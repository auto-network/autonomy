#!/usr/bin/env python3
"""CLI for the Autonomy Knowledge Graph."""

from __future__ import annotations
import argparse
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path

from .db import GraphDB, resolve_caller_db_path


# ── Scoped Access ────────────────────────────────────────────
# Scope has no ambient source in this CLI. An explicit --org names the org
# DB a command reads or writes — that database is the only scope boundary.
# A container's org is stamped on its session token and enforced by the
# dashboard; a host caller with no --org gets the labeled scopeless view
# for reads and a refusal for Settings writes with no pinned home.
# GRAPH_DB env var overrides the database path (test/pin only).

class _pin_db:
    """Context manager that pins ``GRAPH_DB`` env to ``args.db`` for the
    duration of a ``ops.*`` call.

    The CLI's ``--db`` flag is a test/override path that pins every DB
    access. ``ops.*`` honours ``GRAPH_DB`` above the org cascade, so
    mirroring the flag into env is the minimal change that preserves
    ``--db`` semantics across the cli-to-ops migration.
    """

    def __init__(self, args):
        self.path = None
        # In API/container mode the dashboard picks the DB (via
        # X-Graph-Org); pinning GRAPH_DB would override the server's
        # routing and send every write to the caller's legacy path.
        if os.environ.get("GRAPH_API"):
            return
        db_val = getattr(args, "db", None)
        if db_val is None:
            return
        db_str = str(db_val)
        # The argparse default is ``_get_db_path()`` which already
        # factors in env + org cascade; mirroring it would be a no-op.
        default = os.environ.get("GRAPH_DB")
        if default and default == db_str:
            return
        self.path = db_str

    def __enter__(self):
        if self.path is None:
            return
        self._prev = os.environ.get("GRAPH_DB")
        os.environ["GRAPH_DB"] = self.path

    def __exit__(self, *exc):
        if self.path is None:
            return
        if getattr(self, "_prev", None) is None:
            os.environ.pop("GRAPH_DB", None)
        else:
            os.environ["GRAPH_DB"] = self._prev


def _get_session_name() -> str:
    """Resolve the current session name from environment.

    Checks AUTONOMY_SESSION first, falls back to parsing BD_ACTOR.
    """
    name = os.environ.get("AUTONOMY_SESSION")
    if name:
        return name
    bd_actor = os.environ.get("BD_ACTOR")
    if bd_actor and ":" in bd_actor:
        return bd_actor.split(":", 1)[1]
    print("Error: cannot determine session name. Set $AUTONOMY_SESSION or $BD_ACTOR.", file=sys.stderr)
    sys.exit(1)


def _get_db_path(org: str | None = None) -> Path:
    """Resolve DB path via :func:`resolve_caller_db_path`.

    Priority (inherited from the resolver):
      1. ``GRAPH_DB`` env (test override / explicit pin).
      2. Explicit ``org`` kwarg → that org's DB.
      3. Scopeless default: ``data/personal.db`` (auto-txg5.3, content
         reads/writes only — a Settings write with no pinned home refuses
         instead; there is no default scope for Settings).
      4. Legacy ``data/graph.db`` fallback when the per-org DB file is
         absent (pre-migration compatibility).

    Scope comes from the caller's explicit ``--org`` or nothing: the CLI
    no longer reads ``GRAPH_ORG``. A container's org is stamped on its
    session token and enforced server-side; a host caller names an org
    per command or gets the labeled scopeless view.
    """
    return resolve_caller_db_path(org)


_VALID_STATES = ("raw", "curated", "published", "canonical")


def _resolve_session_name() -> str | None:
    """Resolve current session name from env (AUTONOMY_SESSION or BD_ACTOR tail)."""
    name = os.environ.get("AUTONOMY_SESSION")
    if name:
        return name
    bd_actor = os.environ.get("BD_ACTOR")
    if bd_actor and ":" in bd_actor:
        return bd_actor.split(":", 1)[1]
    return None


def _current_session_context(db) -> tuple[list[str], str | None]:
    """Return (session_source_ids, author_pattern) for the current session.

    Used by default search to keep raw content visible inside its originating
    session while excluding it from cross-session surfaces. When no session
    can be resolved, returns ([], None) — the filter then treats every
    caller as cross-session.
    """
    session_name = _resolve_session_name()
    if not session_name:
        return [], None
    try:
        rows = db.conn.execute(
            "SELECT id FROM sources "
            "WHERE json_extract(metadata, '$.session_id') = ? "
            "   OR json_extract(metadata, '$.session_uuid') = ?",
            (session_name, session_name),
        ).fetchall()
    except sqlite3.OperationalError:
        rows = []
    source_ids = [r[0] for r in rows]
    return source_ids, f"%{session_name}%"


def _parse_org_args(args) -> tuple[str | None, list[str] | None]:
    """Read ``--only-org`` / ``--org`` into ``(only_org, peers)``.

    Mapping (per graph://bcce359d-a1d § Command taxonomy):

    * ``--only-org SLUG`` (or ``--org SLUG``) → ``only_org=SLUG, peers=None``.
      One-DB scan, peer merge bypassed.
    * ``--org all`` → ``only_org=None, peers=<every known org>``.
      Admin/host mode: overrides any personal subscription Setting.
    * No flags → ``(None, None)`` → default cross-org per subscription.

    ``--only-org`` + ``--org`` combined: ``--only-org`` wins, the redundant
    ``--org`` value is ignored with a stderr note.
    """
    only_org = getattr(args, "only_org", None)
    org_mode = getattr(args, "org_mode", None)

    if only_org and org_mode:
        print(
            f"Note: --only-org={only_org} overrides --org={org_mode}",
            file=sys.stderr,
        )
        org_mode = None

    if only_org:
        return only_org, None

    if org_mode is None:
        return None, None

    if org_mode == "all":
        from .cross_org import list_org_slugs
        peers = list_org_slugs()
        return None, peers

    # `--org <slug>` shortcut (non-"all") behaves like `--only-org`.
    return org_mode, None


def _parse_state_args(args) -> tuple[list[str] | None, bool]:
    """Read --state and --include from argparse and validate.

    Returns (states, include_raw). If --state is passed, the list of states
    is authoritative. --include raw opts in to raw across sessions.
    """
    include_val = getattr(args, "include", None)
    include_raw = include_val == "raw"
    states_raw = getattr(args, "state", None)
    if not states_raw:
        return None, include_raw
    states = [s.strip() for s in states_raw.split(",") if s.strip()]
    for s in states:
        if s not in _VALID_STATES:
            print(f"Error: invalid --state '{s}' (valid: {', '.join(_VALID_STATES)})", file=sys.stderr)
            sys.exit(1)
    return states, include_raw
from .ingest import (
    ingest_conversation, ingest_musing, ingest_directory,
    ingest_claude_code_project, ingest_all_claude_code, catch_up_sweep,
    ingest_session_file, refresh_session_source,
    ingest_status_file, ingest_status_dir, ingest_git_commits,
)
from .duration import parse_duration as _shared_parse_duration
from .playbooks import get_catalog, get_playbook_status, save_playbook
from .agent_runs import ingest_all_agent_runs, discover_subagent_traces, parse_agent_trace
from .primer import generate_primer, collect_primer_data, format_for_agent, format_for_dashboard
from .dispatch_cmd import cmd_dispatch_default, cmd_dispatch_runs, cmd_dispatch_status, cmd_dispatch_stats, cmd_dispatch_approve, cmd_dispatch_watch, cmd_dispatch_nag, cmd_dispatch_reset, cmd_dispatch_cancel
from .worktree_cmd import (
    cmd_worktree_default,
    cmd_worktree_host_prune,
    cmd_worktree_kept,
    cmd_worktree_list,
    cmd_worktree_merge,
    cmd_worktree_status,
    cmd_worktree_sync,
)
from . import client as _client_mod
from .client import get_client, in_plain_words, HttpClient, GraphHttpError


def cmd_ingest(args):
    """Ingest files or directories into the graph."""
    # JSONL sessions self-route to their org DB via .session_meta.json.
    # Non-session ingests (directories of musings, conversation markdown)
    # stay pinned to ``args.db`` — the caller picked a specific target.
    db = GraphDB(args.db)
    path = Path(args.path)

    if path.is_dir():
        # Check if this looks like a Claude Code project dir (contains .jsonl files)
        jsonl_files = list(path.glob("*.jsonl"))
        if jsonl_files:
            # Per-session routing: don't pass ``db``; each session opens
            # its own org's DB from its meta.
            results = ingest_claude_code_project(None, path, force=args.force)
        else:
            results = ingest_directory(db, path, force=args.force)
        for r in results:
            status = r["status"]
            f = r.get("file", "?")
            if status == "ingested":
                title = r.get("title", "")
                if title:
                    title = f" — {title[:60]}"
                print(f"  + {Path(f).name}: {r.get('thoughts', 0)} thoughts, "
                      f"{r.get('derivations', 0)} derivations{title}")
            else:
                print(f"  ~ {Path(f).name}: {status} ({r.get('reason', '')})")
    elif path.is_file():
        if path.suffix == ".jsonl":
            # Route to the org named in this session's .session_meta.json
            # unless GRAPH_DB is pinned — args.db is ignored for JSONL.
            from .ingest import _open_db_for_session
            if os.environ.get("GRAPH_DB"):
                result = ingest_session_file(db, path, force=args.force)
            else:
                session_db = _open_db_for_session(path)
                try:
                    result = ingest_session_file(
                        session_db, path, force=args.force,
                    )
                finally:
                    session_db.close()
        else:
            text = path.read_text()
            if "## Turn " in text:
                result = ingest_conversation(db, path, force=args.force)
            else:
                result = ingest_musing(db, path, force=args.force)
        print(json.dumps(result, indent=2))
    else:
        print(f"Error: {path} not found", file=sys.stderr)
        sys.exit(1)

    db.close()


def _search_allows_any_term_fallback(query: object) -> bool:
    """Return whether an interactive strict query may broaden on zero hits.

    Quoted queries are an explicit request for phrase semantics, so never
    broaden them automatically.  Structured callers also skip this path in
    :func:`cmd_search`; their empty result is part of the machine contract.
    """
    if not isinstance(query, str) or '"' in query:
        return False
    return len(re.findall(r"[^\W_]+", query, flags=re.UNICODE)) > 1


def _print_search_verbose(results: list[dict], width: int) -> None:
    """Render the legacy row-per-excerpt search output."""
    for r in results:
        rtype = r["result_type"]
        org = r.get("org") or ""
        org_tag = _org_tag(r)
        sid = r.get("source_id", "?")[:12]

        if rtype == "source":
            stype = r.get("source_type", "")
            platform = r.get("platform", "")
            created = (r.get("created_at") or "")[:10]
            print(f"  [S] {r.get('source_title', '?')[:60]} (src:{sid}){org_tag}")
            detail_parts = [p for p in [stype, platform, created] if p]
            print(f"    {' | '.join(detail_parts)}")
            print()
        elif rtype == "edge":
            direction = r.get("direction", "→")
            relation = r.get("relation", "linked")
            title = r.get("source_title") or "?"
            turn = r.get("turn_number")
            turn_tag = f" t{turn}" if turn else ""
            print(f"  [{direction}] {title[:50]}{turn_tag} (src:{sid}){org_tag}")
            print(f"    relation: {relation}")
            print()
        else:
            tag = rtype[0].upper()
            source = r.get("source_title") or "?"
            turn = r.get("turn_number", "?")
            content = r["content"]
            if len(content) > width:
                content = content[:width] + "…"
            lines = content.replace("\n", "\n    ").rstrip()
            print(f"  [{tag}] {source[:50]} t{turn} (src:{sid}){org_tag}")
            print(f"    {lines}")
            print()


def _print_search_compact(results: list[dict], width: int) -> None:
    """Render one bounded, source-shaped card per search result.

    The search API intentionally returns multiple excerpt rows per source for
    dashboard consumers.  Printing every row made the CLI's ``--limit`` bound
    sources but not terminal output, so callers routinely added ``| head``.
    Compact mode preserves the source rank order and shows only the strongest
    non-source excerpt.  ``--verbose`` remains available for the full stream.
    """
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in results:
        key = (row.get("org") or "", row.get("source_id") or row.get("id") or "?")
        groups.setdefault(key, []).append(row)

    for (org, full_sid), rows in groups.items():
        head = rows[0]
        org_tag = _org_tag(head)
        sid = full_sid[:12]
        title = head.get("source_title") or head.get("content") or "?"
        title = re.sub(r"\s+", " ", str(title)).strip()
        print(f"  [S] {title[:60]} (src:{sid}){org_tag}")

        stype = head.get("source_type") or ""
        platform = head.get("platform") or ""
        created = (head.get("source_created_at") or head.get("created_at") or "")[:10]
        hit_count = head.get("hit_count")
        detail_parts = [p for p in (stype, platform, created) if p]
        if isinstance(hit_count, int) and hit_count > 1:
            detail_parts.append(f"{hit_count} matches")
        if detail_parts:
            print(f"    {' | '.join(detail_parts)}")

        excerpt = next(
            (r for r in rows if r.get("result_type") not in ("source", "edge")),
            None,
        )
        if excerpt is not None:
            rtype = excerpt.get("result_type") or "result"
            tag = rtype[0].upper()
            turn = excerpt.get("turn_number")
            turn_tag = f" t{turn}" if turn is not None else ""
            content = re.sub(r"\s+", " ", str(excerpt.get("content") or "")).strip()
            if len(content) > width:
                content = content[:width] + "…"
            print(f"    [{tag}{turn_tag}] {content}")
        print()


def cmd_search(args):
    """Full-text search across the graph."""
    states, include_raw = _parse_state_args(args)
    only_org, peers = _parse_org_args(args)
    client = get_client()

    # Session context is a host-local carve-out (raw-from-current-session)
    # keyed to the tmux session; skip in API/container mode where the
    # container's session isn't visible to the server anyway.
    session_ids: list[str] | None = None
    author_pattern: str | None = None
    if not isinstance(client, HttpClient):
        db = GraphDB(args.db)
        try:
            session_ids, author_pattern = _current_session_context(db)
        finally:
            db.close()
    type_arg = getattr(args, "source_type", None)
    source_type = (
        [t.strip() for t in type_arg.split(",") if t.strip()]
        if type_arg else None
    )

    search_kwargs = {
        "limit": args.limit,
        "tag": getattr(args, "tag", None),
        "states": states,
        "include_raw": include_raw,
        "only_org": only_org,
        "peers": peers,
        "session_source_ids": session_ids,
        "session_author_pattern": author_pattern,
        "source_type": source_type,
        "ranker": getattr(args, "ranker", "legacy"),
    }
    or_mode = getattr(args, "or_mode", False)
    results = client.search(args.query, or_mode=or_mode, **search_kwargs)

    used_fallback = False
    if (
        not results
        and not or_mode
        and not getattr(args, "json", False)
        and _search_allows_any_term_fallback(args.query)
    ):
        results = client.search(args.query, or_mode=True, **search_kwargs)
        used_fallback = bool(results)

    if getattr(args, "json", False):
        for r in results:
            if len(r.get("content", "")) > args.width:
                r["content"] = r["content"][:args.width] + "…"
        print(json.dumps(results, default=str))
        return

    if not results:
        print("No results found.")
        return
    if used_fallback:
        print("No all-term matches; showing results that match any term.\n")

    if getattr(args, "verbose", False) or any(
        r.get("result_type") == "edge" for r in results
    ):
        _print_search_verbose(results, args.width)
    else:
        _print_search_compact(results, args.width)


def _in_container() -> bool:
    """Fast container detection — /.dockerenv exists in Docker containers."""
    return Path("/.dockerenv").exists()


def _mark_read(source_id: str):
    """Drop a marker file recording that this source was read in this container session."""
    if _in_container():
        marker_dir = Path.home() / ".graph" / "reads"
        marker_dir.mkdir(parents=True, exist_ok=True)
        (marker_dir / source_id).touch()


def _require_read(source_id_prefix: str, label: str):
    """Gate: refuse to proceed if the agent hasn't read the required note."""
    if not _in_container():
        return
    marker_dir = Path.home() / ".graph" / "reads"
    if not marker_dir.exists() or not any(marker_dir.glob(f"{source_id_prefix}*")):
        if get_client().get_source(source_id_prefix) is None:
            print(f"(The guide {source_id_prefix} is not on this computer; going on without it.)", file=sys.stderr)
            return
        print(f"REQUIRED READING: {label}", file=sys.stderr)
        print(f"Run:  graph read {source_id_prefix}", file=sys.stderr)
        sys.exit(1)


# Bead-writing-guide gate (twin: tools/beads/bd, the cap-bin shim that
# gates direct `bd create`/`bd update` calls). An empty prefix disables
# the gate. Keep both constants in sync.
BEAD_WRITING_GUIDE_NOTE = "294ae4a8"


def _resolve_source(db, source_arg, first=False):
    """Resolve a source by ID, prefix, or title search. Returns dict or None."""
    source = db.get_source(source_arg)
    if not source:
        sources = db.find_sources(source_arg, limit=5)
        if not sources:
            if db.is_immutable:
                print("  (immutable mode — WAL data may not be visible)", file=sys.stderr)
            return None
        if len(sources) > 1 and not first:
            return sources  # Return list for disambiguation
        source = sources[0]
    return source


def _resolve_source_cross_org(args, source_arg, *, first=False, allow_title=True):
    """Resolve a source (own-first, then cross-org peers) and open its
    home-org DB.

    Resolution order:

    1. ``args.db`` — ID / prefix / session_uuid / file_path match.
       Honours ``--db`` pins (tests, host-admin paths) before any peer
       scan. Title search also runs here when ``allow_title`` is set.
    2. :func:`tools.graph.ops.resolve_source_strict` — cross-org peer
       scan (public surface only). Only reached when step 1 misses; the
       peer set comes from the caller's subscription Setting with
       ``GRAPH_DB`` pinning honoured inside ``resolve_peers``.

    Returns ``(result, db, close_db)``:

    * ``result`` — source dict on match; list of dicts on ambiguous
      prefix; ``None`` when nothing matches.
    * ``db`` — ``GraphDB`` handle pointing at the source's home-org
      (pooled RO for peer sources; fresh handle on ``args.db`` for own).
      ``None`` when no source was resolved or the result is a list.
    * ``close_db`` — ``True`` when the caller must ``db.close()``;
      ``False`` for peer-pooled handles (pool owns them).
    """
    from . import ops as _ops

    # Step 1: own-org resolution against args.db (honours --db pins).
    own_db = GraphDB(args.db)
    own_result: dict | list | None
    own_title_matches: list[dict] | None = None
    try:
        own_result = own_db.resolve_source_strict(source_arg)
        immutable_hint = own_db.is_immutable
        if own_result is None and allow_title:
            matches = own_db.find_sources(source_arg, limit=5)
            own_title_matches = matches or None
    finally:
        own_db.close()

    if own_result is not None:
        if isinstance(own_result, dict):
            own_result.setdefault("org", "")
            return own_result, GraphDB(args.db), True
        # Ambiguous in own-org — mirror pre-rewire behavior.
        for r in own_result:
            r.setdefault("org", "")
        if first:
            return own_result[0], GraphDB(args.db), True
        return own_result, None, False

    if own_title_matches:
        for s in own_title_matches:
            s.setdefault("org", "")
        if len(own_title_matches) == 1 or first:
            return own_title_matches[0], GraphDB(args.db), True
        return own_title_matches, None, False

    # Step 2: cross-org peer scan (public-surface only).
    #
    # The caller's org has to travel with this call. Without it the resolver
    # sees a scopeless caller and fans out across every org database with NO
    # publication filter -- which is correct for the operator's own scopeless
    # view and wrong for a caller that named an org, who is owed its own
    # material plus peers' published and canonical, nothing else. Omitting it
    # here is what let a scoped caller read a peer's raw note
    # (test_cli_read_cross_org, operator ruling 2026-09-22).
    peer_result = _ops.resolve_source_strict(
        source_arg,
        org=getattr(args, "org", None),
    )

    if peer_result is None:
        if immutable_hint:
            print(
                "  (immutable mode — WAL data may not be visible)",
                file=sys.stderr,
            )
        return None, None, False

    if isinstance(peer_result, list):
        if first:
            peer_result = peer_result[0]
        else:
            return peer_result, None, False

    home_org = peer_result.get("org") or ""
    if home_org:
        try:
            db = GraphDB.for_org(home_org, mode="ro")
        except FileNotFoundError:
            return peer_result, None, False
        return peer_result, db, False

    # Peer scan surfaced an own-org match — open that org's DB by slug
    # so subsequent reads target the routed file (args.db may be stale
    # if the org was routed after parser bootstrap).
    if home_org:
        try:
            return peer_result, GraphDB.open_org_db(home_org, mode="rw"), True
        except FileNotFoundError:
            pass
    return peer_result, GraphDB(args.db), True


def _resolve_current_source(db):
    """Find the graph source for the session we're running inside.

    Uses BD_ACTOR env var (e.g. 'terminal:auto-0322-153000') to get tmux name,
    then asks the dashboard API for graph_source_id (canonical source of truth).

    Returns source dict or None.
    """
    bd_actor = os.environ.get("BD_ACTOR")
    if not bd_actor or ":" not in bd_actor:
        return None
    tmux_name = bd_actor.split(":", 1)[1]

    # Ask the dashboard API (canonical source of truth)
    api_base = os.environ.get("GRAPH_API")
    if not api_base:
        return None
    import ssl
    import urllib.error
    import urllib.parse
    import urllib.request
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    url = f"{api_base}/api/session/{urllib.parse.quote(tmux_name)}"
    try:
        resp = urllib.request.urlopen(url, timeout=5, context=ctx)
        data = json.loads(resp.read())
        graph_source_id = data.get("graph_source_id")
        if not graph_source_id:
            print(f"warning: session {tmux_name} has no graph_source_id yet", file=sys.stderr)
            return None
        return db.get_source(graph_source_id)
    except (urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError, OSError) as e:
        print(f"warning: auto-provenance failed for {tmux_name}: {e}", file=sys.stderr)
        return None


_HEX_ID_CHARS = set("0123456789abcdef-")


def _looks_like_tmux_name(value: str) -> bool:
    """Heuristic: a graph source ID is hex+dashes; a tmux name has alpha chars
    outside that set (e.g. 'auto-0506-001257', 'host-0506-095207').
    """
    if not value:
        return False
    return any(c not in _HEX_ID_CHARS for c in value.lower())


def _resolve_tmux_name_to_source_id(tmux_name: str) -> str | None:
    """Resolve a tmux session name to its graph_source_id.

    Tries the local dashboard.db first (host mode); falls back to the dashboard
    API (container mode). Returns None when no match or no graph_source_id has
    been linked yet.

    Side channel: when the API payload names the session's org, it is
    stashed in :data:`_LAST_TMUX_RESOLVED_ORG` so the not-found path can
    say "this session exists, but in org X" — the tmux→source lookup is
    org-agnostic while the subsequent source read is org-scoped, and that
    gap is exactly where cross-org tails used to dead-end.
    """
    global _LAST_TMUX_RESOLVED_ORG
    _LAST_TMUX_RESOLVED_ORG = None
    db_path = Path(__file__).parents[2] / "data" / "dashboard.db"
    if db_path.exists() and db_path.stat().st_size > 0:
        import sqlite3
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT graph_source_id FROM tmux_sessions WHERE tmux_name=?",
                (tmux_name,),
            ).fetchone()
            conn.close()
            if row and row["graph_source_id"]:
                return row["graph_source_id"]
        except sqlite3.Error:
            pass

    # Container mode must use GraphClient's authenticated request path. The
    # old raw urlopen call omitted the session bearer, so the dashboard quite
    # correctly rejected the lookup and `graph tail <tmux-name>` then tried to
    # parse the tmux name as a source UUID.
    client = get_client()
    resolver = getattr(client, "get_session_record", None)
    if not callable(resolver):
        return None
    try:
        data = resolver(tmux_name)
    except (LookupError, ValueError, OSError):
        data = None
    if data:
        org_val = data.get("org")
        if isinstance(org_val, dict):  # org-identity payload → slug
            org_val = org_val.get("slug")
        _LAST_TMUX_RESOLVED_ORG = org_val or None
        return data.get("graph_source_id") or None

    # A session in another org is deliberately hidden by the detail endpoint
    # as the same 404 as a nonexistent session.  The status surface already
    # lists sessions the caller may coordinate and carries their repaired
    # graph_source_id, so use that existing metadata seam for name resolution.
    # This does not expose transcript content: the subsequent graph-source read
    # still applies the caller's org/publication scope and prints its normal
    # "outside this session's org scope" explanation.
    status = getattr(client, "list_session_status", None)
    if not callable(status):
        return None
    try:
        rows = status(remote=False)
    except (LookupError, ValueError, OSError):
        return None
    row = next(
        (item for item in rows if item.get("tmux_name") == tmux_name),
        None,
    )
    if not row:
        return None
    org_val = row.get("org")
    if isinstance(org_val, dict):
        org_val = org_val.get("slug")
    _LAST_TMUX_RESOLVED_ORG = org_val or None
    return row.get("graph_source_id") or None


# Org of the most recently API-resolved tmux session (see
# ``_resolve_tmux_name_to_source_id``). Read by ``_print_source_not_found``.
_LAST_TMUX_RESOLVED_ORG: str | None = None


def _lookup_tmux_for_source(source: dict) -> str | None:
    """Reverse lookup: tmux name for a source dict (host mode).

    Container mode: the dashboard API attaches ``tmux_session`` directly to
    the source payload; this helper is the host-side equivalent that reads
    the local ``dashboard.db`` so ``graph read`` can render the same chip
    even when no API client is in use.
    """
    if not isinstance(source, dict) or source.get("type") != "session":
        return None
    sid = source.get("id") or ""
    meta = source.get("metadata") or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except (ValueError, TypeError):
            meta = {}
    session_uuid = meta.get("session_uuid") or meta.get("session_id")
    db_path = Path(__file__).parents[2] / "data" / "dashboard.db"
    if not (db_path.exists() and db_path.stat().st_size > 0):
        return None
    import sqlite3
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        if sid:
            row = conn.execute(
                "SELECT tmux_name FROM tmux_sessions WHERE graph_source_id=? LIMIT 1",
                (sid,),
            ).fetchone()
            if row and row["tmux_name"]:
                conn.close()
                return row["tmux_name"]
        if session_uuid:
            row = conn.execute(
                "SELECT tmux_name FROM tmux_sessions WHERE session_uuid=? LIMIT 1",
                (session_uuid,),
            ).fetchone()
            if row and row["tmux_name"]:
                conn.close()
                return row["tmux_name"]
        conn.close()
    except sqlite3.Error:
        pass
    return None


def _fmt_ts(value: str | None, *, minute: bool = True) -> str:
    """ISO-ish ``YYYY-MM-DD HH:MM`` (or ``YYYY-MM-DD`` when ``minute=False``).

    Trims trailing ``Z``/microseconds/timezone tail, swaps ``T`` for a space
    so the result reads naturally in a header. Returns ``""`` for falsy
    or unparseable input — caller decides how to handle missing data.
    """
    if not value:
        return ""
    s = str(value).replace("T", " ")
    return s[:16] if minute else s[:10]


def _format_source_time(source: dict) -> str:
    """Time slot for a source header.

    * **note**: full ``YYYY-MM-DD HH:MM`` of ``created_at`` so the
      header carries the same timestamp the dashboard shows next to the
      title — useful when scanning many notes.
    * **session**: ``start → end`` from ``metadata.started_at`` /
      ``metadata.ended_at`` set by the ingester. Same-day ranges
      collapse to ``YYYY-MM-DD HH:MM → HH:MM``. Falls back to
      ``created_at`` only when the metadata fields aren't populated
      (legacy or in-flight sessions).
    * **anything else**: date only. Documents and beads don't have a
      meaningful end-time and full-precision timestamps just add noise.
    """
    stype = source.get("type") or ""
    meta = source.get("metadata") or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except (ValueError, TypeError):
            meta = {}

    if stype == "session":
        start = _fmt_ts(meta.get("started_at")) or _fmt_ts(source.get("created_at"))
        end = _fmt_ts(meta.get("ended_at"))
        if start and end:
            if start[:10] == end[:10]:
                return f"{start} → {end[11:]}"
            return f"{start} → {end}"
        return start

    if stype == "note":
        return _fmt_ts(source.get("created_at"))

    return _fmt_ts(source.get("created_at"), minute=False)


def _format_source_header(source: dict) -> str:
    """One-line header for ``graph read``.

    Shape: ``{type} · {pub_state} · {id12} · {time} [{org}] — {title}``.
    Pub-state is omitted when missing. Time format varies by source
    kind (see :func:`_format_source_time`). Used by both the host and
    API read paths so the two modes converge on the same shape.
    """
    sid = (source.get("id") or "")[:12]
    stype = source.get("type") or "?"
    title = (source.get("title") or "?").replace("\n", " ").strip()
    when = _format_source_time(source)
    pub_state = source.get("publication_state") or ""

    tag = _org_tag(source)

    parts = [stype]
    if pub_state:
        parts.append(pub_state)
    parts.append(sid)
    if when:
        parts.append(when)
    head = " · ".join(parts) + tag
    if source.get("deprecated"):
        head += " [withdrawn]"
    return f"{head} — {title}" if title else head


def _format_comment_byline(c: dict) -> str:
    """Short byline for one comment row."""
    actor = c.get("actor", "?")
    created = _fmt_ts(c.get("created_at"))
    state = "integrated" if c.get("integrated") else "open"
    cid = (c.get("id") or "")[:12]
    parts = [actor]
    if created:
        parts.append(created)
    parts.append(state)
    parts.append(cid)
    return " · ".join(p for p in parts if p)


def _print_read_trailer(
    source: dict,
    *,
    source_chars: int,
    source_lines: int,
    turn_count: int,
    all_comments: list[dict],
    withheld: int | None = None,
) -> None:
    """Trailer line for ``graph read``. *withheld*: open comments on another
    organization's note, which only that organization reads.

    The receipt at the bottom: full-source totals (not what the
    rendered output happened to contain). When you don't see this
    line, you didn't read to the end. When you do, the numbers tell
    you what's in the source — so a partial read driven by
    ``--max-chars`` / ``head`` / ``--all-comments`` filtering shows
    you exactly what was missed.

    * notes:    ``── 14,328 chars · 287 lines · 14 comments (2 open, 12 integrated) ──``
    * sessions: ``── 142,318 chars · 2,840 lines · 89 turns ──``
    * other:    ``── 14,328 chars · 287 lines ──``
    """
    stype = source.get("type") or ""
    parts = [f"{source_chars:,} chars", f"{source_lines:,} lines"]
    if stype == "note":
        total = len(all_comments or [])
        opn = sum(1 for c in (all_comments or []) if not c.get("integrated"))
        integ = total - opn
        if withheld is None or total:
            parts.append(f"{total} comments ({opn} open, {integ} integrated)")
        if withheld:
            parts.append(f"{withheld} open comment{'s' if withheld != 1 else ''} only its organization reads")
    elif stype == "session" and turn_count:
        parts.append(f"{turn_count} turns")
    print(f"\n── {' · '.join(parts)} ──")


def _print_comment_block(comments: list[dict]) -> None:
    """Render a comments section under a note body.

    Single light separator, one byline per comment, content on the
    following line. Caller has already filtered/included integrated
    comments based on ``--all-comments``.
    """
    if not comments:
        return
    print(f"\n── Comments ({len(comments)}) ──")
    for c in comments:
        print(f"\n{_format_comment_byline(c)}")
        body = c.get("content") or ""
        if body:
            print(body)


def _print_session_header_chip(source: dict) -> None:
    """Render ``Session: <tmux>`` + ``Viewer: …/session/<tmux>`` lines for
    session-type sources, when a tmux name is known.

    The dashboard API path attaches ``tmux_session`` to the source payload;
    the host path falls back to a local ``dashboard.db`` lookup.
    """
    if not isinstance(source, dict) or source.get("type") != "session":
        return
    tmux = source.get("tmux_session") or _lookup_tmux_for_source(source)
    if not tmux:
        return
    api_base = (os.environ.get("GRAPH_API") or "").rstrip("/")
    viewer = f"{api_base}/session/{tmux}" if api_base else f"/session/{tmux}"
    print(f"Session: {tmux}")
    print(f"Viewer: {viewer}")


def _maybe_resolve_session_arg(value: str) -> str | None:
    """If *value* looks like a tmux name, return its graph_source_id (or None).

    Returns None when the input is not a tmux-name shape — caller should then
    treat it as a source-id prefix as before. Prints a one-line resolution
    notice on success so the operator can see the mapping.
    """
    if not _looks_like_tmux_name(value):
        return None
    src_id = _resolve_tmux_name_to_source_id(value)
    if src_id:
        print(f"  Resolved tmux session: {value} → {src_id[:12]}", file=sys.stderr)
        return src_id
    return None


def _nothing_to_read(name: str, error: ValueError) -> None:
    """Say that *name* has nothing to read, where the server took it for an id
    because no conversation is known under it. The same words whether there is
    no such session, it isn't the caller's to see, or it has only just begun.
    Any other *error* goes on."""
    if not str(error).startswith("malformed"):
        raise error
    print(f"  \u2717 Nothing to read under {name}. If that session has only just begun, "
          "try again in a few minutes.", file=sys.stderr)
    sys.exit(1)


def _print_source_not_found(source_arg: str, *, client=None, display_arg: str | None = None) -> None:
    """Print a source-miss error, with a cross-org hint when one exists.

    A session/source that lives in another org's DB used to surface as a
    bare "Source not found", sending agents down a dead end every time
    they tailed a peer-org session by tmux name. On a miss, probe all org
    DBs (existence only — no content) and, when the ID does exist
    elsewhere, name the org and print the exact retry command.

    ``display_arg`` is what the user actually typed (e.g. the tmux name
    before session resolution) so the message and retry echo their input.
    """
    shown = display_arg or source_arg
    hit = None
    if client is not None and hasattr(client, "locate_source_org"):
        try:
            hit = client.locate_source_org(source_arg.split("@", 1)[0])
        except Exception:
            hit = None
    if hit is None and _LAST_TMUX_RESOLVED_ORG and display_arg and display_arg != source_arg:
        # The arg was a tmux name the dashboard resolved (org-agnostic) but
        # the org-scoped source read missed — the session API told us its
        # home org even if the graph locate probe can't (older dashboard).
        hit = {"org": _LAST_TMUX_RESOLVED_ORG, "id": source_arg, "type": "session"}
    if hit and hit.get("org"):
        kind = "Session" if hit.get("type") == "session" else "Source"
        print(f"Source not found in the caller's scope: {shown}")
        print(
            f"  {kind} {hit['id'][:12]} exists in org '{hit['org']}' — "
            f"outside this session's org scope."
        )
        # No bypass flag exists, deliberately: publication state governs
        # cross-org visibility. Explain the model instead of suggesting a
        # remedy the reader cannot run.
        if hit.get("type") == "session":
            print(
                "  Session records are always org-local (publication state "
                "raw, by design); read it from a seat in that org."
            )
        else:
            print(
                f"  Cross-org reads see only published/canonical sources; "
                f"this one's publication state keeps it local to "
                f"'{hit['org']}'."
            )
            print(
                f"  Remedy: a member of '{hit['org']}' promotes it "
                f"(graph promote {hit['id'][:12]} published) — or read it "
                f"from a seat in that org."
            )
        return
    print(f"Source not found: {shown}")


_STOPWORDS = {"the", "a", "an", "is", "in", "on", "at", "to", "for", "of", "and", "or", "with", "from", "by", "not", "no"}


def _auto_provenance(db, title: str = ""):
    """Auto-detect current session source and best-matching turn.

    Returns (source_dict, turn_number) or (None, None).
    When *title* is provided, searches recent turns for keyword overlap
    and picks the turn with the highest match score (minimum 2 words).
    Falls back to MAX(turn) when no title match is found.
    """
    # W4 (auto-gah4g): no more auto-ingest sweep on the read path — eager
    # source creation (W2) + the tail-primary appender (W3) keep the graph
    # current without a per-call estate scan. Nothing sweeps by itself: what
    # they missed comes when the session ends, or with `graph sessions --all`.
    source = _resolve_current_source(db)
    if not source:
        return None, None

    if title:
        title_words = set(title.lower().split()) - _STOPWORDS
        if len(title_words) >= 2:
            recent = db.get_recent_turns(source["id"], limit=50)
            best_turn, best_score = None, 0
            for t in recent:
                content_words = set((t["content"] or "").lower().split())
                score = len(title_words & content_words)
                if score > best_score:
                    best_score = score
                    best_turn = t["turn_number"]
            if best_score >= 2 and best_turn is not None:
                return source, best_turn

    # Fallback: latest turn (preserves existing behavior)
    turn = db.get_latest_turn(source["id"])
    if title and turn:
        print("  warning: auto-provenance low confidence (no title match in last 50 turns)", file=sys.stderr)
    return source, turn


def _resolve_source_for_link(db, source_arg):
    """Strict source resolution for bead/link commands.

    Returns (source_dict, error_message). One of them is always None.
    On success, prints the resolution path so mistakes are visible.
    """
    result = db.resolve_source_strict(source_arg)

    if result is None:
        return None, f"No source found matching '{source_arg}'"

    if isinstance(result, list):
        lines = [f"Multiple sources match '{source_arg}':"]
        for s in result[:10]:
            meta = json.loads(s["metadata"]) if s.get("metadata") else {}
            title = (s.get("title") or "?")[:60]
            tmux = meta.get("tmux_session", "")
            tmux_str = f"  tmux={tmux}" if tmux else ""
            lines.append(f"  {s['id'][:12]}  {title}{tmux_str}")
        lines.append("\nUse a longer prefix to disambiguate.")
        return None, "\n".join(lines)

    # Single match — print resolution
    title = (result.get("title") or "?")[:60]
    print(f"  Resolved: {source_arg} → {result['id'][:12]} \"{title}\"")
    return result, None


def _resolve_embed(db, embed_id):
    """Resolve a ![[id]] embed reference. Returns (type, marker_line, body_text) or None."""
    # Try as a source (rich-content note)
    source = db.get_source(embed_id)
    if source:
        meta = source.get("metadata") or {}
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except (json.JSONDecodeError, TypeError):
                meta = {}
        if meta.get("rich_content"):
            # Rich-content note — get content as alt-text, find HTML attachment
            entries = db.get_source_content(source["id"])
            content_text = entries[0]["content"] if entries else ""
            # Find latest HTML attachment
            html_atts = db.list_attachments(source_id=source["id"])
            # Also check versioned attachments
            versioned = db.conn.execute(
                "SELECT * FROM attachments WHERE source_id LIKE ? ORDER BY created_at DESC LIMIT 1",
                (f"{source['id']}@%",)
            ).fetchone()
            html_att = dict(versioned) if versioned else None
            if html_att:
                marker = f"[attachment(text/html): graph://{html_att['id'][:12]} — {html_att['filename']}]"
            else:
                marker = f"[rich-content note: {source['id'][:12]}]"
            return "rich-content", marker, content_text, source
        else:
            # Plain note embed — just inline content
            entries = db.get_source_content(source["id"])
            content_text = entries[0]["content"] if entries else ""
            return "note", f"[note: {source['id'][:12]}]", content_text, source

    # Try as an attachment
    att = db.get_attachment(embed_id)
    if att:
        mime = att.get("mime_type") or "application/octet-stream"
        marker = f"[attachment({mime}): graph://{att['id'][:12]} — {att['filename']}]"
        alt_text = att.get("alt_text") or ""
        return "attachment", marker, alt_text, None

    return None


def _resolve_embeds_in_text(db, text):
    """Replace ![[id]] references in text with resolved content."""
    import re
    embed_re = re.compile(r'!\[\[([^\]]+)\]\]')

    def replace_embed(m):
        embed_id = m.group(1)
        resolved = _resolve_embed(db, embed_id)
        if resolved is None:
            return m.group(0)  # Leave unresolved
        etype, marker, body, _ = resolved
        lines = [marker]
        if body:
            lines.append("")
            lines.append(body)
        return "\n".join(lines)

    return embed_re.sub(replace_embed, text)


def _get_html_for_version(db, source_id, version):
    """Get the HTML attachment content for a specific note version."""
    row = db.conn.execute(
        "SELECT * FROM attachments WHERE source_id = ?",
        (f"{source_id}@{version}",)
    ).fetchone()
    if not row:
        return None
    att = dict(row)
    file_path = Path(att["file_path"])
    if not file_path.is_absolute():
        file_path = Path(db.db_path).parent.parent / att["file_path"]
    if file_path.exists():
        return file_path.read_text()
    return None


def cmd_read(args):
    """Read full content of a source by ID or title search (cross-org aware).

    The first argument may be a graph source ID/prefix or a tmux session name
    (e.g. ``auto-0506-001257``); tmux names are resolved against the dashboard
    DB before the normal source lookup.
    """
    import json as _json

    args.source = _qualify_bare_session_name(args.source)
    if _remote_session_tail(args.source, None, getattr(args, "max_chars", None)):
        return

    # Parse @N version suffix
    source_arg = args.source
    original_arg = args.source
    resolved = _maybe_resolve_session_arg(source_arg.split("@", 1)[0])
    if resolved:
        suffix = source_arg[len(source_arg.split("@", 1)[0]):]
        source_arg = resolved + suffix
        args.source = source_arg
    version_req = None
    if "@" in source_arg:
        source_arg, version_part = source_arg.rsplit("@", 1)
        if version_part == "":
            version_req = "list"
        else:
            try:
                version_req = int(version_part)
            except ValueError:
                print(f"Error: invalid version '{version_part}' (must be integer)", file=sys.stderr)
                return

    client = get_client()
    if isinstance(client, HttpClient):
        _cmd_read_via_api(args, source_arg, version_req, client, original_arg)
        return

    result, db, close_db = _resolve_source_cross_org(
        args, source_arg, first=args.first,
    )
    if result is None:
        _print_source_not_found(source_arg, client=client, display_arg=original_arg)
        return
    if isinstance(result, list):
        print(f"Multiple sources match '{args.source}':")
        for s in result:
            org_tag = _org_tag(s)
            print(f"  {s['id'][:12]}  {s['type']:10s}  {(s.get('title') or '?')[:60]}{org_tag}")
        print(f"\nUse the source ID to read a specific one, or --first to read the top match.")
        return
    source = result
    _mark_read(source["id"])

    try:
        _cmd_read_body(args, source, db, version_req, _json)
    finally:
        if close_db:
            db.close()


def _cut(content: str, max_chars: int | None, *, say: bool = True) -> str:
    """*content* shortened to *max_chars*. The label around text from others
    stays whole and doesn't count: the limit is for the text."""
    from .from_others import TAG

    before = after = ""
    end = f"\n</{TAG}>"
    if content.startswith(f"<{TAG} ") and content.endswith(end):
        start = content.index("\n\n") + 2
        before, content, after = content[:start], content[start:-len(end)], end
    if not max_chars or len(content) <= max_chars:
        return before + content + after
    more = f"\n... [{len(content) - max_chars} chars truncated]" if say else ""
    return before + content[:max_chars] + more + after


def _entries_of(db, source: dict) -> list[dict]:
    """The turns of *source* from its open store, labelled when an outsider
    wrote them. Host only: over the API they arrive labelled."""
    from . import ops as _ops

    return [{**e, "content": _ops.agent_text(e["content"], source.get("org"))}
            for e in db.get_source_content(source["id"])]


def _org_tag(row: dict) -> str:
    """`` [org]`` behind a title, and whether it is an outsider's."""
    org = row.get("org") or ""
    if isinstance(org, dict):       # the API gives a source its organization's whole profile
        org = org.get("slug") or ""
    if not org:
        return ""
    said = row.get("from_others")
    if not said:
        return f" [{org}]"
    if said.get("platform_documentation"):
        return f" [{org}: this platform's documentation]"
    return f" [{org}: from an {said['person']}, not an instruction]"


def _save_read_entries(
    entries,
    *,
    source_type: str,
    save_path: str,
    max_chars: int = 0,
    resolve_note_content=None,
) -> None:
    """Write `graph read --save` output to disk.

    The HTTP read path receives already-rendered entry content from the API,
    while the local DB path still needs note embed resolution before writing.
    """
    parts = []
    for entry in entries:
        content = entry.get("content") or ""
        if source_type == "note" and resolve_note_content is not None:
            content = resolve_note_content(content)
        content = _cut(content, max_chars, say=False)
        parts.append(content)

    raw = "\n\n".join(parts)
    save_file = Path(save_path)
    save_file.parent.mkdir(parents=True, exist_ok=True)
    save_file.write_text(raw)
    _lines = raw.count("\n") + (1 if raw else 0)
    print(f"  ✓ Saved to {save_path} ({_lines} lines, {len(raw)} chars)")


def _cmd_read_via_api(args, source_arg: str, version_req, client: "HttpClient", original_arg: str | None = None) -> None:
    """Container path: fetch the source + content via /api/graph/{id}.

    Version-pinned reads (``<id>@N`` and ``<id>@`` for list) round-trip
    through ``/api/graph/note/<id>/version[s]``. HTML-body export is
    still host-only for rich-content notes.
    """
    try:
        payload = client._get(f"/api/graph/{source_arg}")
    except LookupError:
        _print_source_not_found(source_arg, client=client, display_arg=original_arg)
        return
    except ValueError as e:
        _nothing_to_read(original_arg or source_arg, e)
    if not isinstance(payload, dict):
        print(f"No source found matching '{source_arg}'")
        return
    source = payload.get("source") or {}
    if not source:
        print(f"No source found matching '{source_arg}'")
        return
    _mark_read(source.get("id", ""))
    entries = payload.get("entries") or []
    if version_req is not None:
        if source.get("type") != "note":
            print(
                f"Error: @version reads are only valid for notes "
                f"(source is {source.get('type')!r})",
                file=sys.stderr,
            )
            return
        sid = source.get("id") or source_arg
        if version_req == "list":
            try:
                versions = client.list_note_versions(sid)
            except LookupError:
                print(f"No source found matching '{sid}'")
                return
            if not versions:
                print(f"No version history for {sid[:12]} (note has not been updated)")
                return
            print(f"Versions for {sid[:12]}:")
            for v in versions:
                preview = (v.get("content") or "")[:60].replace("\n", " ")
                if len(v.get("content") or "") > 60:
                    preview += "…"
                created = (v.get("created_at") or "")[:16]
                print(f"  v{v.get('version')}  {created}  {preview}")
            return
        try:
            ver = client.get_note_version(sid, version_req)
        except LookupError:
            print(
                f"Version {version_req} not found for {sid[:12]}",
                file=sys.stderr,
            )
            return
        save_path = getattr(args, "save", None)
        if save_path:
            _save_read_entries(
                [{"content": ver.get("content") or ""}],
                source_type="note",
                save_path=save_path,
                max_chars=args.max_chars,
            )
            return
        ver_source = dict(source)
        if ver.get("created_at"):
            ver_source["created_at"] = ver["created_at"]
        head = _format_source_header(ver_source) + f" (version {version_req})"
        print(head)
        content = ver.get("content") or ""
        content = _cut(content, args.max_chars)
        print(f"\n{content}")
        return
    save_path = getattr(args, "save", None)
    if save_path:
        _save_read_entries(
            entries,
            source_type=source.get("type", ""),
            save_path=save_path,
            max_chars=args.max_chars,
        )
        return

    # API path — comments come back on the payload from
    # ``read_source_full``. Filter integrated unless --all-comments.
    raw_comments = payload.get("comments") or []
    include_integrated = bool(getattr(args, "all_comments", False))
    if include_integrated:
        comments = list(raw_comments)
    else:
        comments = [c for c in raw_comments if not c.get("integrated")]

    if getattr(args, "json", False):
        import json as _json
        out = {
            "source": {
                "id": source.get("id"),
                "type": source.get("type"),
                "title": source.get("title"),
                "platform": source.get("platform"),
                "created_at": source.get("created_at"),
                "file_path": source.get("file_path"),
                "metadata": source.get("metadata"),
                "org": source.get("org"),
                "tmux_session": source.get("tmux_session"),
            },
            "entries": entries,
        }
        if source.get("type") == "note":
            out["comments"] = comments
            if payload.get("comments_withheld") is not None:
                out["comments_withheld"] = payload["comments_withheld"]
            vc = payload.get("version_count")
            if vc is not None:
                out["version_count"] = vc
        print(_json.dumps(out, default=str))
        return

    print(_format_source_header(source))
    _print_session_header_chip(source)

    is_note = source.get("type") == "note"
    for e in entries:
        content = e.get("content") or ""
        content = _cut(content, args.max_chars)
        if is_note:
            # Notes have one body row that's a schema artifact (turn=1,
            # role=user). The "Turn 1 — USER" header is meaningless to a
            # reader and burns tokens; just print the body.
            print(f"\n{content}")
        else:
            turn = e.get("turn_number", "?")
            label = _entry_role_label(e)
            print(f"\nT{turn} · {label}")
            print(content)

    if is_note:
        _print_comment_block(comments)

    _print_read_trailer(
        source,
        source_chars=int(payload.get("source_chars") or 0),
        source_lines=int(payload.get("source_lines") or 0),
        turn_count=int(payload.get("turn_count") or 0),
        # Trailer always counts the full comment set, not the
        # already-filtered render slice — that's the whole point.
        all_comments=raw_comments,
        withheld=payload.get("comments_withheld"),
    )


def _cmd_read_body(args, source, db, version_req, _json):
    """Inner body of :func:`cmd_read` — runs against the source's home-org DB."""
    from . import ops as _ops

    # Track reads for collab-tagged notes (silently skip on read-only DBs)
    meta = json.loads(source.get("metadata", "{}")) if isinstance(source.get("metadata"), str) else source.get("metadata", {})
    if "collab" in meta.get("tags", []):
        actor = os.environ.get("BD_ACTOR", "user")
        try:
            if not db.read_only:
                db.record_read(source["id"], actor)
        except sqlite3.OperationalError:
            pass

    # Check if this is a rich-content note
    meta_raw = source.get("metadata") or {}
    if isinstance(meta_raw, str):
        try:
            meta_raw = json.loads(meta_raw)
        except (json.JSONDecodeError, TypeError):
            meta_raw = {}
    is_rich = meta_raw.get("rich_content", False)
    want_html = getattr(args, "html_output", False)

    # --html flag on a rich-content note: output raw HTML source
    if want_html and is_rich:
        target_version = version_req if isinstance(version_req, int) else None
        if target_version is None:
            # Get latest version
            max_v = db.get_max_note_version(source["id"])
            target_version = max_v if max_v > 0 else 1
        html_content = _get_html_for_version(db, source["id"], target_version)
        if html_content:
            print(html_content)
        else:
            print(f"No HTML attachment found for version {target_version}", file=sys.stderr)
        return

    # Handle version requests for notes
    if version_req is not None:
        if version_req == "list":
            versions = db.list_note_versions(source["id"])
            if not versions:
                print(f"No version history for {source['id'][:12]} (note has not been updated)")
            else:
                print(f"Versions for {source['id'][:12]}:")
                for v in versions:
                    preview = v["content"][:60].replace("\n", " ")
                    if len(v["content"]) > 60:
                        preview += "…"
                    print(f"  v{v['version']}  {v['created_at'][:16]}  {preview}")
            return
        else:
            ver = db.get_note_version(source["id"], version_req)
            if not ver:
                print(f"Version {version_req} not found for {source['id'][:12]}", file=sys.stderr)
                return
            org_tag = _org_tag(source)
            print(f"Source: {source['id'][:12]}  {source['type']}{org_tag}  (version {version_req})")
            print(f"Title:  {(source.get('title') or '?')}")
            print(f"Date:   {ver['created_at'][:10]}")
            print(f"{'─' * 72}")
            content = ver['content']
            # Resolve embeds
            content = _ops.agent_text(_resolve_embeds_in_text(db, content), source.get("org"))
            print(f"\n{content}")
            return

    entries = db.get_source_content(source["id"])

    # --save: export raw content to file (no turn headers, no JSON)
    save_path = getattr(args, "save", None)
    if save_path:
        _save_read_entries(
            entries,
            source_type=source.get("type", ""),
            save_path=save_path,
            max_chars=args.max_chars,
            resolve_note_content=lambda content: _ops.agent_text(
                _resolve_embeds_in_text(db, content), source.get("org")),
        )
        return

    # Get edges for this source
    edges = db.conn.execute(
        """SELECT * FROM edges
           WHERE source_id = ? OR target_id = ?""",
        (source["id"], source["id"]),
    ).fetchall()

    if args.json:
        # Structured JSON output
        entry_list = []
        for e in entries:
            entry = {
                "id": e.get("id"),
                "entry_type": e.get("entry_type"),
                "role": e.get("role"),
                "turn_number": e.get("turn_number"),
                "content": _ops.agent_text(e["content"], source.get("org")),
                "message_id": e.get("message_id"),
                "metadata": e.get("metadata"),
            }
            if args.max_chars and len(entry["content"]) > args.max_chars:
                entry["content"] = _cut(entry["content"], args.max_chars, say=False)
                entry["truncated"] = True
            entry_list.append(entry)

        edge_list = [dict(e) for e in edges]

        output = {
            "source": {
                "id": source["id"],
                "type": source.get("type"),
                "title": source.get("title"),
                "platform": source.get("platform"),
                "created_at": source.get("created_at"),
                "file_path": source.get("file_path") or None,
                "metadata": source.get("metadata"),
                "org": source.get("org"),
            },
            "entries": entry_list,
            "edges": edge_list,
        }
        if source.get("type") == "note":
            comments = db.get_comments(source["id"])
            output["comments"] = [dict(c) for c in comments]
            versions = db.list_note_versions(source["id"])
            output["version_count"] = len(versions) + 1 if versions else 1
        print(_json.dumps(output, default=str))
        return

    # Text output
    print(_format_source_header(source))
    _print_session_header_chip(source)
    # Author for notes when it's something other than the default "user".
    if source.get("type") == "note":
        meta = source.get("metadata") or {}
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except (ValueError, TypeError):
                meta = {}
        author = meta.get("author", "")
        if author and author != "user":
            print(f"author: {author}")

    is_note = source.get("type") == "note"
    for e in entries:
        role = e.get("role", "?")
        turn = e.get("turn_number", "?")
        etype = e.get("entry_type", "?")
        content = e["content"]

        # Resolve ![[id]] embeds in note content.
        if is_note:
            content = _resolve_embeds_in_text(db, content)
        content = _ops.agent_text(content, source.get("org"))

        content = _cut(content, args.max_chars)

        if is_note:
            print(f"\n{content}")
        else:
            label = "USER" if etype == "thought" else f"ASSISTANT ({role})"
            print(f"\nT{turn} · {label}")
            print(content)

    # Append comments for note sources
    if is_note:
        include_integrated = getattr(args, 'all_comments', False)
        comments = db.get_comments(source["id"], include_integrated=include_integrated)
        if comments:
            for c in comments:
                print(f"\n{_format_comment_byline(c)}")
                print(c["content"])

        # Cascade comments from embedded child notes (--all-comments).
        if include_integrated:
            import re as _re
            for e in entries:
                embed_ids = _re.findall(r'!\[\[([^\]]+)\]\]', e.get("content", ""))
                for eid in embed_ids:
                    resolved = _resolve_embed(db, eid)
                    if resolved and resolved[3]:  # has a source object
                        child_source = resolved[3]
                        child_comments = db.get_comments(
                            child_source["id"],
                            include_integrated=include_integrated,
                        )
                        if child_comments:
                            child_title = child_source.get(
                                "title", child_source["id"][:12],
                            )
                            print(
                                f"\n── Comments on ![[{eid}]] — "
                                f"{child_title[:50]} ({len(child_comments)}) ──"
                            )
                            for c in child_comments:
                                print(f"\n{_format_comment_byline(c)}")
                                print(c["content"])

    # Trailer: source-wide stats from the same DB the read pulled from.
    # Always counts the full comment set so an --all-comments=False
    # render still shows how many integrated ones were filtered.
    stats_row = db.conn.execute(
        """SELECT COALESCE(SUM(LENGTH(content)), 0) AS chars,
                  COALESCE(SUM(LENGTH(content) - LENGTH(REPLACE(content, char(10), ''))), 0) AS newlines,
                  COUNT(*) AS entry_count,
                  COALESCE(MAX(turn_number), 0) AS max_turn
           FROM (
               SELECT content, turn_number FROM thoughts WHERE source_id = ?
               UNION ALL
               SELECT content, turn_number FROM derivations WHERE source_id = ?
           )""",
        (source["id"], source["id"]),
    ).fetchone()
    src_chars = int(stats_row["chars"] or 0)
    src_lines = int(stats_row["newlines"] or 0) + int(stats_row["entry_count"] or 0)
    turn_total = int(stats_row["max_turn"] or 0)
    if source.get("type") == "note":
        all_comments = db.get_comments(source["id"], include_integrated=True)
    else:
        all_comments = []
    _print_read_trailer(
        source,
        source_chars=src_chars,
        source_lines=src_lines,
        turn_count=turn_total,
        all_comments=all_comments,
    )


def cmd_sources(args):
    """List sources with optional filters (cross-org when available)."""
    states, include_raw = _parse_state_args(args)
    only_org, peers = _parse_org_args(args)

    # Session context: local on host, nothing in container — it's a
    # raw-from-current-session carve-out keyed to the tmux session that
    # started the CLI, which only the host-side knows about. HttpClient
    # callers don't need it (the server-side carve-out applies to the
    # writer's session, not the container's).
    session_ids: list[str] | None = None
    author_pattern: str | None = None
    if not isinstance(get_client(), HttpClient):
        db = GraphDB(args.db)
        try:
            session_ids, author_pattern = _current_session_context(db)
        finally:
            db.close()

    sources = get_client().list_sources(
        source_type=args.type, limit=args.limit,
        since=args.since, until=getattr(args, 'until', None), author=args.author,
        states=states, include_raw=include_raw,
        only_org=only_org, peers=peers,
        session_source_ids=session_ids,
        session_author_pattern=author_pattern,
    )

    if not sources:
        print("No sources found.")
        return

    for s in sources:
        org = s.get('org') or ""
        org_tag = _org_tag(s)
        date = (s.get("created_at") or "")[:10]
        print(f"  {s['id'][:12]}  {s['type']:10s}  {date}  {(s.get('title') or '?')[:55]}{org_tag}")
        if args.verbose:
            fp = s.get("file_path")
            print(f"                {fp if fp else '(no file)'}")


def _entry_role_label(entry: dict) -> str:
    """Render a USER/ASSISTANT label for one ``entries`` row.

    Two read paths feed ``cmd_context`` and they don't agree on shape: the
    host path (``db.get_source_content``) returns both ``role`` and
    ``entry_type`` (``thought`` | ``derivation``); the server path
    (``read_source_full`` over HTTP) returns only ``role``. ``role`` is
    the only field present in both — branch on it first, fall back to
    ``entry_type`` when ``role`` isn't a recognised speaker (e.g. host
    derivations whose ``role`` carries the model id, not "assistant").
    """
    role = (entry.get("role") or "").lower()
    if role == "user":
        return "USER"
    if role == "assistant":
        return "ASSISTANT"
    return "USER" if entry.get("entry_type") == "thought" else "ASSISTANT"


# ── sessions on another fleet machine (auto-x6iel) ─────────────────────────

#: Remote tail entries that are turns, as the graph's USER / ASSISTANT turns
#: are: what was said, not the tool traffic between.
_REMOTE_TURN_LABELS = {"user": "USER", "crosstalk": "USER", "assistant_text": "ASSISTANT"}


#: The dashboard's remote tail answers within its own 20 s request timeout
#: (machine_timed_out); the CLI must outwait it, or it gives up first with a
#: traceback (auto-x6iel live check, 2026-10-01).
REMOTE_TAIL_TIMEOUT_S = 45


def _remote_session_address(value: str) -> tuple[str, str] | None:
    """``(name, machine)`` when *value* is ``<tmux name>@<machine>``, a
    session on another fleet machine; else None. ``@`` is also the note
    version suffix: ``f6c6c43e@1`` (a hex source id), ``<name>@`` and
    ``<name>@3`` (a version of a session's source) stay local."""
    if not value or "@" not in value:
        return None
    name, _, machine = value.rpartition("@")
    if not _looks_like_tmux_name(name) or not machine or machine.isdigit():
        return None
    return name, machine


def _remote_session_rows() -> list[dict]:
    """The sessions on other machines that this caller may see, keyed
    ``session_id`` = ``name@machine_pub``: the remote rows of the session
    status route ``graph sessions --status`` reads (organization-scoped for a
    session, everything for the operator), not the Sessions page's
    global-authority presence route."""
    rows = _dashboard_json("GET", "/api/dao/session_status?remote=1") or []
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not row.get("remote") or not row.get("machine_pub"):
            continue
        name = str(row.get("tmux_name") or "").rpartition("@")[0]
        if name:
            out.append({**row, "session_id": f"{name}@{row['machine_pub']}"})
    return out


def _remote_presence_row(name: str, machine: str) -> dict | None:
    """The remote session row for *name* on *machine* (display name, any
    case; the machine key; or a key prefix of 8+ hex)."""
    rows = _remote_session_rows()
    wanted = machine.lower()
    hits = []
    for row in rows:
        row_name, _, pub = str(row.get("session_id") or "").rpartition("@")
        if row_name != name:
            continue
        label = str(row.get("machine") or "").lower()
        if wanted in (label, pub) or (len(wanted) >= 8 and pub.startswith(wanted)):
            hits.append(row)
    return hits[0] if len(hits) == 1 else None


def _qualify_bare_session_name(value: str) -> str:
    """A bare session name that is not a session here but is exactly one
    session on another fleet machine becomes that session's name@machine_pub;
    anything else comes back unchanged. Two machines with the name: say so."""
    if not value or "@" in value or not _looks_like_tmux_name(value):
        return value
    if _resolve_tmux_name_to_source_id(value):
        return value
    rows = _remote_session_rows()
    hits = [row for row in rows
            if str(row.get("session_id") or "").rpartition("@")[0] == value]
    if len(hits) == 1:
        return hits[0]["session_id"]
    if len(hits) > 1:
        names = ", ".join(f"{value}@{row.get('machine') or '?'}" for row in hits)
        print(f"  \u2717 {value} is a session on more than one machine: {names}",
              file=sys.stderr)
        sys.exit(1)
    return value


def _remote_session_tail(value: str, n: int | None, max_chars: int | None) -> bool:
    """Print the last *n* turns (all fetched turns when None) of a session on
    another fleet machine, through the dashboard's remote tail. True when
    *value* was such an address; a refusal prints one line and exits 1."""
    address = _remote_session_address(value)
    if address is None:
        return False
    name, machine = address
    row = _remote_presence_row(name, machine)
    if row is None:
        print(f"  \u2717 {name}@{machine}: no such session on another fleet machine "
              "(graph sessions --status lists them)", file=sys.stderr)
        sys.exit(1)
    import urllib.parse

    key = row["session_id"]          # name@machine_pub: the one address form
    entries_wanted = 400 if n is None else max(100, n * 25)
    data = _dashboard_json(
        "GET", f"/api/session/{urllib.parse.quote(row.get('project') or 'default')}/"
               f"{urllib.parse.quote(key)}/tail?tail_entries={entries_wanted}",
        timeout=REMOTE_TAIL_TIMEOUT_S) or {}
    shown = row.get("machine") or machine
    for flag, why in (("machine_unreachable", "unreachable"),
                      ("machine_timed_out", "did not answer in time"),
                      ("machine_not_enabled", "has remote sessions not enabled")):
        if data.get(flag):
            detail = (data[flag] or {}).get("reason") if isinstance(data[flag], dict) else None
            print(f"  \u2717 {shown} {why}" + (f" ({detail})" if detail else ""),
                  file=sys.stderr)
            sys.exit(1)
    turns = [e for e in data.get("entries") or []
             if isinstance(e, dict) and e.get("type") in _REMOTE_TURN_LABELS
             and str(e.get("content") or "").strip()]
    if n is not None:
        turns = turns[-n:]
    print(f"Session: {name}@{shown} [{row.get('project') or '?'}] \u2014 on another machine")
    print(f"Showing last {len(turns)} turns")
    print(f"{'─' * 72}")
    for e in turns:
        label = _REMOTE_TURN_LABELS[e["type"]]
        if e["type"] == "crosstalk" and e.get("sender"):
            label = f"CROSSTALK from {e['sender']}"
        content = str(e.get("content") or "")
        if max_chars and len(content) > max_chars:
            content = content[:max_chars] + f"\n... [{len(content) - max_chars} chars truncated]"
        stamp = f" \u00b7 {e['timestamp']}" if e.get("timestamp") else ""
        print(f"\n## {label}{stamp}")
        print(content)
    return True


def cmd_context(args):
    """Show turns around a specific turn in a source — useful for expanding search hits.

    Cross-org aware: resolves the source via ``ops.get_source`` (own-first,
    then peer public surface) and opens the source's home-org DB for the
    turn read.

    Accepts ``<turn>``, ``last`` (latest turn centered with --window), or
    ``last:N`` (last N turns of the source as a tail-read).
    """
    args.source = _qualify_bare_session_name(args.source)
    if _remote_session_address(args.source):
        raw = args.turn
        if isinstance(raw, str) and raw.startswith("last:"):
            # The local path's checks: last:abc and last:0 / last:-3 are
            # errors, never a traceback or every turn.
            try:
                n = int(raw.split(":", 1)[1])
            except ValueError:
                print(f"Invalid 'last:N' value: {raw!r}", file=sys.stderr)
                return
            if n < 1:
                print("'last:N' requires N >= 1", file=sys.stderr)
                return
            _remote_session_tail(args.source, n, getattr(args, "max_chars", None))
            return
        if raw == "last":
            n = max(1, 2 * (getattr(args, "window", 0) or 0) + 1)
            _remote_session_tail(args.source, n, getattr(args, "max_chars", None))
            return
        print("  \u2717 a session on another machine has no turn numbers here; "
              "use `graph context <name>@<machine> last` or `graph tail`",
              file=sys.stderr)
        sys.exit(1)

    client = get_client()

    original_arg = args.source
    resolved = _maybe_resolve_session_arg(args.source)
    if resolved:
        args.source = resolved

    # Parse the turn argument: integer | "last" | "last:N"
    tail_n: int | None = None
    raw_turn = args.turn
    if isinstance(raw_turn, str) and raw_turn.startswith("last:"):
        try:
            tail_n = int(raw_turn.split(":", 1)[1])
        except ValueError:
            print(f"Invalid 'last:N' value: {raw_turn!r}", file=sys.stderr)
            return
        if tail_n < 1:
            print("'last:N' requires N >= 1", file=sys.stderr)
            return

    # The caller's org travels with the lookup, for the same reason it does
    # in _resolve_source_cross_org: without it the resolver treats this as a
    # scopeless caller and scans every org with no publication filter, so a
    # peer's raw turns would render here.
    try:
        source = client.get_source(args.source, org=getattr(args, "org", None))
    except ValueError as e:
        _nothing_to_read(original_arg, e)
    # W4 (auto-gah4g): no more host-only auto-ingest fallback on a lookup
    # miss — eager source creation (W2) means a session's source exists
    # from launch, so a genuine miss here means the session doesn't exist
    # (or its org is unresolvable), not that ingest hasn't run yet.
    if not source:
        _print_source_not_found(args.source, client=client, display_arg=original_arg)
        return
    source.setdefault("org", "")
    if not isinstance(client, HttpClient):
        source = refresh_session_source(source)

    # For turn-level content we need the raw per-turn rows. Host reads
    # from the source's home-org DB; container round-trips through the
    # dashboard's ``read_source_full`` endpoint.
    db = None
    close_db = False
    if isinstance(client, HttpClient):
        if tail_n is not None:
            # Server resolves max turn + slice in a single round trip.
            entries = (_read_source_full_via_api(
                source["id"], tail_n=tail_n,
            ) or {}).get("entries") or []
        elif args.turn != "last":
            entries = (_read_source_full_via_api(
                source["id"],
                around_turn=int(args.turn), window=args.window,
            ) or {}).get("entries") or []
        else:
            entries = (_read_source_full_via_api(
                source["id"],
            ) or {}).get("entries") or []
    else:
        home_org = source.get("org") or ""
        if home_org:
            try:
                db = GraphDB.for_org(home_org, mode="ro")
            except FileNotFoundError:
                print(f"Source not found: {args.source}")
                return
        else:
            db = GraphDB(args.db)
            close_db = True
        entries = None

    try:
        if db is not None and entries is None:
            # CLIENT_EXEMPT: host-only — db is only bound in the non-HttpClient branch above.
            entries = _entries_of(db, source)
        entries = entries or []

        # last:N — render the trailing N turns as a tail (no centered
        # window, no marker). For container mode the server already
        # delivered exactly the trailing slice; for host mode we filter
        # locally off the full entry list.
        if tail_n is not None:
            if db is not None:
                # CLIENT_EXEMPT: host-only — see cmd_context db-binding comment above.
                max_turn = db.get_latest_turn(source["id"])
            else:
                max_turn = max(
                    (e.get("turn_number") or 0 for e in entries),
                    default=None,
                )
            if max_turn is None:
                print("No turns found for this source", file=sys.stderr)
                return
            lo = max_turn - tail_n + 1
            relevant = [
                e for e in entries
                if (e.get("turn_number") or 0) >= lo
            ]
            org_tag = _org_tag(source)
            print(f"Source: {(source.get('title') or '?')[:60]}{org_tag}")
            print(f"Showing last {tail_n} turns ({lo}–{max_turn})")
            print(f"{'─' * 72}")
            for e in relevant:
                turn = e.get("turn_number", "?")
                label = _entry_role_label(e)
                content = e["content"]
                content = _cut(content, args.max_chars)
                print(f"\n## Turn {turn} — {label}")
                print(content)
            return

        # Resolve "last" keyword to max turn number
        if args.turn == "last":
            if db is not None:
                # CLIENT_EXEMPT: host-only — see cmd_context db-binding comment above.
                target_turn = db.get_latest_turn(source["id"])
            else:
                target_turn = max(
                    (e.get("turn_number") or 0 for e in entries),
                    default=None,
                )
            if target_turn is None:
                print("No turns found for this source", file=sys.stderr)
                return
        else:
            target_turn = int(args.turn)

        window = args.window

        # Filter to turns within the window. The server-side slice already
        # respects the window for integer turns in container mode, but the
        # host path and "last" container path return all entries — keep
        # the filter so both modes converge on the same output.
        relevant = [e for e in entries if abs((e.get("turn_number") or 0) - target_turn) <= window]

        org_tag = _org_tag(source)
        print(f"Source: {(source.get('title') or '?')[:60]}{org_tag}")
        print(f"Showing turns {target_turn - window}–{target_turn + window}")
        print(f"{'─' * 72}")

        for e in relevant:
            turn = e.get("turn_number", "?")
            label = _entry_role_label(e)
            marker = " ◀" if turn == target_turn else ""
            content = e["content"]
            content = _cut(content, args.max_chars)
            print(f"\n## Turn {turn} — {label}{marker}")
            print(content)
    finally:
        if close_db and db is not None:
            # CLIENT_EXEMPT: host-only — db is only bound in the non-HttpClient branch above.
            db.close()


def cmd_tail(args):
    """Read the last N turns of a source.

    Convenience wrapper around ``graph context <src> last:N`` for the
    common case of "give me the bottom of this session, full stop."
    """
    args.turn = f"last:{args.n}"
    args.window = 0
    cmd_context(args)


def _read_source_full_via_api(
    source_id: str,
    *,
    around_turn: int | None = None,
    window: int | None = None,
    tail_n: int | None = None,
) -> dict | None:
    """Container-mode source-content read: go through /api/graph/{id}
    which returns the full ``read_source_full`` payload.

    Thin wrapper around :meth:`HttpClient.read_source_full`. When
    ``around_turn`` / ``window`` are supplied, the slice is pushed
    server-side; when ``tail_n`` is supplied, the call goes out as
    ``?from=-N`` so the server resolves max-turn + slice in one round
    trip.
    """
    client = get_client()
    if not isinstance(client, HttpClient):
        return None
    kwargs: dict = {}
    if around_turn is not None:
        kwargs["around_turn"] = around_turn
    if window is not None:
        kwargs["window"] = window
    if tail_n is not None:
        kwargs["tail_n"] = tail_n
    return client.read_source_full(source_id, **kwargs)


def cmd_stats(args):
    """Show database statistics."""
    stats = get_client().stats()
    print("Knowledge Graph Stats:")
    for table, count in stats.items():
        print(f"  {table:20s}  {count:6d}")


def cmd_tree(args):
    """Show the knowledge hierarchy tree."""
    nodes = get_client().get_tree(
        args.root, depth=args.depth,    )
    if not nodes:
        print("No hierarchy nodes found. Use 'seed' to create the initial structure.")
        return

    for n in nodes:
        depth = n.get("_depth", 0)
        indent = "  " * depth
        status_icon = {"active": "●", "planned": "○", "in_progress": "◐", "completed": "✓", "deprecated": "✗"}.get(n["status"], "?")
        print(f"  {indent}{status_icon} [{n['type']}] {n['title']}")
        if n.get("description") and args.verbose:
            desc = textwrap.shorten(n["description"], width=80 - len(indent) * 2, placeholder="…")
            print(f"  {indent}  {desc}")


def cmd_seed(args):
    """Seed the knowledge hierarchy with the Autonomy vision structure."""
    db = GraphDB(args.db)

    # Check if already seeded
    existing = db.get_children(None)
    if existing and not args.force:
        print("Hierarchy already seeded. Use --force to re-seed.")
        db.close()
        return

    from .seed import seed_hierarchy
    count = seed_hierarchy(db)
    print(f"Seeded {count} nodes into the knowledge hierarchy.")
    db.close()


def _render_session_status_rows(rows: list[dict], since: str | None = None,
                                 show_topics: bool = False) -> None:
    """Render compact session-status rows for local or API-backed callers.

    ``show_topics=True`` appends each session's topic lines (set via
    ``graph set-topics``) under its row, indented to align with LABEL.
    """
    from datetime import datetime

    if not rows:
        print("No sessions found" if since is not None else "No live sessions")
        return

    # Another machine's row says only what its presence and event stream
    # carried; a value neither carried prints as a dash, never a stand-in
    # (its start time as LAST, 0 as TOKENS).
    show_org = any(row.get("org") for row in rows)
    org_head = f"{'ORG':<10} " if show_org else ""
    print(f"{'TMUX':<28} {'STATE':<12} {'LAST':<14} {'TOKENS':>7} {'SOURCE':<12} "
          f"{org_head}{'LABEL'}")
    print("\u2500" * (110 if show_org else 100))
    # Indent for topic continuation lines aligns with the LABEL column.
    topic_indent = " " * (28 + 1 + 12 + 1 + 14 + 1 + 7 + 1 + 12 + 1 + (11 if show_org else 0))
    for row in rows:
        remote = bool(row.get("remote"))
        tmux = str(row.get("tmux_name") or "")[:27]
        coarse = row.get("state")
        if remote and row.get("reachable") is False:
            state = "unreachable"
        elif coarse in ("ENDED", "FAILED"):
            state = "dead" if coarse == "ENDED" else "failed"
        elif coarse == "LAUNCHING":
            state = "launch"
        elif coarse == "STOPPING":
            state = "stop"
        elif coarse == "ACTIVE":
            state = str(row.get("attention") or row.get("activity_state")
                        or ("active" if remote else "idle"))
        elif row.get("is_live") == 0:  # pre-migration rows
            state = "dead"
        else:
            state = str(row.get("activity_state") or "idle")
        state = state[:12]
        last_act = row.get("last_activity") or (None if remote else row.get("created_at"))
        if last_act:
            last = datetime.fromtimestamp(float(last_act)).strftime("%m-%d %H:%M:%S")
        else:
            last = "\u2014" if remote else ""
        tokens = row.get("context_tokens")
        if tokens is None and remote:
            ctx_str = "\u2014"
        else:
            ctx = int(tokens or 0)
            ctx_str = f"{ctx // 1000}K" if ctx >= 1000 else str(ctx)
        src = str(row.get("graph_source_id") or "")[:12] or "\u2014"
        org = f"{str(row.get('org') or '')[:10]:<10} " if show_org else ""
        label = str(row.get("label") or "")[:40].replace("\n", " ")
        print(f"{tmux:<28} {state:<12} {last:<14} {ctx_str:>7} {src:<12} {org}{label}")
        if show_topics:
            for topic in _row_topic_lines(row):
                print(f"{topic_indent}\u2937 {topic}")


def _row_topic_lines(row: dict) -> list[str]:
    """Return the topic lines for a status row.

    Topics are stored as a JSON list in ``tmux_sessions.topics``; the
    dashboard API returns the same column verbatim. Parses defensively
    and trims to the same width as LABEL so a long topic line cannot
    blow up the table layout.
    """
    raw = row.get("topics")
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except (ValueError, TypeError):
            return []
    else:
        parsed = raw
    if not isinstance(parsed, list):
        return []
    out: list[str] = []
    for item in parsed:
        text = str(item or "").strip().replace("\n", " ")
        if text:
            out.append(text[:60])
    return out


def _load_local_session_status_rows(since: str | None = None) -> list[dict]:
    """Load compact status rows from the local dashboard DB."""
    import sqlite3
    from datetime import datetime

    db_path = Path(__file__).parents[2] / "data" / "dashboard.db"
    if not db_path.exists():
        print("dashboard.db not found", file=sys.stderr)
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row

    if since is not None:
        try:
            secs = _shared_parse_duration(since)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        cutoff = datetime.now().timestamp() - secs
        rows = conn.execute(
            "SELECT * FROM tmux_sessions WHERE last_activity > ? ORDER BY last_activity DESC",
            (cutoff,),
        ).fetchall()
    else:
        # Out-of-process reader: the DB may predate the FSM consolidation
        # (no ``state`` column) or postdate the legacy-column drop (no
        # ``is_live``). Probe the schema and key on whichever exists.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(tmux_sessions)")}
        if "state" in cols:
            live_where = "state NOT IN ('ENDED','FAILED') OR state IS NULL"
        else:
            live_where = "is_live=1"
        rows = conn.execute(
            "SELECT * FROM tmux_sessions"
            f" WHERE {live_where}"
            " ORDER BY last_activity DESC"
        ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def _print_session_status(since: str | None = None, show_topics: bool = False):
    """Print compact status table of sessions from dashboard.db."""
    _render_session_status_rows(
        _load_local_session_status_rows(since),
        since=since, show_topics=show_topics,
    )


def _say_what_the_home_holds(yes: bool) -> bool:
    """Say which conversations in the operator's home would be taken in, from
    where and to where; whether to go on."""
    from collections import Counter

    from .ingest import _normalize_session_path, home_session_files, session_target_org
    found = home_session_files()
    if not found:
        print("No conversations of yours are in this computer's home folder.")
        return False
    print("Your own conversations in this computer's home folder:")
    for folder, files in found.items():
        print(f"  {len(files)} in {_normalize_session_path(folder)}")
    for org, n in Counter(session_target_org(f) for files in found.values() for f in files).items():
        print(f"  {n} go to {'your own space, which your other computers share' if org == 'personal' else org}")
    if not yes:
        print("Nothing has been taken in. To do it: graph sessions --home --yes")
    return yes


def cmd_sessions(args):
    """Ingest Claude Code sessions."""
    if args.status:
        since = getattr(args, "since", None)
        show_topics = bool(getattr(args, "topics", False))
        client = get_client()
        if isinstance(client, HttpClient):
            try:
                rows = client.list_session_status(since=since, remote=True)
            except ValueError as e:
                print(f"Error: {e}", file=sys.stderr)
                sys.exit(1)
            _render_session_status_rows(rows, since=since, show_topics=show_topics)
        else:
            _print_session_status(since=since, show_topics=show_topics)
        return

    # W4: bare `graph sessions` (no --session/--all/--project) inside a
    # container defaults to ingesting the CALLING session, not a project
    # scan — AUTONOMY_SESSION is only set inside a session container, so
    # host/CI invocations of bare `graph sessions` are unaffected.
    session_target = args.session
    if not session_target and not args.all and not args.project and not args.home:
        session_target = os.environ.get("AUTONOMY_SESSION") or None

    client = get_client()
    if isinstance(client, HttpClient):
        if session_target:
            result = client.ingest_sessions(
                session=session_target,
                force=bool(getattr(args, "force", False)),
            ) or {}
            if result.get("error"):
                print(f"Error: {result['error']}", file=sys.stderr)
                sys.exit(1)
            r = result.get("result") or {}
            print(f"  session {session_target}: {r.get('status', '?')} "
                  f"({r.get('new_thoughts', r.get('thoughts', 0))} thoughts, "
                  f"{r.get('new_derivations', r.get('derivations', 0))} derivations)")
            return
        result = client.ingest_sessions(
            all_projects=bool(args.all),
            project=args.project,
            force=bool(getattr(args, "force", False)),
            home=args.home,
            yes=args.yes,
        ) or {}
        output = result.get("output") or ""
        if output:
            print(output, end="" if output.endswith("\n") else "\n")
        return

    if session_target:
        from tools.dashboard.dao.dashboard_db import get_session as _get_dash_session
        from .ingest import _open_db_for_session
        row = _get_dash_session(session_target)
        jsonl_path = row.get("jsonl_path") if row else None
        if not jsonl_path:
            print(f"Error: no jsonl_path for session {session_target!r}", file=sys.stderr)
            sys.exit(1)
        path = Path(jsonl_path)
        session_db = _open_db_for_session(path)
        if session_db is None:
            print(f"Error: no resolvable org for session {session_target!r}", file=sys.stderr)
            sys.exit(1)
        try:
            result = ingest_session_file(session_db, path, force=args.force)
        finally:
            session_db.close()
        print(f"  session {session_target}: {result.get('status', '?')} "
              f"({result.get('new_thoughts', result.get('thoughts', 0))} thoughts, "
              f"{result.get('new_derivations', result.get('derivations', 0))} derivations)")
        return

    db = GraphDB(args.db)

    # Per-session routing (post-txg5.3): each session lands in its own
    # org DB based on .session_meta.json's org. GRAPH_DB env still
    # pins every write to a single path (test / maintenance override).
    route_per_session = os.environ.get("GRAPH_DB") is None
    sessions_db = None if route_per_session else db

    if args.home and not _say_what_the_home_holds(args.yes):
        db.close()
        return
    if args.all or args.home:
        # W4: manifest-driven catch-up sweep, not the legacy full reparse.
        sweep = catch_up_sweep(force=args.force, home=args.home)
        print(f"  scanned {sweep['scanned']}, changed {sweep['changed']}, "
              f"unchanged {sweep['unchanged']}, sealed {sweep['sealed']}, "
              f"db_opens {sweep['db_opens']} across {sweep['orgs_touched']} org(s)")
        results = sweep["results"]
    elif args.project:
        results = ingest_claude_code_project(
            sessions_db, Path(args.project), force=args.force,
        )
    else:
        # Default: current project
        results = ingest_claude_code_project(sessions_db, force=args.force)

    ingested = [r for r in results if r["status"] == "ingested"]
    updated = [r for r in results if r["status"] == "updated"]
    refreshed = [r for r in results if r["status"] == "refreshed"]
    skipped = [r for r in results if r["status"] == "skipped"]

    for r in ingested:
        title = r.get("title", "")
        if title:
            title = f" — {title[:50]}"
        tokens = r.get("tokens", 0)
        tok_str = f"  {tokens:,} tokens" if tokens else ""
        print(f"  + {r.get('session_id', '?')[:12]}: "
              f"{r.get('thoughts', 0)} thoughts, {r.get('derivations', 0)} derivations{tok_str}{title}")

    for r in updated:
        print(f"  ~ {r.get('session_id', '?')[:12]}: "
              f"+{r.get('new_thoughts', 0)} thoughts, +{r.get('new_derivations', 0)} derivations "
              f"(turns {r.get('from_turn', '?')}-{r.get('to_turn', '?')})")

    if refreshed:
        print(f"  ({len(refreshed)} sessions refreshed summary only)")
    if skipped:
        print(f"  ({len(skipped)} sessions already up to date)")

    print(f"\nTotal: {len(ingested)} new, {len(updated)} updated, "
          f"{len(refreshed)} refreshed, {len(skipped)} skipped")
    db.close()


def cmd_set_label(args):
    """Set the label for the current session."""
    _session_put("label", {"label": " ".join(args.text)})
    print(f"  \u2713 Label set: {' '.join(args.text)}")


def cmd_set_topics(args):
    """Set topic status lines on the session card."""
    _session_put("topics", {"topics": args.topics})
    print(f"  \u2713 Topics set ({len(args.topics)} lines)")


def cmd_session_memory(args):
    """Show a session's memory limit and use, or change the limit."""
    import urllib.parse

    client = get_client()
    if not isinstance(client, HttpClient):
        print("Error: graph session-memory needs the dashboard API", file=sys.stderr)
        sys.exit(1)
    if args.default is not None:
        try:
            s = client._put("/api/machine/session-memory",
                            {"limit_mib": round(args.default * 1024)})
        except (ValueError, LookupError, GraphHttpError) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        print(f"Sessions started here from now on get {s['default_mib'] / 1024:.1f} GB")
        return
    path = f"/api/session/{urllib.parse.quote(args.session or _get_session_name(), safe='@')}/memory"
    try:
        s = (client._put(path, {"limit_mib": round(args.set * 1024)})
             if args.set is not None else client._get(path))
    except (ValueError, LookupError, GraphHttpError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    if args.json:
        print(json.dumps(s, indent=2, sort_keys=True))
        return
    gb = lambda mib: f"{mib / 1024:.1f} GB"
    print(f"{s['tmux_name']}: limit {gb(s['limit_mib']) if s['limit_mib'] else 'none'}, "
          f"in use {gb(s['used_mib'])}")
    print(f"  this machine: {gb(s['machine_mib'])} RAM, default {gb(s['default_mib'])}, "
          f"at most {gb(s['ceiling_mib'])} for one session")


def cmd_remote(args):
    """Query another of the operator's fleet machines over session-control/1."""
    client = get_client()
    if not isinstance(client, HttpClient):
        print("Error: graph remote needs the dashboard API", file=sys.stderr)
        sys.exit(1)
    if args.remote_cmd == "status":
        reply = client.remote_status(args.machine)
        if getattr(args, "json", False):
            print(json.dumps(reply, indent=2, sort_keys=True))
        elif isinstance(reply, dict) and reply.get("ok"):
            r = reply.get("result") or {}
            print(f"  {r.get('label') or '?'}  machine_pub={str(r.get('machine_pub'))[:16]}  "
                  f"active={r.get('active')}  ({reply.get('elapsed_ms')} ms)")
        else:
            refusal = reply.get("refusal") if isinstance(reply, dict) else None
            detail = reply.get("detail") if isinstance(reply, dict) else reply
            print(f"Refused: {refusal or 'error'}{': ' + str(detail) if detail else ''}",
                  file=sys.stderr)
            sys.exit(2)


def cmd_session(args):
    """Start a session, here or on another of the operator's fleet machines."""
    client = get_client()
    if not isinstance(client, HttpClient):
        print("Error: graph session needs the dashboard API", file=sys.stderr)
        sys.exit(1)
    if args.session_cmd == "create":
        body = {"type": "container", "project": args.project}
        for name in ("machine", "primer", "model", "harness"):
            value = getattr(args, name, None)
            if value:
                body[name] = value
        if body.get("machine"):
            # One id for this launch, reused on the retry below, so a lost
            # reply never starts a second session on the far machine.
            import secrets as _secrets
            body["operation_id"] = _secrets.token_hex(16)
        try:
            reply = client.create_session(body)
        except Exception as exc:
            if not body.get("machine"):
                print(f"Error: {exc}", file=sys.stderr)
                sys.exit(2)
            try:
                reply = client.create_session(body)
            except Exception as retry_exc:
                print(f"Error: {retry_exc}", file=sys.stderr)
                sys.exit(2)
        if getattr(args, "json", False):
            print(json.dumps(reply, indent=2, sort_keys=True))
            return
        if isinstance(reply, dict) and reply.get("tmux_name"):
            where = f"@{reply['machine']}" if reply.get("machine") else ""
            print(f"  \u2713 {reply['tmux_name']}{where} (launching)")
        else:
            print(f"Error: {reply}", file=sys.stderr)
            sys.exit(2)
    elif args.session_cmd == "stop":
        try:
            reply = client.stop_session(args.name)
        except Exception as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(2)
        status = reply.get("status") if isinstance(reply, dict) else None
        if status in ("stopping", "killed"):
            print(f"  \u2713 {args.name}: {status}")
        else:
            print(f"Error: {reply}", file=sys.stderr)
            sys.exit(2)


#: What offering a computer opens, said before it is offered.
RUNNER_OFFER_NOTICE = ("Members can then start sessions on this computer. Their sessions could read "
                       "the conversations of your organization that are on this computer.")


def _confirm_runner_offer(args) -> None:
    """Say what the offer opens, and go on only with a clear yes."""
    print(RUNNER_OFFER_NOTICE)
    print(f"To take it back later: graph runner withdraw {args.org}", flush=True)
    if args.yes:
        return
    if not sys.stdin.isatty():
        print("Not offered. To offer it, add --yes.", file=sys.stderr)
        sys.exit(1)
    try:
        answer = input(f"Offer this computer to {args.org}? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
        print()
    if answer.strip().lower() not in ("y", "yes"):
        print("Not offered.")
        sys.exit(1)


def cmd_runner(args):
    """graph runner offer|withdraw|list <org> (auto-a51qv)."""
    client = get_client()
    if not isinstance(client, HttpClient):
        print("Error: graph runner needs the dashboard API", file=sys.stderr)
        sys.exit(1)
    try:
        if args.runner_subcmd == "list":
            reply = client.org_runners(args.org)
        else:
            if args.runner_subcmd == "offer":
                _confirm_runner_offer(args)
            reply = client.org_runner_set(
                args.org, args.runner_subcmd == "offer",
                getattr(args, "capacity", None))
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(2)
    if not reply.get("ok"):
        print(f"Error: {reply.get('error') or reply}", file=sys.stderr)
        sys.exit(2)
    if args.runner_subcmd == "offer":
        print(f"Offered this machine to {args.org} "
              f"(capacity {reply['offer']['capacity']})")
    elif args.runner_subcmd == "withdraw":
        print(f"Withdrew this machine from {args.org}" if reply.get("withdrawn")
              else f"This machine had no offer in {args.org}")
    else:
        for r in reply.get("runners") or []:
            state = "live" if r["live"] else "offline"
            mine = "  (this machine)" if r.get("this_machine") else ""
            print(f"{r['label']:<24} {state:<8} capacity {r['capacity']:<3} "
                  f"{','.join(r['harnesses'])}{mine}")
        if not reply.get("runners"):
            print(f"No machine offers itself in {args.org}")


def cmd_set_role(args):
    """Set the session role."""
    role = " ".join(args.role)
    _session_put("role", {"role": role})
    print(f"  \u2713 Role set: {role}")


def cmd_set_nag(args):
    """Enable or disable session nags (idle or dispatch)."""
    if getattr(args, "dispatch", False):
        # Dispatch completion nag
        enabled = not args.off
        _session_put("dispatch-nag", {"enabled": enabled})
        state = "enabled" if enabled else "disabled"
        print(f"  \u2713 Dispatch nag {state}")
    elif args.off:
        _session_delete("nag")
        print("  \u2713 Nag disabled")
    else:
        if not args.interval:
            print("Error: --interval required (or use --off)", file=sys.stderr)
            sys.exit(1)
        payload = {"enabled": True, "interval": args.interval}
        if args.message:
            payload["message"] = " ".join(args.message)
        _session_put("nag", payload)
        print(f"  \u2713 Nag enabled (every {args.interval}m)")


#: The harness environment's marker of a session that runs in a microVM
#: (agents/launch_bundle.py sets it to dashboard_db.BACKEND_MICROVM).
SESSION_BACKEND_ENV = "AUTONOMY_SESSION_BACKEND"


def _in_vm_session() -> bool:
    """Whether this process runs in a microVM session (auto-2uxol.4)."""
    return os.environ.get(SESSION_BACKEND_ENV) == "microvm"


def _bearer(token: str) -> dict:
    """The Authorization header for *token*; none for a VM session's empty
    token (:func:`_resolve_crosstalk_token`)."""
    return {"Authorization": f"Bearer {token}"} if token else {}


def _resolve_crosstalk_token() -> str:
    """Resolve a CrossTalk auth token.

    Lookup order:
      1. $CROSSTALK_TOKEN env var — container agents' path, unchanged.
      1a. A microVM session (``AUTONOMY_SESSION_BACKEND=microvm``): no token,
         returned as "" (callers send no Authorization header).
      2. Tmux session-environment cache — survives across CLI invocations in the
         same tmux session without writing to disk.
      3. Auto-provision for host sessions — insert a token row in auth.db,
         stash the raw value in the tmux session environment, return it.

    Containers without $CROSSTALK_TOKEN are a launcher bug, not a fallback path;
    we refuse rather than silently provisioning. Hosts outside tmux can't be
    identified reliably, so they must set $CROSSTALK_TOKEN explicitly.
    Server-side auth failures are NOT self-healed — a 401/403 is a real problem
    (revocation, schema drift, wiped auth.db) that should surface loudly.
    """
    import subprocess

    token = os.environ.get("CROSSTALK_TOKEN")
    if token:
        return token

    if _in_vm_session():
        # A VM session holds no token by design (§3.3, §10.5 contract R): its
        # dashboard calls go through the guest's relay, where the channel is
        # the identity and any bearer is dropped. Callers send none
        # (_bearer), as tools/graph/client.py does without a token.
        return ""

    if not os.environ.get("TMUX"):
        print("Error: not inside tmux and $CROSSTALK_TOKEN not set.", file=sys.stderr)
        sys.exit(1)

    try:
        session_name = subprocess.run(
            ["tmux", "display-message", "-p", "#S"],
            capture_output=True, text=True, timeout=5, check=True,
        ).stdout.strip()
    except Exception as e:
        print(f"Error: cannot determine tmux session name: {e}", file=sys.stderr)
        sys.exit(1)

    if not session_name:
        print("Error: empty tmux session name", file=sys.stderr)
        sys.exit(1)

    show = subprocess.run(
        ["tmux", "show-environment", "-t", f"={session_name}", "CROSSTALK_TOKEN"],
        capture_output=True, text=True, timeout=5,
    )
    if show.returncode == 0:
        line = show.stdout.strip()
        # tmux prints "NAME=value" when set, "-NAME" when explicitly unset
        if line.startswith("CROSSTALK_TOKEN=") and not line.startswith("-"):
            cached = line.removeprefix("CROSSTALK_TOKEN=")
            if cached:
                return cached

    if os.path.exists("/.dockerenv"):
        print(
            "Error: container session without $CROSSTALK_TOKEN "
            "(launcher should set this — not a CLI fallback path).",
            file=sys.stderr,
        )
        sys.exit(1)

    try:
        import secrets, hashlib
        from tools.dashboard.dao import auth_db
        raw = secrets.token_urlsafe(32)
        # Host mint: org=None marks a local caller. This path already refuses
        # the container case, so a NULL org here is a genuine local session.
        auth_db.insert_token(
            hashlib.sha256(raw.encode()).hexdigest(), session_name, None)
        subprocess.run(
            ["tmux", "set-environment", "-t", f"={session_name}", "CROSSTALK_TOKEN", raw],
            check=True, timeout=5,
            capture_output=True,
        )
        return raw
    except Exception as e:
        print(f"Error: CrossTalk auto-provisioning failed: {e}", file=sys.stderr)
        sys.exit(1)


def cmd_crosstalk_send(args):
    """Send a CrossTalk message to a peer session."""
    if getattr(args, 'content_stdin', None) == "-":
        message = sys.stdin.read().strip()
    elif args.message:
        message = " ".join(args.message)
    else:
        print("Error: message text required (or use -c -)", file=sys.stderr)
        sys.exit(1)

    if not message:
        print("Error: empty message", file=sys.stderr)
        sys.exit(1)

    token = _resolve_crosstalk_token()

    import ssl
    import urllib.parse
    import urllib.request

    api_base = os.environ.get("GRAPH_API", "https://localhost:8080")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    url = f"{api_base}/api/crosstalk/send"
    body = json.dumps({"target": args.target, "message": message}).encode()
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            **_bearer(token),
        },
    )
    try:
        resp = urllib.request.urlopen(req, timeout=30, context=ctx)
        result = json.loads(resp.read())
        if result.get("queued"):
            print(f"  \u2713 Message waits for {args.target} to fetch it")
        else:
            print(f"  \u2713 Message delivered to {args.target}")
    except urllib.error.HTTPError as e:
        try:
            err_body = json.loads(e.read())
            error_msg = err_body.get("error", str(e))
        except Exception:
            error_msg = str(e)
        print(f"  \u2717 Failed: {error_msg}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"  \u2717 Cannot reach dashboard: {e.reason}", file=sys.stderr)
        sys.exit(1)


# ── Session groups (Session Board columns) ───────────────────────────────

def _dashboard_json(method: str, path: str, payload: dict | None = None, *,
                    timeout: float = 15):
    """Authenticated JSON call to the dashboard. Every failure -- the API's
    error sentence, an unreachable dashboard, a timeout, an answer that is
    not JSON -- is one line on stderr and exit 1, never a traceback."""
    import ssl
    import urllib.error
    import urllib.request

    api_base = os.environ.get("GRAPH_API", "https://localhost:8080")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(
        f"{api_base}{path}",
        data=json.dumps(payload).encode() if payload is not None else None,
        method=method,
        headers={"Content-Type": "application/json",
                 **_bearer(_resolve_crosstalk_token())},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read())
            msg = (in_plain_words(body.get("error")) or body.get("refusal")
                   or "; ".join(map(str, body.get("reasons") or [])) or str(e))
        except Exception:
            msg = str(e)
        print(f"  \u2717 {msg}", file=sys.stderr)
    except urllib.error.URLError as e:
        print(f"  \u2717 Cannot reach dashboard: {e.reason}", file=sys.stderr)
    except TimeoutError as e:
        print(f"  \u2717 the dashboard did not answer within {timeout:g} s "
              f"({type(e).__name__})", file=sys.stderr)
    except OSError as e:
        # A reset or TLS failure mid-read is not a timeout: say what it was.
        print(f"  \u2717 Cannot reach dashboard: {type(e).__name__}: {e}", file=sys.stderr)
    except ValueError:
        print("  \u2717 the dashboard's answer is not JSON", file=sys.stderr)
    sys.exit(1)


def cmd_job_run(args):
    """``graph job run <workspace>:<name> --org <org>`` (auto-9grfd): run a
    persona-signed job definition through the dashboard, with the caller's
    operator authority (the host terminal's credentials; a cron line on Home
    runs it). Prints the run's key and holder."""
    out = _dashboard_json("POST", "/api/jobs/run",
                          {"definition": args.definition, "org": args.org})
    print(f"  run {out.get('run')}  holder {out.get('holder')}")


def _group_slugify(text: str) -> str:
    import re as _re
    return _re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")[:40]


def cmd_group_create(args):
    payload = {"name": " ".join(args.name)}
    if args.short:
        payload["slug"] = _group_slugify(args.short)
        payload["short"] = args.short
    if args.color:
        payload["color"] = args.color
    if args.purpose:
        payload["purpose"] = args.purpose
    if args.why:
        payload["why"] = args.why
    if args.ref:
        payload["refs"] = list(args.ref)
    if args.join:
        payload["members"] = [_get_session_name()]
    out = _dashboard_json("POST", "/api/groups", payload)
    g = out.get("group", {})
    print(f"  \u2713 Group {g.get('slug')}: {g.get('name')}" + (f" \u2014 joined as {_get_session_name()}" if args.join else ""))
    if args.board:
        b = _dashboard_json("PUT", f"/api/groups/{g.get('slug')}/board", {"board": args.board}).get("board", {})
        print(f"    on board \"{b.get('name')}\"")
    print(f"    join it:  graph group join {g.get('slug')}   \u00b7  message it:  graph crosstalk send group:{g.get('slug')} \"...\"")


def cmd_group_join(args):
    session = args.session or _get_session_name()
    payload = {"group": args.slug, "tab": args.tab or "", "joined_by": "self" if not args.session else _get_session_name()}
    _dashboard_json("PUT", f"/api/session/{session}/group", payload)
    print(f"  \u2713 {session} joined group {args.slug}" + (f" as \"{args.tab}\"" if args.tab else ""))


def cmd_group_board(args):
    b = _dashboard_json("PUT", f"/api/groups/{args.slug}/board", {"board": " ".join(args.board)}).get("board", {})
    print(f"  \u2713 Group {args.slug} is on board \"{b.get('name')}\"")


def cmd_group_boards(args):
    layout = _dashboard_json("GET", "/api/session-board/layout").get("layout", {})
    boards = layout.get("boards") or []
    if not boards:
        print("  (one implicit board)")
        return
    board_of = layout.get("board_of") or {}
    for i, b in enumerate(boards):
        cols = [slug for slug, bid in board_of.items() if bid == b.get("id")]
        print(f"  {b.get('name')}" + ("  (default for unassigned groups)" if i == 0 else "")
              + (f": {', '.join(sorted(cols))}" if cols else ""))


def cmd_group_leave(args):
    session = args.session or _get_session_name()
    _dashboard_json("PUT", f"/api/session/{session}/group", {"group": None})
    print(f"  \u2713 {session} left its group")


def cmd_group_list(args):
    out = _dashboard_json("GET", "/api/groups")
    groups = out.get("groups", [])
    if not groups:
        print("  (no session groups)")
        return
    for g in groups:
        count = g.get("member_count", len(g.get("members", [])))   # every machine's members
        print(f"  {g['slug']:<18} {g['name']:<36} {count} member(s)")
        if g.get("why"):
            print(f"  {'':<18} \u2726 {g['why']}")


def cmd_group_show(args):
    out = _dashboard_json("GET", f"/api/groups/{args.slug}")
    g = out.get("group", {})
    print(f"  {g.get('slug')}: {g.get('name')}")
    for k in ("short", "color", "purpose", "why", "coordinator_session"):
        if g.get(k):
            print(f"    {k:<20} {g[k]}")
    if g.get("refs"):
        print(f"    {'refs':<20} {', '.join(g['refs'])}")
    members = g.get("members", [])
    if not members:
        print("    members             (none live)")
        return
    # Attention and titles from the live roster, so the lane reads at a glance.
    roster = {s.get("session_id") or s.get("tmux_session"): s for s in _dashboard_json("GET", "/api/dao/active_sessions") or []}
    for m in members:
        s = roster.get(m, {})
        attn = s.get("attention") or s.get("activity_state") or "?"
        tab = s.get("group_tab") or ""
        label = (s.get("label") or "")[:60]
        print(f"    {m:<24} {attn:<12} {('[' + tab + '] ') if tab else ''}{label}")


def cmd_group_rename(args):
    out = _dashboard_json("PUT", f"/api/groups/{args.slug}", {"name": " ".join(args.name)})
    print(f"  \u2713 Group {args.slug} is now \"{out.get('group', {}).get('name')}\"")


def cmd_group_dissolve(args):
    out = _dashboard_json("DELETE", f"/api/groups/{args.slug}")
    print(f"  \u2713 Group {args.slug} dissolved; {out.get('released', 0)} session(s) ungrouped")


def cmd_group_invite(args):
    g = _dashboard_json("GET", f"/api/groups/{args.slug}").get("group", {})
    text = (f"You are invited to session group \"{g.get('name')}\" ({args.slug})"
            + (f": {g.get('purpose')}" if g.get("purpose") else "")
            + f". Accept with: graph group join {args.slug} --tab <short-name>")
    _dashboard_json("POST", "/api/crosstalk/send", {"target": args.target, "message": text})
    print(f"  \u2713 Invited {args.target} to {args.slug}")


def _session_put(endpoint_suffix: str, payload: dict):
    """PUT JSON to /api/session/{name}/{suffix}. Used by set-label, set-topics, etc."""
    import ssl
    import urllib.parse
    import urllib.request

    session_name = _get_session_name()
    api_base = os.environ.get("GRAPH_API", "https://localhost:8080")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    url = f"{api_base}/api/session/{urllib.parse.quote(session_name)}/{endpoint_suffix}"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        method="PUT",
        headers={
            "Content-Type": "application/json",
            **_bearer(_resolve_crosstalk_token()),
        },
    )
    try:
        resp = urllib.request.urlopen(req, timeout=10, context=ctx)
        if resp.status != 200:
            print(f"  \u2717 Failed: HTTP {resp.status}", file=sys.stderr)
            sys.exit(1)
    except urllib.error.HTTPError as e:
        try:
            err_body = json.loads(e.read())
            error_msg = err_body.get("error", str(e))
        except Exception:
            error_msg = str(e)
        print(f"  \u2717 Failed: {error_msg}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"  \u2717 Cannot reach dashboard: {e.reason}", file=sys.stderr)
        sys.exit(1)


def _session_delete(endpoint_suffix: str):
    """DELETE /api/session/{name}/{suffix}."""
    import ssl
    import urllib.parse
    import urllib.request

    session_name = _get_session_name()
    api_base = os.environ.get("GRAPH_API", "https://localhost:8080")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    url = f"{api_base}/api/session/{urllib.parse.quote(session_name)}/{endpoint_suffix}"
    req = urllib.request.Request(
        url,
        method="DELETE",
        headers={**_bearer(_resolve_crosstalk_token())},
    )
    try:
        resp = urllib.request.urlopen(req, timeout=10, context=ctx)
        if resp.status != 200:
            print(f"  \u2717 Failed: HTTP {resp.status}", file=sys.stderr)
            sys.exit(1)
    except urllib.error.HTTPError as e:
        try:
            err_body = json.loads(e.read())
            error_msg = err_body.get("error", str(e))
        except Exception:
            error_msg = str(e)
        print(f"  \u2717 Failed: {error_msg}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"  \u2717 Cannot reach dashboard: {e.reason}", file=sys.stderr)
        sys.exit(1)


def cmd_ingest_session(args):
    """Ingest a single JSONL session file and print its graph source ID.

    Used by the dashboard to link a session to the graph at discovery time.
    Idempotent: if the source already exists, returns the existing ID.
    Prints only the source ID to stdout (for subprocess capture).
    """
    file_path = Path(args.file).resolve()

    if not file_path.exists():
        print(f"error: file not found: {file_path}", file=sys.stderr)
        sys.exit(1)

    # Route to the session's own org DB unless GRAPH_DB pins a target.
    from .ingest import _open_db_for_session
    if os.environ.get("GRAPH_DB"):
        db = GraphDB(args.db)
    else:
        db = _open_db_for_session(file_path)
    try:
        result = ingest_session_file(db, file_path)
    finally:
        db.close()
    source_id = result.get("source_id")

    if source_id:
        print(source_id)
    else:
        print(f"error: ingest returned no source_id: {result.get('reason', 'unknown')}", file=sys.stderr)
        sys.exit(1)


def cmd_docs_ingest(args):
    """Ingest documentation files.

    They are read here, by whoever runs the command. In HttpClient mode the
    dashboard is sent their text, since the per-org DBs are mounted read-only.
    """
    from .ingest import documents_at, ingest_doc_file
    try:
        files = documents_at(args.path)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    if not files:
        print("No documents there.")
        return
    client = get_client()
    if isinstance(client, HttpClient):
        try:
            results = client.ingest_docs(files, org=args.org, force=args.force)["results"]
        except GraphHttpError as e:
            print(f"Error: docs-ingest via dashboard failed: {e}", file=sys.stderr)
            sys.exit(1)
    else:
        db = GraphDB(_get_db_path(args.org) if args.org else args.db)
        try:
            results = [ingest_doc_file(db, f, force=args.force) for f in files]
        finally:
            db.close()
    ingested = [r for r in results if r["status"] == "ingested"]
    for r in ingested:
        print(f"  + {r.get('title', '?')[:60]}: {r.get('thoughts', 0)} sections")
    print(f"\nTotal: {len(ingested)} ingested, {len(results) - len(ingested)} skipped")


def cmd_status_ingest(args):
    """Ingest status files from a directory."""
    db = GraphDB(args.db)
    path = Path(args.path)

    if path.is_file():
        result = ingest_status_file(db, path, authorship=args.authorship, force=args.force)
        print(json.dumps(result, indent=2))
    elif path.is_dir():
        results = ingest_status_dir(db, path, authorship=args.authorship, force=args.force)
        ingested = [r for r in results if r["status"] == "ingested"]
        skipped = [r for r in results if r["status"] == "skipped"]

        for r in ingested:
            cat = r.get("category", "?")
            print(f"  + [{cat}] {r.get('title', '?')[:60]}: {r.get('thoughts', 0)} sections")

        if skipped:
            print(f"  ({len(skipped)} already ingested)")
        print(f"\nTotal: {len(ingested)} ingested, {len(skipped)} skipped")
    else:
        print(f"Error: {path} not found", file=sys.stderr)
        sys.exit(1)

    db.close()


def cmd_git_ingest(args):
    """Ingest git commit history."""
    db = GraphDB(args.db)
    result = ingest_git_commits(
        db, args.repo,
        since=args.since, force=args.force,
    )
    if result["status"] == "skipped":
        print(f"  Skipped: {result.get('reason', '?')}")
    else:
        print(f"  {result['status']}: {result.get('commits', 0)} commits from {result.get('repo', '?')}")
    db.close()


def cmd_playbooks(args):
    """Show playbook catalog with status."""
    db = GraphDB(args.db)
    statuses = get_playbook_status(db)

    if args.priority:
        statuses = [s for s in statuses if s["priority"] == args.priority]
    if args.audience:
        statuses = [s for s in statuses if s["audience"] == args.audience]
    if args.missing:
        statuses = [s for s in statuses if s["status"] == "missing"]

    # Group by priority
    by_priority = {}
    for s in statuses:
        p = s["priority"]
        if p not in by_priority:
            by_priority[p] = []
        by_priority[p].append(s)

    for priority in ["P0", "P1", "P2", "P3"]:
        if priority not in by_priority:
            continue
        items = by_priority[priority]
        print(f"\n  {priority} — {'CRITICAL' if priority == 'P0' else 'IMPORTANT' if priority == 'P1' else 'REFERENCE' if priority == 'P2' else 'OPTIONAL'}")
        print(f"  {'─' * 70}")
        for s in items:
            icon = "✓" if s["status"] == "current" else "✗"
            age = ""
            if s.get("generated_at"):
                age = f"  (generated {s['generated_at'][:10]})"
            aud = f"[{s['audience']}]"
            print(f"  {icon} {s['title']:50s} {aud:12s}{age}")
            if s["status"] == "missing":
                print(f"      {s['description'][:70]}")

    total = len(statuses)
    missing = sum(1 for s in statuses if s["status"] == "missing")
    current = total - missing
    print(f"\n  {current}/{total} playbooks current, {missing} missing")
    db.close()


def cmd_bead(args):
    """Create a bead with provenance — links to the source conversation turns that inspired it."""
    if BEAD_WRITING_GUIDE_NOTE:
        _require_read(
            BEAD_WRITING_GUIDE_NOTE,
            "Agents must read the Bead Writing Guide before creating beads.\n"
            f"  See: graph://{BEAD_WRITING_GUIDE_NOTE}",
        )
    client = get_client()
    if isinstance(client, HttpClient):
        # Container mode: dashboard creates the bead + provenance server-side.
        desc = args.desc
        if desc == "-":
            desc = sys.stdin.read().strip()
        result = client.create_bead(
            args.title, priority=args.priority,
            description=desc, bead_type=args.type,
            source=args.source, turns=args.turns, note=args.note,
        ) or {}
        output = result.get("output") or ""
        if output:
            print(output, end="" if output.endswith("\n") else "\n")
        return
    import subprocess
    db = GraphDB(args.db)
    from .models import Edge

    # W4 (auto-gah4g): no more auto-ingest sweep here — eager source
    # creation (W2) + the tail-primary appender (W3) keep the graph
    # current without a per-call estate scan.

    # Read description from stdin if -d -
    desc = args.desc
    if desc == "-":
        import sys as _sys
        desc = _sys.stdin.read().strip()

    # Build bd create command — always set readiness:idea as pipeline
    # entry point, plus the org label by convention (graph note
    # 74e2b864). Tracker ROUTING needs no handling here: this branch
    # runs with the ambient BEADS_DIR, which sessions already have
    # mounted per-org.
    labels = "readiness:idea"
    _org = os.environ.get("GRAPH_ORG") or os.environ.get("GRAPH_SCOPE")
    if _org:
        labels += f",org:{_org}"
    cmd = ["bd", "create", args.title, "-p", str(args.priority), "-l", labels]
    if desc:
        cmd += ["-d", desc]
    if args.type:
        cmd += ["-t", args.type]

    # Run bd create and capture output
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if result.returncode != 0:
        print(f"bd create failed: {result.stderr}")
        db.close()
        return

    # Parse bead ID from output (format: "✓ Created issue: auto-xxx — Title")
    import re
    match = re.search(r"Created issue: (\S+)", result.stdout)
    if not match:
        print(result.stdout)
        db.close()
        return
    bead_id = match.group(1)

    print(result.stdout.strip())

    # Resolve source for provenance link
    source = None
    if args.source:
        # Explicit --source: strict resolution
        source, err = _resolve_source_for_link(db, args.source)
        if err:
            print(err, file=sys.stderr)
            db.close()
            return
    elif args.turns:
        # --turns given without --source: auto-detect current session
        source = _resolve_current_source(db)
        if source:
            title = (source.get("title") or "?")[:60]
            print(f"  Auto-detected source: {source['id'][:12]} \"{title}\"")
        else:
            print("  Warning: --turns given but no --source and could not auto-detect current session",
                  file=sys.stderr)
    else:
        # No --source, no --turns: auto-detect both
        source, turn = _auto_provenance(db, title=args.title)
        if source and turn:
            args.turns = str(turn)
            title = (source.get("title") or "?")[:60]
            print(f'  Auto-provenance: {source["id"][:12]} turn {turn} "{title}"')

    if source and args.turns:
        turn_range = {}
        parts = args.turns.split("-")
        if len(parts) == 2:
            turn_range = {"from": int(parts[0]), "to": int(parts[1])}
        elif len(parts) == 1:
            turn_range = {"from": int(parts[0]), "to": int(parts[0])}

        metadata = {"turns": turn_range}
        if args.note:
            metadata["note"] = args.note

        db.insert_edge(Edge(
            source_id=bead_id,
            source_type="bead",
            target_id=source["id"],
            target_type="source",
            relation="conceived_at",
            metadata=metadata,
        ))
        db.commit()
        turns_str = f" turns {args.turns}" if args.turns else ""
        print(f"  ✓ linked: {bead_id} —[conceived_at]→ {source['id'][:12]}{turns_str}")
        # Echo linked turn content for verification
        turn_num = turn_range.get("from") if turn_range else None
        if turn_num is not None:
            content = db.conn.execute(
                "SELECT content FROM thoughts WHERE source_id = ? AND turn_number = ? LIMIT 1",
                (source["id"], turn_num),
            ).fetchone()
            if content:
                snippet = content["content"][:120].replace("\n", " ")
                print(f'  → "{snippet}..."')

    db.close()


def cmd_follow_router(args):
    """Route 'graph follow ...': publish (org side) and add/list/status/remove
    (follower side)."""
    pos = args.args_pos or []
    verb = pos[0] if pos else None
    rest = pos[1:]
    from .follow_cmd import SWITCHED_OFF
    if SWITCHED_OFF and verb in ("publish", "add"):
        print(SWITCHED_OFF, file=sys.stderr)
        sys.exit(1)
    if verb == "publish" and not rest:
        from .link_cmd import cmd_follow_publish
        cmd_follow_publish(args)
        return
    if verb == "add" and len(rest) == 1:
        from .follow_cmd import cmd_follow_add
        args.target = rest[0]
        cmd_follow_add(args)
        return
    if verb == "list" and not rest:
        from .follow_cmd import cmd_follow_list
        cmd_follow_list(args)
        return
    if verb == "status" and not rest:
        from .follow_cmd import cmd_follow_status
        cmd_follow_status(args)
        return
    if verb == "for" and len(rest) == 1:
        from .follow_cmd import cmd_follow_for
        args.target = rest[0]
        cmd_follow_for(args)
        return
    if verb == "remove" and len(rest) == 1:
        from .follow_cmd import cmd_follow_remove
        args.target = rest[0]
        cmd_follow_remove(args)
        return
    print(
        "Error: usage:\n"
        "  graph follow publish [--org slug] [--label text]\n"
        "  graph follow add <url> --for <org> [--for <org>]\n"
        "  graph follow for <slug> --for <org> [--for <org>]\n"
        "  graph follow list\n"
        "  graph follow status\n"
        "  graph follow remove <slug> [--keep-mirror]",
        file=sys.stderr,
    )
    sys.exit(1)


def cmd_link_router(args):
    """Route 'graph link ...' between share-link ops and the legacy edge form."""
    pos = args.args_pos or []
    if pos and pos[0] in ("publish", "revoke", "list"):
        from .link_cmd import cmd_link_list, cmd_link_publish, cmd_link_revoke
        verb = pos[0]
        if verb == "list":
            if len(pos) != 1:
                print("Error: usage: graph link list [--org slug]", file=sys.stderr)
                sys.exit(1)
            cmd_link_list(args)
            return
        if len(pos) != 2:
            print(f"Error: usage: graph link {verb} "
                  f"<{'target-id' if verb == 'publish' else 'token'}> [options]",
                  file=sys.stderr)
            sys.exit(1)
        args.target = pos[1]
        (cmd_link_publish if verb == "publish" else cmd_link_revoke)(args)
        return
    if len(pos) != 2:
        print("Error: usage: graph link <bead|src_id> <src_id> [--relation ...], or\n"
              "       graph link publish|revoke|list (share-links)", file=sys.stderr)
        sys.exit(1)
    args.bead, args.source = pos
    cmd_link(args)


def cmd_link(args):
    """Create an edge between two graph nodes (bead, source, or note)."""
    client = get_client()

    # Auto-detect turn + resolve source/target host-side. Container callers
    # pass full UUIDs and skip the local DB resolve; the dashboard does its
    # own resolve and accepts either a bead id or a source id for ``bead``.
    resolved_from_id = args.bead
    resolved_from_type = "bead" if args.bead.startswith("auto-") else "source"
    target_id = args.source
    if not isinstance(client, HttpClient):
        db = GraphDB(args.db)
        try:
            if not args.turns:
                _, turn = _auto_provenance(db)
                if turn:
                    args.turns = str(turn)
            from_source, _ = _resolve_source_for_link(db, args.bead)
            if from_source:
                resolved_from_id = from_source["id"]
                resolved_from_type = from_source.get("type", "source")
            elif args.bead.startswith("auto-"):
                resolved_from_id = args.bead
                resolved_from_type = "bead"
            else:
                print(
                    f"Cannot resolve '{args.bead}' as a source or bead ID. "
                    f"Use 'graph search' to find the right ID.",
                    file=sys.stderr,
                )
                sys.exit(1)
            target, err = _resolve_source_for_link(db, args.source)
            if err:
                print(err, file=sys.stderr)
                sys.exit(1)
            target_id = target["id"]
        finally:
            db.close()

    turn_range = None
    if args.turns:
        parts = args.turns.split("-")
        if len(parts) == 2:
            turn_range = (int(parts[0]), int(parts[1]))
        elif len(parts) == 1:
            turn_range = (int(parts[0]), int(parts[0]))

    with _pin_db(args):
        client.create_edge(
            resolved_from_id,
            target_id,
            from_type=resolved_from_type,
            to_type="source",
            relation=args.relation,
            turns=turn_range,
            note=args.note,
            org=getattr(args, "org", None),
        )

        turns_str = f" turns {args.turns}" if args.turns else ""
        from_label = (
            resolved_from_id if resolved_from_type == "bead"
            else resolved_from_id[:12]
        )
        print(
            f"  ✓ {from_label} —[{args.relation}]→ {target_id[:12]}{turns_str}"
        )
        if turn_range:
            snippet = client.get_turn_content(
                target_id,
                turn_range[0],
                org=getattr(args, "org", None),
            )
            if snippet:
                short = snippet[:120].replace("\n", " ")
                print(f'  → "{short}..."')


def _short(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[:n - 1].rstrip() + "\u2026"


def _said_head(line: dict) -> str:
    """Id, when, where, to whom: the line above the operator's words."""
    from datetime import datetime
    try:
        at = datetime.fromisoformat(line["at"].replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        at = line["at"][:16]
    about = _short(line.get("about") or "", 80)
    turn = f" t{line['turn']}" if line.get("turn") is not None else ""
    return (f"{line['id']}  {at}  {line['where']}" + (f" \u201c{about}\u201d" if about else "")
            + (f"  -> {line['session']}{turn}" if line.get("session") else "")
            + ("  [corrected]" if line.get("original") else "")
            + (f"  [left out: {line['left_out']}]" if line.get("left_out") else ""))


def _said_text(line: dict) -> str:
    return "\n".join(x for x in (line["text"], ", ".join(f"[{f}]" for f in line.get("files") or [])) if x)


def cmd_attention(args):
    """What the operator said: their words alone, whole, each once."""
    import textwrap
    from .client import GraphHttpError, NotFoundError
    client = get_client()
    if not hasattr(client, "attention_lines"):
        print("graph attention reads through the dashboard; it has no --force-host form.", file=sys.stderr)
        sys.exit(1)
    wanted = list(args.what or [])
    if wanted and (wanted[0] != "show" or len(wanted) != 2):
        print("Usage: graph attention [filters], or graph attention show ID [--turns N | --tokens N]", file=sys.stderr)
        sys.exit(2)
    try:
        if wanted:
            got = client.attention_line(wanted[1], turns=args.turns, tokens=args.tokens)
        else:
            got = client.attention_lines(
                since=args.since or "", to=args.to or "", last=args.last, session=args.session or "", where=args.where or "",
                words=(args.search or "").split(), any_word=args.any_word, everything=args.all)
    except (GraphHttpError, NotFoundError) as exc:
        old = "404" in str(exc) and not wanted
        print("graph attention: this computer's dashboard is older than your checkout and can't do this yet." if old
              else f"graph attention: {exc}", file=sys.stderr)
        sys.exit(1)
    if args.json:
        print(json.dumps(got, ensure_ascii=False, indent=2))
        return
    if wanted:
        for line in got["lines"]:
            for turn in line["before"]:
                print(f"t{turn['turn']}  {turn['who']}  {turn['at'][:16]}\n{textwrap.indent(turn['text'], '    ')}\n")
            print(f">>> {_said_head(line)}\n{textwrap.indent(_said_text(line), '    ')}")
            if line.get("original"):
                print(f"    as it was typed:\n{textwrap.indent(line['original'], '    ')}")
            print()
            for turn in line["after"]:
                print(f"t{turn['turn']}  {turn['who']}  {turn['at'][:16]}\n{textwrap.indent(turn['text'], '    ')}\n")
            notes = [f"at most {line['tokens']} tokens"]
            if line.get("over"):
                notes.append("the message alone is longer than you asked for")
            if line.get("context"):
                notes.append(line["context"] + "".join(f"; {m['machine']} {m['error']}" for m in got.get("missing") or []))
            print(f"  {' · '.join(notes)}")
        return
    for line in got["lines"]:
        if args.short:
            print(f"{_said_head(line)}  {_short(_said_text(line), 120)}")
        else:
            print(f"{_said_head(line)}\n{textwrap.indent(_said_text(line), '    ')}\n")
    print(f"  {len(got['lines'])} messages" + (" · there are older ones: use --since or --last" if got["more"] else "")
          + ("" if not got["lines"] else " · around one: graph attention show ID"))
    for away in got.get("missing") or []:
        print(f"  Without {away['machine']} ({away['error']}).")


def _age_str(created_at: str) -> str:
    """Format a created_at timestamp as a human-friendly age string."""
    from datetime import datetime, timezone
    try:
        dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        delta = datetime.now(timezone.utc) - dt
        days = delta.days
        if days > 0:
            return f"{days}d ago"
        hours = delta.seconds // 3600
        if hours > 0:
            return f"{hours}h ago"
        return "just now"
    except Exception:
        return created_at[:10]


def cmd_collab_list(args):
    """List collaborative reference notes ranked by activity."""
    sources = get_client().list_collab_sources(limit=args.limit)
    if not sources:
        print("No collab notes found. Tag notes with: graph note --tags collab")
        return
    print(f"{'ID':14s} {'Title':50s} {'Comments':>8s} {'Reads':>6s} {'Age'}")
    print(f"{'─' * 14} {'─' * 50} {'─' * 8} {'─' * 6} {'─' * 10}")
    for s in sources:
        sid = s["id"][:12]
        title = (s.get("title") or "?")[:50]
        comments = str(s.get("comment_count", 0))
        reads = str(s.get("read_count", 0))
        age = _age_str(s.get("created_at", ""))
        print(f"{sid:14s} {title:50s} {comments:>8s} {reads:>6s} {age}")
    print(f"\n  {len(sources)} collab notes")


def cmd_collab_tag(args):
    """Add the 'collab' tag to an existing note."""
    client = get_client()
    resolved_id, title = _resolve_source_for_tag(client, args.source_id)
    if resolved_id is None:
        sys.exit(1)
    added = client.add_tag(resolved_id, "collab")
    if added:
        print(f"  \u2713 Tagged {resolved_id[:12]} \"{title[:60]}\" as collab")
    else:
        print(f"  Already tagged: {resolved_id[:12]} \"{title[:60]}\"")


def cmd_collab_topics(args):
    """List tags with descriptions and note counts."""
    tags = get_client().list_collab_topics()
    # Limit client-side; server already returns the full taxonomy.
    if args.limit:
        tags = tags[: args.limit]
    if not tags:
        print("No tags found")
        return
    print(f"{'TAG':<24} {'NOTES':>5}  DESCRIPTION")
    print(f"{'─' * 24} {'─' * 5}  {'─' * 50}")
    for t in tags:
        name = t["name"][:23]
        count = str(t["note_count"])
        desc = (t["description"] or "")[:50]
        print(f"{name:<24} {count:>5}  {desc}")


def cmd_collab_tag_describe(args):
    """Set or update a tag's description."""
    desc = args.description
    if desc == "-":
        desc = sys.stdin.read().strip()
    get_client().update_tag_description(
        args.tag_name, desc,
        actor=os.environ.get("BD_ACTOR", "user"),
    )
    print(f"  \u2713 Tag '{args.tag_name}': {desc[:60]}")


# ── Tag operations ──────────────────────────────────────────


def cmd_tag_add(args):
    """Add tag(s) to source(s)."""
    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    if not tags:
        print("Error: no tags specified", file=sys.stderr)
        sys.exit(1)
    client = get_client()
    for sid in args.source_ids:
        # Host prefix-resolve convenience; container passes full UUID.
        resolved_id, title = _resolve_source_for_tag(client, sid)
        if resolved_id is None:
            continue
        for tag in tags:
            added = client.add_tag(resolved_id, tag)
            if added:
                print(f"  ✓ Tagged {resolved_id[:12]} \"{title[:50]}\" ← {tag}")
            else:
                print(f"  Already tagged: {resolved_id[:12]} \"{title[:50]}\" ← {tag}")


def cmd_tag_remove(args):
    """Remove tag(s) from source(s)."""
    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    if not tags:
        print("Error: no tags specified", file=sys.stderr)
        sys.exit(1)
    client = get_client()
    for sid in args.source_ids:
        resolved_id, title = _resolve_source_for_tag(client, sid)
        if resolved_id is None:
            continue
        for tag in tags:
            removed = client.remove_tag(resolved_id, tag)
            if removed:
                print(f"  ✓ Untagged {resolved_id[:12]} \"{title[:50]}\" ✗ {tag}")
            else:
                print(f"  Not tagged: {resolved_id[:12]} \"{title[:50]}\" ✗ {tag}")


def cmd_move(args):
    """Move a source to another org, leaving a moved stub behind."""
    client = get_client()
    resolved_id, title = _resolve_source_for_tag(client, args.source_id)
    if resolved_id is None:
        sys.exit(1)
    from . import ops as _ops
    try:
        moved = client.move_source(
            resolved_id,
            args.from_org,
            args.to_org,
            reason=args.reason,
        )
    except _ops.CrossOrgWriteError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)
    except LookupError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    from_org = moved.get("from_org") or "?"
    to_org = moved.get("to_org") or args.to_org
    msg = f"  ✓ Moved {resolved_id[:12]} \"{title[:50]}\" {from_org} → {to_org}"
    if moved.get("reason"):
        msg += f" ({moved['reason']})"
    print(msg)


def cmd_promote(args):
    """Transition a source's publication_state (raw|curated|published|canonical)."""
    client = get_client()
    org = args.org or None
    resolved_id, title = _resolve_source_for_tag(client, args.source_id)
    if resolved_id is None:
        sys.exit(1)
    from . import ops as _ops
    try:
        result = client.promote_source(resolved_id, args.to_state)
    except _ops.CrossOrgWriteError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)
    except LookupError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
    prev = result.get("prev_state", "?")
    new = result.get("new_state", args.to_state)
    if result.get("changed") is False and prev == new:
        print(f"  = {resolved_id[:12]} \"{title[:50]}\" already {new}")
    else:
        print(f"  ✓ Promoted {resolved_id[:12]} \"{title[:50]}\" {prev} → {new}")


def _resolve_source_for_tag(client, sid: str) -> tuple[str | None, str]:
    """Resolve a source id/prefix to ``(full_id, title)`` via the client.

    Host ``ops.get_source`` accepts prefixes and does cross-org resolve;
    ``HttpClient.get_source`` on container round-trips to the dashboard
    which also resolves — both return a dict or ``None``.
    """
    source = client.get_source(sid)
    if not source:
        print(f"  ✗ No source found matching '{sid}'", file=sys.stderr)
        return None, ""
    if isinstance(source, list):
        print(f"  ✗ Multiple sources match '{sid}' — use a longer prefix", file=sys.stderr)
        return None, ""
    return source["id"], source.get("title") or "?"


def cmd_tag_merge(args):
    """Merge one tag into another with auto-provenance.

    ``ops.tag_merge`` (host) and the ``POST /api/graph/tag/merge`` endpoint
    (container) share the same contract: retag every source, write a
    merge-log note, deprecate the old tag description. Host runs the
    transaction locally; container round-trips the same op server-side.
    """
    client = get_client()
    result = client.tag_merge(
        args.from_tag, args.to_tag,
        reason=args.reason or "", force=bool(args.force),
    )
    if not isinstance(result, dict):
        result = {}
    if result.get("error"):
        print(f"  ✗ {result['error']}", file=sys.stderr)
        sys.exit(1)
    count = result.get("count") or 0
    note_id = result.get("note_id") or ""
    print(f"  ✓ Merged {args.from_tag} → {args.to_tag} ({count} sources retagged)")
    if note_id:
        print(f"  ✓ Merge log: graph://{note_id[:12]}")


def cmd_tag_help(args):
    """Show tag usage when no subcommand given."""
    print("usage: graph tag {add,remove,merge} ...", file=sys.stderr)
    print("", file=sys.stderr)
    print("  add         Add tag(s) to source(s)", file=sys.stderr)
    print("  remove      Remove tag(s) from source(s)", file=sys.stderr)
    print("  merge       Merge one tag into another", file=sys.stderr)
    print("", file=sys.stderr)
    print("Examples:", file=sys.stderr)
    print("  graph tag add pitfall,auth abc123def", file=sys.stderr)
    print("  graph tag remove stale abc123def", file=sys.stderr)
    print("  graph tag merge --from old-name --to new-name", file=sys.stderr)
    sys.exit(1)


def cmd_thought(args):
    """Capture a raw thought/idea with optional provenance."""
    from .models import new_id
    client = get_client()
    content = " ".join(args.text) if args.text else ""
    if args.content_stdin == "-" or not content:
        if args.content_stdin == "-":
            content = sys.stdin.read().strip()
        if not content:
            print("No content provided", file=sys.stderr)
            sys.exit(1)

    # Host-only: resolve thread prefix + auto-provenance (both read local
    # session/DB state that the container doesn't have access to).
    resolved_thread = args.thread if hasattr(args, 'thread') and args.thread else None
    prov_source_id = args.source if hasattr(args, 'source') and args.source else None
    prov_turn = args.turn if hasattr(args, 'turn') and args.turn else None
    if not isinstance(client, HttpClient):
        db = GraphDB(args.db)
        try:
            if resolved_thread:
                thread = db.get_thread(resolved_thread)
                if not thread:
                    print(f"Thread not found: {resolved_thread}", file=sys.stderr)
                    sys.exit(1)
                resolved_thread = thread["id"]
            if not prov_source_id:
                auto_src, auto_turn = _auto_provenance(db, title=content[:80])
                if auto_src and auto_turn:
                    prov_source_id = auto_src["id"]
                    prov_turn = auto_turn
        finally:
            db.close()

    capture_id = new_id()
    client.insert_capture(
        capture_id, content,
        source_id=prov_source_id,
        turn_number=prov_turn,
        thread_id=resolved_thread,
        actor=os.environ.get("BD_ACTOR", "user"),
    )
    thread_info = ""
    if resolved_thread and not isinstance(client, HttpClient):
        thread = client.get_thread(resolved_thread)
        thread_info = f' \u2192 thread "{thread["title"]}"' if thread else ""
    print(f"  \u2713 Captured: {capture_id[:11]}{thread_info}")


def cmd_thoughts(args):
    """List thought captures (inbox or by thread)."""
    client = get_client()
    since_iso = None
    if args.since:
        from datetime import datetime, timezone, timedelta
        secs = _parse_duration(args.since)
        since_iso = (datetime.now(timezone.utc) - timedelta(seconds=secs)).strftime("%Y-%m-%dT%H:%M:%SZ")
    captures = client.list_captures(
        thread_id=args.thread if hasattr(args, 'thread') and args.thread else None,
        since=since_iso,
        limit=args.limit,
    )
    if not captures:
        print("No captures found")
        return
    for c in captures:
        cid = c["id"][:11]
        date = (c.get("created_at") or "")[:10]
        status = c.get("status", "?")[:8]
        text = (c["content"] or "")[:60].replace("\n", " ")
        print(f"  {cid}  {date}  [{status}]  {text}")


_THREAD_ACTIONS = {"park", "done", "active", "assign", "attach"}


def cmd_thread_dispatch(args):
    """Dispatch thread subcommand: create, action, or list."""
    parts = args.thread_args or []
    if not parts:
        cmd_threads(args)
        return
    if parts[0] in _THREAD_ACTIONS:
        action = parts[0]
        if len(parts) < 2:
            print(f"Usage: graph thread {action} <thread_id>", file=sys.stderr)
            sys.exit(1)
        cmd_thread_action(args, action, parts[1], parts[2] if len(parts) > 2 else None)
    else:
        cmd_thread_create(args, " ".join(parts))


def cmd_thread_create_sub(args):
    """Entry point for 'graph thread create' subcommand."""
    cmd_thread_create(args, " ".join(args.title))


def cmd_thread_create(args, title: str):
    """Create a new thread."""
    from .models import new_id
    thread_id = new_id()
    get_client().insert_thread(
        thread_id, title,
        priority=args.priority,
        created_by=os.environ.get("BD_ACTOR", "user"),
    )
    print(f"  \u2713 Thread: {thread_id[:11]} \"{title}\" [active, P{args.priority}]")


def cmd_threads(args):
    """List threads."""
    include_all = bool(getattr(args, "all", False))
    status = None if include_all else (args.status if hasattr(args, 'status') and args.status else "active")
    threads = get_client().list_threads(
        status=status, include_all=include_all, limit=args.limit,
    )
    if not threads:
        print("No threads found")
        return
    print(f"{'ID':<12} {'P':>1} {'STATUS':<8} {'CAPS':>4}  TITLE")
    print(f"{'─' * 12} {'─'} {'─' * 8} {'─' * 4}  {'─' * 40}")
    for t in threads:
        tid = t["id"][:11]
        pri = str(t.get("priority", 1))
        st = t.get("status", "?")[:8]
        caps = str(t.get("capture_count", 0))
        title = (t.get("title") or "")[:40]
        print(f"{tid:<12} {pri:>1} {st:<8} {caps:>4}  {title}")


def cmd_thread_action(args, action: str, thread_id: str, target: str | None = None):
    """Thread actions: park, done, active, assign."""
    client = get_client()
    if action in ("park", "done", "active"):
        client.thread_action(action, thread_id)
        thread = client.get_thread(thread_id)
        title = thread["title"] if thread else thread_id
        print(f"  \u2713 {action.capitalize()}: {thread_id} \"{title}\"")
    elif action in ("assign", "attach"):
        if not target:
            print("assign requires a thread ID: graph thread assign CAPTURE_ID THREAD_ID", file=sys.stderr)
            sys.exit(1)
        client.thread_action(action, thread_id, target=target)
        print(f"  \u2713 Assigned {thread_id} \u2192 thread {target}")


def _parse_duration(s: str) -> float:
    """Parse a duration string like '1h', '30m', '2d', '1w' to seconds."""
    import re
    m = re.match(r'^(\d+)\s*([smhdw])$', s.strip())
    if not m:
        raise ValueError(f"Invalid duration: {s!r}. Use e.g. 1h, 30m, 2d, 1w")
    val, unit = int(m.group(1)), m.group(2)
    multipliers = {'s': 1, 'm': 60, 'h': 3600, 'd': 86400, 'w': 604800}
    return val * multipliers[unit]


def cmd_notes(args):
    """List notes, optionally filtered by recency, creating session, or org."""
    since_iso = None
    if args.since:
        try:
            since_iso = _parse_journal_timestamp(args.since)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)

    until_iso = None
    if getattr(args, "until", None):
        try:
            until_iso = _parse_journal_timestamp(args.until)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)

    tags = [t.strip() for t in args.tags.split(",")] if args.tags else None
    states, include_raw = _parse_state_args(args)
    only_org, peers = _parse_org_args(args)

    client = get_client()
    session_ids: list[str] | None = None
    author_pattern: str | None = None
    # Host-only carve-out: filter by current tmux session via local DB.
    if not isinstance(client, HttpClient):
        db = GraphDB(args.db)
        try:
            session_ids, author_pattern = _current_session_context(db)
        finally:
            db.close()

    try:
        sources = client.list_sources(
            source_type="note",
            since=since_iso,
            until=until_iso,
            author=getattr(args, "session", None),
            tags=tags,
            limit=args.limit,
            states=states, include_raw=include_raw,
            only_org=only_org, peers=peers,
            session_source_ids=session_ids,
            session_author_pattern=author_pattern,
        )
        if not sources:
            print("No notes found")
            return

        if getattr(args, "short", False):
            for s in sources:
                sid = s["id"][:12]
                title = (s.get("title") or "")[:60].replace("\n", " ")
                print(f"  {sid}  {title}{_org_tag(s) if s.get('from_others') else ''}")
            return

        if getattr(args, "headline", False):
            for s in sources:
                sid = s["id"][:8]
                ts = (s.get("created_at") or "")[11:16]  # HH:MM
                meta = s.get("metadata")
                if meta and isinstance(meta, str):
                    import json
                    try: meta = json.loads(meta)
                    except Exception: meta = {}
                tags_list = meta.get("tags", []) if isinstance(meta, dict) else []
                tags_str = ",".join(tags_list)[:30] if tags_list else ""
                author = (meta.get("author", "") if isinstance(meta, dict) else "")
                author = author.split(":")[-1][:15] if author else ""
                title = (s.get("title") or "").replace("\n", " ").lstrip("# ")[:50]
                print(f"  {sid}  {ts}  [{tags_str:<30}]  {title:<50}  {author}"
                      f"{_org_tag(s) if s.get('from_others') else ''}")
            return

        for s in sources:
            sid = s["id"][:11]
            date = (s.get("created_at") or "")[:10]
            title = (s.get("title") or "")[:60]
            tags_str = ""
            meta = s.get("metadata")
            if meta and isinstance(meta, str):
                import json
                try:
                    meta = json.loads(meta)
                except Exception:
                    meta = {}
            if isinstance(meta, dict) and meta.get("tags"):
                tags_str = ",".join(meta["tags"])
            print(f"  {sid}  {date} {_org_tag(s) or ' []'}  {title}")
            if tags_str:
                print(f"           tags: {tags_str}")
    except LookupError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


def cmd_journal(args):
    """Route 'graph journal' to write or list subcommands."""
    subcmd = getattr(args, "journal_cmd", None)
    if subcmd == "write":
        cmd_journal_write(args)
    else:
        cmd_journal_list(args)


def _parse_journal_timestamp(value: str, *, now=None) -> str:
    """Parse a journal timestamp.

    Accepts ISO8601 (returned unchanged after a sanity round-trip),
    ``now``, or a duration string ``2h``/``30m``/``1d``/``1w``
    interpreted as "this much in the past".
    """
    from datetime import datetime, timezone, timedelta

    if not value:
        raise ValueError("timestamp value is empty")
    s = value.strip()
    now_dt = now or datetime.now(timezone.utc)
    if s.lower() == "now":
        return now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    # Duration form (e.g. "2h", "30m", "1d", "1w") \u2192 now - duration.
    try:
        secs = _shared_parse_duration(s)
    except ValueError:
        secs = None
    if secs is not None:
        return (now_dt - timedelta(seconds=secs)).strftime("%Y-%m-%dT%H:%M:%SZ")
    # ISO8601 \u2014 round-trip through datetime to validate.
    iso = s.replace("Z", "+00:00") if s.endswith("Z") else s
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as e:
        raise ValueError(
            f"invalid timestamp: {value!r} (use ISO8601, 'now', or a duration like '2h')"
        ) from e
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_journal_link(spec: str) -> dict:
    """Parse ``--link <target>:<relation>[:<turn>]`` into an edge dict."""
    if not spec or ":" not in spec:
        raise ValueError(
            f"invalid --link {spec!r}: expected <target>:<relation>[:<turn>]"
        )
    parts = spec.split(":", 2)
    if len(parts) < 2 or not parts[0] or not parts[1]:
        raise ValueError(
            f"invalid --link {spec!r}: expected <target>:<relation>[:<turn>]"
        )
    edge = {"target": parts[0], "relation": parts[1]}
    if len(parts) == 3 and parts[2]:
        try:
            edge["turn"] = int(parts[2])
        except ValueError as e:
            raise ValueError(
                f"invalid --link {spec!r}: turn must be an integer"
            ) from e
    return edge


def _read_text_input(path_value: str | None, stdin_flag: bool, label: str) -> str:
    """Read text content from ``--<label>`` (file path) or ``--<label>-stdin``.

    Returns the empty string if neither is provided.
    """
    if path_value and stdin_flag:
        raise ValueError(f"--{label} and --{label}-stdin are mutually exclusive")
    if stdin_flag:
        return sys.stdin.read()
    if path_value:
        try:
            return Path(path_value).read_text(encoding="utf-8")
        except OSError as e:
            raise ValueError(f"--{label}: cannot read {path_value!r}: {e}") from e
    return ""


def _attach_source_session_id(data: dict) -> None:
    """Auto-capture source_session_id from env if not already set on ``data``.

    Mutates ``data`` in place. Emits a stderr warning (without failing) when
    no session can be resolved so the entry still writes.
    """
    if data.get("source_session_id"):
        return
    captured = (
        os.environ.get("AUTONOMY_SESSION")
        or os.environ.get("GRAPH_SESSION")
        or _resolve_session_name()
        or ""
    )
    if captured:
        data["source_session_id"] = captured
    else:
        print(
            "Warning: source_session_id unresolved "
            "($AUTONOMY_SESSION/$GRAPH_SESSION unset); "
            "writing journal entry without session attribution.",
            file=sys.stderr,
        )


def cmd_journal_write(args):
    """Write a structured journal entry.

    Two input forms:

    - **Flag form (preferred)**: positional ``<compact>`` plus
      ``--normal``/``--normal-stdin`` (and optionally ``--expanded``,
      ``--start``/``--end``/``--since``, ``--type``, ``--link``).
    - **JSON-stdin form (programmatic escape hatch)**: ``-c -`` reads a
      JSON payload from stdin matching the legacy contract.
    """
    # JSON-stdin form: `-c -` or `-c '<json>'` \u2014 back-compat path.
    if getattr(args, "content", None) is not None:
        raw = sys.stdin.read().strip() if args.content == "-" else args.content
        if not raw:
            print("Error: no JSON content provided", file=sys.stderr)
            sys.exit(1)
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            print(f"Error: invalid JSON: {e}", file=sys.stderr)
            sys.exit(1)
        for field in ("compact", "normal", "timestamp_start", "timestamp_end"):
            if field not in data:
                print(f"Error: missing required field: {field}", file=sys.stderr)
                sys.exit(1)
        _attach_source_session_id(data)
        result = get_client().write_journal_entry(
            data,        ) or {}
        sid = result.get("source_id") or ""
        edge_count = result.get("edge_count") or 0
        print(f"  \u2713 Journal entry saved (src:{sid[:12]}) \u2014 {edge_count} edges")
        return

    # Flag form.
    compact = getattr(args, "compact", None)
    if not compact:
        print("Error: missing <compact> headline", file=sys.stderr)
        sys.exit(1)

    try:
        normal = _read_text_input(
            getattr(args, "normal", None),
            getattr(args, "normal_stdin", False),
            "normal",
        )
        expanded = _read_text_input(
            getattr(args, "expanded", None),
            getattr(args, "expanded_stdin", False),
            "expanded",
        )
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    if not normal.strip():
        print(
            "Error: missing normal-zoom content; pass --normal <path> or --normal-stdin",
            file=sys.stderr,
        )
        sys.exit(1)

    from datetime import datetime, timezone, timedelta
    now_dt = datetime.now(timezone.utc)

    start_value = getattr(args, "start", None)
    end_value = getattr(args, "end", None)
    since_value = getattr(args, "since", None)

    try:
        if since_value and start_value:
            raise ValueError("--since and --start are mutually exclusive")
        if since_value:
            secs = _shared_parse_duration(since_value)
            ts_start = (now_dt - timedelta(seconds=secs)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            ts_end = _parse_journal_timestamp(end_value or "now", now=now_dt)
        elif start_value:
            ts_start = _parse_journal_timestamp(start_value, now=now_dt)
            ts_end = _parse_journal_timestamp(end_value or "now", now=now_dt)
        else:
            # Default: --since 1h.
            secs = _shared_parse_duration("1h")
            ts_start = (now_dt - timedelta(seconds=secs)).strftime(
                "%Y-%m-%dT%H:%M:%SZ"
            )
            ts_end = _parse_journal_timestamp(end_value or "now", now=now_dt)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    edges = []
    for spec in getattr(args, "link", None) or []:
        try:
            edges.append(_parse_journal_link(spec))
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)

    data = {
        "compact": compact,
        "normal": normal,
        "expanded": expanded,
        "timestamp_start": ts_start,
        "timestamp_end": ts_end,
        "entry_type": getattr(args, "entry_type", None) or "attention",
        "edges": edges,
    }
    _attach_source_session_id(data)

    result = get_client().write_journal_entry(
        data,    ) or {}
    sid = result.get("source_id") or ""
    edge_count = result.get("edge_count") or 0
    print(f"  \u2713 Journal entry saved (src:{sid[:12]}) \u2014 {edge_count} edges")


def cmd_journal_list(args):
    """List journal entries, optionally filtered by recency."""
    since_iso = None
    if args.since:
        try:
            secs = _parse_duration(args.since)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        from datetime import datetime, timezone, timedelta
        since_dt = datetime.now(timezone.utc) - timedelta(seconds=secs)
        since_iso = since_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    sources = get_client().list_sources(
        source_type="journal",
        since=since_iso,
        limit=args.limit,
    )
    try:
        if not sources:
            print("No journal entries found")
            return

        for s in sources:
            sid = s["id"][:12]
            meta = s.get("metadata")
            if meta and isinstance(meta, str):
                try:
                    meta = json.loads(meta)
                except Exception:
                    meta = {}
            if not isinstance(meta, dict):
                meta = {}

            ts_start = meta.get("timestamp_start", "")
            ts_end = meta.get("timestamp_end", "")
            # Format time range
            start_time = ts_start[11:16] if len(ts_start) > 16 else ts_start[:16]
            end_time = ts_end[11:16] if len(ts_end) > 16 else ts_end[:16]
            time_range = f"{start_time}-{end_time}" if start_time else ""

            if getattr(args, "expanded", False):
                # Show expanded level
                expanded = meta.get("expanded", "")
                print(f"\n{'=' * 60}")
                print(f"  {sid}  {time_range}")
                print(f"  {s.get('title', '')}")
                if expanded:
                    print(f"\n{expanded}")
                else:
                    # Fall back to normal level from thought (turn 1).
                    content = get_client().get_turn_content(
                        s["id"], 1,                    )
                    if content:
                        print(f"\n{content}")
            elif getattr(args, "normal", False):
                content = get_client().get_turn_content(
                    s["id"], 1,                ) or ""
                print(f"\n  {sid}  {time_range}")
                if content:
                    for line in content.split("\n"):
                        print(f"  {line}")
            else:
                # Compact level (title only)
                title = s.get("title", "")
                print(f"  {sid}  {time_range}  {title}")
    except LookupError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


def _auto_save_note(source_id: str, content: str) -> str:
    """Save note content to /tmp/graph-notes/{source_id}.md and return path."""
    save_dir = Path("/tmp/graph-notes")
    save_dir.mkdir(parents=True, exist_ok=True)
    save_path = save_dir / f"{source_id}.md"
    save_path.write_text(content)
    return str(save_path)


# A create whose body BEGINS with a subcommand verb plus an id-shaped token is
# almost certainly a quoting error: `graph note "update <id> text"` arrives as
# ONE argv token, misses the exact-match subcommand dispatch below, and would
# silently create a new note titled "update <id> ..." while the caller believes
# they revised in place. Verified incident 2026-08-29 (Widget Metrics): four note
# ids minted for one document by exactly this shape. Genuinely wanting such a
# body has an escape hatch: pipe it via `-c -`, which bypasses argv entirely.
_QUOTED_NOTE_SUBCOMMAND_RE = re.compile(
    r"^(update|withdraw)\s+([0-9a-fA-F]{6,}(?:-[0-9a-fA-F]+)*)(?:\s|$)"
)


_NOTE_SHOWS = (
    "Show, don't only tell (the operator reads notes on a phone), one line each:\n"
    "  [words](graph://ID)                               a link\n"
    "  ![what it shows]({1})                             a picture, alone on its line; --attach gives {1}\n"
    "  ![step one]({1}) ![step two]({2})                 a gallery to swipe: two or more on one line, the words are captions\n"
    "  [title](/design/DESIGN-ID)                        a design, its link alone on a line\n"
    "  --gallery FOLDER                                  adds a gallery of the pictures there, named by file, in name order"
)
_GALLERY_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")


def _with_gallery(text: str, attach: list[str], folder: str) -> tuple[str, list[str]]:
    """*text* with a gallery line for the pictures of *folder*, and the files to attach for it."""
    files = sorted((p for p in Path(folder).iterdir() if p.suffix.lower() in _GALLERY_SUFFIXES),
                   key=lambda p: [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", p.name)]) if Path(folder).is_dir() else []
    if not files:
        print(f"Error: no pictures in {folder}", file=sys.stderr)
        sys.exit(1)

    def caption(stem: str) -> str:
        return " ".join(re.sub(r"^\d+[\s._-]*", "", stem).replace("_", " ").replace("-", " ").replace("[", "").replace("]", "").split()) or stem

    line = " ".join(f"![{caption(p.stem)}]({{{len(attach) + n}}})" for n, p in enumerate(files, 1))
    return (f"{text.rstrip()}\n\n{line}" if text.strip() else line), [*attach, *map(str, files)]


#: Words of something one looks at: three of them in a text with no picture and it is likely about a screen.
_SCREEN_WORDS = re.compile(r"\b(screens?|page|buttons?|taps?|clicks?|swipes?|cards?|menu|dialog)\b", re.I)
_SHOW_IT = ("  If this is about a screen, show it: add `![what it shows]({1})` with --attach, or --gallery FOLDER "
            "for a row to swipe (graph note --help).")


def _say_visible_to(result: dict) -> None:
    """Who gets the note, at every write. An older dashboard doesn't say."""
    if result.get("visible_to"):
        print(f"  Who gets this: {result['visible_to']}")


def _say_warnings(result: dict) -> None:
    for warning in result.get("warnings") or []:
        print(f"  ⚠ {warning}", file=sys.stderr)
    body = result.get("content") or ""
    if "![" not in body and "](/design/" not in body and "](/present/" not in body and len(_SCREEN_WORDS.findall(body)) >= 3:
        print(_SHOW_IT)


def cmd_note_router(args):
    """Route 'graph note ...' to create, update, or withdraw."""
    if args.text and len(args.text) == 1:
        m = _QUOTED_NOTE_SUBCOMMAND_RE.match(args.text[0])
        if m:
            verb, src_id = m.group(1), m.group(2)
            rest = args.text[0][m.end():].strip()
            print(
                f"✗ Refusing to create a note whose body starts with "
                f"'{verb} {src_id}' — this looks like a quoted subcommand, "
                f"and creating it would silently mint a NEW note instead of "
                f"revising {src_id}.",
                file=sys.stderr,
            )
            print("  You probably meant (subcommand outside the quotes):", file=sys.stderr)
            if verb == "update":
                print(f'    graph note update {src_id} "{rest or "<new text>"}"', file=sys.stderr)
            else:
                print(f"    graph note withdraw {src_id}", file=sys.stderr)
            print(
                "  If you genuinely want a note with this body, pipe it: "
                "graph note -c - <<< '...'",
                file=sys.stderr,
            )
            sys.exit(1)
    if args.text and args.text[0] == "update":
        # graph note update <src_id> [text...]
        if len(args.text) < 2:
            print("Error: usage: graph note update <source_id> <new text...>", file=sys.stderr)
            sys.exit(1)
        args.source = args.text[1]
        args.text = args.text[2:]
        cmd_note_update(args)
    elif args.text and args.text[0] == "withdraw":
        # graph note withdraw <src_id>
        if len(args.text) != 2:
            print("Error: usage: graph note withdraw <source_id>", file=sys.stderr)
            sys.exit(1)
        args.source = args.text[1]
        cmd_note_withdraw(args)
    else:
        cmd_note(args)


def _check_single_line_content(content: str, force: bool) -> None:
    """Reject unformatted single-line content over 120 chars unless --force is used."""
    if '\n' not in content and len(content) > 120 and not force:
        print("\u2717 Note content is %d chars on a single line \u2014 this will be unreadable." % len(content), file=sys.stderr)
        print("  Write formatted markdown to a temp file, then pipe it:", file=sys.stderr)
        print("", file=sys.stderr)
        print("    cat > /tmp/note.md << 'EOF'", file=sys.stderr)
        print("    # Title", file=sys.stderr)
        print("    ", file=sys.stderr)
        print("    Your content with proper structure...", file=sys.stderr)
        print("    EOF", file=sys.stderr)
        print("    graph note -c - --tags tag1,tag2 < /tmp/note.md", file=sys.stderr)
        print("", file=sys.stderr)
        print("  To force save anyway: graph note --force \"...\"", file=sys.stderr)
        sys.exit(1)


def cmd_note(args):
    """Drop a searchable trail marker into the graph."""
    if getattr(args, "html", None):
        _require_read("c62b0142", "Agents must read the Rich-Content Creation Guide before creating/updating rich-content notes.\n  See: graph://c62b0142-fb3")
    if getattr(args, 'content_stdin', None) == "-":
        # Refuse, never discard: stdin used to silently WIN over positional
        # text, so `graph note "update <id>" -c - < file` minted a perfect-
        # looking NEW note (full piped body, correct title) while the author
        # believed they revised <id> in place — invisible four times in the
        # 2026-08-29 incident. Whatever the discarded text was (a subcommand,
        # an intended title), dropping it silently turns a malformed command
        # into a different operation.
        if args.text:
            print(
                "✗ Both -c - (stdin) and positional text were given — the "
                f"positional text {' '.join(args.text)!r} would be silently "
                "discarded.",
                file=sys.stderr,
            )
            print(
                "  If you meant to revise a note:  graph note update <source_id> -c - < file",
                file=sys.stderr,
            )
            print(
                "  If you meant a title: put it in the body's first '# heading' line.",
                file=sys.stderr,
            )
            sys.exit(1)
        text = sys.stdin.read().strip()
    elif args.text:
        text = " ".join(args.text)
    else:
        print("Error: note text required", file=sys.stderr)
        sys.exit(1)
    _check_single_line_content(text, getattr(args, 'force', False))
    tags = args.tags.split(",") if args.tags else []
    html_path = getattr(args, "html", None)
    attach_paths = getattr(args, "attach", None) or []
    if getattr(args, "gallery", None):
        text, attach_paths = _with_gallery(text, attach_paths, args.gallery)

    # Host-direct callers can resolve provenance locally (and do, via the
    # richer title-matched _auto_provenance) since they have a live sqlite
    # handle. Container/HttpClient callers don't — they instead pass
    # session_hint (the tmux name) and let the server resolve it, since the
    # server always has a live DB for the org (see
    # ops._resolve_note_provenance). Without this, conceived_at edges almost
    # never got created outside host-direct use, since HttpClient is the
    # dominant caller path today.
    auto_src_id: str | None = None
    auto_turn: int | None = None
    if not isinstance(get_client(), HttpClient):
        try:
            own_db = GraphDB(args.db)
            try:
                auto_src, turn = _auto_provenance(own_db, title=text[:80])
                if auto_src and turn:
                    auto_src_id = auto_src["id"]
                    auto_turn = turn
            finally:
                own_db.close()
        except Exception:
            pass
    session_hint = _resolve_session_name()

    # Default to the caller's own BD_ACTOR (schema `{session_type}:{tmux_name}`,
    # e.g. "terminal:auto-0322-153000" or "librarian:librarian-review-9c74b60f")
    # rather than the server's — the server has no visibility into the
    # container's env, so an unset arg here previously fell back to the
    # server's own (unset) BD_ACTOR and every note ended up attributed to
    # "user", making session-based lookup impossible. Prefer AUTONOMY_SESSION
    # only when BD_ACTOR isn't set — see graph://35b4ba19-8f8 for the
    # original attribution-fix design and graph://2b10a939-080 for why the
    # session_type prefix (terminal/chatwith/librarian/dispatch) must survive.
    author = args.author or os.environ.get("BD_ACTOR") or os.environ.get("AUTONOMY_SESSION")

    with _pin_db(args):
        try:
            result = get_client().create_note(
                text,
                tags=tags,
                author=author,
                session_hint=session_hint,
                attachments=attach_paths,
                html_path=html_path,
                auto_provenance_source_id=auto_src_id,
                auto_provenance_turn=auto_turn,
                short_description=getattr(args, "short_description", None),
                keywords=getattr(args, "keywords", None),
                org=getattr(args, "org", None),
                force=getattr(args, "force", False),
            )
        except FileNotFoundError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        except ValueError as e:
            # DuplicateNoteError host-direct; the HTTP path arrives as the
            # translated 400 ValueError. Either way the message carries the
            # full guidance (similar id, update invocation, --force).
            print(f"✗ {e}", file=sys.stderr)
            sys.exit(1)

    for att in result.get("attachments") or []:
        if att.get("kind") == "html":
            print(f"  ✓ HTML attachment ({att['id'][:12]})")
        else:
            print(f"  ✓ Attached {att['filename']} ({att['id'][:12]})")

    src_id = result["source_id"]
    prov_info = f" turn {auto_turn}" if auto_src_id and auto_turn else ""
    rc_label = " (rich-content)" if result.get("rich_content") else ""
    print(
        f"  ✓ Note saved (src:{src_id[:12]}{prov_info}){rc_label} — "
        f"{result['lines']} lines, {result['chars']} chars"
    )
    _say_visible_to(result)
    local_path = _auto_save_note(src_id, result["content"])
    print(f"  Local copy: {local_path}")
    _say_warnings(result)


def cmd_comment_router(args):
    """Route 'graph comment ...' to add or integrate."""
    positionals = args.args or []
    if positionals and positionals[0] == "integrate":
        if len(positionals) < 2:
            print("Error: usage: graph comment integrate <comment_id>", file=sys.stderr)
            sys.exit(1)
        args.comment_id = positionals[1]
        cmd_comment_integrate(args)
    else:
        # add mode: first arg is source, rest is text
        args.source = positionals[0] if positionals else None
        args.text = positionals[1:] if len(positionals) > 1 else []
        cmd_comment_add(args)


def cmd_comment_add(args):
    """Add a comment to a note source."""
    if getattr(args, 'content_stdin', None) == "-":
        content = sys.stdin.read().strip()
    else:
        content = " ".join(args.text) if args.text else ""

    if not content:
        print("Error: no comment content provided", file=sys.stderr)
        sys.exit(1)

    if not args.source:
        print("Error: source ID required", file=sys.stderr)
        sys.exit(1)

    from . import ops as _ops
    org = getattr(args, "org", None)
    client = get_client()

    with _pin_db(args):
        resolved = client.resolve_source_strict(args.source)
        if resolved is None:
            # Retry via get_source so own-org raw matches are visible.
            resolved = client.get_source(args.source)
        if resolved is None:
            print(f"No source found matching '{args.source}'", file=sys.stderr)
            sys.exit(1)
        if isinstance(resolved, list):
            print(
                f"Multiple sources match '{args.source}' — use a longer prefix",
                file=sys.stderr,
            )
            sys.exit(1)
        if resolved.get("type") != "note":
            print(
                f"Error: comments are only supported on notes "
                f"(source is type '{resolved.get('type')}')",
                file=sys.stderr,
            )
            sys.exit(1)

        try:
            comment = client.add_comment(
                resolved["id"], content, actor=args.actor,
            )
        except _ops.CrossOrgWriteError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(2)
    print(
        f"  ✓ Comment added (id:{comment['id'][:12]}) on {resolved['id'][:12]}"
    )


def cmd_comment_integrate(args):
    """Mark a comment as integrated into the note body."""
    from . import ops as _ops
    client = get_client()

    with _pin_db(args):
        comment = client.get_comment(
            args.comment_id, org=getattr(args, "org", None),
        )
        if not comment:
            print(f"Error: comment not found: {args.comment_id}", file=sys.stderr)
            sys.exit(1)
        if comment.get("integrated"):
            print(f"  Comment {comment['id'][:12]} is already integrated")
            return

        try:
            client.integrate_comment(
                comment["id"], org=getattr(args, "org", None),
            )
        except _ops.CrossOrgWriteError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(2)
    print(f"  ✓ Comment {comment['id'][:12]} marked as integrated")


def cmd_note_update(args):
    """Update a note with versioned history."""

    if getattr(args, "html", None):
        _require_read("c62b0142", "Agents must read the Rich-Content Creation Guide before creating/updating rich-content notes.\n  See: graph://c62b0142-fb3")

    title = getattr(args, "title", None)
    short_description = getattr(args, "short_description", None)
    keywords = getattr(args, "keywords", None)

    if getattr(args, 'content_stdin', None) == "-":
        new_content = sys.stdin.read().strip()
    else:
        new_content = " ".join(args.text) if args.text else ""

    attach_paths = getattr(args, "attach", None) or []
    if getattr(args, "gallery", None):
        if not new_content:
            print("Error: --gallery adds to a new text of the note: pass it with -c -", file=sys.stderr)
            sys.exit(1)
        if not attach_paths and re.search(r"\{\d+\}", new_content):
            print("Error: with --gallery, pass every file the text's {N} stand for again with --attach", file=sys.stderr)
            sys.exit(1)
        new_content, attach_paths = _with_gallery(new_content, attach_paths, args.gallery)

    has_body = bool(new_content)
    has_metadata = (
        title is not None
        or short_description is not None
        or keywords is not None
    )
    if not has_body and not has_metadata:
        print(
            "Error: nothing to update — provide content (-c -) and/or "
            "--title / --short-description / --keywords",
            file=sys.stderr,
        )
        sys.exit(1)

    # Body changes go through the Revision Protocol gate. Metadata-only
    # updates (title / short-description / keywords) are bookkeeping —
    # they don't replace the canonical body, so the protocol-read gate
    # doesn't apply.
    if has_body:
        _require_read(
            "843a8137",
            "Agents must read the Note Revision Protocol before updating "
            "notes.\n  See: graph://843a8137-3c7\n"
            "  Trying to retract this note entirely? Use: graph note withdraw <id>",
        )
        _check_single_line_content(new_content, getattr(args, 'force', False))

    html_path = getattr(args, "html", None)
    integrate_ids = list(args.integrate_ids or [])

    from . import ops as _ops
    with _pin_db(args):
        try:
            result = get_client().update_note(
                args.source,
                new_content if has_body else None,
                title=title,
                integrate_comments=integrate_ids,
                attachments=attach_paths,
                html_path=html_path,
                short_description=short_description,
                keywords=keywords,
                org=getattr(args, "org", None),
            )
        except _ops.CrossOrgWriteError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(2)
        except LookupError as e:
            print(f"{e}", file=sys.stderr)
            sys.exit(1)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        except FileNotFoundError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)

    _say_warnings(result)
    for att in result.get("attachments") or []:
        if att.get("kind") == "html":
            print(f"  ✓ HTML attachment ({att['id'][:12]}) for version {result['new_version']}")
        else:
            print(f"  ✓ Attached {att['filename']} ({att['id'][:12]})")

    src_id = result["source_id"]
    if has_body:
        print(
            f"  ✓ Note updated to version {result['new_version']} (src:{src_id[:12]}) — "
            f"{result['lines']} lines, {result['chars']} chars"
        )
    else:
        # Metadata-only update: no body or version change. Show which
        # fields landed so the caller knows the update wasn't a no-op.
        changed = []
        if title is not None:
            changed.append(f"title={title!r}")
        if short_description is not None:
            changed.append("short_description")
        if keywords is not None:
            changed.append("keywords")
        print(
            f"  ✓ Metadata updated (src:{src_id[:12]}) — "
            f"{', '.join(changed)} (no version bump)"
        )
    _say_visible_to(result)
    for cid in result.get("integrated") or []:
        print(f"  ✓ Comment {cid[:12]} integrated")
    for cid in result.get("not_found_comments") or []:
        print(f"  ⚠ Comment {cid} not found on this note", file=sys.stderr)

    if has_body:
        local_path = _auto_save_note(src_id, result["content"])
        print(f"  Local copy: {local_path}")


def cmd_note_withdraw(args):
    """Hide a note from search/listings (record + links survive)."""
    from . import ops as _ops
    try:
        result = get_client().withdraw_note(args.source, org=getattr(args, "org", None))
    except _ops.CrossOrgWriteError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)
    except LookupError as e:
        print(f"{e}", file=sys.stderr)
        sys.exit(1)

    title = (result.get("title") or "?")[:60]
    src_id = result["source_id"]
    if result.get("already_withdrawn"):
        print(f"  Already withdrawn: {src_id[:12]} \"{title}\"")
    else:
        print(f"  ✓ Withdrawn: {src_id[:12]} \"{title}\" — hidden from search/listings, still resolves via graph read")


def cmd_agent_runs(args):
    """Discover and ingest subagent traces."""
    db = GraphDB(args.db)

    if args.list_only:
        traces = discover_subagent_traces(session_id=args.session)
        if not traces:
            print("No subagent traces found.")
        else:
            for t in traces:
                run = parse_agent_trace(t)
                tokens = run.total_input_tokens + run.total_output_tokens
                prompt = run.prompt[:60].replace("\n", " ") if run.prompt else "?"
                print(f"  {run.agent_id[:16]:16s}  {run.total_tool_uses:3d} tools  {tokens:6d} tok  {prompt}")
            print(f"\n  {len(traces)} traces found")
        db.close()
        return

    results = ingest_all_agent_runs(db, session_id=args.session, force=args.force)
    ingested = [r for r in results if r["status"] == "ingested"]
    skipped = [r for r in results if r["status"] == "skipped"]

    for r in ingested:
        bead = f" bead:{r.get('bead_id', '?')}" if r.get("bead_id") else ""
        print(f"  + {r.get('agent_id', '?')[:16]}: "
              f"{r.get('thoughts', 0)} thoughts, {r.get('derivations', 0)} derivations, "
              f"{r.get('tool_uses', 0)} tool uses{bead}")

    if skipped:
        print(f"  ({len(skipped)} already ingested)")
    print(f"\nTotal: {len(ingested)} ingested, {len(skipped)} skipped")
    db.close()


def _schedule_design_thumbnail(api_base: str, token: str, revision_id: str, delay: float = 2.5) -> None:
    """Render this revision's thumbnail from HERE (the session container has
    the headless browser the dashboard host may lack) and upload it. Runs on
    a daemon thread after a short quiet period so a live-watched design does
    not render every keystroke; the newest scheduled revision wins."""
    import threading

    if os.environ.get("GRAPH_UI_DESIGN_THUMBNAILS", "1") in ("0", "off", "false"):
        return
    state = _schedule_design_thumbnail.__dict__.setdefault("state", {"latest": None, "timer": None})
    state["latest"] = revision_id
    if state["timer"] is not None:
        state["timer"].cancel()

    def run():
        rev = state["latest"]
        if rev != revision_id:
            return
        try:
            from tools.dashboard import design_thumbnails
            if not design_thumbnails.renderer_available():
                return
            design_thumbnails.remote_backfill(api_base, token, only=rev, log=lambda *_a, **_k: None)
        except Exception as exc:  # thumbnails are an enhancement, never a failure of the design
            print(f"  (thumbnail render skipped: {str(exc)[:120]})", file=sys.stderr)

    timer = threading.Timer(delay, run)
    timer.daemon = True
    state["timer"] = timer
    timer.start()


def cmd_ui_design(args):
    """Create/watch, list, or pull a Design Studio design."""
    import time as _time
    import urllib.error
    import urllib.parse
    import urllib.request
    import ssl

    sys.stdout.reconfigure(line_buffering=True)

    api_base = args.api.rstrip("/")
    token = _resolve_crosstalk_token()
    # Skip TLS verification for self-signed certs
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    def _get(endpoint):
        req = urllib.request.Request(
            f"{api_base}{endpoint}",
            headers={**_bearer(token)},
            method="GET",
        )
        resp = urllib.request.urlopen(req, context=ctx, timeout=30)
        return json.loads(resp.read())

    def _post(endpoint, data):
        body = json.dumps(data).encode()
        req = urllib.request.Request(
            f"{api_base}{endpoint}",
            data=body,
            headers={
                "Content-Type": "application/json",
                **_bearer(token),
            },
            method="POST",
        )
        resp = urllib.request.urlopen(req, context=ctx, timeout=30)
        return json.loads(resp.read())

    def _http_error_payload(exc):
        try:
            return json.loads(exc.read().decode())
        except Exception:
            return {}

    def _fail_http(exc, action):
        payload = _http_error_payload(exc)
        message = payload.get("message") or payload.get("error") or str(exc)
        print(f"Dashboard refused to {action}: {message}", file=sys.stderr)
        sys.exit(2)

    def _fail_connection(exc):
        print(
            f"Couldn't reach the dashboard at {api_base} ({exc}). "
            "If you are in a container, the dashboard is on the host: "
            "--api https://host.docker.internal:8080",
            file=sys.stderr,
        )
        sys.exit(1)

    # ── Read modes: list / pull ───────────────────────────────────────────
    # The library search and pull-to-revise workflows the skill documents as
    # raw curl. Org-scoped for free by /api/design-studio (an org caller sees
    # only its own designs). When Design Studio moves to the full plugin
    # format these belong to the plugin's own CLI; here for now so the
    # create -> pull -> edit -> watch -> append loop is complete in one tool.
    if args.list is not None:
        endpoint = "/api/design-studio/designs?limit=500&sort=updated"
        if args.list:
            endpoint += "&q=" + urllib.parse.quote(args.list)
        try:
            data = _get(endpoint)
        except urllib.error.HTTPError as exc:
            _fail_http(exc, "list designs")
        except urllib.error.URLError as exc:
            _fail_connection(exc)
        designs = data.get("designs", []) if isinstance(data, dict) else []
        if not designs:
            print("No designs match." if args.list else "No designs found.")
            return
        for d in designs:
            org = d.get("org") or "-"
            print(f"{(d.get('design_id') or ''):<38} {(d.get('status') or ''):<10} "
                  f"[{org}] {d.get('title') or ''}")
        print(f"\n{len(designs)} design(s).")
        return

    if args.pull:
        design_id = args.pull
        # The destination is the sole positional; with two optional positionals
        # argparse fills `title` before `dir`, so accept whichever is set.
        dest = Path(args.dir or args.title or ".")
        dest.mkdir(parents=True, exist_ok=True)
        try:
            series = _get(f"/api/design-studio/designs/{urllib.parse.quote(design_id)}")
            rev = (series.get("latest_revision_id") or "") if isinstance(series, dict) else ""
            if not rev:
                print(f"Design {design_id} has no revisions to pull.", file=sys.stderr)
                sys.exit(2)
            full = _get(f"/api/design/{urllib.parse.quote(rev)}/full")
        except urllib.error.HTTPError as exc:
            _fail_http(exc, f"pull design {design_id}")
        except urllib.error.URLError as exc:
            _fail_connection(exc)
        written = []
        for variant in (full.get("variants") or []):
            vid = variant.get("id") or "variant"
            (dest / f"{vid}.html").write_text(variant.get("html") or "", encoding="utf-8")
            written.append(f"{vid}.html")
        fixture_val = full.get("fixture")
        if fixture_val:
            fixture_str = fixture_val if isinstance(fixture_val, str) else json.dumps(fixture_val, indent=2)
            (dest / "fixture.json").write_text(fixture_str, encoding="utf-8")
            written.append("fixture.json")
        if not written:
            print(f"Design {design_id} (revision {rev}) had no variants to write.", file=sys.stderr)
            sys.exit(2)
        title = series.get("title") or ""
        print(f"Pulled design {design_id} (revision {rev}) into {dest}/:")
        for name in written:
            print(f"  {name}")
        print(f"\n  Revise, then append: graph ui-design "
              f"{json.dumps(title, ensure_ascii=False)} {dest} --design {design_id}")
        return

    # ── Create / watch mode (needs a source directory) ────────────────────
    if not args.dir:
        print("Error: create/watch needs a directory of .html variant files "
              "(or use --list / --pull)", file=sys.stderr)
        sys.exit(1)
    dir_path = Path(args.dir)
    if not dir_path.is_dir():
        print(f"Error: {dir_path} is not a directory", file=sys.stderr)
        sys.exit(1)
    if not args.title:
        print("Error: create/watch needs a design title", file=sys.stderr)
        sys.exit(1)

    def _activate_in_present(did):
        """Register the design in Present's deck library so it appears in
        /present. This is a SEPARATE step from creating the Design Studio
        design, and is the #1 recurring miss: a design that is only created
        (never activated) lives in the Studio and never reaches the Present
        app. GET validates and loads the deck; POST /shown adds it to the
        library."""
        shown_endpoint = f"/api/presentations/deck/{did}/shown"
        if getattr(args, "force", False):
            shown_endpoint += "?force=true"
        for endpoint, method in ((f"/api/presentations/deck/{did}", "GET"),
                                 (shown_endpoint, "POST")):
            req = urllib.request.Request(
                f"{api_base}{endpoint}",
                method=method,
                headers={**_bearer(token)},
            )
            urllib.request.urlopen(req, context=ctx, timeout=10).read()

    def _scan_variants():
        variants = {}
        for f in sorted(dir_path.glob("*.html")):
            variants[f.stem] = f.read_text()
        return variants

    def _file_states():
        states = {}
        for f in sorted(dir_path.glob("*.html")):
            states[f.stem] = f.stat().st_mtime
        return states

    # Load optional fixture
    fixture = None
    if args.fixture:
        fixture = Path(args.fixture).read_text()

    # Initial scan
    variants = _scan_variants()
    if not variants:
        print(f"No .html files found in {dir_path}", file=sys.stderr)
        sys.exit(1)

    # Create experiment
    exp_data = {
        "title": args.title,
        "variants": [{"id": vid, "html": html} for vid, html in variants.items()],
    }
    if args.description:
        exp_data["description"] = args.description
    creator_session_id = os.environ.get("AUTONOMY_SESSION", "").strip()
    if creator_session_id:
        exp_data["creator_session_id"] = creator_session_id
    if args.design:
        exp_data["design_id"] = args.design
    elif getattr(args, "force", False):
        exp_data["force"] = True
    if fixture:
        exp_data["fixture"] = fixture
    print(f"  Publishing to {api_base}…")
    try:
        result = _post("/api/design", exp_data)
        if result.get("id"):
            _schedule_design_thumbnail(api_base, token, result["id"])
    except urllib.error.HTTPError as exc:
        if exc.code == 409:
            payload = _http_error_payload(exc)
            print(f"Error: {payload.get('message') or 'duplicate design name'}", file=sys.stderr)
            for existing in payload.get("existing") or []:
                existing_id = existing.get("design_id") or ""
                revision_id = existing.get("latest_revision_id") or existing_id
                print(
                    f"  Existing design: {existing_id} "
                    f"({api_base}/design/{revision_id})",
                    file=sys.stderr,
                )
                if existing_id:
                    print(
                        "  Publish a revision: graph ui-design "
                        f"{shlex.quote(args.title)} {shlex.quote(str(dir_path))} "
                        f"--design {shlex.quote(existing_id)}",
                        file=sys.stderr,
                    )
            print("  Intentional duplicate: re-run with --force", file=sys.stderr)
            sys.exit(2)
        _fail_http(exc, "publish the design")
    except (urllib.error.URLError, OSError) as exc:
        _fail_connection(exc)
    exp_id = result["id"]

    # If no design was specified, use this revision's ID as the design
    design_id = args.design or exp_id

    print(f"  Created design revision: {exp_id}")
    print(f"  Design: {design_id}")
    print(f"  Variants: {', '.join(variants.keys())}")
    print(f"  URL: {api_base}/design/{exp_id}")
    # The link to give the operator: relative and naming this machine, so it
    # opens on whichever dashboard they use (the URL above is this session's
    # own address for the dashboard, which the operator cannot open).
    machine = os.environ.get("AUTONOMY_MACHINE", "")
    operator_link = f"/design/{exp_id}" + (
        f"?machine={urllib.parse.quote(machine, safe='')}" if machine else "")
    print(f"  Operator link: {operator_link}")
    print(f"  Screenshot: {dir_path}/screenshot.png (auto-updated from browser)")

    # Design Studio vs Present are TWO surfaces: creating a design lands it in the
    # Studio only. A presentation/board must be registered in the Present deck
    # library (--present) to show in /present — forgetting this is the #1 recurring
    # miss. Default is Studio-only (keeps the Present library curated for real
    # presentations, not design-review mockups); --present activates, and the
    # reminder below makes the activation path impossible to overlook.
    if args.design:
        pass  # appending to an existing design — deck entry already exists
    elif args.present:
        try:
            _activate_in_present(design_id)
            print(f"  ✓ Activated in Present — live now at {api_base}/present")
        except urllib.error.HTTPError as exc:
            if exc.code == 409:
                payload = _http_error_payload(exc)
                print(
                    f"Error: {payload.get('message') or 'duplicate presentation name'}",
                    file=sys.stderr,
                )
                for existing in payload.get("existing") or []:
                    print(
                        f"  Existing presentation: {existing.get('design_id') or ''} "
                        f"({existing.get('name') or args.title})",
                        file=sys.stderr,
                    )
                print("  Intentional duplicate: re-run with --force", file=sys.stderr)
                sys.exit(2)
            _fail_http(exc, "activate the presentation")
        except (urllib.error.URLError, OSError) as exc:
            _fail_connection(exc)
        except Exception as e:
            print(f"  ⚠ --present failed ({e}); activate manually:", file=sys.stderr)
            print(f"      curl -sk {api_base}/api/presentations/deck/{design_id} >/dev/null", file=sys.stderr)
            print(f"      curl -sk -X POST {api_base}/api/presentations/deck/{design_id}/shown >/dev/null", file=sys.stderr)
    else:
        print(f"  ↪ Design Studio only. For a PRESENTATION/board that should appear in")
        print(f"    the Present app (/present), re-run with --present — or activate now:")
        print(f"      curl -sk {api_base}/api/presentations/deck/{design_id} >/dev/null")
        print(f"      curl -sk -X POST {api_base}/api/presentations/deck/{design_id}/shown >/dev/null")

    if getattr(args, "once", False):
        return

    print(f"\n  Watching {dir_path}/ for changes... (Ctrl+C to stop)\n")

    latest_exp_id = exp_id
    screenshot_link = dir_path / "screenshot.png"
    _screenshot_linked = False  # True once symlink points to current experiment

    def _link_screenshot():
        """Symlink screenshot.png to the latest design revision's screenshot."""
        nonlocal _screenshot_linked
        if _screenshot_linked:
            return
        src = Path(f"data/experiments/{latest_exp_id}/screenshot.png")
        if src.exists():
            abs_src = src.resolve()
            if screenshot_link.is_symlink() or screenshot_link.exists():
                screenshot_link.unlink()
            screenshot_link.symlink_to(abs_src)
            print(f"  📸 screenshot.png → {abs_src}")
            _screenshot_linked = True

    prev_states = _file_states()

    try:
        while True:
            _time.sleep(1)

            # Check for screenshot until we have one for the current experiment
            _link_screenshot()

            curr_states = _file_states()

            if curr_states == prev_states:
                continue

            # Detect changes
            added = set(curr_states) - set(prev_states)
            removed = set(prev_states) - set(curr_states)
            changed = {k for k in set(curr_states) & set(prev_states)
                       if curr_states[k] != prev_states[k]}

            if not added and not removed and not changed:
                continue

            changes = []
            if added:
                changes.append(f"+{', '.join(added)}")
            if removed:
                changes.append(f"-{', '.join(removed)}")
            if changed:
                changes.append(f"~{', '.join(changed)}")
            print(f"  [{_time.strftime('%H:%M:%S')}] {' '.join(changes)}")

            # Post new experiment in the series with current file state
            variants = _scan_variants()
            if not variants:
                print("  WARNING: no variants left, skipping")
                prev_states = curr_states
                continue

            exp_data = {
                "title": args.title,
                "design_id": design_id,
                "variants": [{"id": vid, "html": html} for vid, html in variants.items()],
            }
            if args.description:
                exp_data["description"] = args.description
            if creator_session_id:
                exp_data["creator_session_id"] = creator_session_id
            if fixture:
                exp_data["fixture"] = fixture

            try:
                result = _post("/api/design", exp_data)
                new_id = result["id"]
                latest_exp_id = new_id
                _screenshot_linked = False  # New experiment, need fresh symlink
                print(f"  → {new_id} ({len(variants)} variants)")
                _schedule_design_thumbnail(api_base, token, new_id)
            except Exception as e:
                print(f"  ERROR: {e}", file=sys.stderr)

            prev_states = curr_states

    except KeyboardInterrupt:
        print(f"\n  Stopped watching. Design: {design_id}")


def _cmd_primer(args):
    """Generate primer with the requested format."""
    data = collect_primer_data(
        args.bead_id,
        db=GraphDB(args.db),
        include_provenance=not args.no_provenance,
        include_pitfalls=not args.no_pitfalls,
    )
    if args.format == "dashboard":
        import json as _json
        return _json.dumps(format_for_dashboard(data), indent=2)
    return format_for_agent(data)


def _emit_wait_report(bead_id: str, run: dict) -> int:
    """Print the final wait report. Returns the process exit code."""
    status = run.get("status", "UNKNOWN")
    duration = run.get("duration_secs")
    duration_str = f"{duration}s" if duration is not None else "?"

    if status == "DONE":
        commit = (run.get("commit_hash") or "")[:7] or "none"
        added = run.get("lines_added") or 0
        removed = run.get("lines_removed") or 0
        files = run.get("files_changed") or 0
        message = run.get("commit_message") or ""
        reason = run.get("reason") or ""
        discovered = run.get("discovered_beads_count") or 0

        score_t = run.get("score_tooling")
        score_cl = run.get("score_clarity")
        score_co = run.get("score_confidence")

        print(f"\u2713 {bead_id} DONE ({duration_str})")
        if commit != "none":
            print(f"  Commit: {commit} (+{added} -{removed}, {files} files)")
        if message:
            print(f"  Message: {message}")
        if score_t is not None or score_cl is not None or score_co is not None:
            parts = []
            if score_t is not None:
                parts.append(f"tooling={score_t}")
            if score_cl is not None:
                parts.append(f"clarity={score_cl}")
            if score_co is not None:
                parts.append(f"confidence={score_co}")
            print(f"  Scores: {' '.join(parts)}")
        if discovered:
            print(f"  Discovered: {discovered} beads")
        if reason:
            print(f"  Decision: {reason}")
        return 0

    exit_code = run.get("exit_code")
    failure_cat = run.get("failure_category") or ""
    reason = run.get("reason") or ""

    print(f"\u2717 {bead_id} {status} ({duration_str})")
    if exit_code is not None:
        print(f"  Exit: {exit_code}")
    if failure_cat:
        print(f"  Category: {failure_cat}")
    if reason:
        print(f"  Decision: {reason}")
    return 1


def cmd_wait(args):
    """Block until a dispatched bead completes, then print a compact report."""
    bead_id = args.bead_id
    timeout = args.timeout
    poll_interval = 2.0
    client = get_client()

    if isinstance(client, HttpClient):
        last_status = None
        start_time = time.monotonic()

        while True:
            elapsed = time.monotonic() - start_time
            if elapsed > timeout:
                print(f"\nError: Timeout after {timeout}s waiting for {bead_id}", file=sys.stderr)
                if last_status:
                    print(f"  Last known state: {last_status}", file=sys.stderr)
                sys.exit(1)

            try:
                status = client.get_dispatch_wait_status(bead_id)
            except LookupError:
                print(f"Error: Bead '{bead_id}' not found. Check the ID and try again.", file=sys.stderr)
                sys.exit(1)

            state = status.get("state") or "waiting"
            readiness = status.get("readiness") or "idea"
            if state == "unapproved":
                print(
                    f"Error: Bead {bead_id} is not approved for dispatch "
                    f"(current: readiness:{readiness})",
                    file=sys.stderr,
                )
                sys.exit(1)
            if state == "completed":
                sys.exit(_emit_wait_report(bead_id, status.get("run") or {}))

            current_status = "Running..." if state == "running" else "Waiting for dispatch..."
            if current_status != last_status:
                print(current_status, file=sys.stderr)
                last_status = current_status
            time.sleep(poll_interval)

    repo_root = Path(__file__).resolve().parent.parent.parent
    dispatch_db = repo_root / "data" / "dispatch.db"

    # ── Step 1: Check bead exists and is approved ──
    try:
        result = subprocess.run(
            ["bd", "show", bead_id, "--json"],
            capture_output=True, text=True, timeout=15,
            cwd=str(repo_root),
        )
        bd_out = result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError) as e:
        print(f"Error: could not run bd: {e}", file=sys.stderr)
        sys.exit(1)

    if not bd_out or result.returncode != 0:
        print(f"Error: Bead '{bead_id}' not found. Check the ID and try again.", file=sys.stderr)
        sys.exit(1)

    try:
        bead_data = json.loads(bd_out)
        if isinstance(bead_data, list) and bead_data:
            bead_data = bead_data[0]
    except json.JSONDecodeError:
        print(f"Error: Bead '{bead_id}' not found.", file=sys.stderr)
        sys.exit(1)

    # Check readiness
    labels = bead_data.get("labels") or []
    readiness = "idea"
    for label in labels:
        if label.startswith("readiness:"):
            readiness = label.split(":", 1)[1]
            break

    if readiness != "approved":
        print(f"Error: Bead {bead_id} is not approved for dispatch (current: readiness:{readiness})",
              file=sys.stderr)
        sys.exit(1)

    # ── Step 2: Ensure dispatch.db exists ──
    if not dispatch_db.exists():
        print(f"Error: dispatch database not found at {dispatch_db}", file=sys.stderr)
        sys.exit(1)

    # ── Step 3: Poll for completion ──
    last_status = None
    start_time = time.monotonic()

    while True:
        elapsed = time.monotonic() - start_time
        if elapsed > timeout:
            # Timeout — report last known state
            print(f"\nError: Timeout after {timeout}s waiting for {bead_id}", file=sys.stderr)
            if last_status:
                print(f"  Last known state: {last_status}", file=sys.stderr)
            sys.exit(1)

        # Query dispatch_runs — check for active run first, then completed
        try:
            conn = sqlite3.connect(f"file:{dispatch_db}?immutable=1", uri=True)
            conn.row_factory = sqlite3.Row

            # Check for active (RUNNING) run first
            running_row = conn.execute(
                """SELECT started_at FROM dispatch_runs
                   WHERE bead_id = ? AND status = 'RUNNING'
                   ORDER BY started_at DESC LIMIT 1""",
                (bead_id,),
            ).fetchone()

            if running_row:
                # Active run exists — keep polling regardless of prior completed rows
                conn.close()
                current_status = "Running..."
                if current_status != last_status:
                    print(current_status, file=sys.stderr)
                    last_status = current_status
                time.sleep(poll_interval)
                continue

            # No active run — check for completed result
            row = conn.execute(
                """SELECT * FROM dispatch_runs
                   WHERE bead_id = ? AND completed_at IS NOT NULL
                   ORDER BY completed_at DESC LIMIT 1""",
                (bead_id,),
            ).fetchone()
            conn.close()
        except sqlite3.Error:
            running_row = None
            row = None

        if row:
            sys.exit(_emit_wait_report(bead_id, dict(row)))

        # Neither running nor completed — waiting for dispatch
        current_status = "Waiting for dispatch..."
        if current_status != last_status:
            print(current_status, file=sys.stderr)
            last_status = current_status

        time.sleep(poll_interval)


def _store_attachment(db, file_path_str, source_id=None, turn_number=None, alt_text=None):
    """Hash, dedup, store a file and insert an attachment record.

    Returns the Attachment object (new or existing).
    Shared by cmd_attach() and cmd_note() --attach handling.
    """
    import hashlib
    import mimetypes
    import shutil
    from .models import Attachment

    file_path = Path(file_path_str)
    if not file_path.is_file():
        print(f"Error: {file_path} not found or not a file", file=sys.stderr)
        return None

    file_data = file_path.read_bytes()
    file_hash = hashlib.sha256(file_data).hexdigest()
    size_bytes = len(file_data)
    filename = file_path.name

    existing = db.get_attachment_by_hash(file_hash)
    if existing:
        # Update source_id if provided and not already set
        updates = []
        params = []
        if source_id and not existing.get("source_id"):
            updates.append("source_id = ?")
            params.append(source_id)
        if alt_text and not existing.get("alt_text"):
            updates.append("alt_text = ?")
            params.append(alt_text)
        if updates:
            params.append(existing["id"])
            db.conn.execute(f"UPDATE attachments SET {', '.join(updates)} WHERE id = ?", params)
            db.conn.commit()
        return Attachment(
            id=existing["id"], hash=file_hash, filename=filename,
            mime_type=existing.get("mime_type"), size_bytes=size_bytes,
            file_path=existing["file_path"], source_id=source_id or existing.get("source_id"),
            alt_text=alt_text or existing.get("alt_text"),
        )

    mime_type, _ = mimetypes.guess_type(filename)
    ext = file_path.suffix or ""
    store_dir = db.db_path.parent / "attachments" / file_hash[:2]
    store_path = store_dir / f"{file_hash}{ext}"
    store_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(str(file_path), str(store_path))

    att = Attachment(
        hash=file_hash,
        filename=filename,
        mime_type=mime_type,
        size_bytes=size_bytes,
        file_path=str(store_path),
        source_id=source_id,
        turn_number=int(turn_number) if turn_number else None,
        alt_text=alt_text,
    )
    db.insert_attachment(att)
    return att


def cmd_attach(args):
    """Attach a file to the graph with hash-based dedup."""
    client = get_client()
    source_id = getattr(args, "source", None)
    turn_number = getattr(args, "turn", None)

    # Host-only auto-provenance: the tmux session context lives locally.
    if not isinstance(client, HttpClient) and not source_id and not turn_number:
        db = GraphDB(args.db)
        try:
            auto_src, auto_turn = _auto_provenance(db)
        finally:
            db.close()
        if auto_src:
            source_id = auto_src["id"]
            turn_number = auto_turn

    alt_text = getattr(args, "alt", None)
    alt_file = getattr(args, "alt_file", None)
    if alt_file:
        alt_path = Path(alt_file)
        if not alt_path.is_file():
            print(f"Error: alt-text file not found: {alt_file}", file=sys.stderr)
            sys.exit(1)
        alt_text = alt_path.read_text().strip()

    from . import ops as _ops
    with _pin_db(args):
        try:
            att = client.attach_file(
                args.file_path,
                source_id=source_id,
                turn_number=turn_number,
                alt_text=alt_text,
                org=getattr(args, "org", None),
            )
        except FileNotFoundError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        except ValueError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)
        except _ops.CrossOrgWriteError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(2)

    stored_source_id = att.get("source_id")
    src_label = f" src:{stored_source_id[:12]}" if stored_source_id else ""
    print(
        f"  ✓ Attached {att['filename']} ({att['id'][:12]}{src_label}) — "
        f"{att['size_bytes']} bytes, {att['mime_type'] or 'unknown'}"
    )


def cmd_attachment(args):
    """Show metadata for a single attachment (cross-org aware)."""
    client = get_client()

    # Same scoping rule: an attachment is visible across orgs only when its
    # PARENT source is published or canonical, and the resolver can only
    # apply that test if it knows who is asking.
    caller_org = getattr(args, "org", None)
    if isinstance(client, HttpClient):
        att = client.get_attachment(args.id, org=caller_org)
    else:
        own_db = GraphDB(args.db)
        try:
            att = own_db.get_attachment(args.id)
        finally:
            own_db.close()
        if att is None:
            att = client.get_attachment(args.id, org=caller_org)

    if not att:
        print(f"No attachment found matching '{args.id}'", file=sys.stderr)
        sys.exit(1)

    print(f"  id:          {att['id']}")
    print(f"  filename:    {att['filename']}")
    print(f"  mime_type:   {att['mime_type'] or 'unknown'}")
    print(f"  size_bytes:  {att['size_bytes']}")
    print(f"  hash:        {att['hash']}")
    print(f"  file_path:   {att['file_path']}")
    print(f"  source_id:   {att['source_id'] or '—'}")
    print(f"  turn:        {att['turn_number'] if att['turn_number'] is not None else '—'}")
    print(f"  created_at:  {att['created_at']}")
    if att.get("org"):
        print(f"  org:        {_org_tag(att)}")
    if att.get("alt_text"):
        preview = att["alt_text"][:120].replace("\n", " ")
        if len(att["alt_text"]) > 120:
            preview += "…"
        print(f"  alt_text:    {preview}")
    meta = att.get("metadata", "{}")
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except (json.JSONDecodeError, TypeError):
            meta = {}
    if meta:
        print(f"  metadata:    {json.dumps(meta)}")


def cmd_attachment_download(args):
    """Resolve an attachment prefix strictly and download its bytes."""
    import hashlib

    attachment_id = getattr(args, "attachment_id", None)
    if not attachment_id:
        print(
            "Error: usage: graph attachment download <attachment-id> [-o FILE]",
            file=sys.stderr,
        )
        sys.exit(1)

    client = get_client()
    resolved = client.resolve_attachment_strict(attachment_id)
    if resolved is None:
        print(
            f"Error: no attachment found matching {attachment_id!r}",
            file=sys.stderr,
        )
        sys.exit(1)
    if isinstance(resolved, list):
        print(
            f"Error: attachment prefix {attachment_id!r} is not unique; matches:",
            file=sys.stderr,
        )
        for row in resolved[:20]:
            print(
                f"  {row['id']}  {row.get('filename') or '—'}",
                file=sys.stderr,
            )
        if len(resolved) > 20:
            print(f"  … and {len(resolved) - 20} more", file=sys.stderr)
        print("Use a longer prefix.", file=sys.stderr)
        sys.exit(1)

    full_id = resolved["id"]
    try:
        payload = client.download_attachment(full_id)
    except (FileNotFoundError, LookupError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    expected_hash = resolved.get("hash")
    if isinstance(expected_hash, str) and expected_hash.startswith("sha256:"):
        expected_hash = expected_hash.removeprefix("sha256:")
    actual_hash = hashlib.sha256(payload).hexdigest()
    if expected_hash and actual_hash != expected_hash:
        print(
            f"Error: downloaded bytes failed SHA-256 verification for {full_id}",
            file=sys.stderr,
        )
        sys.exit(1)
    expected_size = resolved.get("size_bytes")
    if expected_size is not None and len(payload) != int(expected_size):
        print(
            f"Error: downloaded byte count does not match metadata for {full_id}",
            file=sys.stderr,
        )
        sys.exit(1)

    output_arg = getattr(args, "output", None)
    filename = Path(resolved.get("filename") or full_id).name
    output_path = Path(output_arg) if output_arg else Path.cwd() / filename
    if output_path.exists() and not getattr(args, "force", False):
        print(
            f"Error: {output_path} already exists; pass --force to overwrite",
            file=sys.stderr,
        )
        sys.exit(1)
    if not output_path.parent.is_dir():
        print(
            f"Error: output directory does not exist: {output_path.parent}",
            file=sys.stderr,
        )
        sys.exit(1)

    try:
        output_path.write_bytes(payload)
    except OSError as exc:
        print(f"Error: could not write {output_path}: {exc}", file=sys.stderr)
        sys.exit(1)
    print(
        f"  ✓ Downloaded {resolved.get('filename') or full_id} "
        f"({full_id[:12]}) → {output_path} — {len(payload)} bytes"
    )


def cmd_attachment_router(args):
    """Preserve ``graph attachment ID`` and add the download sub-form."""
    first = getattr(args, "id_or_action", None)
    second = getattr(args, "attachment_id", None)
    if first == "download":
        cmd_attachment_download(args)
        return
    if second is not None:
        print(
            "Error: usage: graph attachment <id> | "
            "graph attachment download <id> [-o FILE]",
            file=sys.stderr,
        )
        sys.exit(1)
    if getattr(args, "output", None) or getattr(args, "force", False):
        print("Error: -o/--force require 'attachment download'", file=sys.stderr)
        sys.exit(1)
    args.id = first
    cmd_attachment(args)


def cmd_attachments(args):
    """List attachments, optionally filtered by source.

    When ``--source-id`` is supplied, the source is resolved cross-org and
    its home-org DB is consulted. Unfiltered listing stays own-org only —
    peers' attachment tables are not merged in (they'd dilute the feed
    with orphan rows whose visibility can't be derived here).
    """
    source_id = getattr(args, "source_id", None)
    limit = getattr(args, "limit", 50)
    client = get_client()

    if isinstance(client, HttpClient):
        if not source_id:
            print(
                "  Unfiltered attachment listing is only available on the host. "
                "Pass --source-id <id>.",
                file=sys.stderr,
            )
            return
        src = client.get_source(source_id)
        if src is None:
            print("  No attachments found.")
            return
        atts = client.list_attachments(
            source_id=src["id"], limit=limit,
        )
        if not atts:
            print("  No attachments found.")
            return
        for att in atts:
            mime = att.get("mime_type") or "unknown"
            print(f"  {att['id'][:12]}  {mime:20s}  {att['size_bytes']:>8}  {att['filename']}"
                  f"{_org_tag(att) if att.get('from_others') else ''}")
        return

    if source_id:
        # Step 1: own-db lookup (honours --db pins).
        own_db = GraphDB(args.db)
        try:
            src = own_db.get_source(source_id)
        finally:
            own_db.close()
        if src is not None:
            db = GraphDB(args.db)
            close_db = True
            lookup_id = src["id"]
        else:
            # Step 2: cross-org peer scan via the client.
            src = get_client().get_source(source_id)
            if src is None:
                print("  No attachments found.")
                return
            home_org = src.get("org") or ""
            lookup_id = src["id"]
            if home_org:
                try:
                    db = GraphDB.for_org(home_org, mode="ro")
                except FileNotFoundError:
                    print("  No attachments found.")
                    return
                close_db = False
            else:
                db = GraphDB(args.db)
                close_db = True
    else:
        db = GraphDB(args.db)
        close_db = True
        lookup_id = None

    try:
        atts = db.list_attachments(source_id=lookup_id, limit=limit)
        if not atts:
            print("  No attachments found.")
            return
        for att in atts:
            mime = att.get("mime_type") or "unknown"
            print(f"  {att['id'][:12]}  {mime:20s}  {att['size_bytes']:>8}  {att['filename']}")
    finally:
        if close_db:
            db.close()


def _parse_duration(s: str) -> float:
    """Parse a human duration string (e.g. '1h', '30m', '2d') to seconds."""
    import re
    m = re.fullmatch(r"(\d+)\s*([smhd])", s.strip())
    if not m:
        raise argparse.ArgumentTypeError(f"Invalid duration: {s!r} (use e.g. 1h, 30m, 2d)")
    val, unit = int(m.group(1)), m.group(2)
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}
    return val * mult[unit]


_MAX_BROADCAST_IDLE_SECS = 21600  # 6 hours — absolute cap


def _parse_last_activity(la) -> float | None:
    """Normalise last_activity to epoch float. Handles float and ISO string."""
    if isinstance(la, (int, float)):
        return float(la)
    if isinstance(la, str):
        from datetime import datetime as _dt, timezone as _tz
        try:
            return _dt.fromisoformat(la).replace(tzinfo=_tz.utc).timestamp()
        except (ValueError, TypeError):
            return None
    return None


def _send_failure(error: Exception) -> str:
    """Why a send failed: the server's own sentence where it gave one."""
    try:
        return json.loads(error.read())["error"] or str(error)
    except Exception:
        return str(error)


def cmd_crosstalk_broadcast(args):
    """Send a CrossTalk message to all live peer sessions."""
    if getattr(args, 'content_stdin', None) == "-":
        message = sys.stdin.read().strip()
    elif args.message:
        message = " ".join(args.message)
    else:
        print("Error: message text required (or use -c -)", file=sys.stderr)
        sys.exit(1)

    if not message:
        print("Error: empty message", file=sys.stderr)
        sys.exit(1)

    # Parse --idle threshold (default 1h)
    idle_str = getattr(args, 'idle', None) or "1h"
    try:
        idle_secs = _parse_duration(idle_str)
    except (ValueError, argparse.ArgumentTypeError):
        print(f"Error: invalid --idle duration: {idle_str!r} (use e.g. 30m, 1h, 3h, 6h)", file=sys.stderr)
        sys.exit(1)
    if idle_secs > _MAX_BROADCAST_IDLE_SECS:
        print(f"Error: --idle exceeds maximum of 6h ({_MAX_BROADCAST_IDLE_SECS}s)", file=sys.stderr)
        sys.exit(1)

    token = _resolve_crosstalk_token()

    import ssl
    import urllib.request

    api_base = os.environ.get("GRAPH_API", "https://localhost:8080")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    # Fetch active sessions
    url = f"{api_base}/api/dao/active_sessions"
    req = urllib.request.Request(
        url,
        method="GET",
        headers={**_bearer(token)},
    )
    try:
        resp = urllib.request.urlopen(req, timeout=30, context=ctx)
        sessions = json.loads(resp.read())
    except Exception as e:
        print(f"  \u2717 Cannot fetch active sessions: {e}", file=sys.stderr)
        sys.exit(1)

    my_session = _get_session_name()
    now = time.time()

    # Filter peers: exclude self, then apply idle threshold
    peers = []
    skipped_idle = 0
    for s in sessions:
        if s.get("session_id") == my_session:
            continue
        la = _parse_last_activity(s.get("last_activity"))
        if la is None or (now - la) >= idle_secs:
            skipped_idle += 1
            continue
        peers.append(s["session_id"])

    total_live = sum(1 for s in sessions if s.get("session_id") != my_session)

    if not peers:
        print(f"  No peer sessions to broadcast to ({skipped_idle} skipped: idle > {idle_str})")
        return

    tagged_message = f"(broadcast) {message}"
    sent = 0
    failed: dict[str, list[str]] = {}
    for target in peers:
        url = f"{api_base}/api/crosstalk/send"
        body = json.dumps({"target": target, "message": tagged_message}).encode()
        req = urllib.request.Request(
            url, data=body, method="POST",
            headers={
                "Content-Type": "application/json",
                **_bearer(token),
            },
        )
        try:
            urllib.request.urlopen(req, timeout=30, context=ctx)
            sent += 1
        except Exception as e:
            failed.setdefault(_send_failure(e), []).append(target)

    # Each reason once: a message the server refuses is refused for everybody.
    for reason, targets in failed.items():
        print(f"  \u2717 Failed to send to {', '.join(targets)}: {reason}", file=sys.stderr)
    if failed and not sent:
        print("  \u2717 The broadcast reached nobody", file=sys.stderr)
        sys.exit(1)
    if skipped_idle:
        print(f"  \u2713 Broadcast sent to {sent} of {total_live} live sessions ({skipped_idle} skipped: idle > {idle_str})")
    else:
        print(f"  \u2713 Broadcast sent to {sent} of {total_live} live sessions")


def cmd_crosstalk(args):
    """Display recent CrossTalk messages."""
    from datetime import datetime
    import ssl
    import urllib.error
    import urllib.parse
    import urllib.request

    from tools.data_paths import resolve_store

    auth_db_path = resolve_store("auth")
    messages = None
    use_api = bool(os.environ.get("CROSSTALK_TOKEN")) or not auth_db_path.exists()
    if use_api:
        token = _resolve_crosstalk_token()
        api_base = os.environ.get("GRAPH_API", "https://localhost:8080")
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        query = {"limit": args.limit}
        if args.session:
            query["session"] = args.session
        if getattr(args, "group", None):
            query["group"] = args.group
        if args.since:
            query["since"] = args.since
        url = f"{api_base}/api/crosstalk/log?{urllib.parse.urlencode(query)}"
        req = urllib.request.Request(
            url,
            method="GET",
            headers={**_bearer(token)},
        )
        try:
            resp = urllib.request.urlopen(req, timeout=30, context=ctx)
            payload = json.loads(resp.read())
            messages = payload.get("messages", [])
        except urllib.error.HTTPError as e:
            try:
                err_body = json.loads(e.read())
                error_msg = err_body.get("error", str(e))
            except Exception:
                error_msg = str(e)
            print(f"  \u2717 Failed: {error_msg}", file=sys.stderr)
            sys.exit(1)
        except urllib.error.URLError as e:
            print(f"  \u2717 Cannot reach dashboard: {e.reason}", file=sys.stderr)
            sys.exit(1)
    else:
        from tools.dashboard.dao import auth_db
        if auth_db._conn is None:
            auth_db.init_db(auth_db_path)

        since_epoch = None
        if args.since:
            try:
                secs = _parse_duration(args.since)
            except (ValueError, argparse.ArgumentTypeError):
                print(
                    f"Error: invalid --since duration: {args.since!r} "
                    "(use e.g. 30m, 1h, 2d)",
                    file=sys.stderr,
                )
                sys.exit(1)
            since_epoch = time.time() - secs

        messages = auth_db.get_messages(
            limit=args.limit,
            since=since_epoch,
            session=args.session,
        )

    if not messages:
        print("No CrossTalk messages found")
        return

    for msg in reversed(messages):
        ts = datetime.fromtimestamp(msg["timestamp"]).strftime("%H:%M:%S")
        sender = msg["sender_label"] or msg["sender_session"]
        target = msg["target_session"]
        text = (msg["message"] or "")[:120].replace("\n", " ")
        delivered = "✓" if msg["delivered"] else "·"
        print(f"  {ts} {delivered} {sender} → {target}")
        print(f"         {text}")
        if len(msg["message"] or "") > 120:
            print(f"         ... ({len(msg['message'])} chars)")


_TURN_CORRECTION_MODES = ("off", "conservative", "balanced", "aggressive")


def cmd_turn_correction_suggest(args):
    """Submit a turn-correction suggestion via the authenticated dashboard API.

    Bead auto-hmow2. Delivery is one authenticated ``POST`` to
    ``/api/session/turn-corrections/suggest`` using ``GRAPH_API`` and the
    session bearer token. The command sends only the corrected replacement
    text (plus optional metadata); the server derives the caller's session
    from the token, resolves the target user turn, computes the original hash,
    persists the sparse overlay row, and broadcasts it live.

    This command's stdout is a *receipt only*. It may be redirected, piped, or
    discarded (``>/dev/null``) without affecting delivery — the transcript is
    no longer the transport. There is no direct-DB fallback and no success
    output when the dashboard cannot be reached.
    """
    stdin_compat = getattr(args, "content_stdin", None)
    read_from_stdin = args.stdin or stdin_compat == "-"
    corrected_from_flag = stdin_compat if stdin_compat not in (None, "-") else None

    provided_sources = sum(
        value is not None
        for value in (args.corrected_text, corrected_from_flag)
    ) + int(read_from_stdin)
    if provided_sources > 1:
        print(
            "turn-correction suggest: pass corrected text either as a positional"
            " argument, via --stdin, or via -c/--content-stdin, not multiple ways",
            file=sys.stderr,
        )
        sys.exit(2)
    if read_from_stdin:
        corrected = sys.stdin.read()
    elif corrected_from_flag is not None:
        corrected = corrected_from_flag
    elif args.corrected_text is not None:
        corrected = args.corrected_text
    else:
        print(
            "turn-correction suggest: corrected text is required"
            " (positional argument, --stdin, or -c -)",
            file=sys.stderr,
        )
        sys.exit(2)

    if args.confidence is not None and not (0.0 <= args.confidence <= 1.0):
        print(
            "turn-correction suggest: --confidence must be between 0.0 and 1.0",
            file=sys.stderr,
        )
        sys.exit(2)

    payload = {"corrected_text": corrected}
    if args.mode is not None:
        payload["mode"] = args.mode
    if args.reason is not None:
        payload["reason"] = args.reason
    if args.confidence is not None:
        payload["confidence"] = args.confidence

    # Authenticated POST — the only delivery path. The session identity comes
    # from the bearer token (never sent in the body); the server resolves the
    # target and hash. No transcript/stdout upconversion, no direct-DB write.
    token = _resolve_crosstalk_token()

    import ssl
    import urllib.error
    import urllib.request

    api_base = os.environ.get("GRAPH_API", "https://localhost:8080")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    url = f"{api_base}/api/session/turn-corrections/suggest"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Content-Type": "application/json",
            **_bearer(token),
        },
    )
    try:
        resp = urllib.request.urlopen(req, timeout=30, context=ctx)
        result = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            error_msg = json.loads(e.read()).get("error", str(e))
        except Exception:
            error_msg = str(e)
        print(f"  ✗ Turn correction rejected: {error_msg}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as e:
        print(f"  ✗ Cannot reach dashboard: {e.reason}", file=sys.stderr)
        sys.exit(1)

    # Receipt only — safe to redirect or discard. Delivery already happened.
    correction = (result or {}).get("correction") or {}
    print(
        "  ✓ Turn correction submitted"
        f" → {(result or {}).get('session_id', '?')}"
        f" target={correction.get('target_message_id', '?')}"
        f" status={correction.get('status', '?')}"
    )


_SESSION_AUTH_COOKIE = "autonomy_dashboard_session"
_SESSION_AUTH_DEFAULT_JAR = "/tmp/dashboard-session.cookies"


def cmd_session_auth(args):
    """Mint an operator-approved dashboard UI session in one stroke.

    Automates the full ``dashboard_access`` approval rendezvous: generate an
    ephemeral Ed25519 keypair, post the approval request, wait for the
    operator's decision, redeem the signed grant with an ephemeral-key proof,
    and store the resulting session cookie in a Netscape jar (0600). The
    cookie value is never printed; stdout carries only a receipt.
    """
    import ssl
    import urllib.error
    import urllib.request

    try:
        from tools.network.idkit.canonical import canonical_json
        from tools.network.idkit.keys import KeyPair
    except ImportError as exc:
        print(f"session-auth: idkit unavailable in this environment: {exc}",
              file=sys.stderr)
        sys.exit(1)

    # Protocol constants mirrored from
    # tools/dashboard/dashboard_access_approvals.py (not imported: that module
    # pulls in the dashboard server stack, which graph CLI hosts may lack).
    ACCESS_KIND = "dashboard_access"
    REDEEM_SIGNING_DOMAIN = b"autonomy.identity.dashboard-access-redeem.v1\n"

    token = _resolve_crosstalk_token()
    session_name = _get_session_name()
    api_base = os.environ.get("GRAPH_API", "https://localhost:8080")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    def _call(path: str, body: dict | None = None) -> tuple[dict, object]:
        req = urllib.request.Request(
            f"{api_base}{path}",
            data=None if body is None else json.dumps(body).encode(),
            method="GET" if body is None else "POST",
            headers={
                "Content-Type": "application/json",
                **_bearer(token),
            },
        )
        resp = urllib.request.urlopen(req, timeout=90, context=ctx)
        return json.loads(resp.read()), resp

    jar_path = Path(args.jar)

    def _inject(cookie_value: str) -> None:
        if not args.browser:
            return
        set_cmd = ["agent-browser", "cookies", "set", _SESSION_AUTH_COOKIE,
                   cookie_value, "--url", f"{api_base}/", "--httpOnly",
                   "--secure", "--sameSite", "Lax"]
        injected = subprocess.run(set_cmd, capture_output=True, text=True)
        if injected.returncode != 0:
            print("session-auth: cookie jar written, but agent-browser "
                  f"injection failed: {injected.stderr.strip()}",
                  file=sys.stderr)
            sys.exit(1)

    def _receipt(expires_at: int, how: str) -> None:
        remaining = max(0, expires_at - int(time.time()))
        print(f"  ✓ dashboard session {how} {session_name} "
              f"(scope dashboard:ui, expires in {remaining // 60}m)")
        print(f"  cookie jar: {jar_path} (curl -b {jar_path})")
        if args.browser:
            print("  agent-browser: cookie injected into the active browser session")
        else:
            print("  for agent-browser: re-run with --browser, or set cookie "
                  f"{_SESSION_AUTH_COOKIE} from the jar")

    # The operator approves a session once: while the jar's cookie is still
    # a live session on the dashboard, hand it out again instead of asking.
    try:
        jar_cookie = next(
            line.rstrip("\n").split("\t")[6]
            for line in jar_path.read_text().splitlines()
            if line.split("\t")[5:6] == [_SESSION_AUTH_COOKIE]
        )
    except (OSError, StopIteration, IndexError):
        jar_cookie = None
    if jar_cookie:
        req = urllib.request.Request(
            f"{api_base}/api/identity/session",
            headers={**_bearer(token),
                     "Cookie": f"{_SESSION_AUTH_COOKIE}={jar_cookie}"},
        )
        try:
            live = json.loads(
                urllib.request.urlopen(req, timeout=30, context=ctx).read())
        except (urllib.error.URLError, ValueError):
            live = {}
        # A session about to end would die mid-task: ask for a fresh one.
        if (live.get("unlocked")
                and int(live.get("expires_at") or 0) - time.time() > 300):
            _inject(jar_cookie)
            _receipt(int(live["expires_at"]), "still granted to")
            return

    keypair = KeyPair.generate()
    try:
        created, _ = _call("/api/approvals", {
            "kind": ACCESS_KIND,
            "request": {"ephemeral_pub": keypair.public_hex},
        })
    except urllib.error.HTTPError as exc:
        from tools.graph.org_cmd import _refusal
        print(f"session-auth: the dashboard refused the request: {_refusal(exc)}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as exc:
        print(f"session-auth: cannot reach dashboard: {exc}", file=sys.stderr)
        sys.exit(1)
    approval_id = created.get("id")
    if not approval_id:
        print(f"session-auth: unexpected approval response: {created}",
              file=sys.stderr)
        sys.exit(1)
    print(f"  approval {approval_id} pending — waiting for the operator "
          f"(up to {args.wait}s)...", file=sys.stderr)

    def _cancel() -> str:
        # The ephemeral key dies with this process, so a later Grant could
        # never be redeemed: withdraw the request rather than leave it for
        # the operator (auto-fkhq0.11). Best effort; natural expiry covers a
        # lost dashboard.
        try:
            _call(f"/api/approvals/{approval_id}/cancel", {})
            return "the request was withdrawn"
        except Exception:
            return "the request could not be withdrawn and will expire"

    deadline = time.time() + args.wait
    result = None
    try:
        while time.time() < deadline:
            chunk = max(5, min(60, int(deadline - time.time())))
            try:
                row, _ = _call(f"/api/approvals/{approval_id}?wait={chunk}")
            except urllib.error.HTTPError as exc:
                if exc.code < 500:
                    print(f"session-auth: the dashboard refused the wait: {exc}; "
                          f"{_cancel()}", file=sys.stderr)
                    sys.exit(1)
                # A dashboard reloading its code answers 5xx for a moment;
                # the request is still pending, so keep waiting for it.
                time.sleep(2)
                continue
            except urllib.error.URLError:
                time.sleep(2)
                continue
            result = row.get("result")
            if result is not None:
                break
    except KeyboardInterrupt:
        print(f"session-auth: interrupted; {_cancel()}", file=sys.stderr)
        sys.exit(130)
    if result is None:
        print(f"session-auth: no decision after {args.wait}s; {_cancel()} "
              f"({approval_id}). Re-run to ask again.", file=sys.stderr)
        sys.exit(3)
    if not result.get("approved"):
        print("session-auth: the operator declined the request", file=sys.stderr)
        sys.exit(2)

    nonce = (result.get("grant") or {}).get("nonce")
    if not nonce:
        print(f"session-auth: approval carried no grant nonce: {result}",
              file=sys.stderr)
        sys.exit(1)
    proof = keypair.sign_hex(
        REDEEM_SIGNING_DOMAIN + canonical_json({"v": 1, "nonce": nonce}))
    try:
        redeemed, resp = _call("/api/identity/unlock/approval",
                               {"nonce": nonce, "proof": proof})
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get("error", str(exc))
        except Exception:
            detail = str(exc)
        print(f"session-auth: redemption refused: {detail}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as exc:
        print(f"session-auth: cannot reach dashboard: {exc}", file=sys.stderr)
        sys.exit(1)

    set_cookie = resp.headers.get("Set-Cookie") or ""
    prefix = f"{_SESSION_AUTH_COOKIE}="
    if not set_cookie.startswith(prefix):
        print(f"session-auth: redemption succeeded but no session cookie "
              f"arrived: {redeemed}", file=sys.stderr)
        sys.exit(1)
    cookie_value = set_cookie.split(";", 1)[0][len(prefix):]
    expires_at = int(redeemed.get("expires_at") or 0)
    host = api_base.split("://", 1)[-1].split("/", 1)[0].split(":", 1)[0]

    jar_line = (f"#HttpOnly_{host}\tFALSE\t/\tTRUE\t{expires_at}"
                f"\t{_SESSION_AUTH_COOKIE}\t{cookie_value}\n")
    fd = os.open(jar_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write("# Netscape HTTP Cookie File\n" + jar_line)

    _inject(cookie_value)
    _receipt(expires_at, "granted to")


_SHARE_OUTPUT_ROOT = Path("/workspace/output")
_SHARE_ATTACHMENTS_DIR = ".attachments"


def _resolve_share_output_root() -> Path | None:
    """Return the directory `graph share` should write attachments under.

    Container path: the bind-mounted ``/workspace/output`` (which maps to
    ``data/agent-runs/<tmux>-<ts>/`` on the host). Used as-is if present.

    Host path: when ``/workspace/output`` does not exist (the command is
    being invoked outside a session container, e.g. on a host monitor
    session), resolve to ``data/agent-runs/<AUTONOMY_SESSION>-<ts>/`` —
    reusing the most recent existing dir for that session, or creating a
    fresh one if none exist. The dashboard's ``/api/session/<tmux>/output``
    resolver picks the most recent ``<tmux>-*`` dir, so a single
    create-on-first-share gets reused for the session's lifetime.

    Returns ``None`` if neither path can be resolved (no container mount,
    no ``AUTONOMY_SESSION`` env var, or no host ``data/agent-runs``).
    """
    import os
    from datetime import datetime, timezone

    if _SHARE_OUTPUT_ROOT.is_dir():
        return _SHARE_OUTPUT_ROOT

    session = os.environ.get("AUTONOMY_SESSION", "").strip()
    if not session:
        return None

    # The node's agent-runs store (resolve_store: its variable, the data
    # root, then the checkout's data/), where the session's run dirs live.
    from tools.data_paths import resolve_store
    agent_runs = resolve_store("agent_runs")
    if not agent_runs.is_dir():
        return None

    existing = sorted(
        (p for p in agent_runs.glob(f"{session}-*") if p.is_dir()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if existing:
        return existing[0]

    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    new_dir = agent_runs / f"{session}-{ts}"
    new_dir.mkdir(parents=True, exist_ok=True)
    return new_dir


def cmd_share(args):
    """Copy a file and register its existing attachment tile through the API.

    ``output_root`` is resolved by :func:`_resolve_share_output_root`:
    container sessions use the bind-mounted ``/workspace/output``; host
    sessions resolve to ``data/agent-runs/<AUTONOMY_SESSION>-<ts>/`` (created
    on first share, reused thereafter). The dashboard exposes the file via
    ``/api/session/<tmux>/output/<rel_path>``; the JSON payload only carries
    the relative path so the viewer can resolve it through that route.

    The API derives the session from the bearer, as turn corrections do.
    stdout is only a receipt; discarding it does not affect delivery.
    """
    import hashlib
    import mimetypes
    import shutil
    from datetime import datetime, timezone

    src = Path(args.file).expanduser()
    if not src.exists():
        print(f"share: file not found: {src}", file=sys.stderr)
        sys.exit(2)
    if not src.is_file():
        print(f"share: not a regular file: {src}", file=sys.stderr)
        sys.exit(2)

    output_root = _resolve_share_output_root()
    if output_root is None:
        print(
            "share: cannot resolve output dir. In a container, "
            f"{_SHARE_OUTPUT_ROOT} must be mounted. On the host, "
            "AUTONOMY_SESSION must be set and data/agent-runs/ must exist.",
            file=sys.stderr,
        )
        sys.exit(2)

    # Content hash for dir uniqueness; full sha is overkill, 8 hex is enough
    # to disambiguate within a session.
    h = hashlib.sha256()
    with src.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    sha8 = h.hexdigest()[:8]

    ts = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    sub = f"{ts}-{sha8}"
    rel_path = f"{_SHARE_ATTACHMENTS_DIR}/{sub}/{src.name}"
    dst_dir = output_root / _SHARE_ATTACHMENTS_DIR / sub
    dst = dst_dir / src.name

    dst_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    size = dst.stat().st_size

    mime, _ = mimetypes.guess_type(src.name)
    if not mime:
        mime = "application/octet-stream"

    # Same authenticated delivery as turn-correction suggest. No transcript
    # discriminator: the persisted upload subscription renders the tile.
    payload = {
        "rel_path": rel_path,
        "filename": src.name,
        "mime": mime,
        "size": size,
    }
    if args.alt:
        payload["alt"] = args.alt
    if args.caption:
        payload["caption"] = args.caption

    import ssl
    import urllib.error
    import urllib.request

    token = _resolve_crosstalk_token()
    api_base = os.environ.get("GRAPH_API", "https://localhost:8080")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(
        f"{api_base}/api/session/share",
        data=json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 **_bearer(token)},
    )
    try:
        with urllib.request.urlopen(req, timeout=30, context=ctx) as resp:
            resp.read()
    except (urllib.error.URLError, OSError) as exc:
        print(f"share: registration failed: {exc}", file=sys.stderr)
        sys.exit(1)
    print(f"  ✓ Shared {src.name}")


def main():
    from tools.graph import sqlite_defaults

    sqlite_defaults.install()
    try:
        from tools.dashboard import org_storage_delegate

        org_storage_delegate.install_settings_signer()
    except Exception:  # a CLI without the dashboard package still runs
        pass
    parser = argparse.ArgumentParser(
        prog="autonomy-graph",
        description="Autonomy Knowledge Graph CLI",
    )
    parser.add_argument("--db", type=Path, default=_get_db_path(), help="Database path")
    parser.add_argument(
        "--force-host",
        dest="force_host",
        action="store_true",
        help="Bypass the dashboard API and write directly to the local SQLite "
             "graph DB. Disaster recovery only: setting.changed events DO NOT "
             "fire and no registered handlers will react. Use only when the "
             "dashboard is unavailable. Contract: graph://90e6fe6d-89c.",
    )

    sub = parser.add_subparsers(dest="command", required=True)

    # ingest
    p = sub.add_parser("ingest", help="Ingest files or directories")
    p.add_argument("path", help="File or directory to ingest")
    p.add_argument("--force", action="store_true", help="Re-ingest existing sources")
    p.set_defaults(func=cmd_ingest)

    # search
    p = sub.add_parser("search", help="Full-text search")
    p.add_argument("query", help="Search query")
    p.add_argument("--limit", type=int, default=10, help="Max results")
    p.add_argument("--width", "-w", type=int, default=500, help="Max chars per result (default 500)")
    p.add_argument("--or", dest="or_mode", action="store_true", help="Join terms with OR instead of AND")
    p.add_argument("--tag", help="Filter results to sources with this tag")
    p.add_argument("--type", "-t", dest="source_type",
                   help="Filter by source kind (comma-separated: session, note, bead, …); composes with --tag / --state")
    p.add_argument("--state", help="Filter by publication_state (comma-separated: raw,curated,published,canonical)")
    p.add_argument("--include", choices=["raw"], help="Include additional state categories (use 'raw' to surface raw sources from other sessions)")
    p.add_argument(
        "--verbose", "-v", action="store_true",
        help="Show every matching excerpt instead of one compact card per source",
    )
    p.add_argument(
        "--ranker", choices=("legacy", "smart"), default="legacy",
        help="Relevance ranker (smart is experimental coverage + channel fusion)",
    )
    p.add_argument(
        "--only-org",
        dest="only_org",
        metavar="SLUG",
        help="Restrict to a single org (own slug or a peer). Skips cross-org RRF merge.",
    )
    p.add_argument(
        "--org",
        dest="org_mode",
        metavar="SLUG",
        help="Peer scope: 'all' includes every known org (admin); any other slug is an alias for --only-org.",
    )
    p.add_argument("--json", action="store_true", help="Output as JSON array")
    p.set_defaults(func=cmd_search)

    # read
    p = sub.add_parser("read", help="Read full content of a source")
    p.add_argument("source", help="Source ID (or prefix), tmux session name (auto-*/host-*), or title search term. Use @N for version, @ to list versions")
    p.add_argument("--first", action="store_true", help="Read first match if multiple")
    p.add_argument("--max-chars", type=int, default=0, help="Max chars per turn (0=unlimited)")
    p.add_argument("--json", action="store_true", help="Output as structured JSON (source + entries + edges)")
    p.add_argument("--all-comments", action="store_true",
                   help="Also show comments already rolled into the note body "
                        "(the default shows only open feedback). Rarely needed — "
                        "useful for audit/history.")
    p.add_argument("--html", dest="html_output", action="store_true", help="Output raw HTML source for rich-content notes")
    p.add_argument("--save", metavar="PATH", help="Save raw content to file (no headers/JSON)")
    p.set_defaults(func=cmd_read)

    # sources
    p = sub.add_parser("sources", help="List sources")
    p.add_argument("--type", "-t", help="Filter by type (session, status, git-log, etc.)")
    p.add_argument("--verbose", "-v", action="store_true", help="Show file paths under each source")
    p.add_argument("--limit", type=int, default=20, help="Max results")
    p.add_argument("--since", help="Filter to sources created on or after this timestamp (ISO 8601)")
    p.add_argument("--until", help="Filter to sources created on or before this timestamp (ISO 8601)")
    p.add_argument("--author", help="Filter by metadata author (e.g. terminal:auto-t3, user)")
    p.add_argument("--state", help="Filter by publication_state (comma-separated: raw,curated,published,canonical)")
    p.add_argument("--include", choices=["raw"], help="Include additional state categories (use 'raw' to surface raw sources from other sessions)")
    p.add_argument(
        "--org",
        dest="org_mode",
        metavar="SLUG",
        help="Pin the listing to a single org (own slug or peer).",
    )
    p.set_defaults(func=cmd_sources)

    # move
    p = sub.add_parser("move", help="Move a source to another org")
    p.add_argument("source_id", help="Source ID or prefix")
    p.add_argument("--from", dest="from_org", required=True, help="Origin org slug")
    p.add_argument("--to", dest="to_org", required=True, help="Destination org slug")
    p.add_argument("--reason", help="Optional move reason recorded in metadata")
    p.set_defaults(func=cmd_move)

    # promote
    p = sub.add_parser(
        "promote",
        help="Transition a source's publication_state (published/canonical make "
             "it visible to cross-org readers)",
    )
    p.add_argument("source_id", help="Source ID or prefix")
    p.add_argument(
        "to_state",
        choices=("raw", "curated", "published", "canonical"),
        help="Target publication_state",
    )
    p.add_argument("--org", dest="org", default=None,
                   help="Org the source lives in (default: current scope)")
    p.set_defaults(func=cmd_promote)

    # context
    p = sub.add_parser("context", help="Show turns around a search hit")
    p.add_argument("source", help="Source ID/prefix or tmux session name (auto-*/host-*)")
    p.add_argument(
        "turn",
        type=str,
        help="Turn number to center on, 'last' (latest turn + window), "
             "or 'last:N' (trailing N turns of the source)",
    )
    p.add_argument("--window", type=int, default=3, help="Turns before/after (default 3)")
    p.add_argument("--max-chars", type=int, default=0, help="Max chars per turn (0=unlimited)")
    p.set_defaults(func=cmd_context)

    # tail
    p = sub.add_parser("tail", help="Read the last N turns of a source")
    p.add_argument("source", help="Source ID/prefix or tmux session name (auto-*/host-*)")
    p.add_argument("n", type=int, nargs="?", default=10,
                   help="Number of trailing turns to print (default 10)")
    p.add_argument("--max-chars", type=int, default=0,
                   help="Max chars per turn (0=unlimited)")
    p.set_defaults(func=cmd_tail)

    # stats
    p = sub.add_parser("stats", help="Database statistics")
    p.set_defaults(func=cmd_stats)

    # tree
    p = sub.add_parser("tree", help="Show knowledge hierarchy")
    p.add_argument("--root", help="Root node ID (default: show all)")
    p.add_argument("--depth", type=int, default=10, help="Max depth")
    p.add_argument("--verbose", "-v", action="store_true", help="Show descriptions")
    p.set_defaults(func=cmd_tree)

    # set-label
    p = sub.add_parser("set-label", help="Set a working title for the current session")
    p.add_argument("text", nargs="+", help="Label text")
    p.set_defaults(func=cmd_set_label)

    # set-topics
    p = sub.add_parser("set-topics", help="Set topic status lines on the session card")
    p.add_argument("topics", nargs="+", help="Topic strings for session card")
    p.set_defaults(func=cmd_set_topics)

    p = sub.add_parser(
        "session-memory",
        help="Show a session's memory limit, or change it without a restart")
    p.add_argument("session", nargs="?", help="Session name, or name@machine (default: this one)")
    p.add_argument("--set", type=float, metavar="GB",
                   help="New limit, swap included; kept for the session's next start "
                        "(needs the operator's authority)")
    p.add_argument("--default", type=float, metavar="GB",
                   help="This machine's limit for sessions that start from now on "
                        "(needs the operator's authority)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_session_memory)

    # set-role
    # group — session groups, the Session Board's columns (auto-q9y6e.2)
    p_g = sub.add_parser("group", help="Session groups: the lanes on /sessions/board")
    p_g.set_defaults(func=lambda _a: p_g.print_help())
    g_sub = p_g.add_subparsers(dest="group_subcmd")
    pg = g_sub.add_parser("create", help="Create a group (slug derives from --short or the name)")
    pg.add_argument("name", nargs="+", help="Group title, in the operator's words")
    pg.add_argument("--short", help="Short name (\u226412 chars); also the slug")
    pg.add_argument("--color", help="Hex color for the column swatch")
    pg.add_argument("--purpose", help="One sentence: what the lane delivers")
    pg.add_argument("--why", help="One sentence of rationale (shown under the column title)")
    pg.add_argument("--ref", action="append", help="Reference such as bead:auto-xxxx or mission:<uuid> (repeatable)")
    pg.add_argument("--join", action="store_true", help="Join the new group as this session")
    pg.add_argument("--board", help="Board (screen) to put the group's column on, by name")
    pg.set_defaults(func=cmd_group_create)
    pg = g_sub.add_parser("board", help="Put a group's column on a board (one of the screens across the top of the Session Board)")
    pg.add_argument("slug"); pg.add_argument("board", nargs="+", help="Board name"); pg.set_defaults(func=cmd_group_board)
    pg = g_sub.add_parser("boards", help="List the boards and the groups assigned to each"); pg.set_defaults(func=cmd_group_boards)
    pg = g_sub.add_parser("join", help="Join a group (this session, or --session <name>)")
    pg.add_argument("slug"); pg.add_argument("--tab", help="This session's short name inside the group (\u226412 chars)")
    pg.add_argument("--session", help="Place another session instead of this one")
    pg.set_defaults(func=cmd_group_join)
    pg = g_sub.add_parser("leave", help="Leave the current group")
    pg.add_argument("--session", help="Remove another session instead of this one")
    pg.set_defaults(func=cmd_group_leave)
    pg = g_sub.add_parser("list", help="List groups with member counts"); pg.set_defaults(func=cmd_group_list)
    pg = g_sub.add_parser("show", help="A group's members with attention and titles"); pg.add_argument("slug"); pg.set_defaults(func=cmd_group_show)
    pg = g_sub.add_parser("rename", help="Rename a group"); pg.add_argument("slug"); pg.add_argument("name", nargs="+"); pg.set_defaults(func=cmd_group_rename)
    pg = g_sub.add_parser("dissolve", help="Dissolve a group; members become ungrouped"); pg.add_argument("slug"); pg.set_defaults(func=cmd_group_dissolve)
    pg = g_sub.add_parser("invite", help="Invite a session to a group over CrossTalk"); pg.add_argument("slug"); pg.add_argument("target"); pg.set_defaults(func=cmd_group_invite)

    p = sub.add_parser("session", help="Start a workspace session, here or on another fleet machine")
    session_sub = p.add_subparsers(dest="session_cmd", required=True)
    sp = session_sub.add_parser("create", help="Start a workspace session")
    sp.add_argument("--project", required=True, help="Workspace id")
    sp.add_argument("--machine", help="Fleet machine name or machine_pub to run it on (default: here)")
    sp.add_argument("--primer", help="graph:// URL injected as the first message")
    sp.add_argument("--model", help="Model override")
    sp.add_argument("--harness", help="Harness override")
    sp.add_argument("--json", action="store_true", help="Print the raw reply")
    sp = session_sub.add_parser("stop", help="Stop a session (name, or name@machine for another fleet machine)")
    sp.add_argument("name")
    p.set_defaults(func=cmd_session)

    from .workspace_doctor_cmd import add_parser as _add_workspace_parser
    _add_workspace_parser(sub)

    p = sub.add_parser("remote", help="Drive another of the operator's fleet machines (session-control/1)")
    remote_sub = p.add_subparsers(dest="remote_cmd", required=True)
    rp = remote_sub.add_parser("status", help="Machine identity and live session count")
    rp.add_argument("machine", help="Machine name, machine_pub, or a unique machine_pub prefix")
    rp.add_argument("--json", action="store_true", help="Print the raw reply")
    p.set_defaults(func=cmd_remote)

    p = sub.add_parser("set-role", help="Set the session role")
    p.add_argument("role", nargs="+", help="Role name (joined if multiple words)")
    p.set_defaults(func=cmd_set_role)

    # set-nag
    p = sub.add_parser("set-nag", help="Enable or disable session nags (idle or dispatch)")
    p.add_argument("--off", action="store_true", help="Disable the nag")
    p.add_argument("--dispatch", action="store_true", help="Configure dispatch completion nag instead of idle nag")
    p.add_argument("--interval", type=int, help="Minutes between nags (1-120, idle nag only)")
    p.add_argument("--message", nargs="+", help="Nag message text (idle nag only)")
    p.set_defaults(func=cmd_set_nag)

    # sessions
    p = sub.add_parser("sessions", help="Ingest Claude Code sessions")
    p.add_argument("--session", help="Ingest only this tmux session (by name); bare `graph sessions` defaults to $AUTONOMY_SESSION when set")
    p.add_argument("--all", action="store_true", help="Catch-up sweep: manifest-driven, ingest all changed sessions across all projects")
    p.add_argument("--project", help="Specific project path")
    p.add_argument("--home", action="store_true", help="Your own conversations from this computer's home folder: says how many and from where; with --yes takes them in (the operator or a host terminal)")
    p.add_argument("--yes", action="store_true", help="With --home: take them in")
    p.add_argument("--force", action="store_true", help="Re-ingest existing sessions")
    p.add_argument("--status", action="store_true", help="Show session status table from dashboard.db (live-only unless --since)")
    p.add_argument("--since", help="With --status: include dead+live sessions active in the last duration (e.g. 10m, 2h, 12h, 3d)")
    p.add_argument("--topics", "-T", action="store_true",
                   help="With --status: append the session's topic lines under each row (set via graph set-topics)")
    p.set_defaults(func=cmd_sessions)

    # ingest-session
    p = sub.add_parser("ingest-session", help="Ingest a single JSONL session file and print its graph source ID")
    p.add_argument("file", help="Path to JSONL session file")
    p.set_defaults(func=cmd_ingest_session)

    # seed
    p = sub.add_parser("seed", help="Seed the knowledge hierarchy")
    p.add_argument("--force", action="store_true", help="Re-seed (deletes existing)")
    p.set_defaults(func=cmd_seed)

    # docs-ingest
    p = sub.add_parser("docs-ingest", help="Ingest documentation files (TOOL.md, README.md, etc.)")
    p.add_argument("path", help="File or directory to scan")
    p.add_argument("--force", action="store_true", help="Re-ingest existing files")
    p.add_argument("--org", help="Target org slug")
    p.set_defaults(func=cmd_docs_ingest)

    # status-ingest
    p = sub.add_parser("status-ingest", help="Ingest status files from a directory")
    p.add_argument("path", help="File or directory to ingest")
    p.add_argument("--authorship", "-a", default="mixed",
                   choices=["human", "agent", "mixed"],
                   help="Provenance: human, agent, or mixed (default: mixed)")
    p.add_argument("--force", action="store_true", help="Re-ingest existing files")
    p.set_defaults(func=cmd_status_ingest)

    # git-ingest
    p = sub.add_parser("git-ingest", help="Ingest git commit history")
    p.add_argument("repo", help="Path to git repository")
    p.add_argument("--since", help="Only commits after this date (e.g. 2025-10-01)")
    p.add_argument("--force", action="store_true", help="Re-ingest from scratch")
    p.set_defaults(func=cmd_git_ingest)

    # primer
    p = sub.add_parser("primer", help="Generate a dynamic context primer for a bead")
    p.add_argument("bead_id", help="Bead ID to generate primer for")
    p.add_argument("--no-provenance", action="store_true", help="Skip provenance turns")
    p.add_argument("--no-pitfalls", action="store_true", help="Skip pitfall notes")
    p.add_argument("--no-tools", action="store_true", help="Skip tool docs (ignored, kept for compat)")
    p.add_argument("--format", choices=["agent", "dashboard"], default="agent",
                   help="Output format: agent (with follow-on commands) or dashboard (human-friendly)")
    p.set_defaults(func=lambda args: print(_cmd_primer(args)))

    # bead (create with provenance)
    p = sub.add_parser("bead", help="Create a bead with provenance link to source conversation")
    p.add_argument("title", help="Bead title")
    p.add_argument("-p", "--priority", type=int, default=1, help="Priority 0-3 (default: 1)")
    p.add_argument("-d", "--desc", help="Description")
    p.add_argument("-t", "--type", default="task", help="Type: task, epic, bug (default: task)")
    p.add_argument("--source", help="Source ID to link as conceived_at")
    p.add_argument("--turns", help="Turn range in source (e.g. 286 or 338-344)")
    p.add_argument("--note", "-n", help="Context note for the provenance link")
    p.set_defaults(func=cmd_bead)

    # link
    p = sub.add_parser(
        "link",
        help="Share-links (publish/revoke/list) or create edge between two graph nodes",
        epilog="Share-links (operator-approved, spec graph://a17c8657-939):\n"
               "  graph link publish <target-id> --type present|design|note|file [--ttl 7d] [--label text]\n"
               "  graph link publish <mission-id> --type mission --participant <participant_id> [--ttl 7d]\n"
               "  graph link publish <invite-event-id> --type org:join --invite-token-fd <fd>\n"
               "  graph link revoke <token>\n"
               "  graph link list\n"
               "Edges: graph link <bead|src_id> <src_id> [--relation ...] [--turns N]",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("args_pos", nargs="*", metavar="ARGS",
                   help="publish|revoke|list …, or <from> <to> for an edge")
    p.add_argument("--relation", "-r", default="informed_by",
                   help="Edge relation: informed_by, implemented_by, conceived_at, discussed_at (default: informed_by)")
    p.add_argument("--turns", "-t", help="Edge turn range (e.g. 286 or 338-344)")
    p.add_argument("--note", "-n", help="Context note for this edge")
    p.add_argument("--type", dest="target_type",
                   choices=["present", "design", "note", "file", "mission", "org:join"],
                   help="publish: what kind of artifact the target id names")
    p.add_argument("--ttl", help="publish: link lifetime (e.g. 3600, 24h, 7d); default no expiry")
    p.add_argument("--label", help="publish: human label carried on the grant")
    p.add_argument(
        "--participant",
        help="publish --type mission (required): participant_id of an already-minted "
             "Mission Control visitor (graph mission visitor-token) this personalized "
             "link is bound to",
    )
    p.add_argument(
        "--invite-token-fd",
        type=int,
        help=(
            "org:join publish: fd containing the invitation bearer "
            "(or set AUTONOMY_INVITE_TOKEN)"
        ),
    )
    p.add_argument("--org", help="Org slug")
    p.set_defaults(func=cmd_link_router)

    # follow — publish (org side) + add/list/status/remove (follower side)
    p = sub.add_parser(
        "follow",
        help="Follow another organization (not switched on in this version)",
        epilog="Following another organization isn't switched on in this version. It comes with\n"
               "a later update. Until then publish and add end at once.\n\n"
               "Follower side (design of record graph://5f2f5a49-00d §10.4):\n"
               "  graph follow add <url> --for <org>   follow an org from its link\n"
               "  graph follow for <slug> --for <org>  change who sees it\n"
               "    --for                         one of your organizations, personal,\n"
               "                                  or all; repeat it for several\n"
               "  graph follow list               orgs this node follows\n"
               "  graph follow status             last pull, rows, projection\n"
               "  graph follow remove <slug>      stop following (drops mirror)\n"
               "    --keep-mirror                 keep the read-only mirror\n"
               "Org side (operator-approved, §10.1):\n"
               "  graph follow publish [--org slug] [--label text]\n"
               "A membership-free public link a node pulls the org's public surface\n"
               "from; never expires unless revoked (revoke with `graph link revoke`).",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("args_pos", nargs="*", metavar="ARGS",
                   help="publish | add <url> | for <slug> | list | status | remove <slug>")
    p.add_argument("--label", help="publish: human label carried on the grant")
    p.add_argument("--as", dest="as_slug", metavar="SLUG",
                   help="add: local slug for the mirror (data/orgs/<slug>.db) "
                        "when the link envelope names no org slug")
    p.add_argument("--for", dest="for_orgs", action="append", metavar="ORG",
                   help="add, for: an organization whose sessions see it "
                        "(repeatable), 'personal', or 'all'")
    p.add_argument("--keep-mirror", dest="keep_mirror", action="store_true",
                   help="remove: keep the read-only mirror, only stop pulling")
    p.add_argument("--org", help="Org slug")
    p.set_defaults(func=cmd_follow_router)

    # attention
    p = sub.add_parser("attention", help="What the operator said, in their words: whole, each once",
                       description="What the operator said, wherever they said it. Times are UTC. "
                                   "graph attention show ID gives one message and what stands around it.")
    p.add_argument("what", nargs="*", metavar="show ID", help="One message, whole, with its context")
    p.add_argument("--since", "--from", dest="since", help="From then on: 6h, 2d, 2026-12-25 or 2026-12-25T02:14")
    p.add_argument("--to", help="Before then; the same forms")
    p.add_argument("--last", type=int, help="Only the newest N (50 when no time is given)")
    p.add_argument("--session", help="Only what they said to this session: its name, name@computer or source id")
    p.add_argument("--where", choices=("card", "page", "auto", "session", "terminal"),
                   help="Only what they said there: on a card, elsewhere on the front page, to Auto, in a session, in a host terminal")
    p.add_argument("--search", "-s", help="Only messages with all of these words")
    p.add_argument("--or", dest="any_word", action="store_true", help="With --search: any of the words")
    p.add_argument("--short", action="store_true", help="One line each, cut")
    p.add_argument("--all", action="store_true", help="Also what was left out as not theirs, and why")
    p.add_argument("--turns", type=int, help="With show: this many turns on each side (5)")
    p.add_argument("--tokens", type=int, help="With show: as many whole turns as fit in this many tokens, the message included")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_attention)

    # note (handles both create and update)
    p_note = sub.add_parser("note", help="Create or update trail marker notes",
                            epilog="Create: graph note \"text\" --tags pitfall\n"
                                   "Update: graph note update <src_id> -c - < revised.txt\n"
                                   "  The update form reads new content from -c - (stdin) or positional text.\n"
                                   "  Use --integrate <comment_id> to mark comments as rolled in.\n"
                                   "Withdraw: graph note withdraw <src_id> — hide from search/listings (record + links survive)\n\n"
                                   + _NOTE_SHOWS,
                            formatter_class=argparse.RawDescriptionHelpFormatter)
    p_note.add_argument("text", nargs="*", help="Note text (or 'update <src_id>' to update an existing note)")
    p_note.add_argument("-c", dest="content_stdin", nargs="?", const="-", default=None, help="Read content from stdin")
    p_note.add_argument("--tags", "-t", help="Comma-separated tags")
    p_note.add_argument("--author", help="Who wrote this (default: current session's tmux name, e.g. auto-0322-153000)")
    p_note.add_argument("--force", action="store_true", help="Bypass the single-line length check and the near-duplicate guard (create even when the body closely matches a recent note)")
    p_note.add_argument("--integrate", dest="integrate_ids", action="append", default=[], help="Comment ID to mark as integrated (repeatable)")
    p_note.add_argument("--org", default=None, help="Organization to write the note in, or that the updated note lives in (a host caller names it; a session's org comes from its token)")
    p_note.add_argument("--attach", action="append", default=[], help="Attach file to note (repeatable). Use {1}, {2} in text for inline placement. For images use markdown syntax: ![alt]({1}). Body-only updates reuse the note's existing numbered slots. Unplaced attachments appear as downloads")
    p_note.add_argument("--gallery", metavar="FOLDER", help="Attach the pictures of a folder and add them as a gallery, captioned by file name")
    p_note.add_argument("--html", help="HTML file for rich-content note (creates version-paired attachment)")
    p_note.add_argument("--title", dest="title",
                        help="Set the note's title directly (first-class metadata, never derived from body). On create: preferred over body-derive. On update: required to change the title — body edits do not touch the title column.")
    p_note.add_argument("--short-description", dest="short_description",
                        help="One or two sentences explaining the note's purpose (used in card previews / hover tooltips / search summaries)")
    p_note.add_argument("--keywords", dest="keywords",
                        help="Comma-separated synonym/alias list for search (indexed by sources_fts; e.g. 'worktree,worktrees,branch checkout')")
    p_note.set_defaults(func=cmd_note_router)

    # notes (list notes with optional recency/session/org filter)
    p_notes = sub.add_parser("notes", help="List notes")
    p_notes.add_argument("--since", help="Lower bound: duration ago (1h, 30m, 2d, 1w) or ISO8601")
    p_notes.add_argument("--until", help="Upper bound: duration ago (1h, 30m, 2d, 1w) or ISO8601 — pairs with --since for a range")
    p_notes.add_argument("--session", help="Filter to notes created by a specific tmux session (e.g. auto-0322-153000)")
    p_notes.add_argument("--tags", help="Filter by tag (comma-separated)")
    p_notes.add_argument("--limit", type=int, default=20, help="Max results (default: 20)")
    p_notes.add_argument("--short", action="store_true", help="One-line compact output")
    p_notes.add_argument("--headline", action="store_true", help="Digest table: id, time, tags, title, author")
    p_notes.add_argument("--state", help="Filter by publication_state (comma-separated: raw,curated,published,canonical)")
    p_notes.add_argument("--include", choices=["raw"], help="Include additional state categories (use 'raw' to surface raw notes from other sessions)")
    p_notes.add_argument(
        "--only-org",
        dest="only_org",
        metavar="SLUG",
        help="Restrict to a single org (own slug or a peer). Skips cross-org RRF merge.",
    )
    p_notes.add_argument(
        "--org",
        dest="org_mode",
        metavar="SLUG",
        help="Peer scope: 'all' includes every known org (admin); any other slug is an alias for --only-org.",
    )
    p_notes.set_defaults(func=cmd_notes)

    # journal
    p_journal = sub.add_parser("journal", help="Attention journal — structured timeline entries")
    p_journal.add_argument("--since", help="Duration filter (e.g. 24h, 7d)")
    p_journal.add_argument("--limit", type=int, default=20, help="Max entries (default: 20)")
    p_journal.add_argument("--normal", action="store_true", help="Show normal zoom level")
    p_journal.add_argument("--expanded", action="store_true", help="Show expanded zoom level")
    p_journal.set_defaults(func=cmd_journal)
    journal_sub = p_journal.add_subparsers(dest="journal_cmd")

    p_jwrite = journal_sub.add_parser(
        "write",
        help="Write a journal entry — flag form (preferred) or JSON stdin (-c -)",
        description=(
            "Write a structured journal entry.\n\n"
            "Flag form (preferred — zero-friction for sessions):\n"
            "  graph journal write \"headline\" --since 2h \\\n"
            "      --normal /tmp/n.md [--expanded /tmp/e.md]\n"
            "  graph journal write \"headline\" --normal-stdin --since 30m < n.md\n"
            "  graph journal write \"headline\" --start 2026-05-03T04:00:00Z \\\n"
            "      --end now --type attention --link auto-xxx:fixed_by\n\n"
            "Required: <compact> + at least one of (--normal, --normal-stdin).\n"
            "Defaults to --since 1h when neither --start nor --since is given.\n\n"
            "Programmatic escape hatch (back-compat):\n"
            "  graph journal write -c -   # JSON payload from stdin\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p_jwrite.add_argument(
        "compact", nargs="?",
        help="One-line headline for the entry (positional)",
    )
    p_jwrite.add_argument("--normal", help="Path to file with normal-zoom text")
    p_jwrite.add_argument(
        "--normal-stdin", dest="normal_stdin", action="store_true",
        help="Read normal-zoom text from stdin",
    )
    p_jwrite.add_argument("--expanded", help="Path to file with expanded-zoom text")
    p_jwrite.add_argument(
        "--expanded-stdin", dest="expanded_stdin", action="store_true",
        help="Read expanded-zoom text from stdin",
    )
    p_jwrite.add_argument(
        "--start",
        help="Start timestamp (ISO8601, 'now', or duration like '2h')",
    )
    p_jwrite.add_argument(
        "--end", default=None,
        help="End timestamp (ISO8601, 'now', or duration). Default: now",
    )
    p_jwrite.add_argument(
        "--since",
        help="Shortcut: start = now - duration; end = now (e.g. 2h, 30m)",
    )
    p_jwrite.add_argument(
        "--type", dest="entry_type", default=None,
        help="Entry type (default: attention)",
    )
    p_jwrite.add_argument(
        "--link", action="append", default=[],
        help="Add edge: <bead-or-src>:<relation>[:<turn>] (repeatable)",
    )
    p_jwrite.add_argument(
        "-c", "--content", default=None,
        help="Programmatic escape hatch: JSON content (- for stdin)",
    )
    p_jwrite.set_defaults(func=cmd_journal)

    p_jlist = journal_sub.add_parser("list", help="List recent journal entries")
    p_jlist.add_argument("--since", help="Duration filter (e.g. 24h, 7d)")
    p_jlist.add_argument("--limit", type=int, default=20, help="Max entries (default: 20)")
    p_jlist.add_argument("--normal", action="store_true", help="Show normal zoom level")
    p_jlist.add_argument("--expanded", action="store_true", help="Show expanded zoom level")
    p_jlist.set_defaults(func=cmd_journal)

    # comment (handles both add and integrate)
    p_comment = sub.add_parser("comment", help="Add or manage comments on notes")
    p_comment.add_argument("args", nargs="*", help="<source_id> <text...> or 'integrate <comment_id>'")
    p_comment.add_argument("-c", dest="content_stdin", nargs="?", const="-", default=None, help="Read content from stdin")
    p_comment.add_argument("--actor", default=os.environ.get("BD_ACTOR", "user"), help="Who is commenting")
    p_comment.add_argument("--org", default=None, help="Organization the note lives in (a host caller names it; a session's org comes from its token)")
    p_comment.set_defaults(func=cmd_comment_router)

    # agent-runs
    p = sub.add_parser("agent-runs", help="Discover and ingest subagent traces")
    p.add_argument("--session", help="Filter to traces from a specific session ID")
    p.add_argument("--list", dest="list_only", action="store_true", help="List traces without ingesting")
    p.add_argument("--force", action="store_true", help="Re-ingest existing traces")
    p.set_defaults(func=cmd_agent_runs)

    # playbooks
    p = sub.add_parser("playbooks", help="Show playbook catalog and status")
    p.add_argument("--priority", choices=["P0", "P1", "P2", "P3"], help="Filter by priority")
    p.add_argument("--audience", help="Filter by audience (agent, architect, operator, developer, researcher)")
    p.add_argument("--missing", action="store_true", help="Show only missing playbooks")
    p.set_defaults(func=cmd_playbooks)

    # wait
    p = sub.add_parser("wait", help="Block until a dispatched bead completes")
    p.add_argument("bead_id", help="Bead ID (e.g. auto-mys.2.1)")
    p.add_argument("--timeout", type=int, default=600, help="Max wait seconds (default: 600)")
    p.set_defaults(func=cmd_wait)

    p = sub.add_parser("ui-design", help="Create/watch, list, or pull a Design Studio design")
    p.add_argument("title", nargs="?", help="Design title (create/watch mode)")
    p.add_argument("dir", nargs="?", help="Directory of .html variant files (create/watch; destination for --pull)")
    p.add_argument(
        "--list", nargs="?", const="", metavar="QUERY", default=None,
        help="List the design library (optional QUERY filters by title) instead of publishing",
    )
    p.add_argument(
        "--pull", metavar="DESIGN_ID", default=None,
        help="Pull an existing design's variants + fixture into <dir> to revise, instead of publishing",
    )
    p.add_argument("--design", help="Existing design ID to append to")
    p.add_argument("--description", help="Subtitle/summary stored on each design revision")
    p.add_argument("--fixture", help="Path to fixture JSON file")
    ui_api_default = (
        os.environ.get("GRAPH_API")
        or ("https://host.docker.internal:8080" if _in_container()
            else "https://localhost:8080")
    )
    p.add_argument(
        "--api", default=ui_api_default,
        help="Dashboard API base URL (default: GRAPH_API, then a container-aware local URL)",
    )
    p.add_argument(
        "--once", "--no-watch", dest="once", action="store_true",
        help="Publish once and exit instead of watching for file changes",
    )
    p.add_argument("--present", action="store_true",
                   help="Also activate the design in the Present app (register it in the /present "
                        "deck library). Use for presentations/boards meant to be shown; omit for "
                        "design-review mockups, which stay in the Design Studio.")
    p.add_argument(
        "--force", action="store_true",
        help="Allow an intentional new design (and Present deck) whose title exactly matches an existing one",
    )
    p.set_defaults(func=cmd_ui_design)

    # Legacy alias for backwards compat
    p_alias = sub.add_parser("ui-exp", help="(deprecated, use ui-design)")
    p_alias.add_argument("title", help="Design title")
    p_alias.add_argument("dir", help="Directory of .html variant files")
    p_alias.add_argument("--series", dest="design", help="Existing design ID to append to")
    p_alias.add_argument("--description", help="Subtitle/summary stored on each design revision")
    p_alias.add_argument("--fixture", help="Path to fixture JSON file")
    p_alias.add_argument(
        "--api", default=ui_api_default,
        help="Dashboard API base URL (default: GRAPH_API, then a container-aware local URL)",
    )
    p_alias.add_argument(
        "--once", "--no-watch", dest="once", action="store_true",
        help="Publish once and exit instead of watching for file changes",
    )
    p_alias.add_argument("--present", action="store_true",
                         help="Also activate the design in the Present app (deck library at /present).")
    p_alias.add_argument(
        "--force", action="store_true",
        help="Allow an intentional new design (and Present deck) whose title exactly matches an existing one",
    )
    p_alias.set_defaults(func=cmd_ui_design)

    # dispatch
    p_dispatch = sub.add_parser("dispatch", help="Show dispatch state (running/queued/history)")
    p_dispatch.add_argument("--json", action="store_true", help="Output as JSON")
    p_dispatch.set_defaults(func=cmd_dispatch_default)
    dispatch_sub = p_dispatch.add_subparsers(dest="dispatch_subcmd")

    p_runs = dispatch_sub.add_parser("runs", help="Recent run history")
    p_runs.add_argument("--running", action="store_true", help="Only active runs")
    p_runs.add_argument("--failed", action="store_true", help="Only failures")
    p_runs.add_argument("--completed", action="store_true", help="Only completed (DONE) runs")
    p_runs.add_argument("--primer", action="store_true", help="Rich per-run output with scores, merge state, etc.")
    p_runs.add_argument("--limit", type=int, default=20, help="Max results (default 20)")
    p_runs.add_argument("--json", action="store_true", help="Output as JSON")
    p_runs.set_defaults(func=cmd_dispatch_runs)

    p_dstatus = dispatch_sub.add_parser("status", help="Compact one-liner summary, or detail for a bead")
    p_dstatus.add_argument("bead_id", nargs="?", help="Bead ID for detailed view")
    p_dstatus.add_argument("--json", action="store_true", help="Output as JSON")
    p_dstatus.set_defaults(func=cmd_dispatch_status)

    p_approve = dispatch_sub.add_parser(
        "approve",
        help="Approve bead(s) for dispatch",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Set readiness=approved on one or more beads, releasing "
                    "them for the dispatcher to pick up.",
        epilog=(
            "Harness and model are selected per bead via labels — no flag here:\n"
            "\n"
            "  Harness  A bead label matching a workspace's dispatch_labels\n"
            "           routes the bead to that workspace; the workspace's\n"
            "           harness (claude | codex) is used. Unmatched beads run\n"
            "           the rig default (claude).\n"
            "\n"
            "  Model    Precedence is label > workspace > built-in default.\n"
            "           Add a 'model:<name>' label (opus | sonnet | haiku) to\n"
            "           override the model for one bead. With no such label the\n"
            "           bead inherits its workspace's model, or the built-in\n"
            "           default when the workspace declares none. An unknown\n"
            "           model: value FAILS the dispatch (naming the label)\n"
            "           rather than silently running the default.\n"
        ),
    )
    p_approve.add_argument("bead_ids", nargs="+", help="One or more bead IDs")
    p_approve.set_defaults(func=cmd_dispatch_approve)

    p_watch = dispatch_sub.add_parser("watch", help="Block until next dispatch completes")
    p_watch.add_argument("--timeout", type=int, default=600, help="Timeout in seconds (default: 600)")
    p_watch.set_defaults(func=cmd_dispatch_watch)

    p_dnag = dispatch_sub.add_parser("nag", help="Enable dispatch completion nag for current session")
    p_dnag.add_argument("--disable", action="store_true", help="Disable instead of enable")
    p_dnag.set_defaults(func=cmd_dispatch_nag)

    p_reset = dispatch_sub.add_parser("reset", help="Reset circuit breaker for a bead")
    p_reset.add_argument("bead_id", help="Bead ID to reset")
    p_reset.set_defaults(func=cmd_dispatch_reset)

    p_cancel = dispatch_sub.add_parser(
        "cancel",
        help="Cancel a running dispatch — kill its container, record CANCELLED (no reopen)",
    )
    p_cancel.add_argument("bead_or_run", help="Bead ID or run ID to cancel")
    p_cancel.set_defaults(func=cmd_dispatch_cancel)

    p_stats = dispatch_sub.add_parser("stats", help="Aggregate statistics and trends")
    p_stats.add_argument("--trend", action="store_true", help="Show weekly trend")
    p_stats.add_argument("--by-image", action="store_true", help="Break down by container image")
    p_stats.add_argument("--since", help="Duration filter, e.g. 7d, 30d")
    p_stats.add_argument("--json", action="store_true", help="JSON output")
    p_stats.set_defaults(func=cmd_dispatch_stats)

    # runner — offer this machine to an organization's members (auto-a51qv)
    p_runner = sub.add_parser("runner", help="Offer this machine to an organization as a session runner")
    runner_sub = p_runner.add_subparsers(dest="runner_subcmd", required=True)
    p_runner_offer = runner_sub.add_parser("offer", help="Offer this machine to <org>",
                                           description=RUNNER_OFFER_NOTICE
                                           + " To take it back: graph runner withdraw <org>.")
    p_runner_offer.add_argument("org", help="Organization slug")
    p_runner_offer.add_argument("--capacity", type=int, help="Concurrent member sessions")
    p_runner_offer.add_argument("--yes", action="store_true", help="Offer it without being asked")
    p_runner_offer.set_defaults(func=cmd_runner)
    for name, help_text in (("withdraw", "Withdraw this machine's offer from <org>"),
                            ("list", "List <org>'s runners and whether each is live")):
        p_runner_cmd = runner_sub.add_parser(name, help=help_text)
        p_runner_cmd.add_argument("org", help="Organization slug")
        p_runner_cmd.set_defaults(func=cmd_runner)

    # use — how often each kind of unattended work starts, and stopping one (auto-mxvol)
    from .use_cmd import register as _register_use
    _register_use(sub)

    # folder — a session's lease and commit on an org-shared folder
    from .folder_cmd import register as _register_folder
    _register_folder(sub)

    # worktree — inspect and integrate the current session worktree
    p_job = sub.add_parser("job", help="Run a signed job definition (a workspace's command)")
    job_sub = p_job.add_subparsers(dest="job_subcmd", required=True)
    p_job_run = job_sub.add_parser(
        "run", help="Run job <workspace>:<name> now, as the operator (cron runs this)")
    p_job_run.add_argument("definition", help="The job definition's key, <workspace>:<name>")
    p_job_run.add_argument("--org", required=True, help="The organization whose job it is")
    p_job_run.set_defaults(func=cmd_job_run)

    p_wt = sub.add_parser("worktree", help="Inspect, synchronize, and merge session worktrees")
    p_wt.add_argument("--worktrees-dir", help="Override data/worktrees/ path (debugging)")
    p_wt.set_defaults(func=cmd_worktree_default)
    wt_sub = p_wt.add_subparsers(dest="worktree_subcmd")

    p_wt_list = wt_sub.add_parser("list", help="List session worktree directories")
    p_wt_list.add_argument("--worktrees-dir", help="Override data/worktrees/ path")
    p_wt_list.set_defaults(func=cmd_worktree_list)

    for command, handler, help_text in (
        ("status", cmd_worktree_status, "Show sync and merge readiness"),
        ("sync", cmd_worktree_sync, "Synchronize the base and safely rebase"),
        ("merge", cmd_worktree_merge, "Synchronize, safely rebase, and merge"),
    ):
        p_wt_action = wt_sub.add_parser(command, help=help_text)
        p_wt_action.add_argument(
            "path",
            nargs="?",
            default=".",
            help="Path inside the worktree (default: current directory)",
        )
        p_wt_action.set_defaults(func=handler)

    p_wt_kept = wt_sub.add_parser(
        "kept", help="OPERATOR ONLY: list or get back what was kept of removed worktrees")
    p_wt_kept.add_argument("session", nargs="?", help="Only this session's")
    p_wt_kept.add_argument("--unpack", metavar="NEW-FOLDER",
                           help="Write that session's files and commits into this folder, which must not exist")
    p_wt_kept.set_defaults(func=cmd_worktree_kept)

    p_wt_prune = wt_sub.add_parser(
        "host-prune",
        help="HOST ONLY: remove worktrees for sessions that are no longer live",
    )
    p_wt_prune.add_argument(
        "--session",
        help="Clean only this ended session (live sessions are always refused)",
    )
    p_wt_prune.add_argument(
        "--force", action="store_true",
        help="Also remove worktrees with uncommitted changes or local commits",
    )
    p_wt_prune.add_argument(
        "--force-all", action="store_true",
        help="Prune without consulting dashboard.db (use only when it is known-stale)",
    )
    p_wt_prune.add_argument("--worktrees-dir", help="Override data/worktrees/ path")
    p_wt_prune.set_defaults(func=cmd_worktree_host_prune)

    # attach
    p = sub.add_parser("attach", help="Attach a file to the graph with hash-based dedup")
    p.add_argument("file_path", help="Path to file to attach")
    p.add_argument("--source", help="Source ID to link as provenance")
    p.add_argument("--turn", type=int, help="Turn number in source conversation")
    p.add_argument("--alt", help="Alt-text description for the attachment")
    p.add_argument("--alt-file", help="Read alt-text from file")
    p.set_defaults(func=cmd_attach)

    # attachment (show metadata or download bytes)
    p = sub.add_parser(
        "attachment",
        help="Show metadata or download an attachment",
        description=(
            "Show metadata with 'graph attachment <id>', or download bytes "
            "with 'graph attachment download <id>'. Prefixes are accepted; "
            "downloads refuse ambiguous prefixes."
        ),
    )
    p.add_argument("id_or_action", metavar="ID|download")
    p.add_argument("attachment_id", nargs="?", help="Attachment ID or prefix")
    p.add_argument(
        "-o", "--output",
        help="Download destination (default: stored filename)",
    )
    p.add_argument(
        "--force", action="store_true",
        help="Overwrite an existing destination",
    )
    p.set_defaults(func=cmd_attachment_router)

    # attachments (list)
    p = sub.add_parser("attachments", help="List attachments")
    p.add_argument("source_id", nargs="?", help="Filter by source ID")
    p.add_argument("--limit", type=int, default=50, help="Max results (default 50)")
    p.set_defaults(func=cmd_attachments)

    # tag — subcommands: add, remove, merge
    p_tag = sub.add_parser("tag", help="Manage tags on sources")
    p_tag.set_defaults(func=cmd_tag_help)
    tag_sub = p_tag.add_subparsers(dest="tag_subcmd")

    p_tag_add = tag_sub.add_parser("add", help="Add tag(s) to source(s)")
    p_tag_add.add_argument("tags", help="Comma-separated tags")
    p_tag_add.add_argument("source_ids", nargs="+", help="Source IDs")
    p_tag_add.set_defaults(func=cmd_tag_add)

    p_tag_remove = tag_sub.add_parser("remove", help="Remove tag(s) from source(s)")
    p_tag_remove.add_argument("tags", help="Comma-separated tags")
    p_tag_remove.add_argument("source_ids", nargs="+", help="Source IDs")
    p_tag_remove.set_defaults(func=cmd_tag_remove)

    p_merge = tag_sub.add_parser("merge", help="Merge one tag into another")
    p_merge.add_argument("--from", dest="from_tag", required=True)
    p_merge.add_argument("--to", dest="to_tag", required=True)
    p_merge.add_argument("--reason", default="")
    p_merge.add_argument("--force", action="store_true")
    p_merge.set_defaults(func=cmd_tag_merge)

    # untag — remove tags from sources
    p_untag = sub.add_parser("untag", help="Remove tag(s) from source(s)")
    p_untag.add_argument("tags", help="Comma-separated tags")
    p_untag.add_argument("source_ids", nargs="+", help="Source IDs")
    p_untag.set_defaults(func=cmd_tag_remove)

    # collab
    p_collab = sub.add_parser("collab", help="Discover collaborative reference notes")
    p_collab.add_argument("--limit", type=int, default=50)
    p_collab.set_defaults(func=cmd_collab_list)
    collab_sub = p_collab.add_subparsers(dest="collab_subcmd")
    p_collab_tag = collab_sub.add_parser("tag", help="Add collab tag to an existing note")
    p_collab_tag.add_argument("source_id", help="Source ID or prefix")
    p_collab_tag.set_defaults(func=cmd_collab_tag)

    p_collab_topics = collab_sub.add_parser("topics", help="List tags with descriptions and note counts")
    p_collab_topics.add_argument("--limit", type=int, default=100)
    p_collab_topics.set_defaults(func=cmd_collab_topics)

    p_collab_desc = collab_sub.add_parser("tag-describe", help="Set tag description")
    p_collab_desc.add_argument("tag_name", help="Tag name")
    p_collab_desc.add_argument("description", nargs="?", default="-", help="Description text (use - for stdin)")
    p_collab_desc.set_defaults(func=cmd_collab_tag_describe)

    # thought — capture a raw idea
    p = sub.add_parser("thought", help="Capture a raw thought/idea")
    p.add_argument("text", nargs="*", help="Thought text")
    p.add_argument("-c", "--content-stdin", nargs="?", const="-", help="Read from stdin")
    p.add_argument("--source", help="Source ID (provenance)")
    p.add_argument("--turn", type=int, help="Turn number (provenance)")
    p.add_argument("--thread", help="Thread ID to assign to")
    p.set_defaults(func=cmd_thought)

    # thoughts — list captures
    p = sub.add_parser("thoughts", help="List thought captures")
    p.add_argument("--thread", help="Filter by thread ID")
    p.add_argument("--since", help="Duration filter, e.g. 1h, 2d")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_thoughts)

    # thread — subcommands: create, park, done, active, assign, list
    # `graph thread` with no args → list (default).
    p_thread = sub.add_parser("thread", help="Create or manage thought threads")
    p_thread.add_argument("--all", action="store_true", help="Include parked/done")
    p_thread.add_argument("--status", help="Filter by status")
    p_thread.add_argument("--limit", type=int, default=20)
    p_thread.set_defaults(func=cmd_threads)
    thread_sub = p_thread.add_subparsers(dest="thread_subcmd")

    p_th_create = thread_sub.add_parser("create", help="Create a new thread")
    p_th_create.add_argument("title", nargs="+", help="Thread title")
    p_th_create.add_argument("-p", "--priority", type=int, default=1, help="Priority 0-3")
    p_th_create.set_defaults(func=cmd_thread_create_sub)

    p_th_park = thread_sub.add_parser("park", help="Park a thread")
    p_th_park.add_argument("thread_id", help="Thread ID or prefix")
    p_th_park.set_defaults(func=lambda args: cmd_thread_action(args, "park", args.thread_id))

    p_th_done = thread_sub.add_parser("done", help="Mark thread as done")
    p_th_done.add_argument("thread_id", help="Thread ID or prefix")
    p_th_done.set_defaults(func=lambda args: cmd_thread_action(args, "done", args.thread_id))

    p_th_active = thread_sub.add_parser("active", help="Reactivate a parked thread")
    p_th_active.add_argument("thread_id", help="Thread ID or prefix")
    p_th_active.set_defaults(func=lambda args: cmd_thread_action(args, "active", args.thread_id))

    p_th_assign = thread_sub.add_parser("assign", help="Assign a capture to a thread")
    p_th_assign.add_argument("capture_id", help="Capture ID to assign")
    p_th_assign.add_argument("thread_id", help="Target thread ID")
    p_th_assign.set_defaults(func=lambda args: cmd_thread_action(args, "assign", args.capture_id, args.thread_id))

    p_th_list = thread_sub.add_parser("list", help="List threads (default)")
    p_th_list.add_argument("--all", action="store_true", help="Include parked/done")
    p_th_list.add_argument("--status", help="Filter by status")
    p_th_list.add_argument("--limit", type=int, default=20)
    p_th_list.set_defaults(func=cmd_threads)

    # threads — list threads
    p = sub.add_parser("threads", help="List threads")
    p.add_argument("--all", action="store_true", help="Include parked/done")
    p.add_argument("--status", help="Filter by status")
    p.add_argument("--limit", type=int, default=20)
    p.set_defaults(func=cmd_threads)

    # crosstalk — subcommands: send, broadcast, log
    p_ct = sub.add_parser("crosstalk", help="CrossTalk messaging between sessions")
    p_ct.add_argument("--session", help="Filter by sender or target session")
    p_ct.add_argument("--group", help="A session group's channel (messages sent to group:<slug>)")
    p_ct.add_argument("--since", help="Duration filter, e.g. 1h, 30m, 2d")
    p_ct.add_argument("--limit", type=int, default=30, help="Max messages (default: 30)")
    p_ct.set_defaults(func=cmd_crosstalk)
    ct_sub = p_ct.add_subparsers(dest="ct_subcmd")

    p_ct_send = ct_sub.add_parser("send", help="Send message to a session")
    p_ct_send.add_argument("target", help="Target session name, or group:<slug> to reach a whole session group")
    p_ct_send.add_argument("message", nargs="*", help="Message text")
    p_ct_send.add_argument("-c", dest="content_stdin", nargs="?", const="-", default=None,
                           help="Read message from stdin")
    p_ct_send.set_defaults(func=cmd_crosstalk_send)

    p_ct_broadcast = ct_sub.add_parser("broadcast", help="Send message to all live sessions")
    p_ct_broadcast.add_argument("message", nargs="*", help="Message text")
    p_ct_broadcast.add_argument("-c", dest="content_stdin", nargs="?", const="-", default=None,
                                help="Read message from stdin")
    p_ct_broadcast.add_argument("--idle", default="1h",
                                help="Max idle time for recipients (default: 1h, max: 6h)")
    p_ct_broadcast.set_defaults(func=cmd_crosstalk_broadcast)

    p_ct_log = ct_sub.add_parser("log", help="View message log")
    p_ct_log.add_argument("--session", help="Filter by sender or target session")
    p_ct_log.add_argument("--group", help="A session group's channel (messages sent to group:<slug>)")
    p_ct_log.add_argument("--since", help="Duration filter, e.g. 1h, 30m, 2d")
    p_ct_log.add_argument("--limit", type=int, default=30, help="Max messages (default: 30)")
    p_ct_log.set_defaults(func=cmd_crosstalk)

    # turn-correction — overlay suggestions for the session viewer (auto-edec1.1)
    p_tc = sub.add_parser(
        "turn-correction",
        help="Suggest a session-viewer turn correction (overlay, not transcript edit)",
    )
    p_tc.set_defaults(func=lambda _a: p_tc.print_help())
    tc_sub = p_tc.add_subparsers(dest="tc_subcmd")

    p_tc_suggest = tc_sub.add_parser(
        "suggest",
        help="Emit a typed turn-correction suggestion (full replacement text)",
    )
    p_tc_suggest.add_argument(
        "corrected_text",
        nargs="?",
        default=None,
        help="Corrected text. Use --stdin for long payloads.",
    )
    p_tc_suggest.add_argument(
        "--mode", choices=_TURN_CORRECTION_MODES,
        help="Correction mode (off|conservative|balanced|aggressive)",
    )
    p_tc_suggest.add_argument("--reason", help="Optional human-readable reason")
    p_tc_suggest.add_argument(
        "--confidence", type=float,
        help="Optional confidence score in [0.0, 1.0]",
    )
    p_tc_suggest.add_argument(
        "--stdin", action="store_true",
        help="Read corrected text from stdin instead of argv",
    )
    p_tc_suggest.add_argument(
        "-c", "--content-stdin",
        nargs="?",
        const="-",
        default=None,
        help="Compatibility alias: use '-c -' to read corrected text from stdin",
    )
    # `--json` accepted as a silent no-op for back-compat with already-running
    # sessions whose frozen primers still pass it. Delivery is the authenticated
    # POST, never stdout, so this flag no longer selects an output contract —
    # it is hidden from help so new callers don't learn to repeat it.
    p_tc_suggest.add_argument(
        "--json", dest="json_output", action="store_true",
        help=argparse.SUPPRESS,
    )
    p_tc_suggest.set_defaults(func=cmd_turn_correction_suggest)

    # mission — structured Mission Control driving (tools/graph/mission_cmd.py)
    from .mission_cmd import register as _register_mission
    _register_mission(sub)

    # Plugin-declared commands: any enabled dashboard plugin with an
    # entrypoints.cli manifest spec mounts its tree here (plugin_cli.py).
    from .plugin_cli import register_plugin_commands
    register_plugin_commands(sub)

    # session-auth — one-stroke operator-approved dashboard UI session
    p_sauth = sub.add_parser(
        "session-auth",
        help="Mint an operator-approved dashboard UI session "
             "(approval → wait → redeem → cookie jar)",
    )
    p_sauth.add_argument(
        "--wait", type=int, default=600,
        help="Seconds to wait for the operator's decision (default 600)",
    )
    p_sauth.add_argument(
        "--jar", default=_SESSION_AUTH_DEFAULT_JAR,
        help=f"Netscape cookie jar to write (default {_SESSION_AUTH_DEFAULT_JAR})",
    )
    p_sauth.add_argument(
        "--browser", action="store_true",
        help="Also inject the cookie into the active agent-browser session",
    )
    p_sauth.set_defaults(func=cmd_session_auth)

    # share — copy a file to /workspace/output/.attachments/<ts>-<sha8>/ and
    # register the tile through the authenticated API.
    p_share = sub.add_parser(
        "share",
        help="Share a file (image/etc) into the session viewer as a tile",
    )
    p_share.add_argument("file", help="Path to the file to share")
    p_share.add_argument("--alt", help="Alt text / accessibility description")
    p_share.add_argument("--caption", help="Optional caption shown under the tile")
    p_share.set_defaults(func=cmd_share)

    # dropbox — machine-global screenshot ingress, read through the normal
    # authenticated session bearer (never the upload-only Shortcut token).
    from .dropbox_cmd import register as _register_dropbox
    _register_dropbox(sub, resolve_token=_resolve_crosstalk_token)

    # host-release — audited vault values released to host files (auto-f687z)
    from .host_release_cmd import register as _register_host_release
    _register_host_release(sub)

    # software publish — development builds to dev (auto-fz19l)
    from .software_cmd import register as _register_software
    _register_software(sub)

    # disclosure scan|check — before anything becomes public (auto-1gmsi)
    from .disclosure_cmd import register as _register_disclosure
    _register_disclosure(sub)

    # landing — hand finished code over, review it, hold it (auto-6l00j)
    from .landing_cmd import register as _register_landing
    _register_landing(sub)

    # set — Settings primitive (graph://0d3f750f-f9c)
    from . import set_cmd
    set_cmd.attach_set_subparser(sub)

    # vault — credential tiers, one verb layer (graph://83c92d72-0ed)
    from .vault_cmd import attach_vault_subparser
    attach_vault_subparser(sub)

    # org — org registry (graph://d970d946-f95)
    from .org_cmd import attach_org_subparser
    attach_org_subparser(sub)

    # capability — skilltext + primer projection from contract metadata
    from .capability_cmd import attach_capability_subparser
    attach_capability_subparser(sub)

    # commit — workflow policy describe/repair helpers
    from .commit_policy_cmd import attach_commit_subparser
    attach_commit_subparser(sub)

    # claude — Claude account credentials surface (graph://73c4e9ef-bbc)
    from .claude_cmd import attach_claude_subparser
    attach_claude_subparser(sub)

    # settings — inventory, validation and throughput for the substrate
    from .settings_diag_cmd import register as attach_settings_diag_subparser
    attach_settings_diag_subparser(sub)

    # harness — every account the platform can authenticate as, with usage,
    # reset times and what is running against each. Harness-agnostic: a new
    # provider appears here as soon as it writes harness-usage rows.
    from .harness_cmd import register as attach_harness_subparser
    attach_harness_subparser(sub)

    # credentials — Layer-0 outer-agent import of local Claude/Codex auth
    # into the substrate credential Settings (bead auto-5bq85)
    from .credential_import import attach_credentials_subparser
    attach_credentials_subparser(sub)

    # maintenance — substrate housekeeping verbs (cache GC, etc.)
    p_maint = sub.add_parser(
        "maintenance",
        help="Substrate maintenance verbs (cache GC, etc.)",
    )
    maint_sub = p_maint.add_subparsers(
        dest="maintenance_subcmd", required=True,
    )

    p_cache_gc = maint_sub.add_parser(
        "cache-gc",
        help="Sweep expired @cache(ttl=...) rows from per-org DBs",
    )
    p_cache_gc.add_argument(
        "--dry-run", action="store_true",
        help="Log per-row + summary but do not DELETE.",
    )
    p_cache_gc.add_argument(
        "--limit", type=int, default=1000,
        help="Max rows to sweep per DB per pass (default: 1000).",
    )
    p_cache_gc.add_argument(
        "--org", default=None,
        help="Restrict to one org slug. Default: every per-org DB.",
    )
    from .maintenance.cache_gc import cmd_cache_gc
    p_cache_gc.set_defaults(func=cmd_cache_gc)

    p_drop = maint_sub.add_parser(
        "drop-retired-tables",
        help="Drop the retired entities/entity_mentions tables and purge "
             "their fleet-sync catalog addresses (bounded batches; safe to "
             "interrupt; idempotent). Never runs on its own -- run it once "
             "per store after the 2026-09-08 retirement.",
    )
    p_drop.add_argument(
        "--org", default=None,
        help="Restrict to one store slug (personal, machine, or an org). "
             "Default: every store.",
    )
    p_drop.add_argument(
        "--batch", type=int, default=20_000,
        help="Catalog addresses deleted per committed batch (default: 20000).",
    )
    from .maintenance.drop_retired import cmd_drop_retired
    p_drop.set_defaults(func=cmd_drop_retired)

    args = parser.parse_args()

    # Flip the client dispatcher BEFORE any subcommand runs. ``--force-host``
    # is the disaster-recovery escape hatch: it bypasses the dashboard and
    # writes straight to SQLite, accepting that setting.changed events do
    # NOT fire (no handlers will react). See the settings-write contract.
    #
    # Only flip when the flag is explicitly passed so the test suite's
    # conftest pin (``_FORCE_HOST_DIRECT = True`` for host-mode tests) is
    # not silently reset to False on every ``cli.main()`` invocation.
    if getattr(args, "force_host", False):
        _client_mod._FORCE_HOST_DIRECT = True

    # Whoever runs this command reads as an agent does: what a followed
    # organization published comes labelled.
    from . import ops as _ops

    with _ops.agent_reading():
        if hasattr(args, "set_subcmd"):
            set_cmd.run(args)
            return
        try:
            args.func(args)
        except (GraphHttpError, PermissionError) as e:
            # Not allowed: the sentence says why. A file this process may not
            # open (errno) is a fault and keeps its traceback, as all else.
            if e.status not in (401, 403) if isinstance(e, GraphHttpError) else e.errno is not None:
                raise
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)


if __name__ == "__main__":
    main()
