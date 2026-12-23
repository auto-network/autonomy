"""Sessions DAO — dashboard.db backed + recent sessions from graph.db."""

from __future__ import annotations

import json as _json
import logging
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from tools.data_paths import resolve_store

from tools.dashboard.session_lifecycle_worker import derive_lifecycle_state
from tools.dashboard.dao.dashboard_db import get_live_sessions as _db_live_sessions
from tools.dashboard.dao.dashboard_db import find_live_session as _db_find_live
from tools.dashboard.dao.dashboard_db import get_sessions_overlay as _db_all_sessions
from tools.dashboard.dao.dashboard_db import get_session_status_rows as _db_session_status_rows
from tools.dashboard import launch_failures
from tools.dashboard import session_board_settings as _board_settings
from tools.dashboard.org_identity import resolve_session_org
from tools.graph.duration import parse_duration

logger = logging.getLogger(__name__)

# Dropdown values → seconds. `all` disables the filter. Keys match the
# `recent_sessions?since=` query param and the `graph sessions --status --since`
# CLI (auto-0r86); see design acb2829b-4fc0 revision b39626f2.
_SINCE_WINDOWS = {"6h": "6h", "1d": "1d", "1w": "1w"}
_VALID_RECENT_SORTS = {"lastActivity", "created", "turns", "ctx", "duration"}

# Session-type → group mapping. The DAO emits 'interactive', 'dispatch',
# or 'librarian' from _derive_session_type, but extra values are routed
# defensively so legacy metadata doesn't fall on the floor.
#
# 'agent-run' and 'agentic' fold into the dispatch bucket so the /sessions
# Dispatch chip surfaces both bead-driven runs and dashboard-spawned
# agent-action runs. The default-fallback in _group_for_session_type is
# 'interactive', so any new agentic source type that lacks an explicit
# entry here would silently land in the interactive bucket — exactly the
# opposite of intent. Keep entries for both spellings.
_SESSION_TYPE_GROUPS: dict[str, str] = {
    "interactive": "interactive",
    "host": "interactive",
    "terminal": "interactive",
    "chatwith": "interactive",
    "session": "interactive",
    "dispatch": "dispatch",
    "librarian": "librarian",
    "agent-run": "dispatch",
    "agentic": "dispatch",
}

# Per-type quotas. When the UI's filter chip is "all", each group gets its
# own bucket so a busy dispatch/librarian queue can't starve interactive
# sessions out of the top-N. When a specific chip is selected the whole
# budget funnels into that one group.
_DEFAULT_TYPE_QUOTAS: dict[str, dict[str, int]] = {
    "all": {"interactive": 20, "dispatch": 10, "librarian": 10},
    "interactive": {"interactive": 50, "dispatch": 0, "librarian": 0},
    "dispatch": {"interactive": 0, "dispatch": 50, "librarian": 0},
    "librarian": {"interactive": 0, "dispatch": 0, "librarian": 50},
}


_unknown_session_types_warned: set[str] = set()


def _group_for_session_type(session_type: str | None) -> str:
    """Map a DAO session_type to one of the three quota groups.

    Unknown / missing values default to 'interactive' — the safest bucket,
    since human-attended sessions are the ones we most need to preserve.
    An unknown value is logged once per process: the silent default is how
    a new session_type lands in the wrong bucket (or, when the client's
    grouping disagreed, in no bucket at all — 2026-08-29 regression).
    """
    key = (session_type or "").strip()
    group = _SESSION_TYPE_GROUPS.get(key)
    if group is None:
        if key and key not in _unknown_session_types_warned:
            _unknown_session_types_warned.add(key)
            logger.warning(
                "recent-sessions: unknown session_type %r defaulted to the "
                "'interactive' group — add it to _SESSION_TYPE_GROUPS", key,
            )
        return "interactive"
    return group


# Public-spec alias used by tests and the bead description.
_session_group = _group_for_session_type


def _iso_to_epoch(ts: str | None) -> float:
    """Parse ISO 8601 timestamp to a unix epoch float; returns 0.0 on failure."""
    if not ts:
        return 0.0
    try:
        # Strip trailing Z or fractional seconds, support both forms
        normalized = ts.replace("Z", "+00:00")
        return datetime.fromisoformat(normalized).timestamp()
    except (ValueError, TypeError):
        return 0.0


_ACTIVE_SESSION_TYPES = {"container", "host", "terminal", "chatwith"}


def _claude_credentials_alias_map() -> dict[str, str]:
    """Return ``{account_id: alias}`` from the Claude accounts in the vault.

    Used to resolve the friendly alias for a session's stored
    ``harness_token`` (the account id). Best-effort — failures collapse to
    ``{}`` so the harness_token still surfaces as the bare id rather than
    crashing the active-sessions endpoint.
    """
    from tools.dashboard import perf_telemetry
    with perf_telemetry.section("dao.sessions._claude_credentials_alias_map", slow_log_s=1.0):
        try:
            from tools.graph import harness_credentials as hv
            return {
                acct.id: acct.get("alias")
                for acct in hv.list_accounts("claude")
                if acct.get("alias")
            }
        except Exception:
            return {}


def get_active_sessions(threshold: int = 600) -> list[dict]:
    """Return interactive sessions (container/host/terminal/chatwith).

    Dispatch and librarian sessions are first-class in the monitor registry
    (so their tail endpoints and SSE broadcasts work) but MUST NOT surface
    on the Active list (auto-ylj6r Phase 5). Filtering here keeps the UI
    clean while preserving monitor bookkeeping.
    """
    now = time.time()
    db_rows = _db_live_sessions()
    alias_map = _claude_credentials_alias_map()
    try:
        group_index = _board_settings.session_group_index()
    except Exception as exc:
        logger.warning("session group index unavailable: %s", exc)
        group_index = {}
    sessions = []
    for row in db_rows:
        stype = row.get("type", "")
        if stype not in _ACTIVE_SESSION_TYPES:
            continue
        age = now - (row.get("last_activity") or row["created_at"])
        harness_token = row.get("harness_token") or None
        entry = {
            "session_id": row.get("session_uuid") or row["tmux_name"],
            "project": row["project"],
            "size_bytes": 0,  # not tracked per-row cheaply; SSE has live data
            "age_seconds": round(age),
            "active": age < 60,
            "latest": row.get("last_message", ""),
            "last_input_at": row.get("last_input_at"),
            "type": row["type"],
            "tmux_session": row["tmux_name"],
            "session_uuid": row.get("session_uuid"),
            "bead_id": row.get("bead_id"),
            "activity_state": row.get("activity_state", "idle"),
            # auto-ngis4: harness + model are session identity (icon-rail note
            # graph://553c7437-036). harness is the running CLI shell;
            # model is the most-recent assistant turn's model id.
            "harness": row.get("harness") or "claude",
            "model": row.get("model") or None,
            # auto-08n3f: harness_token holds the Anthropic org UUID (substrate
            # key on dashboard.claude.credentials); harness_token_alias is the
            # operator-friendly name from the credentials row's payload, joined
            # in by _claude_credentials_alias_map. Null for codex sessions
            # and pre-cutover rows that may still hold raw alias strings.
            "harness_token": harness_token,
            "harness_token_alias": (
                alias_map.get(harness_token) if harness_token else None
            ),
        }
        # Session-group membership (Session Board columns, auto-q9y6e.2).
        membership = group_index.get(_board_settings.session_key(row["tmux_name"])) or {}
        entry["group_id"] = membership.get("group_id")
        entry["group_tab"] = membership.get("group_tab") or ""
        entry["group"] = membership.get("group")
        entry["org"] = resolve_session_org(entry)
        sessions.append(entry)
    sessions.sort(key=lambda s: s["age_seconds"])
    return sessions


def get_session_status_rows(since: str | None = None) -> list[dict]:
    """Return dashboard session-status rows for ``graph sessions --status``.

    Without ``since`` this mirrors the long-standing live-only behavior.
    With ``since`` it includes both live and dead rows whose most recent
    activity falls within the requested window.
    """
    cutoff = (time.time() - parse_duration(since)) if since is not None else None
    rows = _db_session_status_rows(live_only=(since is None), since_cutoff=cutoff)
    _repair_status_graph_source_ids(rows)
    return rows


def _repair_status_graph_source_ids(rows: list[dict]) -> None:
    """Overlay missing or non-resolving ``graph_source_id`` values in place.

    ``tmux_sessions.graph_source_id`` is a cached hint written when the JSONL
    is first linked to the graph. It can drift: a stale value may point at a
    deleted/old source row while the current session source is still resolvable
    via ``session_uuid`` or ``jsonl_path``. The status table is a coordination
    surface, so it should prefer a currently-resolving source id over a stale
    cached one.
    """
    if not rows:
        return

    from tools.graph.cross_org import all_store_slugs, open_peer_db

    slugs = all_store_slugs()
    if not slugs:
        return

    candidate_ids = sorted({
        str(row.get("graph_source_id") or "").strip()
        for row in rows
        if row.get("graph_source_id")
    })
    valid_ids: set[str] = set()

    if candidate_ids:
        placeholders = ",".join("?" * len(candidate_ids))
        sql = f"SELECT id FROM sources WHERE id IN ({placeholders})"
        for slug in slugs:
            db = open_peer_db(slug)
            if db is None:
                continue
            try:
                valid_ids.update(
                    r["id"] for r in db.conn.execute(sql, candidate_ids).fetchall()
                )
            except sqlite3.OperationalError:
                continue

    needs_resolve = [
        row for row in rows
        if not row.get("graph_source_id") or row.get("graph_source_id") not in valid_ids
    ]
    if not needs_resolve:
        return

    session_uuids = sorted({
        str(row.get("session_uuid") or "").strip()
        for row in needs_resolve
        if row.get("session_uuid")
    })
    jsonl_paths = sorted({
        str(row.get("jsonl_path") or "").strip()
        for row in needs_resolve
        if row.get("jsonl_path")
    })
    if not session_uuids and not jsonl_paths:
        return

    best_by_uuid: dict[str, tuple[float, str]] = {}
    best_by_path: dict[str, tuple[float, str]] = {}

    for slug in slugs:
        db = open_peer_db(slug)
        if db is None:
            continue

        where_parts: list[str] = []
        params: list[str] = []
        if session_uuids:
            placeholders = ",".join("?" * len(session_uuids))
            where_parts.append(
                f"json_extract(metadata, '$.session_uuid') IN ({placeholders})"
            )
            params.extend(session_uuids)
        if jsonl_paths:
            placeholders = ",".join("?" * len(jsonl_paths))
            where_parts.append(f"file_path IN ({placeholders})")
            params.extend(jsonl_paths)
        if not where_parts:
            continue

        sql = (
            "SELECT id, file_path, metadata, created_at, "
            "COALESCE(last_activity_at, created_at) AS activity_at "
            "FROM sources WHERE type IN ('session', 'agentic') AND ("
            + " OR ".join(where_parts)
            + ")"
        )
        try:
            matches = db.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            continue

        for match in matches:
            try:
                meta = _json.loads(match["metadata"] or "{}")
            except Exception:
                meta = {}
            score = _iso_to_epoch(match["activity_at"] or match["created_at"])
            source_id = match["id"]
            session_uuid = str(meta.get("session_uuid") or "").strip()
            file_path = str(match["file_path"] or "").strip()

            if session_uuid:
                prev = best_by_uuid.get(session_uuid)
                if prev is None or score > prev[0]:
                    best_by_uuid[session_uuid] = (score, source_id)
            if file_path:
                prev = best_by_path.get(file_path)
                if prev is None or score > prev[0]:
                    best_by_path[file_path] = (score, source_id)

    for row in needs_resolve:
        session_uuid = str(row.get("session_uuid") or "").strip()
        jsonl_path = str(row.get("jsonl_path") or "").strip()
        resolved = None
        if session_uuid and session_uuid in best_by_uuid:
            resolved = best_by_uuid[session_uuid][1]
        elif jsonl_path and jsonl_path in best_by_path:
            resolved = best_by_path[jsonl_path][1]
        if resolved:
            row["graph_source_id"] = resolved


def _librarian_targets_by_job_id(job_ids: list[str]) -> dict[str, dict]:
    """Look up librarian job payloads by id and extract target metadata.

    Reads ``librarian_jobs.payload`` (JSON) from dispatch.db and returns a
    mapping of ``{job_id: {"bead_id": str|None, "run_id": str|None}}`` for
    each job_id that exists in the table. Missing job_ids are simply absent
    from the result. Best-effort — a missing/broken dispatch.db returns {}.
    """
    # Resolved at use, not import: a module-level resolve_store can raise
    # under the real-data refusal guard when the store env is absent, which
    # made the whole dashboard unimportable on unpinned nodes (auto-5jbqa).
    # NOTE this except swallows RealDataFallbackRefused — a SAFETY refusal,
    # not just a missing file. Defensible here only because this path is
    # read-only and its contract is already "missing/broken dispatch.db
    # returns {}"; anything that ever WRITES through this lookup must not
    # inherit the swallow, or the guard silently stops guarding.
    try:
        dispatch_db = resolve_store("dispatch")
    except Exception:
        return {}
    if not job_ids or not dispatch_db.exists():
        return {}
    out: dict[str, dict] = {}
    try:
        conn = sqlite3.connect(str(dispatch_db))
        conn.row_factory = sqlite3.Row
        placeholders = ",".join("?" * len(job_ids))
        rows = conn.execute(
            f"SELECT id, payload FROM librarian_jobs WHERE id IN ({placeholders})",
            job_ids,
        ).fetchall()
        conn.close()
        for r in rows:
            payload: dict = {}
            if r["payload"]:
                try:
                    payload = _json.loads(r["payload"]) or {}
                except Exception:
                    payload = {}
            out[r["id"]] = {
                "bead_id": payload.get("bead_id") or None,
                "run_id": payload.get("run_id") or None,
            }
    except Exception:
        return {}
    return out


def _bead_titles(bead_ids: list[str]) -> dict[str, str]:
    """Cheap bulk lookup of bead titles by id from the beads DB.

    Uses the dashboard DAO when available. Returns ``{}`` on any failure —
    the UI degrades to showing just the bead id without a title.
    """
    if not bead_ids:
        return {}
    try:
        from tools.dashboard.dao import beads as _beads_dao  # type: ignore

        try:
            return {
                bid: row.get("title", "")
                for bid, row in _beads_dao.get_bead_title_priority(list(set(bead_ids))).items()
                if row and row.get("title")
            }
        except Exception:
            pass
        out: dict[str, str] = {}
        for bid in set(bead_ids):
            try:
                bead = _beads_dao.get_bead(bid)
            except Exception:
                bead = None
            if bead and bead.get("title"):
                out[bid] = bead["title"]
        return out
    except Exception:
        return {}


def _annotate_librarian_rows(rows: list[dict]) -> None:
    """Populate librarian_type / librarian_target_* fields in place.

    For each row whose ``session_type`` is ``librarian``, read the
    ``job_type`` and ``job_id`` fields that the session-launcher wrote into
    the graph source metadata, join back to ``librarian_jobs.payload`` for
    the target bead id, and append a best-effort bead title lookup.

    The DAO does not mutate the ``title`` field — the UI renders from the
    new fields so the raw process name remains available for fallback.
    """
    librarian_rows = [r for r in rows if (r.get("session_type") == "librarian")]
    if not librarian_rows:
        return
    job_ids: list[str] = []
    for r in librarian_rows:
        job_id = r.get("_job_id") or ""
        if job_id:
            job_ids.append(job_id)
    targets = _librarian_targets_by_job_id(job_ids) if job_ids else {}
    bead_ids = [t.get("bead_id") for t in targets.values() if t.get("bead_id")]
    titles = _bead_titles([b for b in bead_ids if b])
    for r in librarian_rows:
        job_id = r.get("_job_id") or ""
        tgt = targets.get(job_id, {}) if job_id else {}
        bead_id = tgt.get("bead_id")
        r["librarian_type"] = r.get("_job_type") or None
        r["librarian_target_bead_id"] = bead_id
        r["librarian_target_bead_title"] = titles.get(bead_id, "") if bead_id else ""


def _derive_session_type(meta: dict, file_path: str) -> str:
    """Derive session type from metadata or file path heuristics."""
    if meta.get("session_type"):
        return meta["session_type"]
    if meta.get("kind") == "agent-action" or (file_path or "").startswith("agentic:"):
        return "agentic"
    if meta.get("bead_id"):
        return "dispatch"
    if "agent-runs" in file_path:
        return "dispatch"
    if meta.get("role") == "librarian" or "librarian" in file_path:
        return "librarian"
    return "interactive"


def _graph_sources_have_last_activity_column(conn: sqlite3.Connection) -> bool:
    """Whether the sources table has the last_activity_at column yet."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(sources)").fetchall()}
    return "last_activity_at" in cols


#: How long a session somebody started, and that never ran, stays listed.
_FAILED_START_SHOWN_S = 24 * 3600


def _failed_start_row(row: dict) -> dict:
    """A Recent row for a start that failed, as the live event has it
    (session_monitor.terminal_session_payload)."""
    at = datetime.fromtimestamp(
        float(row.get("last_activity") or row.get("created_at") or 0), tz=timezone.utc,
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    created = datetime.fromtimestamp(
        float(row.get("created_at") or 0), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    note = launch_failures.shown(row, "FAILED")
    return {
        "id": row.get("graph_source_id") or f"sse-ended:{row['tmux_name']}",
        "type": row.get("type"), "title": (row.get("label") or "").strip() or row["tmux_name"],
        "project": row.get("project") or "", "session_uuid": "", "file_path": "",
        "session_type": "interactive", "total_tokens": 0, "total_turns": 0,
        "entry_count": 0, "context_tokens": 0, "created_at": created,
        "last_activity_at": at, "ended_at": at, "bead_id": "", "role": row.get("role") or "",
        "tmux_session": row["tmux_name"], "activity_state": "dead",
        "startup_state": row.get("startup_state"), "state": "FAILED", "lifecycle_state": "FAILED",
        "harness": row.get("harness") or "claude", "model": row.get("model") or None,
        "end_reason": note["reason"], "end_needs": note["needs"],
        "start_again": note["start_again"], "_source": "dashboard",
    }


def get_recent_sessions(
    limit: int | None = None,
    sort: str = "lastActivity",
    since: str = "1d",
    type_group: str = "all",
    org: str | None = None,
    include_org_floor: bool = False,
) -> list[dict]:
    """Fetch recent session sources, ordered and filtered for the Recent list.

    Args:
      limit: legacy row cap — retained for call-site compatibility. Quotas
             are the primary budget; if ``limit`` is provided it acts only
             as a final cap on the merged result.
      sort:  one of ``lastActivity|created|turns|ctx`` (design acb2829b-4fc0).
             Falls back to ``lastActivity`` on unknown values.
      since: ``6h|1d|1w|all``. Parsed via ``tools.graph.duration.parse_duration``;
             rows whose most-recent activity is older than ``now() - dur`` are
             dropped. ``all`` (or unknown) disables the filter. Matches the
             ``graph sessions --status --since`` CLI (auto-0r86).
      type_group: ``all|interactive|dispatch|librarian`` — picks the per-type
             quota table (see ``_DEFAULT_TYPE_QUOTAS``). ``all`` mixes 20
             interactive + 10 dispatch + 10 librarian so a busy dispatch or
             librarian queue can't starve interactive sessions out of the
             window. Selecting a specific chip funnels the whole budget into
             that one group.
      org: when set, read only this organization's history. Scoped views are
             count-capped by the same per-type quotas but deliberately ignore
             ``since`` so a quiet organization's older sessions remain visible.
      include_org_floor: for the bounded Sessions bootstrap snapshot, union
             each org's ten most-recent sessions regardless of age with the
             normal windowed, quota-capped list. This lets a quiet org render
             locally without sending a new query for its old history.

    Strategy:
      1. Pull recent session rows from graph.db (the historical tail).
      2. Overlay rows from dashboard.db.tmux_sessions on top — for sessions
         that registered with the session monitor, dashboard.db has richer
         metadata (label, entry_count, context_tokens, role) than graph.db.
      3. Filter out currently-live sessions (they belong on Active list).
      4. Apply the ``since`` window to the normal recent-list candidate set.
      5. For ordinary endpoint reads, bucket rows by session-type group and
         trim each bucket to its quota using the requested sort column.
      6. When requested, union each org's age-independent ten-row floor,
         then sort the merged result by the same column.
    """
    if sort not in _VALID_RECENT_SORTS:
        sort = "lastActivity"

    if type_group not in _DEFAULT_TYPE_QUOTAS:
        type_group = "all"
    quotas = _DEFAULT_TYPE_QUOTAS[type_group]
    total_quota = sum(quotas.values())

    # Compute the since cutoff once (epoch seconds). ``all`` / unknown → None.
    since_cutoff: float | None = None
    if not org and since and since != "all":
        dur_str = _SINCE_WINDOWS.get(since, since)
        try:
            since_cutoff = time.time() - parse_duration(dur_str)
        except ValueError:
            since_cutoff = None

    # ── Step 1: pull from per-org DBs ─────────────────────────────
    # Sessions live in data/orgs/<slug>.db post per-org migration; the
    # legacy data/graph.db stub no longer carries them. Iterate every
    # known org and union the rows.
    from tools.graph.cross_org import all_store_slugs, open_peer_db

    graph_rows: list[dict] = []
    org_floor_source_ids: set[str] = set()
    sample_limit = max(total_quota * 25, 1000) if sort in ("turns", "ctx") else max(total_quota * 15, 600)
    # The global firehose samples every store before applying its recency
    # window. A selected organization is different: it must be able to return
    # its full historical tail (then count-cap it), so query that one store
    # without a pre-truncating SQL limit.
    org_slugs = (org,) if org else all_store_slugs()
    for slug in org_slugs:
        slug_db = open_peer_db(slug)
        if slug_db is None:
            continue
        # Pooled handle from open_peer_db — must NOT close.
        conn = slug_db.conn
        has_la = _graph_sources_have_last_activity_column(conn)
        limit_clause = "" if org else " LIMIT ?"
        params: tuple[int, ...] = () if org else (sample_limit,)
        if has_la:
            sql = (
                "SELECT id, type, title, created_at, last_activity_at,"
                " file_path, metadata FROM sources"
                " WHERE type IN ('session', 'agentic')"
                " ORDER BY COALESCE(last_activity_at, created_at) DESC"
            )
        else:
            sql = (
                "SELECT id, type, title, created_at, NULL as last_activity_at,"
                " file_path, metadata FROM sources"
                " WHERE type IN ('session', 'agentic')"
                " ORDER BY created_at DESC"
            )
        rows = conn.execute(sql + limit_clause, params).fetchall()
        # The bounded history snapshot needs a small, age-independent floor
        # for every org. Keep this query explicit rather than relying on the
        # global sample limit: its contract is stable even if that heuristic
        # changes for a future sort mode.
        if include_org_floor and not org:
            floor_rows = conn.execute(sql + " LIMIT 10").fetchall()
            org_floor_source_ids.update(r["id"] for r in floor_rows)
        for r in rows:
            meta: dict = {}
            if r["metadata"]:
                try:
                    meta = _json.loads(r["metadata"])
                except Exception:
                    pass
            file_path = r["file_path"] or ""
            session_uuid = meta.get("session_uuid", "")
            last_activity = r["last_activity_at"] or meta.get("ended_at") or r["created_at"] or ""
            graph_rows.append({
                "id": r["id"],
                "type": r["type"],
                "title": r["title"] or "",
                # The org a session belongs to is which DB it was read
                # from (slug) — not a stored field that can drift from it.
                "project": slug,
                "session_uuid": session_uuid,
                "file_path": file_path,
                "session_type": _derive_session_type(meta, file_path),
                "total_tokens": meta.get("total_input_tokens", 0) + meta.get("total_output_tokens", 0),
                "total_turns": meta.get("total_turns", 0),
                "created_at": r["created_at"] or "",
                "last_activity_at": last_activity,
                "ended_at": meta.get("ended_at") or last_activity,
                "bead_id": meta.get("bead_id", ""),
                # Internal-only fields used to resolve librarian target below;
                # stripped off before the DAO returns. Pulled from the session
                # metadata written by agents/session_launcher.launch_session().
                "_job_id": meta.get("job_id", ""),
                "_job_type": meta.get("job_type", ""),
                "_source": "graph",
            })

    # ── Step 2: overlay dashboard.db ──────────────────────────────
    # dashboard.db owns label, entry_count, context_tokens, role for any
    # session that registered with the monitor. Index by session_uuid AND
    # jsonl_path so we can match either way.
    db_by_uuid: dict[str, dict] = {}
    db_by_path: dict[str, dict] = {}
    live_uuids: set[str] = set()
    live_paths: set[str] = set()
    failed_starts: list[dict] = []
    try:
        for row in _db_all_sessions():
            if derive_lifecycle_state(row) == "FAILED" and not (
                    row.get("session_uuid") or row.get("jsonl_path")
                    or row.get("bead_id") or row.get("role") == "librarian"
                    or row.get("type") not in ("container", "host")) \
                    and (row.get("last_activity") or row.get("created_at") or 0) \
                    > time.time() - _FAILED_START_SHOWN_S:
                failed_starts.append(row)
            if row.get("session_uuid"):
                db_by_uuid[row["session_uuid"]] = row
            if row.get("jsonl_path"):
                db_by_path[row["jsonl_path"]] = row
            # Live-exclusion keys on the ONE state (not the legacy is_live
            # projection): Active and Recent must partition sessions by
            # exactly the same predicate or a session renders in both — the
            # 2026-07-09 double-display. test_section_disjointness.py is
            # the tripwire.
            if derive_lifecycle_state(row) not in ("ENDED", "FAILED"):
                if row.get("session_uuid"):
                    live_uuids.add(row["session_uuid"])
                if row.get("jsonl_path"):
                    live_paths.add(row["jsonl_path"])
    except Exception:
        pass  # dashboard.db not initialised — skip overlay

    # auto-08n3f: substrate join for the friendly alias by org UUID.
    alias_map = _claude_credentials_alias_map()

    # ── Step 3: merge + filter live ───────────────────────────────
    merged: dict[str, dict] = {}
    for row in graph_rows:
        # Filter out currently-live sessions
        if row["session_uuid"] and row["session_uuid"] in live_uuids:
            continue
        if row["file_path"] and row["file_path"] in live_paths:
            continue

        db_row = (db_by_uuid.get(row["session_uuid"])
                  or db_by_path.get(row["file_path"]))
        if db_row:
            # dashboard.db wins on user-curated fields (label, role, topics)
            # and live-tail counters (entry_count, context_tokens). graph.db
            # wins on token totals + structural metadata.
            label = (db_row.get("label") or "").strip()
            if label:
                row["title"] = label
            row["role"] = db_row.get("role", "")
            row["entry_count"] = db_row.get("entry_count", 0) or row["total_turns"]
            row["context_tokens"] = db_row.get("context_tokens", 0)
            row["activity_state"] = db_row.get("activity_state", "dead")
            # Failed launches must render as FAILED (Retry chip), not as a
            # plain Ended card — carry the one state + chip phase through
            # to the Recent surface.
            row["startup_state"] = db_row.get("startup_state")
            row["state"] = derive_lifecycle_state(db_row)
            row["lifecycle_state"] = row["state"]
            row["bead_id"] = row["bead_id"] or db_row.get("bead_id", "")
            row["tmux_session"] = db_row.get("tmux_name", "")
            # auto-ngis4: surface harness + model (stored on tmux_sessions)
            # so /sessions Recent + every other session-rendering surface can
            # consume them via a single DAO contract.
            row["harness"] = db_row.get("harness") or "claude"
            row["model"] = db_row.get("model") or None
            # auto-08n3f: org UUID stored on the row, friendly alias joined
            # in via dashboard.claude.credentials.
            # Disk footprint persisted by resource_monitor (final measure on
            # death) — lets Recent cards show storage with zero polling.
            row["disk_bytes"] = db_row.get("disk_bytes")
            row["disk_detail"] = db_row.get("disk_detail")
            # Why it ended, when that is known (its memory limit), or why it
            # did not start.
            note = launch_failures.shown(db_row, row["state"])
            row["end_reason"], row["end_needs"] = note["reason"], note["needs"]
            row["start_again"] = note["start_again"]
            row["harness_token"] = db_row.get("harness_token") or None
            if row["harness_token"]:
                row["harness_token_alias"] = (
                    alias_map.get(row["harness_token"])
                )
            else:
                row["harness_token_alias"] = None
            # Prefer dashboard.db's last_activity (epoch float) for ordering
            # when newer than graph.db's last_activity_at (ISO).
            db_la = db_row.get("last_activity") or 0
            graph_la_epoch = _iso_to_epoch(row["last_activity_at"])
            if db_la and db_la > graph_la_epoch:
                row["last_activity_at"] = datetime.fromtimestamp(
                    db_la, tz=timezone.utc
                ).strftime("%Y-%m-%dT%H:%M:%SZ")
                # Dead session's last activity IS its end time — keep ended_at in sync
                row["ended_at"] = row["last_activity_at"]
            row["_source"] = "merged"

        if row["id"] in org_floor_source_ids:
            row["_org_floor"] = True

        merged[row["id"]] = row

    # ── Starts that failed ────────────────────────────────────────
    # They left no transcript, so no graph source: without this a session
    # that did not start was gone from the page after a reload, its reason
    # with it.
    for row in failed_starts:
        entry = _failed_start_row(row)
        if org is None or (resolve_session_org(entry) or {}).get("slug") == org:
            merged[entry["id"]] = entry

    # ── Step 3b: collapse the two source rows an agent-action run has ──
    # Each inline/agentic run exists as TWO graph sources: the agentic
    # identity row (file_path "agentic:<slug>", action metadata) and the
    # eager/ingested run-JSONL row (type='session', the one carrying turn
    # and token stats). Serving both doubled every run in the recent list
    # (host dump 148ead24 t346, defect 2: 4 runs -> 10 rows). Collapse on
    # the run slug: the identity row wins (correct badge, action title, no
    # resume), grafting the stats and freshest activity from its JSONL
    # sibling before that sibling is dropped.
    agentic_by_slug: dict[str, dict] = {}
    for r in merged.values():
        fp = r.get("file_path") or ""
        if r.get("type") == "agentic" and fp.startswith("agentic:"):
            agentic_by_slug[fp[len("agentic:"):]] = r
    if agentic_by_slug:
        drop_ids = []
        for r in merged.values():
            if r.get("type") != "session":
                continue
            fp = r.get("file_path") or ""
            if "/agent-runs/" not in fp:
                continue
            run_dir = fp.split("/agent-runs/", 1)[1].split("/", 1)[0]
            slug = run_dir.rsplit("-", 2)[0] if run_dir.count("-") >= 2 else run_dir
            ident = agentic_by_slug.get(slug)
            if ident is None:
                continue
            for stat in ("total_tokens", "total_turns",
                         "entry_count", "context_tokens"):
                # The JSONL sibling is what ingestion actually tracked —
                # its counters win whenever they are ahead of whatever the
                # identity row happens to carry.
                if (r.get(stat) or 0) > (ident.get(stat) or 0):
                    ident[stat] = r[stat]
            if (r.get("last_activity_at") or "") > (ident.get("last_activity_at") or ""):
                ident["last_activity_at"] = r["last_activity_at"]
                ident["ended_at"] = r.get("ended_at") or r["last_activity_at"]
            drop_ids.append(r["id"])
        for rid in drop_ids:
            merged.pop(rid, None)

    # ── Step 4: apply `since` window ──────────────────────────────
    org_floor_rows = [r for r in merged.values() if r.get("_org_floor")]
    rows = list(merged.values())
    if since_cutoff is not None:
        rows = [
            r for r in rows
            if _iso_to_epoch(r.get("last_activity_at") or r.get("created_at", "")) >= since_cutoff
        ]

    # Sort key matching the requested column. Used once per-bucket (to pick
    # the top rows that fit the quota) and once on the merged union.
    if sort == "created":
        def _sort_key(r: dict) -> float:
            return _iso_to_epoch(r.get("created_at", ""))
    elif sort == "turns":
        def _sort_key(r: dict) -> float:
            return float(r.get("entry_count") or r.get("total_turns") or 0)
    elif sort == "ctx":
        def _sort_key(r: dict) -> float:
            return float(r.get("context_tokens") or r.get("total_tokens") or 0)
    elif sort == "duration":
        def _sort_key(r: dict) -> float:
            end = _iso_to_epoch(r.get("last_activity_at") or r.get("ended_at") or "")
            start = _iso_to_epoch(r.get("created_at") or "")
            return end - start if end and start else 0.0
    else:  # "lastActivity" (default)
        def _sort_key(r: dict) -> float:
            return _iso_to_epoch(r.get("last_activity_at", ""))

    # ── Step 5: bucket by type group and trim to quota ────────────
    buckets: dict[str, list[dict]] = {"interactive": [], "dispatch": [], "librarian": []}
    for row in rows:
        group = _group_for_session_type(row.get("session_type"))
        buckets[group].append(row)

    trimmed: list[dict] = []
    for group, bucket in buckets.items():
        q = quotas.get(group, 0)
        if q <= 0:
            continue
        bucket.sort(key=_sort_key, reverse=True)
        trimmed.extend(bucket[:q])

    # ── Step 6: union the bounded org floor, then sort ────────────
    if include_org_floor:
        by_id = {row["id"]: row for row in trimmed}
        by_id.update({row["id"]: row for row in org_floor_rows})
        trimmed = list(by_id.values())
    trimmed.sort(key=_sort_key, reverse=True)
    out = trimmed if limit is None else trimmed[:limit]

    # Annotate librarian rows with type + target so the UI can render a
    # meaningful title ('{type} · {target}') instead of the raw process name.
    _annotate_librarian_rows(out)

    # ── Step 7: enrich ONLY the rows actually being returned ──────
    # Per-row enrichment must stay after the quota trim. It used to run on
    # the full candidate set in the merge loop, and the per-row org
    # resolution dominated the entire request: host cProfile 2026-08-29
    # measured 3,069 resolve_session_org calls (~15,771 os.environ lookups)
    # plus 3,069 Path.exists() stats per call to keep ~40 rows — ~150ms of
    # the autonomy-scoped read's 178ms, while SQL+JSON parse cost ~25ms.
    # Also stamps session_group, the single source of truth the client
    # must consume rather than re-deriving from session_type: the two
    # mappings drifting apart is how agentic rows rendered in no chip at
    # all (2026-08-29 regression — a row renders only where both agree).
    for r in out:
        r.pop("_source", None)
        r.pop("_org_floor", None)
        r.pop("_job_id", None)
        r.pop("_job_type", None)
        r["session_group"] = _group_for_session_type(r.get("session_type"))
        # Resumable: JSONL exists AND the session is interactive. A bare
        # file-existence check put resume buttons on dispatch/agentic rows
        # (their JSONL always exists) — the affordance belongs to sessions
        # a human drives (host dump 148ead24 t346, defect 1).
        r["resumable"] = bool(
            r.get("file_path")
            and r["session_group"] == "interactive"
            and Path(r["file_path"]).exists()
        )
        # date for backwards compat
        r["date"] = (r.get("last_activity_at") or r.get("created_at") or "")[:10]
        # Resolve org identity from the full row BEFORE the bracket-wrap
        # (resolve_session_org reads the unwrapped project slug).
        r["org"] = resolve_session_org(r)
        # Wrap project in brackets for backwards-compat with the existing UI
        r["project"] = f"[{r['project']}]" if r["project"] else ""
    return out


