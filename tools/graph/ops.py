"""Graph service layer.

All graph DB access flows through this module. CLI commands (via
``client.LocalClient``) and dashboard API handlers both call into ``ops.*``;
neither imports ``GraphDB`` directly outside this layer.

Per-org write routing is live (auto-txg5.3): every write lands in the
caller's own org DB. ``org`` resolution cascade:

  1. Explicit ``org=`` kwarg (API handlers, tests, container-aware
     call sites).
  2. ``GRAPH_ORG`` env var (container-scoped default — session launcher
     exports it, dashboard API handlers pass the incoming ``X-Graph-Org``
     header through when present).
  3. Scopeless default → ``personal`` (per the orgs-schema reconciliation;
     auto-s45z9 absorbed here).

``GRAPH_DB`` env still wins above all of the above (test pinning / override).
``peers`` stays reserved for cross-org reads (auto-txg5.4); writes remain
own-org only (cross-org writes are not supported — promote content in
its origin org).

Design reference: graph://bcce359d-a1d (Cross-Org Search Architecture).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

from .db import GraphDB, resolve_caller_db_path
from .duration import parse_duration as _shared_parse_duration
from . import cross_org, from_others, note_passages, note_suggestions, similarity
from .cross_org import (
    PEER_VISIBLE_STATES,
    chronological_merge,
    follow_reaches,
    open_peer_db,
    resolve_peers,
    rrf_merge,
    run_across_orgs,
)
from .settings_ops import (  # noqa: F401 — re-exported as ops.* surface
    CALLER_ORG,
    ResolvedSetting,
    SetMembers,
    MigrationReport,
    add_setting,
    upsert_by_key,
    write_by_key,
    take_shadowed_write,
    ShadowedWrite,
    override_setting,
    exclude_setting,
    promote_setting,
    deprecate_setting,
    undeprecate_setting,
    remove_setting,
    remove_settings_by_key_prefix,
    list_set_ids,
    get_setting,
    read_set,
    count_set_rows,
    migrate_setting_revisions,
    resolve_setting_strict,
    read_set_key,
    read_set_member,
    chain_setting,
    contested_keys,
    check_setting,
    inspect_setting,
    json_merge_patch,
    set_emit_hook,
)


# ── Note title extraction ────────────────────────────────────


def _title_from_content(content: str) -> str:
    """A title from the start of note content: its first line with words, as
    one reads it (:func:`note_passages.first_words`). A note without words
    (only code or a table) keeps the first 80 characters as they
    are. The body is not modified. Always returns a string (possibly empty).
    """
    content = content or ""
    return note_passages.first_words(content)[:80].strip() or content[:80]


# ── Cross-org write-rejection error ──────────────────────────


class CrossOrgWriteError(RuntimeError):
    """Raised when a mutation targets a peer-origin Source/Setting.

    Per the spec (graph://bcce359d-a1d § Cross-org write semantics):
    writes MUST act in the origin org. We surface a structured message
    so CLI + API can translate it into the ``cannot modify cross-org
    content; act in origin org <slug>`` response shape without string
    parsing.

    Exceptions (link/bead primitives) stay write-routed to org
    even when the *target* source lives in a peer DB — the edge/bead
    row is owned by org, so it's a local write that happens to
    reference a peer ID.
    """

    def __init__(self, target_id: str, origin_org: str):
        self.target_id = target_id
        self.origin_org = origin_org
        super().__init__(
            f"cannot modify cross-org content; act in origin org {origin_org!r}"
        )

    def to_dict(self) -> dict:
        return {
            "error": "cross_org_write_rejected",
            "target_id": self.target_id,
            "origin_org": self.origin_org,
            "message": str(self),
        }


# ── DB selection ─────────────────────────────────────────────


import contextlib as _contextlib
import contextvars as _ctxvars

# Per-request caller-org context. The dashboard's API identity middleware
# binds this from authenticated token scope or an allowed ``X-Graph-Org``
# selector, so every ``ops.*`` call inside a handler sees the trusted effective
# org automatically — no manual ``org=`` threading at each endpoint. See
# graph://bcce359d-a1d § Cross-org request routing.
_caller_org_var: "_ctxvars.ContextVar[str | None]" = _ctxvars.ContextVar(
    "graph_caller_org", default=None,
)


def set_caller_org(org: str | None):
    """Set the request-scoped caller org and return the reset token.

    Callers MUST call ``reset(token)`` in a ``finally`` block to avoid
    leaking state between requests. Middleware does this automatically.

    A session cannot be scoped to a *followed* organization's mirror: it is a
    read-only cache of another org's public surface with no write path, so
    adopting it as a working scope is refused with the typed error (design of
    record graph://5f2f5a49-00d §10.4). Reading a followed org happens through
    the cross-org peer path, not by scoping a caller to it.
    """
    if org is not None:
        from .db import assert_org_writable

        assert_org_writable(org)
    return _caller_org_var.set(org)


def reset_caller_org(token) -> None:
    """Reset the caller-org contextvar using the token from ``set_caller_org``."""
    _caller_org_var.reset(token)


def _resolve_org(org: str | None) -> str | None:
    """Resolve the caller's org: explicit → per-request contextvar → None.

    Scope has exactly three sources — the session credential (which the
    dashboard's identity middleware binds into the contextvar), an explicit
    ``org=`` argument, and a setting's own declared home (applied in the
    settings layer). There is no ambient source: nothing in the process
    environment can widen, narrow, or redirect a caller's scope.

    ``None`` means scopeless — content reads iterate every per-org DB
    (:func:`_iter_org_dbs`, unless ``GRAPH_DB`` pins a single database),
    content writes converge on the personal store (auto-txg5.3), and a
    Settings write with no pinned home refuses.
    """
    if org is not None:
        return org
    return _caller_org_var.get() or None


def _global_scope_active(resolved_org: str | None, only_org: str | None) -> bool:
    """Return True when reads should fan out across every per-org DB.

    Global scope fires only when no caller is set anywhere AND ``GRAPH_DB``
    pinning is inactive. ``GRAPH_DB`` is the test/legacy override that
    collapses the entire stack to a single DB; when it's set we route as
    if the caller were that single DB's only org (peers already shrink
    to ``[]`` via :func:`cross_org.resolve_peers`).
    """
    if resolved_org is not None or only_org is not None:
        return False
    if os.environ.get("GRAPH_DB"):
        return False
    return True


def _db_path(org: str | None = None) -> str | None:
    """Resolve graph DB path for the given ``org``.

    ``GRAPH_DB`` env var wins (test/override path); otherwise routes to
    ``data/orgs/<slug>.db`` where ``slug`` is the resolved caller org
    (explicit kwarg → ``GRAPH_ORG`` env → scopeless default ``personal``).
    See :func:`db.resolve_caller_db_path`.
    """
    env_db = os.environ.get("GRAPH_DB")
    if env_db:
        return env_db
    return str(resolve_caller_db_path(_resolve_org(org)))


def _open(org: str | None = None) -> GraphDB:
    """Open a GraphDB for ``org``'s routed path.

    Returns a fresh (non-pooled) connection. Callers are expected to use
    the existing ``try: ... finally: db.close()`` pattern. Process-
    lifetime pooling is available via :meth:`GraphDB.for_org` for the
    dashboard's server-side handlers that want to amortise connection
    cost across requests.

    A *followed* organization's mirror is read-only for every local writer
    (design of record graph://5f2f5a49-00d §10.4): a content write into it —
    ``graph note --org <followed>`` — refuses with the typed error rather than
    opening a writer against a cache the follow loop owns.
    """
    from .db import assert_org_writable

    assert_org_writable(_resolve_org(org))
    return GraphDB(_db_path(org))


def _iter_org_dbs() -> "list[tuple[str, GraphDB]]":
    """Pooled read handles for every known org DB. Used by global-scope
    read paths — when no caller_org is set (no explicit kwarg, no
    contextvar, no env), reads sweep every org's full surface as if each
    were the caller's own DB. See graph://bcce359d-a1d § Global scope.

    The handles come from :func:`cross_org.open_peer_db` which uses the
    process-lifetime pool — **callers MUST NOT close them.**
    """
    from .cross_org import all_store_slugs
    out: list[tuple[str, GraphDB]] = []
    for slug in all_store_slugs():
        db = open_peer_db(slug)
        if db is None:
            continue
        out.append((slug, db))
    return out


def _scan_orgs_for_row(fn) -> "dict | None":
    """Scan every org DB for the first ID-lookup hit (scopeless callers).

    ``fn`` is a ``(GraphDB) -> dict | None`` that runs a single-row lookup
    against one org DB. The first non-None hit is annotated with ``org``
    and returned; no state filter is applied because the caller has no
    org seat (operator UI, host terminal). See user directive 2026-04-22:
    scopeless = see all orgs equally.
    """
    for slug, slug_db in _iter_org_dbs():
        row = fn(slug_db)
        if row is None:
            continue
        if isinstance(row, dict):
            row.setdefault("org", slug)
        return row
    return None


def _union_across_orgs(fn) -> list[dict]:
    """Union a list query across every org DB (scopeless callers).

    ``fn`` is a ``(GraphDB) -> list[dict]`` that runs the listing against
    one org DB. Rows are concatenated in the order orgs are iterated
    (alphabetical by slug); callers that need a specific ordering are
    responsible for re-sorting the union. Every row is annotated with
    ``org`` unless it already carries one.
    """
    out: list[dict] = []
    for slug, slug_db in _iter_org_dbs():
        rows = fn(slug_db) or []
        for r in rows:
            if isinstance(r, dict):
                r.setdefault("org", slug)
        out.extend(rows)
    return out


# ── Text of a followed organization, read by an agent ────────

#: Whether what is read now goes to an agent. The API's identity middleware
#: sets it for a session's request, the command line for itself, and a caller
#: that puts a note into a prompt with :func:`agent_reading`.
_agent_reads_var: "_ctxvars.ContextVar[bool]" = _ctxvars.ContextVar(
    "graph_agent_reads", default=False)


@_contextlib.contextmanager
def agent_reading(agent: bool = True):
    """Reads inside label what a followed organization published."""
    token = _agent_reads_var.set(agent)
    try:
        yield
    finally:
        _agent_reads_var.reset(token)


def _of_an_outsider(row: dict) -> bool:
    return cross_org.is_mirror(row.get("org") or "")


def agent_text(text: str, org: str | None) -> str:
    """*text* of a source of *org* as an agent gets it."""
    if not _agent_reads_var.get() or not _of_an_outsider({"org": org}):
        return text
    return from_others.label(
        text, who=org or "", person=from_others.OUTSIDER, org=org or "",
        platform_documentation=cross_org.is_platform_mirror(org or ""))


def _for_agent(row: dict, *, excerpt: bool = False) -> dict:
    """*row* as an agent gets it: of a followed organization, its names are
    reduced to one plain line each and ``from_others`` says so."""
    if not _agent_reads_var.get() or not _of_an_outsider(row):
        return row
    row = dict(row, from_others={"person": from_others.OUTSIDER,
                                 "who": row["org"], "rule": from_others.RULE,
                                 "platform_documentation": cross_org.is_platform_mirror(row["org"])})
    for key in ("title", "source_title", "short_description", "keywords", "filename", "alt_text"):
        if row.get(key):
            row[key] = from_others.attribute(row[key], 200)
    if excerpt and row.get("content"):
        row["content"] = from_others.attribute(row["content"], len(row["content"]))
    for key in ("metadata", "source_metadata"):
        if not row.get(key):
            continue
        try:
            meta = json.loads(row[key]) if isinstance(row[key], str) else row[key]
            tags = meta.get("tags") if isinstance(meta, dict) else None
        except ValueError:
            meta, tags = {}, None
        plain = {"tags": [from_others.attribute(t, 60) for t in tags or []]}
        if isinstance(meta, dict) and meta.get("rich_content"):
            plain["rich_content"] = True
        row[key] = json.dumps(plain) if isinstance(row[key], str) else plain
    return row


# ── Read paths ───────────────────────────────────────────────


def search(
    q: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
    only_org: str | None = None,
    limit: int = 25,
    or_mode: bool = False,
    tag: str | None = None,
    states: list[str] | None = None,
    include_raw: bool = False,
    session_source_ids: list[str] | None = None,
    session_author_pattern: str | None = None,
    excluded_source_types: list[str] | None = None,
    order: str = "relevance",
    session_type: list[str] | None = None,
    source_type: list[str] | None = None,
    ranker: str = "legacy",
    only_source_ids: list[str] | None = None,
) -> list[dict]:
    """Full-text search across the graph with cross-org RRF merge.

    Returns a list of result dicts (sources, edges, thoughts) — see
    ``GraphDB.search`` for the base shape. Every row is annotated with
    ``org`` (origin slug) and ``rrf_score`` (see graph://bcce359d-a1d
    § Merge algorithms).

    ``states`` / ``include_raw`` / ``session_*`` tune the publication_state
    filter on the caller's own DB (full surface). Peer rows are always
    clamped to ``published``/``canonical`` regardless — that's the
    public surface contract.

    ``only_org`` pins the search to a single org (own slug or a peer
    slug), bypassing peer merge. Useful for ``graph search --only-org``.
    ``peers`` overrides the resolved peer set (empty list = isolated,
    None = default from subscription Setting or every sibling DB).

    ``order`` selects the per-DB ordering — ``'relevance'`` (default) ranks
    by FTS BM25 + boosts; ``'recent'`` orders by ``source.created_at``
    DESC. Under recency, the cross-org merge falls back to a chronological
    union (see ``cross_org.chronological_merge``) instead of RRF — RRF
    re-ranks by relevance score, which is moot for a recency feed.

    ``session_type`` filters strictly on ``metadata.session_type`` —
    ``None`` disables the filter; ``[]`` returns zero rows; rows with
    NULL session_type never match a non-empty list.

    ``only_source_ids`` restricts every DB's candidate set to the listed
    ids (the sessions-page "search only the cards on screen" knob). On
    own-surface DBs the ids are also folded into ``session_source_ids``
    so raw live sessions are searchable; peer DBs keep their public-
    surface clamp, so a listed peer session that is still raw simply
    yields no hits.
    """
    return [_for_agent(row, excerpt=True) for row in (
        _search(q, org=org, peers=peers, only_org=only_org, limit=limit,
        or_mode=or_mode, tag=tag, states=states, include_raw=include_raw,
        session_source_ids=session_source_ids,
        session_author_pattern=session_author_pattern,
        excluded_source_types=excluded_source_types, order=order,
        session_type=session_type, source_type=source_type, ranker=ranker,
        only_source_ids=only_source_ids)
    )]


def _search(
    q: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
    only_org: str | None = None,
    limit: int = 25,
    or_mode: bool = False,
    tag: str | None = None,
    states: list[str] | None = None,
    include_raw: bool = False,
    session_source_ids: list[str] | None = None,
    session_author_pattern: str | None = None,
    excluded_source_types: list[str] | None = None,
    order: str = "relevance",
    session_type: list[str] | None = None,
    source_type: list[str] | None = None,
    ranker: str = "legacy",
    only_source_ids: list[str] | None = None,
) -> list[dict]:
    resolved_org = _resolve_org(org)
    if only_source_ids:
        merged = list(session_source_ids or [])
        merged.extend(i for i in only_source_ids if i not in merged)
        session_source_ids = merged

    if _global_scope_active(resolved_org, only_org):
        # GLOBAL caller: search every org as own-surface, no peer filter.
        # Annotate each row with origin slug; merge with org-agnostic RRF.
        # Handles from _iter_org_dbs are pooled — must NOT close them.
        org_lists: list[tuple[str, list[dict]]] = []
        for slug, slug_db in _iter_org_dbs():
            rows = slug_db.search(
                q, limit=limit, or_mode=or_mode, tag=tag,
                states=states, include_raw=include_raw,
                session_source_ids=session_source_ids,
                session_author_pattern=session_author_pattern,
                excluded_source_types=excluded_source_types,
                order=order, session_type=session_type, source_type=source_type,
                ranker=ranker, only_source_ids=only_source_ids,
            )
            for r in rows:
                r["org"] = slug
            org_lists.append((slug, rows))
        if not org_lists:
            return []
        # Round 7l: source-aware merge — both rrf_merge and
        # chronological_merge apply LIMIT at the source_id level so a
        # 30-hit session can't drown out other distinct sources at the
        # cross-org merge step. Head + tail rows of a source ride the
        # same slot together.
        if order == "recent":
            return chronological_merge(
                org_lists, limit=limit, time_field="source_created_at",
                key="source_id",
            )
        return rrf_merge(org_lists, limit=limit, own_org=None, key="source_id")

    # Single-org pin: skip peer resolution entirely.
    if only_org is not None:
        if only_org == resolved_org:
            db = _open(org)
            try:
                rows = db.search(
                    q, limit=limit, or_mode=or_mode, tag=tag,
                    states=states, include_raw=include_raw,
                    session_source_ids=session_source_ids,
                    session_author_pattern=session_author_pattern,
                    excluded_source_types=excluded_source_types,
                    order=order, session_type=session_type, source_type=source_type,
                    ranker=ranker, only_source_ids=only_source_ids,
                )
            finally:
                db.close()
            for r in rows:
                r.setdefault("org", resolved_org or "")
            return rows
        # Peer-only search — force public-surface states.
        peer_db = open_peer_db(only_org) if follow_reaches(only_org, resolved_org) else None
        if peer_db is None:
            return []
        rows = peer_db.search(
            q, limit=limit, or_mode=or_mode, tag=tag,
            states=list(PEER_VISIBLE_STATES), include_raw=False,
            excluded_source_types=excluded_source_types,
            order=order, session_type=session_type, source_type=source_type,
            ranker=ranker, only_source_ids=only_source_ids,
        )
        for r in rows:
            r.setdefault("org", only_org)
        return rows

    resolved_peers = resolve_peers(resolved_org, peers)

    def fetch_own(db: GraphDB) -> list[dict]:
        return db.search(
            q, limit=limit, or_mode=or_mode, tag=tag,
            states=states, include_raw=include_raw,
            session_source_ids=session_source_ids,
            session_author_pattern=session_author_pattern,
            excluded_source_types=excluded_source_types,
            order=order, session_type=session_type, source_type=source_type,
            ranker=ranker, only_source_ids=only_source_ids,
        )

    def fetch_peer(db: GraphDB, _slug: str) -> list[dict]:
        return db.search(
            q, limit=limit, or_mode=or_mode, tag=tag,
            states=list(PEER_VISIBLE_STATES), include_raw=False,
            excluded_source_types=excluded_source_types,
            order=order, session_type=session_type, source_type=source_type,
            ranker=ranker, only_source_ids=only_source_ids,
        )

    org_lists = run_across_orgs(
        resolved_org, resolved_peers, fetch_own, fetch_peer,
    )
    if not resolved_peers:
        # Own-org only → preserve legacy shape (no RRF re-ranking) so
        # existing tests keep passing. Still annotate ``org`` for
        # consumers that expect it.
        # Round 7l: db.search already applies the source-level LIMIT,
        # so don't re-truncate at the row level here — it could split
        # a source's head + tail row group across the cut.
        rows = org_lists[0][1] if org_lists else []
        for r in rows:
            r.setdefault("org", resolved_org or "")
        return rows
    if order == "recent":
        return chronological_merge(
            org_lists, limit=limit, time_field="source_created_at",
            key="source_id",
        )
    return rrf_merge(
        org_lists, limit=limit, own_org=resolved_org, key="source_id",
    )


def get_source(
    source_id: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
) -> dict | None:
    """Resolve a source by exact ID or prefix, own-first then peers.

    Own-org is queried first with the full surface. If no hit, every
    subscribed peer is queried in alphabetical order with the public
    surface filter (``published``/``canonical`` only). First hit wins;
    the returned dict carries an ``org`` field identifying the origin.
    """
    row = (
        _get_source(source_id, org=org, peers=peers)
    )
    return row if row is None else _for_agent(row)


def _get_source(
    source_id: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
) -> dict | None:
    resolved_org = _resolve_org(org)

    if _global_scope_active(resolved_org, None):
        # GLOBAL caller (no explicit org, no contextvar, no env, no
        # GRAPH_DB pin). Treat every org as own-surface — scan all org
        # DBs without applying the peer-visible-states filter. Used by
        # dashboard URL handlers and any operator UI where the caller
        # isn't acting from an org seat.
        from .cross_org import all_store_slugs
        for slug in all_store_slugs():
            slug_db = open_peer_db(slug)
            if slug_db is None:
                continue
            src = slug_db.get_source(source_id)
            if src is None:
                continue
            src["org"] = slug
            return src
        return None

    db = _open(org)
    try:
        src = db.get_source(source_id)
    finally:
        db.close()
    if src is not None:
        src.setdefault("org", resolved_org or "")
        return src

    for peer in sorted(resolve_peers(resolved_org, peers)):
        peer_db = open_peer_db(peer)
        if peer_db is None:
            continue
        src = peer_db.get_source(source_id)
        if src is None:
            continue
        if src.get("publication_state") not in PEER_VISIBLE_STATES:
            continue
        src["org"] = peer
        return src
    return None


def locate_source_org(
    source_id: str,
    *,
    org: str | None = None,
) -> dict | None:
    """Diagnostic probe: which org DB holds *source_id*, scope ignored.

    Scans every org DB (exact ID or prefix), skipping the peer-visibility
    filter entirely. Returns ``{"org": slug, "id": full_id, "type": ...}``
    for the first hit, or ``None``. No content is returned — this exists
    so a scoped caller's not-found error can say "the source exists, but
    in org X" instead of a bare miss (cross-org ``graph tail <tmux>``
    was the recurring trip-up).

    ``org`` is accepted for client-interface parity and ignored — the
    whole point is to look outside the caller's scope.
    """
    from .cross_org import all_store_slugs
    for slug in all_store_slugs():
        # This lookup is used as an authorization fact by by-ID actions.
        # Do not use the process-lifetime peer pool: a stale/immutable peer
        # snapshot may disagree with a fresh explicit-org read, producing the
        # exact false 404 that locate-then-authorize is meant to prevent.
        try:
            slug_db = GraphDB.open_org_db(slug, mode="ro")
        except FileNotFoundError:
            continue
        try:
            src = slug_db.get_source(source_id)
        finally:
            slug_db.close()
        if src is None:
            continue
        return {
            "org": slug,
            "id": src.get("id") or source_id,
            "type": src.get("type") or "",
        }
    return None


# Fields this repair primitive is allowed to touch — an explicit allowlist,
# not an open "patch any metadata key" API. Extend deliberately.
_BACKFILL_SCALAR_FIELDS = frozenset({"author"})
_BACKFILL_OBJECT_FIELDS = frozenset({"identity"})


def backfill_note_metadata(
    updates: list[dict],
    *,
    field: str,
    dry_run: bool = True,
) -> dict:
    """Bulk-patch one metadata field on an explicit list of existing notes.

    A one-off repair primitive for the historical author/identity
    attribution gap (graph note defaulted to author='user' for every
    container-created note until the bug was fixed; conceived_at edges
    almost never got created) — NOT a general metadata-editing API.
    Deliberately narrow:

    - ``field`` must be in ``_BACKFILL_SCALAR_FIELDS`` (plain string, e.g.
      ``author``) or ``_BACKFILL_OBJECT_FIELDS`` (JSON object, e.g.
      ``identity``) — anything else raises ``ValueError``.
    - Every target is resolved to its home org via :func:`locate_source_org`
      and patched through that org's own ``GraphDB`` handle (WAL-mode,
      same code path the live dashboard uses) — never a raw sqlite write
      against a file the server has open, which is unsafe to do
      out-of-band.
    - Every target must already be ``type == 'note'``; anything else is
      skipped, not silently written.
    - No predicate-based bulk update: ``updates`` is an explicit list of
      ``{"id": note_id, "value": new_value}`` dicts, one row at a time.
    - ``dry_run=True`` (default) computes and returns the full before/after
      diff without writing anything. The caller must pass
      ``dry_run=False`` to actually commit.

    Returns ``{"dry_run": bool, "applied": int, "skipped": [...],
    "changes": [{"id", "org", "before", "after"}, ...]}``.
    """
    if field in _BACKFILL_SCALAR_FIELDS:
        is_object_field = False
    elif field in _BACKFILL_OBJECT_FIELDS:
        is_object_field = True
    else:
        raise ValueError(
            f"backfill_note_metadata: unsupported field {field!r} "
            f"(allowed: {sorted(_BACKFILL_SCALAR_FIELDS | _BACKFILL_OBJECT_FIELDS)})"
        )

    changes: list[dict] = []
    skipped: list[dict] = []
    by_org: dict[str, list[tuple[str, object]]] = {}

    for u in updates:
        note_id = u["id"]
        value = u["value"]
        hit = locate_source_org(note_id)
        if hit is None:
            skipped.append({"id": note_id, "reason": "not found in any org"})
            continue
        if hit["type"] != "note":
            skipped.append({
                "id": note_id,
                "reason": f"type={hit['type']!r}, not a note",
            })
            continue
        org = hit["org"]
        full_id = hit["id"]
        db = _open(org)
        try:
            row = db.conn.execute(
                "SELECT metadata FROM sources WHERE id = ?", (full_id,),
            ).fetchone()
        finally:
            db.close()
        meta = json.loads(row["metadata"]) if row and row["metadata"] else {}
        before = meta.get(field)
        changes.append({"id": full_id, "org": org, "before": before, "after": value})
        by_org.setdefault(org, []).append((full_id, value))

    if dry_run:
        return {"dry_run": True, "applied": 0, "skipped": skipped, "changes": changes}

    applied = 0
    for org, items in by_org.items():
        db = _open(org)
        try:
            for full_id, value in items:
                if is_object_field:
                    db.conn.execute(
                        "UPDATE sources SET metadata = json_set(metadata, '$.' || ?, json(?)) WHERE id = ?",
                        (field, json.dumps(value), full_id),
                    )
                else:
                    db.conn.execute(
                        "UPDATE sources SET metadata = json_set(metadata, '$.' || ?, ?) WHERE id = ?",
                        (field, value, full_id),
                    )
                applied += 1
            db.commit()
        finally:
            db.close()

    return {"dry_run": False, "applied": applied, "skipped": skipped, "changes": changes}


def backfill_note_provenance(
    updates: list[dict],
    *,
    dry_run: bool = True,
) -> dict:
    """Bulk-create ``conceived_at`` edges for an explicit list of notes.

    Companion to :func:`backfill_note_metadata`, for the turn-level half of
    the historical attribution repair — same safety shape:

    - ``updates`` is an explicit list of ``{"id": note_id,
      "session_source_id": ..., "turn": int, "confidence": float}`` dicts.
      No predicate-based bulk update; every row is named.
    - Every ``id`` must resolve (via :func:`locate_source_org`) to an
      existing ``type == 'note'`` source; anything else is skipped, not
      written.
    - A note that already carries a ``conceived_at`` edge is skipped, not
      overwritten — this repair pass must never clobber an edge the
      going-forward fix (``session_hint`` resolution in ``create_note``)
      already created correctly.
    - Writes go through the note's home-org ``GraphDB`` (WAL-mode, same
      code path the live dashboard uses), never a raw sqlite edit.
    - ``dry_run=True`` (default) returns the full plan without writing;
      pass ``dry_run=False`` to commit.

    ``confidence`` is carried into the edge's ``metadata`` purely as an
    audit trail (this recovery pass vs. organic resolution) — the caller
    is responsible for having already filtered to whatever confidence
    threshold they trust before calling this.

    Returns ``{"dry_run": bool, "applied": int, "skipped": [...],
    "changes": [{"id", "org", "session_source_id", "turn", "confidence"}, ...]}``.
    """
    from .models import Edge, new_id

    changes: list[dict] = []
    skipped: list[dict] = []
    by_org: dict[str, list[dict]] = {}

    for u in updates:
        note_id = u["id"]
        session_source_id = u["session_source_id"]
        turn = u["turn"]
        confidence = u.get("confidence")

        hit = locate_source_org(note_id)
        if hit is None:
            skipped.append({"id": note_id, "reason": "not found in any org"})
            continue
        if hit["type"] != "note":
            skipped.append({
                "id": note_id,
                "reason": f"type={hit['type']!r}, not a note",
            })
            continue
        org = hit["org"]
        full_id = hit["id"]

        db = _open(org)
        try:
            existing = db.conn.execute(
                "SELECT id FROM edges WHERE source_id = ? AND relation = 'conceived_at' LIMIT 1",
                (full_id,),
            ).fetchone()
        finally:
            db.close()
        if existing is not None:
            skipped.append({
                "id": note_id,
                "reason": "already has a conceived_at edge",
            })
            continue

        changes.append({
            "id": full_id, "org": org,
            "session_source_id": session_source_id, "turn": turn,
            "confidence": confidence,
        })
        by_org.setdefault(org, []).append({
            "id": full_id, "session_source_id": session_source_id,
            "turn": turn, "confidence": confidence,
        })

    if dry_run:
        return {"dry_run": True, "applied": 0, "skipped": skipped, "changes": changes}

    applied = 0
    for org, items in by_org.items():
        db = _open(org)
        try:
            for item in items:
                db.insert_edge(Edge(
                    id=new_id(),
                    source_id=item["id"],
                    source_type="source",
                    target_id=item["session_source_id"],
                    target_type="source",
                    relation="conceived_at",
                    metadata={
                        "turns": {"from": item["turn"], "to": item["turn"]},
                        "confidence": item["confidence"],
                        "recovery": "uuid-grep-backfill-2026-07-19",
                    },
                ))
                applied += 1
            db.commit()
        finally:
            db.close()

    return {"dry_run": False, "applied": applied, "skipped": skipped, "changes": changes}


def resolve_source_strict(
    source_id: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
) -> dict | list[dict] | None:
    """Strict resolver — own-first, then peers (public surface only).

    Returns the source dict, ``None`` (not found), or a list (ambiguous
    prefix on one scope). Ambiguity is resolved per-scope: an exact hit
    in own-org wins over a peer prefix match; ambiguity within a single
    scope surfaces as a list like in the single-DB world.

    Scopeless callers (dashboard operator UI, host terminal — no org
    kwarg / contextvar / GRAPH_ORG / GRAPH_DB) scan every org as
    own-surface, no publication_state filter. Scoped callers keep the
    peer-public-surface contract.
    """
    found = _resolve_source_strict(source_id, org=org, peers=peers)
    if isinstance(found, list):
        return [_for_agent(row) for row in found]
    return found if found is None else _for_agent(found)


def _resolve_source_strict(
    source_id: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
) -> dict | list[dict] | None:
    resolved_org = _resolve_org(org)

    if _global_scope_active(resolved_org, None):
        return _scan_orgs_for_row(lambda d: d.resolve_source_strict(source_id))

    db = _open(org)
    try:
        own = db.resolve_source_strict(source_id)
    finally:
        db.close()
    if own is not None:
        if isinstance(own, dict):
            own.setdefault("org", resolved_org or "")
            return own
        # Ambiguous in own org — surface the list untouched so the caller
        # can ask the user to disambiguate without surfacing peer data.
        for r in own:
            r.setdefault("org", resolved_org or "")
        return own

    for peer in sorted(resolve_peers(resolved_org, peers)):
        peer_db = open_peer_db(peer)
        if peer_db is None:
            continue
        hit = peer_db.resolve_source_strict(source_id)
        if hit is None:
            continue
        if isinstance(hit, dict):
            if hit.get("publication_state") not in PEER_VISIBLE_STATES:
                continue
            hit["org"] = peer
            return hit
        visible = [
            h for h in hit
            if h.get("publication_state") in PEER_VISIBLE_STATES
        ]
        if not visible:
            continue
        for h in visible:
            h["org"] = peer
        if len(visible) == 1:
            return visible[0]
        return visible
    return None


def _derive_attachment_disk_path(att: dict) -> str | None:
    """Current-frame on-disk path for an attachment, from its content address.

    Attachments are content-addressed: the file lives at
    ``attachment_store_root(org)/<hash[:2]>/<hash><ext>`` (see
    :func:`_store_attachment_db`). The stored ``file_path`` is whatever
    absolute frame the writer observed — ``/app/data/…`` (a container),
    ``/opt/autonomy/data/…`` (the host), or a pre-cutover ``/home/jeremy/…``
    path — all naming the same file but each resolving only in that frame.
    Rederiving from the hash makes the path correct in THIS process's frame no
    matter who wrote it, so the read never depends on the stored value being
    right (it is used only for its frame-independent extension).
    """
    h = att.get("hash")
    if not h:
        return att.get("file_path")
    org = att.get("org") or None
    # The extension is not in the hash; it lives in the frame-independent
    # basename. Prefer the stored path's suffix, then the original filename's,
    # so this keeps working if the file_path column is later dropped.
    ext = (
        Path(str(att.get("file_path") or "")).suffix
        or Path(str(att.get("filename") or "")).suffix
    )
    # Two content-addressed roots hold bytes on this machine, both sharded
    # ``<root>/<hash[:2]>/<hash><ext>``: the upload store this process writes
    # (attach_file) and the fleet blob store where bytes that ARRIVED BY SYNC
    # are installed (tools/network/fleet_sync/materialize.production_blob_store).
    # An attachment row replicated from another member's machine has its file
    # only in the second, so a read that knew only the first served 404s for
    # every synced attachment.
    roots = (attachment_store_root(org), fleet_blob_store_root(org))
    candidate = roots[0] / h[:2] / f"{h}{ext}"
    for root in roots:
        shard = root / h[:2]
        exact = shard / f"{h}{ext}"
        if exact.exists():
            return str(exact)
        # Extension mismatch (or a dropped file_path column) never hides a
        # present file: find the blob by hash.
        try:
            for match in sorted(shard.glob(f"{h}*")):
                return str(match)
        except OSError:
            pass
    return str(candidate)


def get_attachment(
    attachment_id: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
) -> dict | None:
    """Resolve an attachment row and re-root its ``file_path`` to this frame.

    Thin wrapper over :func:`_get_attachment_row`: every consumer — the direct
    ``/api/attachment`` endpoint, the relay share-link path (via
    :func:`note_slot_attachments`), and :func:`download_attachment` — reads the
    blob through this one function, so deriving the current-frame path here (see
    :func:`_derive_attachment_disk_path`) fixes all of them at once, for
    existing and future rows, with no data migration.
    """
    found = _get_attachment(attachment_id, org=org, peers=peers)
    if isinstance(found, list):
        return [_for_agent(row) for row in found]
    return found if found is None else _for_agent(found)


def _get_attachment(
    attachment_id: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
) -> dict | None:
    row = _get_attachment_row(attachment_id, org=org, peers=peers)
    if isinstance(row, dict):
        return {**row, "file_path": _derive_attachment_disk_path(row)}
    if isinstance(row, list):
        return [{**r, "file_path": _derive_attachment_disk_path(r)} for r in row]
    return row


def _get_attachment_row(
    attachment_id: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
) -> dict | None:
    """Get an attachment row by ID prefix — own-first, then peers.

    Own-org returns the attachment unconditionally. Peer attachments are
    only visible when their parent source's ``publication_state`` is in
    :data:`PEER_VISIBLE_STATES` (orphan attachments with no ``source_id``
    are skipped cross-org — their visibility can't be derived).

    Scopeless callers scan every org as own-surface; no parent-state
    filter (operator UI sees all).
    """
    resolved_org = _resolve_org(org)

    if _global_scope_active(resolved_org, None):
        return _scan_orgs_for_row(lambda d: d.get_attachment(attachment_id))

    db = _open(org)
    try:
        att = db.get_attachment(attachment_id)
    finally:
        db.close()
    if att is not None:
        att.setdefault("org", resolved_org or "")
        return att

    for peer in sorted(resolve_peers(resolved_org, peers)):
        peer_db = open_peer_db(peer)
        if peer_db is None:
            continue
        att = peer_db.get_attachment(attachment_id)
        if att is None:
            continue
        parent_id = att.get("source_id")
        if not parent_id:
            # Orphan attachment cross-org: no way to derive visibility.
            continue
        parent = peer_db.get_source(parent_id)
        if parent is None:
            continue
        if parent.get("publication_state") not in PEER_VISIBLE_STATES:
            continue
        att["org"] = peer
        return att
    return None


def resolve_attachment_strict(
    attachment_id: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
) -> dict | list[dict] | None:
    """Resolve an attachment ID exact-first and preserve prefix ambiguity.

    Visibility mirrors :func:`get_attachment`: the caller's own org has its
    full surface, while peer candidates require a published/canonical parent.
    """
    found = _resolve_attachment_strict(attachment_id, org=org, peers=peers)
    if isinstance(found, list):
        return [_for_agent(row) for row in found]
    return found if found is None else _for_agent(found)


def _resolve_attachment_strict(
    attachment_id: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
) -> dict | list[dict] | None:
    resolved_org = _resolve_org(org)

    def _tag(result, slug: str):
        if isinstance(result, dict):
            result.setdefault("org", slug)
        elif isinstance(result, list):
            for row in result:
                row.setdefault("org", slug)
        return result

    if _global_scope_active(resolved_org, None):
        from .cross_org import all_store_slugs

        prefix_hits: list[dict] = []
        for slug in all_store_slugs():
            slug_db = open_peer_db(slug)
            if slug_db is None:
                continue
            hit = slug_db.resolve_attachment_strict(attachment_id)
            if hit is None:
                continue
            _tag(hit, slug)
            rows = [hit] if isinstance(hit, dict) else hit
            for row in rows:
                if row["id"] == attachment_id:
                    return row
            prefix_hits.extend(rows)
        if len(prefix_hits) == 1:
            return prefix_hits[0]
        return prefix_hits or None

    db = _open(org)
    try:
        own = db.resolve_attachment_strict(attachment_id)
    finally:
        db.close()
    if own is not None:
        return _tag(own, resolved_org or "")

    for peer in sorted(resolve_peers(resolved_org, peers)):
        peer_db = open_peer_db(peer)
        if peer_db is None:
            continue
        hit = peer_db.resolve_attachment_strict(attachment_id)
        if hit is None:
            continue
        rows = [hit] if isinstance(hit, dict) else hit
        visible: list[dict] = []
        for row in rows:
            parent_id = row.get("source_id")
            parent = peer_db.get_source(parent_id) if parent_id else None
            if parent and parent.get("publication_state") in PEER_VISIBLE_STATES:
                row["org"] = peer
                visible.append(row)
        if len(visible) == 1:
            return visible[0]
        if visible:
            return visible
    return None


def download_attachment(
    attachment_id: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
) -> bytes:
    """Read attachment bytes after the caller resolves a unique ID."""
    att = get_attachment(attachment_id, org=org, peers=peers)
    if att is None:
        raise FileNotFoundError(f"attachment {attachment_id!r} not found")
    file_path = Path(att["file_path"])
    if not file_path.is_absolute():
        file_path = Path(__file__).resolve().parents[2] / file_path
    if not file_path.is_file():
        raise FileNotFoundError(f"attachment file missing: {file_path}")
    return file_path.read_bytes()


def list_attachments(
    source_id: str | None = None,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
    limit: int = 50,
) -> list[dict]:
    """List attachments, optionally filtered by source_id.

    Scopeless callers union across every org DB.
    """
    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        return [_for_agent(row) for row in _union_across_orgs(
            lambda d: d.list_attachments(source_id=source_id, limit=limit)
        )]
    db = _open(org)
    try:
        return db.list_attachments(source_id=source_id, limit=limit)
    finally:
        db.close()


def waiting_attachments(
    source_id: str | None = None,
    *,
    attachment_id: str | None = None,
    org: str | None = None,
) -> list[dict]:
    """Attachments another computer has named and whose files haven't come
    here yet: those of one source, or the one with this id (or prefix).
    Scoped like :func:`list_attachments`.

    ``needs_direct`` is true for a file too large for the relay."""
    from tools.network.fleet_sync.blob_transport import waiting_files
    from tools.network.fleet_sync_scheduler import RELAY_FILE_MAX_BYTES

    def matching(db) -> list[dict]:
        return [
            {**row, "needs_direct": row["size_bytes"] > RELAY_FILE_MAX_BYTES}
            for row in waiting_files(db.conn)
            if (source_id is None or row["source_id"] == source_id)
            and (attachment_id is None or row["id"].startswith(attachment_id))
        ]

    if _global_scope_active(_resolve_org(org), None):
        return [_for_agent(row) for row in _union_across_orgs(matching)]
    db = _open(org)
    try:
        return matching(db)
    finally:
        db.close()


_CROSS_ORG_LIST_SLOP = 10


def list_sources(
    *,
    org: str | None = None,
    peers: list[str] | None = None,
    only_org: str | None = None,
    limit: int = 50,
    source_type: str | None = None,
    since: str | None = None,
    until: str | None = None,
    author: str | None = None,
    tags: list[str] | None = None,
    states: list[str] | None = None,
    include_raw: bool = False,
    session_source_ids: list[str] | None = None,
    session_author_pattern: str | None = None,
) -> list[dict]:
    """List sources, merged chronologically across own + peers.

    Per graph://bcce359d-a1d § Merge algorithms: fetch ``limit + slop``
    rows from each DB, merge-sort by ``created_at`` DESC, truncate to
    limit. Each row is annotated with ``org`` (origin slug). Peer DBs
    are always clamped to ``published``/``canonical``.

    ``only_org`` pins the listing to a single org (own slug or a peer).
    """
    return [_for_agent(row) for row in (
        _list_sources(org=org, peers=peers, only_org=only_org, limit=limit,
        source_type=source_type, since=since, until=until, author=author, tags=tags,
        states=states, include_raw=include_raw, session_source_ids=session_source_ids,
        session_author_pattern=session_author_pattern)
    )]


def _list_sources(
    *,
    org: str | None = None,
    peers: list[str] | None = None,
    only_org: str | None = None,
    limit: int = 50,
    source_type: str | None = None,
    since: str | None = None,
    until: str | None = None,
    author: str | None = None,
    tags: list[str] | None = None,
    states: list[str] | None = None,
    include_raw: bool = False,
    session_source_ids: list[str] | None = None,
    session_author_pattern: str | None = None,
) -> list[dict]:
    resolved_org = _resolve_org(org)
    per_db_limit = limit + _CROSS_ORG_LIST_SLOP

    if _global_scope_active(resolved_org, only_org):
        # GLOBAL caller: list every org as own-surface, no peer filter,
        # chronological merge across all of them. Pooled handles — don't
        # close them.
        merged: list[dict] = []
        for slug, slug_db in _iter_org_dbs():
            rows = slug_db.list_sources(
                source_type=source_type, limit=per_db_limit,
                since=since, until=until, author=author, tags=tags,
                states=states, include_raw=include_raw,
                session_source_ids=session_source_ids,
                session_author_pattern=session_author_pattern,
            )
            for r in rows:
                r["org"] = slug
            merged.extend(rows)
        merged.sort(key=lambda r: (r.get("created_at") or ""), reverse=True)
        return merged[:limit]

    if only_org is not None:
        if only_org == resolved_org:
            db = _open(org)
            try:
                rows = db.list_sources(
                    source_type=source_type, limit=limit,
                    since=since, until=until, author=author, tags=tags,
                    states=states, include_raw=include_raw,
                    session_source_ids=session_source_ids,
                    session_author_pattern=session_author_pattern,
                )
            finally:
                db.close()
            for r in rows:
                r.setdefault("org", resolved_org or "")
            return rows
        peer_db = open_peer_db(only_org) if follow_reaches(only_org, resolved_org) else None
        if peer_db is None:
            return []
        rows = peer_db.list_sources(
            source_type=source_type, limit=limit,
            since=since, until=until, author=author, tags=tags,
            states=list(PEER_VISIBLE_STATES),
        )
        for r in rows:
            r.setdefault("org", only_org)
        return rows

    resolved_peers = resolve_peers(resolved_org, peers)

    def fetch_own(db: GraphDB) -> list[dict]:
        return db.list_sources(
            source_type=source_type, limit=per_db_limit,
            since=since, until=until, author=author, tags=tags,
            states=states, include_raw=include_raw,
            session_source_ids=session_source_ids,
            session_author_pattern=session_author_pattern,
        )

    def fetch_peer(db: GraphDB, _slug: str) -> list[dict]:
        return db.list_sources(
            source_type=source_type, limit=per_db_limit,
            since=since, until=until, author=author, tags=tags,
            states=list(PEER_VISIBLE_STATES),
        )

    org_lists = run_across_orgs(
        resolved_org, resolved_peers, fetch_own, fetch_peer,
    )
    if not resolved_peers:
        rows = org_lists[0][1] if org_lists else []
        for r in rows:
            r.setdefault("org", resolved_org or "")
        return rows[:limit]
    return chronological_merge(org_lists, limit=limit, time_field="created_at")


def list_notes(
    *,
    org: str | None = None,
    peers: list[str] | None = None,
    only_org: str | None = None,
    since: str | None = None,
    tags: list[str] | None = None,
    limit: int = 50,
) -> list[dict]:
    """List note-type sources (chronological, optional time/tag filters).

    Peers only contribute ``published``/``canonical`` rows — raw notes
    (pitfalls, everyday session notes) stay org-internal. This is the
    "ship-hot-takes-to-peers only when curated" contract.
    """
    return list_sources(
        org=org,
        peers=peers,
        only_org=only_org,
        limit=limit,
        source_type="note",
        since=since,
        tags=tags,
    )


def list_collab_sources(
    *,
    org: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """List collab-tagged sources ranked by activity.

    Scopeless callers union across every org DB.
    """
    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        return _union_across_orgs(lambda d: d.list_collab_sources(limit=limit))
    db = _open(org)
    try:
        return db.list_collab_sources(limit=limit)
    finally:
        db.close()


def list_collab_topics(
    *,
    org: str | None = None,
) -> list[dict]:
    """List tag taxonomy entries (name + description + counts).

    Today returns rows from the ``tags`` table. Empty list if table absent.
    Scopeless callers union across every org DB.
    """
    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        return _union_across_orgs(lambda d: d.list_tags(limit=200))
    db = _open(org)
    try:
        return db.list_tags(limit=200)
    finally:
        db.close()


def list_attention(
    *,
    org: str | None = None,
    since: str | None = None,
    search: str | None = None,
    last: int | None = None,
    session: str | None = None,
    context: int = 0,
) -> list[dict]:
    """List human input ('attention') across sessions.

    Scopeless callers union across every org DB, then re-sort and re-limit
    globally. Scoped callers read only their own org.
    """
    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        merged: list[dict] = []
        for slug, slug_db in _iter_org_dbs():
            # Any row within the global top-`last` must also rank within
            # its own org's top-`last` (an org can't contribute more than
            # `last` rows above it), so per-org top-`last` is sufficient —
            # no slop needed. _query_attention returns per-org rows in
            # chronological (ascending) order when `last` is set; flip
            # back to descending so the cross-org merge sorts cleanly.
            rows = _query_attention(
                slug_db, since=since, search=search, last=last,
                session=session, context=context,
            )
            if last:
                rows = list(reversed(rows))
            for r in rows:
                if isinstance(r, dict):
                    r.setdefault("org", slug)
            merged.extend(rows)
        merged.sort(key=lambda r: (r.get("created_at") or ""), reverse=True)
        if last:
            merged = merged[:last]
            merged.reverse()
        return merged
    db = _open(org)
    try:
        return _query_attention(
            db,
            since=since,
            search=search,
            last=last,
            session=session,
            context=context,
        )
    finally:
        db.close()


def get_recent_turns(
    source_id: str,
    *,
    org: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """Get recent turns of a source. Used by primer/context flows.

    Scopeless callers scan every org DB for the source.
    """
    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        # Unique source IDs live in one org; scan and return the first hit's turns.
        for _slug, slug_db in _iter_org_dbs():
            if slug_db.get_source(source_id) is not None:
                return slug_db.get_recent_turns(source_id, limit=limit)
        return []
    db = _open(org)
    try:
        return db.get_recent_turns(source_id, limit=limit)
    finally:
        db.close()


def get_session(
    session_id: str,
    *,
    org: str | None = None,
) -> dict | None:
    """Get a session-type source by id or session_id metadata.

    Scopeless callers scan every org. ``session_id`` may be the source
    id, a tmux name, or a session_uuid.
    """
    def _probe(db: GraphDB) -> dict | None:
        src = db.get_source(session_id)
        if src and src.get("type") == "session":
            return src
        row = db.conn.execute(
            "SELECT * FROM sources WHERE type = 'session' AND ("
            "  json_extract(metadata, '$.session_id') = ?"
            "  OR json_extract(metadata, '$.session_uuid') = ?"
            "  OR json_extract(metadata, '$.tmux_session') = ?"
            "  OR json_extract(metadata, '$.container_name') = ?"
            ") LIMIT 1",
            (session_id,) * 4,
        ).fetchone()
        return dict(row) if row else None

    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        return _scan_orgs_for_row(_probe)
    db = _open(org)
    try:
        # session_id may be the source id, a tmux name, or a session_uuid.
        # Try direct source first; fall back to metadata lookup.
        src = db.get_source(session_id)
        if src and src.get("type") == "session":
            return src
        row = db.conn.execute(
            "SELECT * FROM sources WHERE type = 'session' AND ("
            "  json_extract(metadata, '$.session_id') = ?"
            "  OR json_extract(metadata, '$.session_uuid') = ?"
            "  OR json_extract(metadata, '$.tmux_session') = ?"
            "  OR json_extract(metadata, '$.container_name') = ?"
            ") LIMIT 1",
            (session_id,) * 4,
        ).fetchone()
        return dict(row) if row else None
    finally:
        db.close()


def stream_get(
    tag: str,
    *,
    org: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """Return notes tagged with ``tag`` as a chronological feed.

    Each item carries the projection the dashboard streams view expects:
    id, title (cleaned), created_at, author, tags, source_type, preview.
    """
    sources = list_sources(
        org=org,
        tags=[tag],
        limit=limit,
        source_type="note",
    )
    items = []
    for s in sources:
        meta = s.get("metadata") or {}
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except (json.JSONDecodeError, TypeError):
                meta = {}
        raw_title = s.get("title") or ""
        clean_title = raw_title.lstrip("# ").split("\n")[0][:80]
        items.append({
            "id": s["id"],
            "title": clean_title,
            "created_at": s.get("created_at", ""),
            "author": meta.get("author", ""),
            "tags": meta.get("tags", []),
            "source_type": s.get("type", "note"),
            "preview": raw_title[:200],
        })
    return items[offset:]


def count_active_streams(
    *,
    org: str | None = None,
) -> int:
    """Return the count of distinct tags across all notes.

    Scopeless callers union the tag set across every org (counting
    distinct tags post-union, not summing per-org).
    """
    sql = (
        "SELECT DISTINCT value AS tag "
        "FROM sources, json_each(json_extract(sources.metadata, '$.tags')) "
        "WHERE sources.type = 'note'"
    )
    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        tags: set[str] = set()
        for _slug, slug_db in _iter_org_dbs():
            for r in slug_db.conn.execute(sql):
                t = r["tag"]
                if t:
                    tags.add(t)
        return len(tags)
    db = _open(org)
    try:
        rows = db.conn.execute(sql).fetchall()
        return len({r["tag"] for r in rows if r["tag"]})
    finally:
        db.close()


def streams_summary(
    *,
    org: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """Summarize active tag streams: tag, count, description, last_active.

    Scopeless callers aggregate across every org (count and last_active
    are summed / taken-as-max over all orgs; description wins by
    first-seen).
    """
    def _collect(db: GraphDB) -> tuple[list, dict[str, str]]:
        rows = db.conn.execute(
            """SELECT metadata, created_at FROM sources
               WHERE type = 'note' AND json_extract(metadata, '$.tags') IS NOT NULL"""
        ).fetchall()
        descs: dict[str, str] = {}
        try:
            for r2 in db.conn.execute("SELECT name, description FROM tags"):
                descs[r2["name"]] = r2["description"] or ""
        except Exception:
            pass
        return [dict(r) for r in rows], descs

    resolved_org = _resolve_org(org)
    tag_desc: dict[str, str] = {}
    rows: list = []
    if _global_scope_active(resolved_org, None):
        for _slug, slug_db in _iter_org_dbs():
            r_rows, r_desc = _collect(slug_db)
            rows.extend(r_rows)
            for k, v in r_desc.items():
                tag_desc.setdefault(k, v)
    else:
        db = _open(org)
        try:
            rows, tag_desc = _collect(db)
        finally:
            db.close()

    tag_counts: dict[str, int] = {}
    tag_last: dict[str, str] = {}
    for r in rows:
        try:
            meta = json.loads(r["metadata"]) if isinstance(r["metadata"], str) else (r["metadata"] or {})
            created = r["created_at"] or ""
            for t in meta.get("tags", []):
                if isinstance(t, str):
                    tag_counts[t] = tag_counts.get(t, 0) + 1
                    if created > tag_last.get(t, ""):
                        tag_last[t] = created
        except (json.JSONDecodeError, TypeError):
            continue
    streams = sorted(tag_counts.items(), key=lambda x: -x[1])[:limit]
    return [
        {"tag": t, "count": c, "description": tag_desc.get(t, ""), "last_active": tag_last.get(t, "")}
        for t, c in streams
    ]


def resolve_embed(
    embed_id: str,
    *,
    org: str | None = None,
    version: str | None = None,
) -> dict | None:
    """Resolve a ![[id]] embed reference for the dashboard renderer.

    Returns a dict describing the embed (rich-content note, plain note, or
    attachment), or ``None`` if not found. See ``api_resolve_embed`` for the
    response shape.

    Scopeless callers scan every org DB; embed IDs are UUIDs so the
    first hit wins.
    """
    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        # Find which org owns the source or attachment; then call ourselves
        # pinned to that org so the rich-content / version lookup runs
        # against the correct DB.
        for slug, slug_db in _iter_org_dbs():
            if slug_db.get_source(embed_id) is not None or slug_db.get_attachment(embed_id) is not None:
                return resolve_embed(embed_id, org=slug, version=version)
        return None
    db = _open(org)
    try:
        source = db.get_source(embed_id)
        if source:
            meta = source.get("metadata") or {}
            if isinstance(meta, str):
                try:
                    meta = json.loads(meta)
                except (json.JSONDecodeError, TypeError):
                    meta = {}
            if meta.get("rich_content"):
                if version:
                    versioned_key = f"{source['id']}@{version}"
                else:
                    row = db.conn.execute(
                        "SELECT * FROM attachments WHERE source_id LIKE ? ORDER BY created_at DESC LIMIT 1",
                        (f"{source['id']}@%",),
                    ).fetchone()
                    versioned_key = dict(row)["source_id"] if row else None
                att = None
                if versioned_key:
                    att_row = db.conn.execute(
                        "SELECT * FROM attachments WHERE source_id = ? LIMIT 1",
                        (versioned_key,),
                    ).fetchone()
                    if att_row:
                        att = dict(att_row)
                entries = db.get_source_content(source["id"])
                alt_text = entries[0]["content"] if entries else ""
                return {
                    "type": "rich-content",
                    "id": source["id"],
                    "title": source.get("title", ""),
                    "attachment_url": f"/api/attachment/{att['id'][:12]}" if att else None,
                    "alt_text": alt_text,
                    "mime_type": "text/html",
                }
            entries = db.get_source_content(source["id"])
            content = entries[0]["content"] if entries else ""
            return {
                "type": "note",
                "id": source["id"],
                "title": source.get("title", ""),
                "content": content,
            }
        att = db.get_attachment(embed_id)
        if att:
            return {
                "type": "attachment",
                "id": att["id"],
                "filename": att["filename"],
                "attachment_url": f"/api/attachment/{att['id'][:12]}",
                "alt_text": att.get("alt_text") or "",
                "mime_type": att.get("mime_type") or "application/octet-stream",
            }
        return None
    finally:
        db.close()


def list_journal_entries(
    *,
    org: str | None = None,
    since: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """List journal-type sources with the dashboard's three-zoom-level shape.

    Scopeless callers union across every org DB.
    """
    def _entries(db: GraphDB) -> list[dict]:
        sources = db.list_sources(source_type="journal", since=since, limit=limit)
        out = []
        for s in sources:
            meta = s.get("metadata") or {}
            if isinstance(meta, str):
                try:
                    meta = json.loads(meta)
                except (json.JSONDecodeError, TypeError):
                    meta = {}
            if not isinstance(meta, dict):
                meta = {}
            rows = db.conn.execute(
                "SELECT content FROM thoughts WHERE source_id = ? AND turn_number = 1",
                (s["id"],),
            ).fetchall()
            normal = rows[0]["content"] if rows else ""
            out.append({
                "id": s["id"],
                "compact": s.get("title", ""),
                "normal": normal,
                "expanded": meta.get("expanded", ""),
                "timestamp_start": meta.get("timestamp_start", ""),
                "timestamp_end": meta.get("timestamp_end", ""),
                "entry_type": meta.get("entry_type", ""),
                "created_at": s.get("created_at", ""),
                "source_session_id": meta.get("source_session_id", ""),
            })
        return out

    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        return _union_across_orgs(_entries)
    db = _open(org)
    try:
        return _entries(db)
    finally:
        db.close()


def get_comment(
    comment_id: str,
    *,
    org: str | None = None,
) -> dict | None:
    """Look up a note comment by id (or id prefix).

    Scopeless callers scan every org DB.
    """
    def _probe(db: GraphDB) -> dict | None:
        row = db.conn.execute(
            "SELECT * FROM note_comments WHERE id = ? OR id LIKE ?",
            (comment_id, f"{comment_id}%"),
        ).fetchone()
        return _public_comment(dict(row)) if row else None

    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        return _scan_orgs_for_row(_probe)
    db = _open(org)
    try:
        return _probe(db)
    finally:
        db.close()


# ── Write paths ──────────────────────────────────────────────


def _resolve_source_home(
    source_id: str,
    *,
    org: str | None,
) -> str | None:
    """Find which org owns ``source_id``. Returns slug or ``None`` if absent.

    Per graph://bcce359d-a1d § Cross-org write semantics: writes always
    target the source's home org. Scopeless callers auto-derive; explicit
    callers that mismatch raise :class:`CrossOrgWriteError`. This helper
    returns the home slug so the callers can route the write accordingly.
    """
    resolved_org = _resolve_org(org) or ""
    db = _open(org)
    try:
        row = db.get_source(source_id)
        if row is not None:
            moved = row.get("moved_to_org")
            if moved:
                return moved
            return resolved_org
    finally:
        db.close()

    for peer in sorted(resolve_peers(resolved_org or None, None)):
        peer_db = open_peer_db(peer)
        if peer_db is None:
            continue
        row = peer_db.get_source(source_id)
        if row is not None:
            moved = row.get("moved_to_org")
            if moved:
                return moved
            return peer
    return None


def _assert_own_source(
    source_id: str,
    *,
    org: str | None,
) -> None:
    """Refuse mutations against peer-origin sources when caller is
    explicit (graph://bcce359d-a1d).

    * Scopeless caller + peer source → silently permitted (auto-derive).
    * Explicit caller + peer source → :class:`CrossOrgWriteError`.
    * Source absent everywhere → silently fall through; downstream write
      will raise its own not-found error.
    """
    resolved_org = _resolve_org(org)
    home = _resolve_source_home(source_id, org=org)
    if home is None:
        return
    # Caller-explicit mismatch → reject. Scopeless falls through so the
    # caller can redirect the write to the home DB.
    if resolved_org and home != resolved_org:
        raise CrossOrgWriteError(source_id, home)


def _write_org_for_source(
    source_id: str,
    *,
    org: str | None,
) -> str | None:
    """Compute the effective write org for mutations targeting ``source_id``.

    Mirrors the spec's cross-org write semantics:

    * Explicit caller mismatching the source's home → raise.
    * Scopeless caller + peer source → peer slug (auto-derive).
    * Own-org source → caller slug (or ``None`` for pinned ``GRAPH_DB``).
    * Source absent everywhere → return caller's slug unchanged so the
      downstream write raises its own not-found.
    """
    resolved_org = _resolve_org(org)
    home = _resolve_source_home(source_id, org=org)
    if home is None:
        return org
    if resolved_org and home != resolved_org:
        raise CrossOrgWriteError(source_id, home)
    # Scopeless caller: auto-derive to home. Own-org hit: stick with caller.
    if not resolved_org and home:
        return home
    return org


def _assert_own_comment(
    comment_id: str,
    *,
    org: str | None,
) -> None:
    """Same rule as :func:`_assert_own_source` but for note comments."""
    resolved_org = _resolve_org(org)
    db = _open(org)
    try:
        row = db.conn.execute(
            "SELECT 1 FROM note_comments WHERE id = ? OR id LIKE ? LIMIT 1",
            (comment_id, f"{comment_id}%"),
        ).fetchone()
        if row is not None:
            return
    finally:
        db.close()

    for peer in sorted(resolve_peers(resolved_org, None)):
        peer_db = open_peer_db(peer)
        if peer_db is None:
            continue
        peer_row = peer_db.conn.execute(
            "SELECT 1 FROM note_comments WHERE id = ? OR id LIKE ? LIMIT 1",
            (comment_id, f"{comment_id}%"),
        ).fetchone()
        if peer_row is not None:
            raise CrossOrgWriteError(comment_id, peer)


def add_tag(
    source_id: str,
    tag: str,
    *,
    org: str | None = None,
) -> bool:
    """Add a tag to a source. Returns True if newly added, False if already present.

    Scopeless caller: auto-derive write to the source's home org.
    Explicit caller + peer source: :class:`CrossOrgWriteError`.
    """
    write_org = _write_org_for_source(source_id, org=org)
    db = _open(write_org)
    try:
        return db.add_source_tag(source_id, tag)
    finally:
        db.close()


def remove_tag(
    source_id: str,
    tag: str,
    *,
    org: str | None = None,
) -> bool:
    """Remove a tag from a source. Returns True if removed, False if not present.

    Cross-org semantics identical to :func:`add_tag`.
    """
    write_org = _write_org_for_source(source_id, org=org)
    db = _open(write_org)
    try:
        return db.remove_source_tag(source_id, tag)
    finally:
        db.close()


def withdraw_note(
    source_id: str,
    *,
    org: str | None = None,
) -> dict:
    """Withdraw (hide) a source — reversible ``deprecated`` flag flip.

    The record and any links to/from it are untouched and still resolve
    directly (``graph read``); only search and listings hide it. Cross-org
    semantics identical to :func:`add_tag`.
    """
    write_org = _write_org_for_source(source_id, org=org)
    db = _open(write_org)
    try:
        resolved = db.get_source(source_id)
        if resolved is None:
            raise LookupError(f"No source found matching '{source_id}'")
        return db.withdraw_source(resolved["id"])
    finally:
        db.close()


_COMMENT_ANCHOR_TOP_FIELDS = {
    "v", "kind", "note_version", "projection", "quote", "position",
}
_COMMENT_ANCHOR_QUOTE_FIELDS = {"exact", "prefix", "suffix"}
_COMMENT_ANCHOR_POSITION_FIELDS = {"start", "end"}


def _utf16_code_units(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _validated_comment_anchor(anchor: object) -> dict | None:
    """Validate and normalize the selected-text anchor v1 contract."""
    if anchor is None:
        return None
    if not isinstance(anchor, dict):
        raise ValueError("comment anchor must be an object")
    if set(anchor) != _COMMENT_ANCHOR_TOP_FIELDS:
        raise ValueError("comment anchor has unknown or missing fields")
    if anchor.get("v") != 1 or anchor.get("kind") != "text_quote":
        raise ValueError("comment anchor must be text_quote v1")
    if anchor.get("projection") != "visible_text_v1":
        raise ValueError("comment anchor projection must be visible_text_v1")

    note_version = anchor.get("note_version")
    if (
        isinstance(note_version, bool)
        or not isinstance(note_version, int)
        or note_version < 1
    ):
        raise ValueError("comment anchor note_version must be an integer >= 1")

    quote = anchor.get("quote")
    if not isinstance(quote, dict) or set(quote) != _COMMENT_ANCHOR_QUOTE_FIELDS:
        raise ValueError("comment anchor quote has unknown or missing fields")
    exact = quote.get("exact")
    prefix = quote.get("prefix")
    suffix = quote.get("suffix")
    if not isinstance(exact, str) or not exact.strip():
        raise ValueError("comment anchor exact quote must be non-empty text")
    if _utf16_code_units(exact) > 4096:
        raise ValueError("comment anchor exact quote exceeds 4096 UTF-16 code units")
    for label, value in (("prefix", prefix), ("suffix", suffix)):
        if not isinstance(value, str):
            raise ValueError(f"comment anchor {label} must be text")
        if _utf16_code_units(value) > 64:
            raise ValueError(
                f"comment anchor {label} exceeds 64 UTF-16 code units"
            )

    position = anchor.get("position")
    if (
        not isinstance(position, dict)
        or set(position) != _COMMENT_ANCHOR_POSITION_FIELDS
    ):
        raise ValueError("comment anchor position has unknown or missing fields")
    start = position.get("start")
    end = position.get("end")
    if any(isinstance(value, bool) or not isinstance(value, int)
           for value in (start, end)):
        raise ValueError("comment anchor positions must be integers")
    if start < 0 or end <= start:
        raise ValueError("comment anchor position must satisfy 0 <= start < end")
    if end - start != _utf16_code_units(exact):
        raise ValueError("comment anchor position length must match exact quote")

    return {
        "v": 1,
        "kind": "text_quote",
        "note_version": note_version,
        "projection": "visible_text_v1",
        "quote": {"exact": exact, "prefix": prefix, "suffix": suffix},
        "position": {"start": start, "end": end},
    }


def _public_comment(comment: dict) -> dict:
    """Return the stable API shape and hide the storage representation."""
    out = dict(comment)
    raw_anchor = out.pop("anchor_json", None)
    anchor = suggestion = None
    if isinstance(raw_anchor, str) and raw_anchor:
        try:
            stored = json.loads(raw_anchor)
            if isinstance(stored, dict) and stored.get("v") == 2:
                suggestion = note_suggestions.public(note_suggestions.validate(stored))
            else:
                anchor = _validated_comment_anchor(stored)
        except (ValueError, TypeError, json.JSONDecodeError):
            anchor = suggestion = None
    out["anchor"] = anchor
    out["suggestion"] = suggestion
    return out


def add_comment(
    source_id: str,
    content: str,
    *,
    org: str | None = None,
    actor: str = "user",
    persona_id: str | None = None,
    session_id: str | None = None,
    anchor: dict | None = None,
) -> dict:
    """Add a comment to a note. Returns the inserted row.

    Scopeless caller: auto-derive to the note's home org (so comments
    land where the note author can see them). Explicit caller + peer note:
    :class:`CrossOrgWriteError`.
    """
    write_org = _write_org_for_source(source_id, org=org)
    normalized_anchor = _validated_comment_anchor(anchor)
    anchor_json = (
        json.dumps(
            normalized_anchor, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"),
        )
        if normalized_anchor is not None
        else None
    )
    db = _open(write_org)
    try:
        comment = db.insert_comment(
            source_id, content, actor=actor,
            persona_id=persona_id, session_id=session_id,
            anchor_json=anchor_json,
        )
        return _public_comment(comment)
    finally:
        db.close()


# ── Suggested wording ────────────────────────────────────────


def _suggestion_row(db, comment_id: str) -> tuple[dict, dict]:
    """``(comment row, stored record)``; LookupError when it isn't one."""
    row = db.conn.execute(
        "SELECT * FROM note_comments WHERE id = ?", (comment_id,)).fetchone()
    if row is None:
        raise LookupError(f"comment not found: {comment_id}")
    try:
        record = note_suggestions.validate(json.loads(row["anchor_json"] or "null"))
    except (ValueError, TypeError):
        raise LookupError(f"comment {comment_id} is not a suggestion") from None
    return dict(row), record


def _write_suggestion(db, comment_id: str, was: str, record: dict) -> None:
    """Move a suggestion from state *was* to *record*, without committing. It
    also stops counting as an open comment: nobody has to act on it again."""
    _row, stored = _suggestion_row(db, comment_id)
    if stored["suggestion"]["state"] != was:
        raise note_suggestions.NoteConflict(
            "suggestion_state", f"this suggestion is already {stored['suggestion']['state']}",
            state=stored["suggestion"]["state"])
    db.conn.execute(
        "UPDATE note_comments SET anchor_json = ?, integrated = 1 WHERE id = ?",
        (json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")), comment_id))


def _note_body(db, source_id: str, version: int | None = None) -> tuple[str, int]:
    """``(body, version)`` of a plain note, now or at *version*. An old note
    may have no version rows yet; its text is then version 1."""
    source = db.get_source(source_id)
    if source is None or source.get("type") != "note":
        raise LookupError(f"note not found: {source_id}")
    meta = source.get("metadata") or {}
    if isinstance(meta, str):
        meta = json.loads(meta or "{}")
    if meta.get("rich_content"):
        raise ValueError("suggestions work on plain notes, not on ones with an HTML page")
    current = max(1, db.get_max_note_version(source["id"]))
    if version is None or version == current:
        thoughts = db.get_thoughts_by_source(source["id"])
        if not thoughts:
            raise LookupError(f"note has no text: {source_id}")
        return thoughts[0]["content"], current
    row = db.get_note_version(source["id"], version)
    if row is None:
        raise LookupError(f"note has no version {version}")
    return row["content"], version


def _show_warnings(db, content: str) -> list[str]:
    """What the writer of a note should mend: a picture or a design it names
    that isn't there, or a line that won't show as meant. Never raises: the
    note is saved by now, and saying so matters more than a warning."""
    try:
        pictures, designs, faults = note_passages.check(content)
        for ref in pictures:
            if not db.conn.execute("SELECT 1 FROM attachments WHERE id LIKE ? LIMIT 1", (ref + "%",)).fetchone():
                faults.append(f"There is no picture graph://{ref} in this organization.")
        if designs:
            from agents import design_db
            conn = design_db._get_conn()
            try:
                faults += [f"There is no design {ref} on this computer." for ref in designs
                           if not conn.execute("SELECT 1 FROM designs WHERE id = ?1 OR design_id = ?1 LIMIT 1", (ref,)).fetchone()]
            finally:
                conn.close()
        return faults
    except Exception:  # noqa: BLE001
        logger.warning("graph note: saved, its pictures and designs not checked", exc_info=True)
        return []


def note_document(source_id: str, *, org: str | None = None) -> dict | None:
    """A plain note as something to read and point at: its sentences with
    their places in the source (:mod:`note_passages`), and the suggestions
    that are waiting or kept, each with its place in the text as it is now:
    a waiting one with the whole sentences it changes (``reads``: how they
    would read, in markdown), since those are what a reader sees and taps.
    A note another organization publishes comes without suggestions. None
    when there is no such note; ValueError for a note with an HTML page."""
    source = get_source(source_id, org=org)
    if source is None or source.get("type") != "note":
        return None
    home = source.get("org") or _resolve_org(org)
    own = not home or home == (_resolve_org(org) or "") or _global_scope_active(_resolve_org(org), None)
    db = _open(home or None) if own else open_peer_db(home)
    if db is None:
        return None
    try:
        body, version = _note_body(db, source["id"])
        # Another organization's published note is its text only: what it is
        # still discussing stays with it.
        comments = db.get_comments(source["id"], include_integrated=True) if own else []
    finally:
        if own:
            db.close()
    blocks = note_passages.split(body)
    words = [["".join(span["t"] for span in s["spans"]) for s in b["sentences"]] for b in blocks]
    heading = next((w[0] for b, w in zip(blocks, words) if b["kind"] == "heading"), "")
    prose = next((w for b, w in zip(blocks, words) if b["kind"] in ("paragraph", "item", "quote")), [])
    suggestions = []
    for row in comments:
        try:
            record = note_suggestions.validate(json.loads(row["anchor_json"] or "null"))
        except (ValueError, TypeError):
            continue
        if record["suggestion"]["state"] not in (note_suggestions.WAITING, note_suggestions.KEPT):
            continue
        spot, before, after = note_suggestions.place(record, body, version), record["quote"]["exact"], record["suggestion"]["after"]
        if spot and record["suggestion"]["state"] == note_suggestions.WAITING:
            spot, before, after = note_passages.whole(blocks, body, spot, after) or (spot, before, after)
        suggestions.append({"id": row["id"], **note_suggestions.public(record), "said": row["content"],
                            "at": spot[0] if spot else None, "end": spot[1] if spot else None,
                            "before_spans": note_passages.shown(before), "after_spans": note_passages.shown(after), "reads": after})
    return {**({"from_others": source["from_others"]} if source.get("from_others") else {}),
            "note": source["id"], "org": home or "", "version": version,
            "title": heading or source.get("title") or "", "lines": prose[:3],
            "blocks": blocks, "suggestions": suggestions, "source": body}


def suggest_wording(
    source_id: str,
    before: str,
    after: str,
    *,
    base_version: int,
    start: int | None = None,
    content: str = "",
    replaces: str | None = None,
    actor: str = "user",
    persona_id: str | None = None,
    session_id: str | None = None,
    org: str | None = None,
) -> dict:
    """Suggest *after* in place of *before*, as it reads in *base_version* of
    a note. Returns the comment that carries it.

    ``start`` is where *before* begins, in UTF-16 units of the markdown
    source; without it *before* must appear once. ``content`` is what was
    said about it. ``replaces`` names a waiting suggestion this one is a
    better version of.
    """
    db = _open(_write_org_for_source(source_id, org=org))
    try:
        body, version = _note_body(db, source_id, base_version)
        record = note_suggestions.build(body, version, before, after, start)
        note_id = db.get_source(source_id)["id"]
        if replaces is not None:
            old_row, old = _suggestion_row(db, replaces)
            if old_row["source_id"] != note_id:
                raise ValueError("the suggestion to replace is on another note")
            _write_suggestion(db, replaces, note_suggestions.WAITING, {
                **old, "suggestion": {**old["suggestion"], "state": note_suggestions.REPLACED}})
        # Commits both writes.
        return _public_comment(db.insert_comment(
            note_id, content or "Suggested wording", actor=actor, persona_id=persona_id, session_id=session_id,
            anchor_json=json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))))
    finally:
        db.close()


def _apply_suggestion(comment_id: str, change, was: str, done: str, *, integrate=(),
                      persona_id=None, session_id=None, org=None) -> dict:
    """Write the version that *change* (keep or undo) makes, on whatever the
    note says now, and move the suggestion with it in one transaction."""
    _assert_own_comment(comment_id, org=org)
    home = _comment_home(comment_id, org=org)
    for _attempt in range(5):
        db = _open(home)
        try:
            row, record = _suggestion_row(db, comment_id)
            state = record["suggestion"]["state"]
            if state == done:
                return {"comment": _public_comment(row), "changed": False, "new_version": None}
            if state != was:
                raise note_suggestions.NoteConflict(
                    "suggestion_state", f"this suggestion is already {state}", state=state)
            body, version = _note_body(db, row["source_id"])
        finally:
            db.close()
        new_body, new_record = change(record, body, version)
        try:
            result = update_note(
                row["source_id"], new_body, expected_version=version,
                integrate_comments=[c for c in integrate if c != comment_id],
                persona_id=persona_id, session_id=session_id, org=home,
                before_commit=lambda tx, _v: _write_suggestion(tx, comment_id, was, new_record))
        except note_suggestions.NoteConflict as conflict:
            if conflict.reason != "stale_version":
                raise
            continue        # someone saved in between: place it on their text
        return {"comment": get_comment(comment_id, org=home), "changed": True,
                "new_version": result["new_version"]}
    raise note_suggestions.NoteConflict("stale_version", "the note keeps changing; try again")


def _comment_home(comment_id: str, *, org: str | None) -> str | None:
    """The organization whose store holds the comment. With *org* given,
    :func:`_assert_own_comment` has already refused any other."""
    if _resolve_org(org):
        return org
    comment = get_comment(comment_id, org=org)
    if comment is None:
        raise LookupError(f"comment not found: {comment_id}")
    return _write_org_for_source(comment["source_id"], org=org)


def note_by_sessions(source_id: str, *, org: str | None = None) -> dict:
    """What sessions wrote of a note: ``own`` the text of every version one
    saved, ``by`` the session that saved the last of them, ``at`` when (epoch
    seconds). Empty for a note that only a person wrote."""
    db = _open(_write_org_for_source(source_id, org=org))
    try:
        source = db.get_source(source_id)
        rows = [v for v in db.list_note_versions(source["id"]) if v.get("session_id")]
        if not rows and source.get("session_id") and not db.list_note_versions(source["id"]):
            rows = [{"content": _note_body(db, source["id"])[0], "session_id": source["session_id"], "created_at": source["created_at"]}]
    finally:
        db.close()
    return {"own": "\n".join(v["content"] for v in rows), "by": rows[-1]["session_id"] if rows else "", "at": _epoch(rows[-1]["created_at"]) if rows else 0.0}


def _epoch(stamp: str) -> float:
    from datetime import datetime, timezone
    at = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    return (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp()


def notes_written(*, since: float, ids: Iterable[str] = (), org: str | None = None) -> list[dict]:
    """The organization's own notes with a version saved after *since* (epoch
    seconds), and those whose id begins with one of *ids*: ``{note, by, at}``
    of the newest version, ``by`` its session or '', ``at`` in epoch seconds."""
    import time
    db = _open(org)
    try:
        rows = db.conn.execute(
            """SELECT s.id AS note, COALESCE(v.session_id, CASE WHEN v.id IS NULL THEN s.session_id END, '') AS by,
                      COALESCE(v.created_at, s.created_at) AS at
               FROM sources s LEFT JOIN note_versions v ON v.id = (
                   SELECT id FROM note_versions WHERE source_id = s.id ORDER BY version DESC LIMIT 1)
               WHERE s.type = 'note' AND (COALESCE(v.created_at, s.created_at) >= ?
                   OR EXISTS (SELECT 1 FROM json_each(?) i WHERE s.id LIKE i.value || '%'))""",
            (time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since)), json.dumps(list(ids)))).fetchall()
        return [{**dict(r), "at": _epoch(r["at"])} for r in rows]
    finally:
        db.close()


SESSION_ROWS_MAX = 1000


def session_rows_with(text: str, *, org: str | None = None, limit: int = SESSION_ROWS_MAX) -> list[tuple[str, str, str]]:
    """``(table, id, content)`` of what the organization's store keeps of
    session logs, and searches, where *text* stands. Notes are not among them:
    they have versions."""
    db = _open(org)
    try:
        return [(table, r[0], r[1]) for table in ("thoughts", "derivations") for r in db.conn.execute(
            f"SELECT id, content FROM {table} WHERE instr(content, ?) > 0 AND source_id NOT IN (SELECT id FROM sources WHERE type = 'note') LIMIT ?",
            (text, limit)).fetchall()]
    finally:
        db.close()


def replace_session_rows(rows: Iterable[tuple[str, str, str, str]], *, org: str | None = None) -> int:
    """Write ``(table, id, old, new)`` where the row still says *old*. The rows
    are replaced, so the operator's other computers get the new ones through
    the sync and keep no old one."""
    db = _open(org)
    try:
        changed = 0
        for table, row_id, old, new in rows:
            if table not in ("thoughts", "derivations"):
                raise ValueError(f"{table} holds no session text")
            changed += db.conn.execute(f"UPDATE {table} SET content = ? WHERE id = ? AND content = ?", (new, row_id, old)).rowcount
        db.conn.commit()
        return changed
    finally:
        db.close()


def keep_suggestion(comment_id: str, *, integrate: Iterable[str] = (), persona_id: str | None = None,
                    session_id: str | None = None, org: str | None = None) -> dict:
    """Put a waiting suggestion into the note as a new version. *integrate*
    names the comments that led to it. Keeping it twice changes nothing.
    NoteConflict ``passage_changed`` when the wording it replaces is gone."""
    return _apply_suggestion(comment_id, note_suggestions.keep, note_suggestions.WAITING, note_suggestions.KEPT,
                             integrate=integrate, persona_id=persona_id, session_id=session_id, org=org)


def undo_suggestion(comment_id: str, *, persona_id: str | None = None, session_id: str | None = None,
                    org: str | None = None) -> dict:
    """Take back a kept suggestion with a further version. Every other change
    to the note stays."""
    return _apply_suggestion(comment_id, note_suggestions.undo, note_suggestions.KEPT, note_suggestions.PUT_BACK,
                             persona_id=persona_id, session_id=session_id, org=org)


def put_back_suggestion(comment_id: str, *, org: str | None = None) -> dict:
    """Turn down a waiting suggestion. The note does not change."""
    _assert_own_comment(comment_id, org=org)
    db = _open(_comment_home(comment_id, org=org))
    try:
        row, record = _suggestion_row(db, comment_id)
        changed = record["suggestion"]["state"] != note_suggestions.PUT_BACK
        if changed:
            _write_suggestion(db, comment_id, note_suggestions.WAITING, {
                **record, "suggestion": {**record["suggestion"], "state": note_suggestions.PUT_BACK}})
            db.commit()
            row, _ = _suggestion_row(db, comment_id)
        return {"comment": _public_comment(row), "changed": changed, "new_version": None}
    finally:
        db.close()


def integrate_comment(
    comment_id: str,
    *,
    org: str | None = None,
) -> bool:
    """Mark a comment as integrated. Returns True if state changed.

    Peer-origin comments raise :class:`CrossOrgWriteError`.
    """
    _assert_own_comment(comment_id, org=org)
    db = _open(org)
    try:
        return db.integrate_comment(comment_id)
    finally:
        db.close()


def tag_merge(
    from_tag: str,
    to_tag: str,
    *,
    org: str | None = None,
    reason: str = "",
    force: bool = False,
) -> dict:
    """Merge ``from_tag`` into ``to_tag``.

    Drops the tag from every source, applies the target tag, writes a
    merge-log note, marks the deprecated tag in the tags table.

    Returns ``{"ok": True, "count": N, "note_id": str}`` on success, or
    ``{"error": str, "status": int}`` on validation failure.
    """
    from .models import Source, Thought, new_id  # local import: writes only
    db = _open(org)
    try:
        from_sources = db.sources_with_tag(from_tag)
        to_sources = db.sources_with_tag(to_tag)
        from_count = len(from_sources)
        to_count = len(to_sources)
        if from_count == 0:
            return {"error": f"no sources tagged '{from_tag}'", "status": 404}
        if from_count > to_count and not force:
            return {
                "error": (
                    f"'{from_tag}' has {from_count} sources, '{to_tag}' has "
                    f"{to_count}. Use force=true to merge majority into minority."
                ),
                "status": 409,
            }
        retagged = 0
        for src in from_sources:
            db.remove_source_tag(src["id"], from_tag)
            db.add_source_tag(src["id"], to_tag)
            retagged += 1
        note_text = f"Tag merge: {from_tag} → {to_tag}\nRetagged {retagged} sources.\n"
        if reason:
            note_text += f"Reason: {reason}\n"
        note_source = Source(
            type="note",
            platform="local",
            title=f"Tag merge: {from_tag} → {to_tag}",
            file_path=f"note:{new_id()}",
            metadata={"tags": ["taxonomy", "tag-merge"], "author": "api"},
        )
        db.insert_source(note_source)
        db.insert_thought(Thought(
            source_id=note_source.id,
            content=note_text,
            role="user",
            turn_number=1,
            tags=["taxonomy", "tag-merge"],
        ))
        db.update_tag_description(
            from_tag,
            f"Deprecated — see graph://{note_source.id[:12]}",
            actor="api",
        )
        db.commit()
        return {"ok": True, "count": retagged, "note_id": note_source.id}
    finally:
        db.close()


def update_tag_description(
    tag_name: str,
    description: str,
    *,
    org: str | None = None,
    actor: str = "user",
) -> bool:
    """Set or update a tag description in the tags table."""
    db = _open(org)
    try:
        return db.update_tag_description(tag_name, description, actor=actor)
    finally:
        db.close()


def insert_capture(
    capture_id: str,
    content: str,
    *,
    org: str | None = None,
    source_id: str | None = None,
    turn_number: int | None = None,
    thread_id: str | None = None,
    actor: str = "user",
) -> None:
    """Insert a thought capture. ``thread_id`` must be the full UUID."""
    db = _open(org)
    try:
        db.insert_capture(
            capture_id, content,
            source_id=source_id,
            turn_number=turn_number,
            thread_id=thread_id,
            actor=actor,
        )
    finally:
        db.close()


def insert_thread(
    thread_id: str,
    title: str,
    *,
    org: str | None = None,
    priority: int = 1,
    created_by: str = "user",
) -> None:
    """Insert a new thought thread."""
    db = _open(org)
    try:
        db.insert_thread(thread_id, title, priority=priority, created_by=created_by)
    finally:
        db.close()


def update_thread_status(
    thread_id: str,
    status: str,
    *,
    org: str | None = None,
) -> dict | None:
    """Update a thread's status. Returns the updated thread row (for title display)."""
    db = _open(org)
    try:
        db.update_thread_status(thread_id, status)
        return db.get_thread(thread_id)
    finally:
        db.close()


def assign_capture_to_thread(
    capture_id: str,
    thread_id: str,
    *,
    org: str | None = None,
) -> None:
    """Assign a capture to a thread."""
    db = _open(org)
    try:
        db.assign_capture_to_thread(capture_id, thread_id)
    finally:
        db.close()


def get_thread(
    thread_id: str,
    *,
    org: str | None = None,
) -> dict | None:
    """Get a thread by id (or id prefix).

    Scopeless callers scan every org DB.
    """
    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        return _scan_orgs_for_row(lambda d: d.get_thread(thread_id))
    db = _open(org)
    try:
        return db.get_thread(thread_id)
    finally:
        db.close()


def thread_action(
    action: str,
    thread_id: str,
    *,
    target: str | None = None,
    org: str | None = None,
) -> dict:
    """Apply a thread action: ``park`` / ``done`` / ``active`` update the
    thread status; ``assign`` / ``attach`` bind a capture to a thread.

    Mirrors the ``POST /api/graph/thread/action`` dashboard endpoint so
    CLI handlers can call ``get_client().thread_action(...)`` uniformly.
    """
    if action in ("park", "done", "active"):
        status = "parked" if action == "park" else action
        update_thread_status(thread_id, status, org=org)
        return {"ok": True, "action": action, "thread_id": thread_id}
    if action in ("assign", "attach"):
        if not target:
            raise ValueError(f"{action} requires a target thread id")
        assign_capture_to_thread(thread_id, target, org=org)
        return {"ok": True, "action": action, "capture_id": thread_id, "thread_id": target}
    raise ValueError(f"unknown thread action: {action!r}")


def list_captures(
    *,
    org: str | None = None,
    thread_id: str | None = None,
    status: str | None = None,
    since: str | None = None,
    limit: int = 50,
) -> list[dict]:
    """List thought captures with optional filters.

    Scopeless callers union across every org DB.
    """
    def _query(db: GraphDB) -> list[dict]:
        try:
            return db.list_captures(
                thread_id=thread_id, status=status, since=since, limit=limit,
            )
        except Exception:
            return []  # captures table may not exist on older DBs

    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        return _union_across_orgs(_query)
    db = _open(org)
    try:
        return _query(db)
    finally:
        db.close()


def list_threads(
    *,
    org: str | None = None,
    status: str | None = "active",
    include_all: bool = False,
    limit: int = 20,
) -> list[dict]:
    """List threads with optional status filter. ``include_all=True``
    overrides ``status`` and returns every status.

    Scopeless callers union across every org DB.
    """
    if include_all:
        status = None

    def _query(db: GraphDB) -> list[dict]:
        try:
            return db.list_threads(status=status, limit=limit)
        except Exception:
            return []  # threads table may not exist on older DBs

    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        return _union_across_orgs(_query)
    db = _open(org)
    try:
        return _query(db)
    finally:
        db.close()


def update_source_title(
    source_id: str,
    title: str,
    *,
    org: str | None = None,
) -> None:
    """Update a source title. Last write wins.

    Cross-org: scopeless caller auto-derives; explicit caller mismatch
    raises :class:`CrossOrgWriteError`.
    """
    write_org = _write_org_for_source(source_id, org=org)
    db = _open(write_org)
    try:
        db.update_source_title(source_id, title)
    finally:
        db.close()


def insert_eager_session_source(
    *,
    org: str,
    file_path: str,
    session_uuid: str,
    platform: str = "claude-code",
    container_name: str | None = None,
    session_type: str | None = None,
) -> dict:
    """Eager-create a zero-turn ``type='session'`` source row (W2).

    Called the instant a session's JSONL is discovered — before any
    content has been ingested — so the Recent-sessions list and
    ``graph_source_id`` linking never wait on the ingest sweep (which may
    be minutes behind, or never run at all for a session whose every turn
    gets noise-filtered). Generalizes the ``agentic_source_id`` pattern
    (:func:`insert_agentic_session`) from agent-action dispatch to every
    session type.

    Idempotent: if a source already exists at ``file_path`` in ``org``'s
    DB (a race with a normal ingest pass, or a re-run of the reconciliation
    retry sweep), returns that row unchanged instead of inserting a
    duplicate — callers must not assume a fresh row was created.

    ``metadata`` carries both ``session_id`` and ``session_uuid`` (matching
    what a normal ingest pass would eventually write via
    ``_build_summary_meta``) so :meth:`GraphDB.get_source`'s session-uuid
    fallback lookup keeps working. ``eager: True`` marks the row's origin
    permanently — ``ingest.py``'s incremental-ingest branch uses it to
    decide whether the *next* content-bearing pass owes this row its first
    (and only) title derivation.

    Uses :func:`_open` (bare, self-creating connection), matching
    ``_open_db_for_session``'s established behavior for normal ingest
    (``GraphDB(resolve_caller_db_path(org))``) rather than
    :meth:`GraphDB.for_org`/``open_org_db``, which fail closed on a
    not-yet-existing org DB — eager creation must be able to write the
    very first source an org ever sees, same as ingest always could.
    """
    from .models import Source

    db = _open(org)
    try:
        existing = db.get_source_by_path(file_path)
        if existing is not None:
            return existing

        metadata = {
            "session_id": session_uuid,
            "session_uuid": session_uuid,
            "eager": True,
            "file_size": 0,
            "ingest_offset": 0,
        }
        if container_name:
            metadata["container_name"] = container_name
        if session_type:                        # what kind of session it is; without it a job reads as a person's
            metadata["session_type"] = session_type

        source = Source(
            type="session",
            platform=platform,
            title=None,
            file_path=file_path,
            metadata=metadata,
        )
        db.insert_source(source)
        return db.get_source(source.id)
    finally:
        db.close()


def insert_agentic_session(
    *,
    org: str,
    set_id: str,
    set_revision: int,
    member_key: str,
    model: str,
    target_source_id: str,
    target_kind: str | None = None,
    target_org: str,
    dispatched_by_session: str,
    title: str,
    harness: str | None = None,
) -> dict:
    """Eager-create an ``agentic`` source row at agent-action dispatch time.

    Returns the new source as a dict. The session-ingest pipeline appends
    turns to it later via the normal session ingest path (type-agnostic).

    The slug used by ingest to match JSONL → source is derived from the
    ``member_key`` plus a short uuid suffix and stored as ``file_path``;
    ingest matches on ``file_path`` for new agent-action runs the same
    way it matches other session sources.
    """
    from .models import Source, new_id, now_iso

    suffix = new_id().replace("-", "")[:4]
    slug_key = (member_key or "agent-action").split(".")[-1].replace("_", "-")
    slug = f"agentic-{slug_key}-{suffix}"

    metadata = {
        "kind": "agent-action",
        "set_id": set_id,
        "set_revision": set_revision,
        "member_key": member_key,
        "model": model,
        "harness": harness or None,
        "target_source_id": target_source_id,
        "target_kind": target_kind or "source",
        "target_org": target_org,
        "dispatched_by_session": dispatched_by_session,
        "dispatched_at": now_iso(),
        "session_type": "agentic",
        "slug": slug,
    }

    source = Source(
        type="agentic",
        platform="local",
        title=title,
        file_path=f"agentic:{slug}",
        metadata=metadata,
        publication_state="raw",
    )

    db = _open(org)
    try:
        db.insert_source(source)
    finally:
        db.close()

    return {
        "id": source.id,
        "type": source.type,
        "platform": source.platform,
        "title": source.title,
        "file_path": source.file_path,
        "metadata": metadata,
        "created_at": source.created_at,
        "ingested_at": source.ingested_at,
        "publication_state": source.publication_state,
        "org": org,
        "slug": slug,
    }


# ── Publication state transitions ────────────────────────────
# Narrow primitive that backs the bootstrap curation runner
# (tools/graph/curation/) and will back the ``graph promote`` CLI from
# auto-j1l9 once it lands. Mirrors ``promote_setting`` shape for the Settings
# primitive (see ``settings_ops.promote_setting``).

_SOURCE_VALID_STATES = ("raw", "curated", "published", "canonical")


def promote_source(
    source_id: str,
    to_state: str,
    *,
    org: str | None = None,
) -> dict:
    """Transition ``sources.publication_state`` for the given id.

    Returns a transition record ``{id, prev_state, new_state, ts}``. Raises
    ``ValueError`` on invalid state, ``LookupError`` on unknown id,
    :class:`CrossOrgWriteError` on peer-origin targets.
    """
    if to_state not in _SOURCE_VALID_STATES:
        raise ValueError(
            f"invalid publication_state {to_state!r}; valid: {_SOURCE_VALID_STATES}"
        )
    write_org = _write_org_for_source(source_id, org=org)
    db = _open(write_org)
    try:
        row = db.conn.execute(
            "SELECT id, publication_state FROM sources WHERE id = ?", (source_id,)
        ).fetchone()
        if not row:
            # Distinguish peer-origin from not-found so operators get a
            # useful message ("act in origin org X") instead of bare 404.
            resolved_org = _resolve_org(write_org)
            for peer in sorted(resolve_peers(resolved_org, None)):
                peer_db = open_peer_db(peer)
                if peer_db is None:
                    continue
                if peer_db.conn.execute(
                    "SELECT 1 FROM sources WHERE id = ?", (source_id,)
                ).fetchone() is not None:
                    raise CrossOrgWriteError(source_id, peer)
            raise LookupError(f"source not found: {source_id!r}")
        prev = row["publication_state"]
        now = db.conn.execute(
            "SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
        ).fetchone()[0]
        if prev == to_state:
            return {"id": row["id"], "prev_state": prev, "new_state": to_state, "ts": now,
                    "changed": False}
        db.conn.execute(
            "UPDATE sources SET publication_state = ? WHERE id = ?",
            (to_state, row["id"]),
        )
        db.conn.commit()
        return {"id": row["id"], "prev_state": prev, "new_state": to_state, "ts": now,
                "changed": True}
    finally:
        db.close()


def move_source(
    source_id: str,
    from_org: str,
    to_org: str,
    *,
    reason: str | None = None,
    org: str | None = None,
) -> dict:
    """Move a source from one explicit org to another.

    ``from_org`` and ``to_org`` are authoritative. This primitive does not
    auto-discover the origin org from ``source_id`` because the CLI contract
    is explicit about both ends of the transfer.

    Each org's rows are written through that org's own ``GraphDB``
    connection, so a fleet-synced org captures the write under its own
    catalog (auto-rfets). The copy into the target commits first; the
    origin's deletes and its ``moved_to_org`` stub commit second. A move
    interrupted between the two is completed by re-running it: the target
    copy is recognized and only the missing rows and the origin side are
    written. Ids are preserved throughout, so existing links keep resolving.
    """
    if not from_org:
        raise ValueError("from_org required")
    if not to_org:
        raise ValueError("to_org required")
    if from_org == to_org:
        raise ValueError(f"source already lives in org {to_org!r}")

    origin_path = resolve_caller_db_path(from_org)
    target_path = resolve_caller_db_path(to_org)
    if not Path(origin_path).exists():
        raise ValueError(f"origin org not found: {from_org!r}")
    if not Path(target_path).exists():
        raise ValueError(f"target org not found: {to_org!r}")

    origin_db = GraphDB(origin_path)
    target_db: GraphDB | None = None
    try:
        o = origin_db.conn
        row = o.execute(
            "SELECT * FROM sources WHERE id = ?", (source_id,),
        ).fetchone()
        if row is None:
            raise LookupError(
                f"source not found in org {from_org!r}: {source_id!r}"
            )
        if row["moved_to_org"]:
            raise ValueError(
                f"source {source_id!r} is already a moved stub to "
                f"{row['moved_to_org']!r}"
            )

        target_db = GraphDB(target_path)
        t = target_db.conn

        existing = t.execute(
            "SELECT created_at, file_path FROM sources WHERE id = ?",
            (source_id,),
        ).fetchone()
        # An interrupted earlier move left the committed copy in the target
        # and the origin still live: same id, same identity fields.
        resuming = existing is not None and (
            existing["created_at"] == row["created_at"]
            and existing["file_path"] == row["file_path"]
        )
        if existing is not None and not resuming:
            raise ValueError(
                f"target org {to_org!r} already has source {source_id!r}"
            )
        if not resuming and row["file_path"] and t.execute(
            "SELECT 1 FROM sources WHERE file_path = ?",
            (row["file_path"],),
        ).fetchone() is not None:
            raise ValueError(
                f"target org {to_org!r} already has source file_path "
                f"{row['file_path']!r}"
            )

        def _rows(sql: str, *params) -> list[dict]:
            return [dict(r) for r in o.execute(sql, params).fetchall()]

        like = f"{source_id}@%"
        children = {
            "thoughts": _rows(
                "SELECT * FROM thoughts WHERE source_id = ?", source_id),
            "derivations": _rows(
                "SELECT * FROM derivations WHERE source_id = ?", source_id),
            "note_comments": _rows(
                "SELECT * FROM note_comments WHERE source_id = ?", source_id),
            # note_versions.id is a local autoincrement; the version key is
            # (source_id, version).
            "note_versions": [
                {k: v for k, v in r.items() if k != "id"}
                for r in _rows(
                    "SELECT * FROM note_versions WHERE source_id = ?",
                    source_id)
            ],
            "note_reads": _rows(
                "SELECT * FROM note_reads WHERE source_id = ?", source_id),
            "attachments": _rows(
                "SELECT * FROM attachments WHERE source_id = ? OR source_id LIKE ?",
                source_id, like),
            "captures": _rows(
                "SELECT * FROM captures WHERE source_id = ?", source_id),
            "edges": _rows(
                "SELECT * FROM edges WHERE source_id = ?", source_id),
            "claims": _rows(
                "SELECT * FROM claims WHERE source_id = ?", source_id),
        }

        if not resuming:
            for a in children["attachments"]:
                if t.execute(
                    "SELECT 1 FROM attachments WHERE file_path = ?",
                    (a["file_path"],),
                ).fetchone() is not None:
                    raise ValueError(
                        "target org already has an attachment row for one of "
                        "this source's blob paths; cannot preserve attachment "
                        "UUIDs safely"
                    )

        now = o.execute(
            "SELECT strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"
        ).fetchone()[0]

        meta_raw = row["metadata"] or "{}"
        if isinstance(meta_raw, str):
            try:
                src_meta = json.loads(meta_raw)
            except (json.JSONDecodeError, TypeError):
                src_meta = {}
        elif isinstance(meta_raw, dict):
            src_meta = dict(meta_raw)
        else:
            src_meta = {}

        target_meta = dict(src_meta)
        if isinstance(target_meta.get("moved"), dict):
            target_meta.pop("moved", None)

        origin_meta = dict(src_meta)
        moved_meta = {"at": now}
        if reason:
            moved_meta["reason"] = reason
        origin_meta["moved"] = moved_meta

        def _insert(table: str, record: dict, verb: str) -> None:
            if record.get("persona_id"):
                record = {**record, "persona_id": target_db.persona_here(record["persona_id"], moved=True)}
            cols = list(record)
            t.execute(
                f"{verb} INTO {table}({', '.join(cols)}) "
                f"VALUES ({', '.join('?' for _ in cols)})",
                tuple(record[c] for c in cols),
            )

        # Phase 1: the copy, authored by the target store.
        t.execute("BEGIN IMMEDIATE")
        try:
            if not resuming:
                _insert("sources", {
                    "id": row["id"], "type": row["type"],
                    "platform": row["platform"], "title": row["title"],
                    "url": row["url"], "file_path": row["file_path"],
                    "metadata": json.dumps(target_meta),
                    "created_at": row["created_at"],
                    "ingested_at": row["ingested_at"],
                    "last_activity_at": row["last_activity_at"],
                    "publication_state": row["publication_state"],
                    "deprecated": row["deprecated"],
                    "successor_id": row["successor_id"],
                    "moved_to_org": None,
                }, "INSERT")
            verb = "INSERT OR IGNORE" if resuming else "INSERT"
            for table, records in children.items():
                for record in records:
                    _insert(table, record, verb)
            t.commit()
        except Exception:
            t.rollback()
            raise

        # Phase 2: the origin's deletes and stub, authored by the origin store.
        o.execute("BEGIN IMMEDIATE")
        try:
            o.execute("DELETE FROM claims WHERE source_id = ?", (source_id,))
            o.execute("DELETE FROM edges WHERE source_id = ?", (source_id,))
            o.execute("DELETE FROM captures WHERE source_id = ?", (source_id,))
            o.execute(
                "DELETE FROM attachments WHERE source_id = ? OR source_id LIKE ?",
                (source_id, like),
            )
            for table in ("note_reads", "note_versions", "note_comments",
                          "derivations", "thoughts"):
                o.execute(f"DELETE FROM {table} WHERE source_id = ?", (source_id,))
            o.execute(
                "UPDATE sources SET deprecated = 1, moved_to_org = ?, "
                "metadata = ?, ingested_at = ? WHERE id = ?",
                (to_org, json.dumps(origin_meta), now, source_id),
            )
            o.commit()
        except Exception:
            o.rollback()
            raise
        return {
            "source_id": source_id,
            "title": row["title"] or "",
            "from_org": from_org,
            "to_org": to_org,
            "moved_at": now,
            "reason": reason,
        }
    finally:
        if target_db is not None:
            target_db.close()
        origin_db.close()


def checkpoint(
    *,
    org: str | None = None,
) -> None:
    """Force a WAL checkpoint so immutable=1 readers see current writes.

    Best-effort — silently swallows errors (read-only mounts, etc.).
    """
    try:
        db = _open(org)
        try:
            db.conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        finally:
            db.close()
    except Exception:
        pass


# ── Note create / update (migrated from cli.py cmd_note / cmd_note_update) ──


@dataclass(frozen=True)
class _TakenIn:
    """A file read, hashed and copied into the store's folder, with no record
    of it yet. One that never gets a record is found again by its hash."""
    hash: str
    filename: str
    mime_type: str | None
    size_bytes: int
    path: Path


def _take_in_file(db: GraphDB, file_path_str: str, original_filename: str | None = None) -> _TakenIn:
    """The slow part of storing a file. Before the first write, never inside a
    transaction: nobody else could save as long as it takes."""
    import hashlib
    import mimetypes
    import shutil

    file_path = Path(file_path_str)
    if not file_path.is_file():
        raise FileNotFoundError(f"{file_path} not found or not a file")
    file_data = file_path.read_bytes()
    file_hash = hashlib.sha256(file_data).hexdigest()
    filename = original_filename or file_path.name
    existing = db.get_attachment_by_hash(file_hash)
    if existing:
        store_path = Path(existing["file_path"])
    else:
        store_dir = db.db_path.parent.parent / "attachments" / file_hash[:2]
        store_path = store_dir / f"{file_hash}{file_path.suffix or ''}"
        store_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(file_path), str(store_path))
    return _TakenIn(file_hash, filename, mimetypes.guess_type(filename)[0], len(file_data), store_path)


def _store_attachment_db(
    db: GraphDB,
    file: str | _TakenIn,
    *,
    source_id: str | None = None,
    turn_number: int | None = None,
    alt_text: str | None = None,
    original_filename: str | None = None,
    persona_id: str | None = None,
    session_id: str | None = None,
    commit: bool = True,
):
    """Hash, dedup, store a file and insert an attachment record.

    Returns the ``Attachment`` dataclass, or raises :class:`FileNotFoundError`
    when the source path does not exist. Shared by :func:`attach_file`,
    :func:`create_note`, and :func:`update_note` so all three use the same
    dedup semantics.

    ``original_filename`` overrides the on-disk basename — needed when
    callers stream uploads into a tempfile and want to preserve the
    caller-supplied name (e.g. dashboard multipart handlers).

    ``commit=False`` leaves the record to the caller's transaction, so that a
    note and its files are there together or not at all. Such a caller has
    taken the file in before (:func:`_take_in_file`): here is only the record.
    """
    from .models import Attachment

    taken = file if isinstance(file, _TakenIn) else _take_in_file(db, file, original_filename)
    file_hash, filename, size_bytes = taken.hash, taken.filename, taken.size_bytes

    existing = db.get_attachment_by_hash(file_hash)
    if existing:
        updates, params = [], []
        existing_source_id = existing.get("source_id")
        legacy_prefix_of_same_source = bool(
            source_id
            and existing_source_id
            and len(existing_source_id) >= 12
            and "@" not in existing_source_id
            and source_id.startswith(existing_source_id)
        )
        if source_id and (not existing_source_id or legacy_prefix_of_same_source):
            updates.append("source_id = ?")
            params.append(source_id)
        if alt_text and not existing.get("alt_text"):
            updates.append("alt_text = ?")
            params.append(alt_text)
        if updates:
            params.append(existing["id"])
            db.conn.execute(
                f"UPDATE attachments SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            if commit:
                db.conn.commit()
        return Attachment(
            id=existing["id"], hash=file_hash, filename=filename,
            mime_type=existing.get("mime_type"), size_bytes=size_bytes,
            file_path=existing["file_path"],
            source_id=source_id or existing.get("source_id"),
            alt_text=alt_text or existing.get("alt_text"),
            persona_id=existing.get("persona_id") or persona_id,
            session_id=existing.get("session_id") or session_id,
        )

    att = Attachment(
        hash=file_hash,
        filename=filename,
        mime_type=taken.mime_type,
        size_bytes=size_bytes,
        file_path=str(taken.path),
        source_id=source_id,
        turn_number=int(turn_number) if turn_number else None,
        alt_text=alt_text,
        persona_id=persona_id,
        session_id=session_id,
    )
    db.insert_attachment(att, commit=commit)
    return att


_NOTE_ATTACHMENT_SLOTS_KEY = "attachment_slots"
_NOTE_ATTACHMENT_PLACEHOLDER_RE = re.compile(r"\{([1-9][0-9]*)\}")
_MARKDOWN_FENCE_OPEN_RE = re.compile(r"^[ ]{0,3}(`{3,}|~{3,})")


def _note_attachment_slots(
    metadata: dict,
) -> list[str]:
    """Return a note's persisted positional attachment slots, if valid."""
    raw_slots = metadata.get(_NOTE_ATTACHMENT_SLOTS_KEY)
    if isinstance(raw_slots, list):
        slots = [slot for slot in raw_slots if isinstance(slot, str) and slot]
        if len(slots) == len(raw_slots):
            return slots
    return []


def fleet_blob_store_root(org: str | None = None) -> "Path":
    """Where fleet sync installs attachment bytes received from other machines
    for *org*'s store: ``<db dir>/uploads/fleet/<hash[:2]>/`` (the layout
    :func:`tools.network.fleet_sync.materialize.production_blob_store` writes).
    """
    return Path(_db_path(org)).parent / "uploads" / "fleet"


def attachment_store_root(org: str | None = None) -> "Path":
    """Root directory that holds every managed attachment file for *org*.

    Attachments are stored under ``<db_dir>/../attachments/<hash[:2]>/`` (see
    :func:`_store_attachment_db`). A serving path that resolves outside this
    root is not a managed attachment and must be refused (path-traversal
    guard for the on-demand fetch path).
    """
    return Path(_db_path(org)).parent.parent / "attachments"


def note_slot_attachments(
    note_id: str,
    *,
    org: str | None = None,
    peers: list[str] | None = None,
) -> list[dict]:
    """Attachment rows a note binds into its content slots (membership).

    This is the authoritative note->attachment membership for serving a
    note's attachments over a share link: the note's positional attachment
    slots, NOT the row ``source_id`` (which is wrong for bytes deduplicated
    across notes into a single row) and NOT bounded by the 50-row
    :func:`list_attachments` cap. Rows are returned in slot order, deduped
    by id, skipping slot ids that no longer resolve.
    """
    src = get_source(note_id, org=org, peers=peers)
    if src is None or src.get("type") != "note":
        return []
    metadata = src.get("metadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except (ValueError, TypeError):
            metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    out: list[dict] = []
    seen: set[str] = set()
    for att_id in _note_attachment_slots(metadata):
        att = get_attachment(att_id, org=org, peers=peers)
        if att is None:
            continue
        aid = att.get("id") or att_id
        if aid in seen:
            continue
        seen.add(aid)
        out.append(att)
    return out


def _transform_inline_markdown_text(
    line: str,
    transform: Callable[[str], str],
) -> str:
    """Apply ``transform`` outside backtick code spans on one line."""
    output: list[str] = []
    cursor = 0
    while cursor < len(line):
        opener = re.search(r"`+", line[cursor:])
        if opener is None:
            output.append(transform(line[cursor:]))
            break

        open_start = cursor + opener.start()
        open_end = cursor + opener.end()
        ticks = opener.group(0)
        output.append(transform(line[cursor:open_start]))

        closer = re.search(
            rf"(?<!`){re.escape(ticks)}(?!`)",
            line[open_end:],
        )
        if closer is None:
            # An unmatched backtick run is literal Markdown text.
            output.append(transform(line[open_start:]))
            break

        close_end = open_end + closer.end()
        output.append(line[open_start:close_end])
        cursor = close_end
    return "".join(output)


def _transform_note_attachment_placeholders(
    content: str,
    transform: Callable[[str], str],
) -> str:
    """Apply ``transform`` only to prose, preserving Markdown code verbatim."""
    output: list[str] = []
    fence_char: str | None = None
    fence_size = 0

    for line in content.splitlines(keepends=True):
        if fence_char is not None:
            output.append(line)
            closing = re.match(
                rf"^[ ]{{0,3}}{re.escape(fence_char)}"
                rf"{{{fence_size},}}[ \t]*(?:\r?\n)?$",
                line,
            )
            if closing is not None:
                fence_char = None
                fence_size = 0
            continue

        opening = _MARKDOWN_FENCE_OPEN_RE.match(line)
        if opening is not None:
            marker = opening.group(1)
            fence_char = marker[0]
            fence_size = len(marker)
            output.append(line)
            continue

        output.append(_transform_inline_markdown_text(line, transform))

    return "".join(output)


def _attachment_placeholder_slots(content: str) -> set[int]:
    """Collect attachment slot numbers outside Markdown code."""
    slots: set[int] = set()

    def collect(text: str) -> str:
        slots.update(
            int(match)
            for match in _NOTE_ATTACHMENT_PLACEHOLDER_RE.findall(text)
        )
        return text

    _transform_note_attachment_placeholders(content, collect)
    return slots


def _bind_attachment_slots(content: str, attachment_ids: list[str]) -> str:
    """Rewrite prose ``{N}`` placeholders, leaving Markdown code literal."""
    def bind(text: str) -> str:
        def replace(match: re.Match[str]) -> str:
            slot = int(match.group(1))
            if slot > len(attachment_ids):
                return match.group(0)
            return f"graph://{attachment_ids[slot - 1][:12]}"

        return _NOTE_ATTACHMENT_PLACEHOLDER_RE.sub(replace, text)

    return _transform_note_attachment_placeholders(content, bind)


_NOTE_PROVENANCE_STOPWORDS = {
    "the", "a", "an", "is", "in", "on", "at", "to", "for", "of",
    "and", "or", "with", "from", "by", "not", "no",
}


def _resolve_note_provenance(
    db: GraphDB, session_hint: str, title: str = "",
) -> tuple[str | None, int | None]:
    """Resolve (session_source_id, turn_number) for a note from a session hint.

    Server-side equivalent of ``cli._auto_provenance`` — that function only
    ever ran for host-direct CLI callers because it needed a local sqlite
    mirror of the caller's session; container/HttpClient callers (the
    dominant path today) never had one, so ``conceived_at`` edges almost
    never got created outside host-direct use. The server always has a live
    DB for ``org``, so it can do the same resolution given just the tmux
    session name the client already knows (``AUTONOMY_SESSION``/``BD_ACTOR``).

    ``title`` narrows to the best-matching recent turn by keyword overlap
    (minimum 2 non-stopword words in common); falls back to the session's
    latest turn when no match is found.
    """
    row = db.conn.execute(
        "SELECT * FROM sources WHERE type = 'session' AND ("
        "  json_extract(metadata, '$.session_id') = ?"
        "  OR json_extract(metadata, '$.session_uuid') = ?"
        "  OR json_extract(metadata, '$.tmux_session') = ?"
        ") LIMIT 1",
        (session_hint, session_hint, session_hint),
    ).fetchone()
    if not row:
        return None, None
    source_id = row["id"]

    if title:
        title_words = set(title.lower().split()) - _NOTE_PROVENANCE_STOPWORDS
        if len(title_words) >= 2:
            recent = db.get_recent_turns(source_id, limit=50)
            best_turn, best_score = None, 0
            for t in recent:
                content_words = set((t["content"] or "").lower().split())
                score = len(title_words & content_words)
                if score > best_score:
                    best_score = score
                    best_turn = t["turn_number"]
            if best_score >= 2 and best_turn is not None:
                return source_id, best_turn

    return source_id, db.get_latest_turn(source_id)


class DuplicateNoteError(ValueError):
    """A note create refused because its body is near-identical to a
    recently created note — the author almost certainly meant
    ``graph note update``. Carries the existing note's id and the
    measured similarity so HTTP handlers can surface both."""

    def __init__(self, message: str, *, similar_id: str, similarity: float):
        super().__init__(message)
        self.similar_id = similar_id
        self.similarity = similarity


def _note_similarity_config() -> dict:
    """Guard tuning from ``autonomy.graph.note-similarity#1`` (machine
    store), falling back to the schema defaults on any read failure —
    the guard must never be the thing that breaks note creation."""
    from .schemas import note_similarity as _ns
    cfg = {
        "enabled": True,
        "threshold": _ns.DEFAULT_THRESHOLD,
        "window_hours": _ns.DEFAULT_WINDOW_HOURS,
        "min_chars": _ns.DEFAULT_MIN_CHARS,
    }
    try:
        row = read_set_key(_ns.SET_ID, "default", org="machine", peers=[])
        payload = ((row or {}).get("payload") or {})
        if isinstance(payload.get("enabled"), bool):
            cfg["enabled"] = payload["enabled"]
        t = payload.get("threshold")
        if isinstance(t, (int, float)) and not isinstance(t, bool) and 0.5 <= float(t) <= 0.95:
            cfg["threshold"] = float(t)
        for name in ("window_hours", "min_chars"):
            v = payload.get(name)
            if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
                cfg[name] = v
    except Exception:
        pass
    return cfg


logger = logging.getLogger(__name__)

#: What the duplicate check of one save may compute, in seconds.
_SIMILARITY_BUDGET_S = 1.0


def _find_similar_note(content: str, candidates, *, threshold: float, min_chars: int):
    """``(candidate, ratio)`` of the first of *candidates* (rows, newest first)
    whose body is at least *threshold* alike, word by word, or None. Raises
    ``similarity.BudgetSpent``."""
    comparison = similarity.Comparison(content.split(), similarity.Budget(_SIMILARITY_BUDGET_S))
    for candidate in candidates:
        other = (candidate["content"] or "").split()
        if sum(map(len, other)) + len(other) - 1 < min_chars:
            continue
        ratio = comparison.ratio(other, threshold)
        if ratio is not None:
            return candidate, ratio
    return None


def _check_duplicate_note(db, content: str) -> None:
    """Refuse a create whose body is near-identical to a recent note.

    Backstop behind the CLI's deterministic quoted-subcommand guard: it
    catches the author who never reached for ``update`` at all (the
    2026-08-29 four-id incident's invisible variant — a piped body plus
    a discarded argv token produced perfect-looking duplicates).
    Threshold measured, not guessed: revisions of one document scored
    0.74-0.93, distinct notes peaked at 0.073 (auto-0828-134703, by
    characters); by words 25 revisions scored 0.74-0.95 (2026-12-23).
    Compares against each note's ORIGINAL body (turn 1); withdrawn notes
    never block a create, and neither does a check that takes too long: the
    note is stored without it.
    """
    from datetime import datetime, timedelta, timezone

    cfg = _note_similarity_config()
    if not cfg["enabled"]:
        return
    normalized = " ".join(content.split())
    if len(normalized) < cfg["min_chars"]:
        return
    cutoff = (
        datetime.now(timezone.utc) - timedelta(hours=cfg["window_hours"])
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = db.conn.execute(
        "SELECT s.id, s.title, s.created_at, t.content FROM sources s"
        " JOIN thoughts t ON t.source_id = s.id AND t.turn_number = 1"
        " WHERE s.type = 'note' AND s.created_at >= ?"
        " AND COALESCE(s.deprecated, 0) = 0"
        " ORDER BY s.created_at DESC LIMIT 100",
        (cutoff,),
    ).fetchall()
    try:
        found = _find_similar_note(normalized, rows, threshold=cfg["threshold"],
                                   min_chars=cfg["min_chars"])
    except similarity.BudgetSpent:
        logger.warning("graph note: stored without the duplicate check, which took over %.0f s "
                       "(%d characters against up to %d notes)",
                       _SIMILARITY_BUDGET_S, len(normalized), len(rows))
        return
    if found is not None:
        r, ratio = found
        short_id = r["id"][:12]
        age_s = (
            datetime.now(timezone.utc)
            - datetime.strptime(r["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        ).total_seconds()
        age = (
            f"{int(age_s // 60)} minutes ago" if age_s < 7200
            else f"{age_s / 3600:.0f} hours ago"
        )
        raise DuplicateNoteError(
            f"This note is {ratio:.0%} similar to {short_id}"
            f" (\"{(r['title'] or '')[:60]}\"), created {age}.\n"
            f"If this is a revision, use:  graph note update {short_id} -c - < file.md\n"
            f"If it is genuinely a new note, re-run with --force.",
            similar_id=r["id"],
            similarity=ratio,
        )


def note_visible_to(org: str | None, publication_state: str | None) -> str:
    """Who gets a note, in words, and apart from that who else may read it on
    this person's computers. Every member of an organization gets each of its
    notes in any state. A published one is read by the person's sessions in
    other organizations, and is marked for followers. Links aren't counted."""
    public = publication_state in PEER_VISIBLE_STATES
    if not org or org == "personal":
        return "only you." + (" Your sessions in all your organizations can read it." if public else "")
    return f"every member of {org}." + (
        " Your sessions in other organizations can read it, and it is marked for followers." if public else "")


def create_note(
    content: str,
    *,
    title: str | None = None,
    tags: list[str] | None = None,
    author: str | None = None,
    session_hint: str | None = None,
    attachments: list[str] | None = None,
    attachment_names: list[str | None] | None = None,
    html_path: str | None = None,
    auto_provenance_source_id: str | None = None,
    auto_provenance_turn: int | None = None,
    short_description: str | None = None,
    keywords: str | None = None,
    persona_id: str | None = None,
    session_id: str | None = None,
    org: str | None = None,
    force: bool = False,
) -> dict:
    """Create a note source + turn-1 thought in ``org``'s DB.

    ``force=False`` runs the duplicate-note guard
    (:func:`_check_duplicate_note`) and raises :class:`DuplicateNoteError`
    when the body is near-identical to a recent note; ``force=True``
    bypasses it (the CLI's ``--force``).

    ``session_hint`` (a tmux session name) resolves the ``conceived_at``
    provenance edge server-side when ``auto_provenance_source_id``/
    ``auto_provenance_turn`` aren't already given explicitly — see
    :func:`_resolve_note_provenance`.

    Returns a dict with ``id``, ``source_id`` (same as ``id``), ``title``,
    ``short_description``, ``org``, ``lines``, ``chars``, ``attachments``
    (list of attachment dicts), ``rich_content`` (bool), ``auto_provenance``
    (optional dict ``{source_id, turn}``). Mirrors :func:`cli.cmd_note`
    output fields so callers can render the same echo lines.

    Title resolution: explicit ``title`` (non-empty) wins. Otherwise the
    body's first line with words is the lazy-fallback, as one reads it:
    without marks, pictures and the addresses of links. The body is never
    modified.

    ``short_description`` is stored as-is when provided; absent, the
    column stays NULL.

    ``html_path`` enables rich-content mode — the HTML is stored as a
    version-paired attachment keyed by ``<source-id>@1``. ``attachments``
    files are stored and ``{1}``/``{2}`` positional placeholders in
    ``content`` are rewritten to ``graph://<id>`` markers.
    """
    if title is not None and not title.strip():
        raise ValueError("title cannot be empty when set explicitly")
    from .models import Source, Thought, Edge, new_id

    tags = list(tags or [])
    is_rich = bool(html_path)
    meta: dict = {"tags": tags, "author": author or os.environ.get("BD_ACTOR", "user")}
    if is_rich:
        meta["rich_content"] = True

    source_key = f"note:{new_id()}"
    # publication_state explicit even though the Source dataclass default is
    # "curated" — long-running server processes may have imported an older
    # Source class, and the intent ("graph note is cross-session visible")
    # shouldn't hinge on process restart.
    source = Source(
        type="note",
        platform="local",
        title=title if title is not None else _title_from_content(content),
        file_path=source_key,
        metadata=meta,
        publication_state="curated",
        short_description=short_description,
        keywords=keywords,
        persona_id=persona_id,
        session_id=session_id,
    )

    db = _open(org)
    if not force:
        _check_duplicate_note(db, content)
    try:
        # Everything slow comes first. Then only rows, in one transaction: a
        # refused write leaves no half a note, and nobody waits for files.
        html_taken = _take_in_file(db, html_path) if is_rich else None
        names = list(attachment_names or [])
        taken = [_take_in_file(db, fp, names[index] if index < len(names) else None)
                 for index, fp in enumerate(attachments or [])]
        if session_hint and not (auto_provenance_source_id and auto_provenance_turn):
            auto_provenance_source_id, auto_provenance_turn = _resolve_note_provenance(
                db, session_hint, title=content[:80],
            )

        db.insert_source(source, commit=False)

        att_records: list[dict] = []

        if is_rich:
            html_att = _store_attachment_db(
                db, html_taken, source_id=f"{source.id}@1", persona_id=persona_id, session_id=session_id,
                commit=False,
            )
            att_records.append({
                "id": html_att.id, "filename": html_att.filename,
                "kind": "html", "source_id": f"{source.id}@1",
            })

        if taken:
            att_ids = []
            for file in taken:
                att = _store_attachment_db(db, file, source_id=source.id, persona_id=persona_id,
                                           session_id=session_id, commit=False)
                att_ids.append(att.id)
                att_records.append({
                    "id": att.id, "filename": att.filename,
                    "kind": "file", "source_id": source.id,
                })
            content = _bind_attachment_slots(content, att_ids)
            meta[_NOTE_ATTACHMENT_SLOTS_KEY] = att_ids
            db.conn.execute(
                "UPDATE sources SET metadata = ? WHERE id = ?",
                (json.dumps(meta), source.id),
            )

        thought = Thought(
            source_id=source.id,
            content=content,
            role="user",
            turn_number=1,
            tags=tags,
            persona_id=persona_id,
            session_id=session_id,
        )
        db.insert_thought(thought)
        db.insert_note_version(source.id, 1, content, persona_id=persona_id, session_id=session_id)

        if auto_provenance_source_id and auto_provenance_turn:
            db.insert_edge(Edge(
                source_id=source.id,
                source_type="source",
                target_id=auto_provenance_source_id,
                target_type="source",
                relation="conceived_at",
                metadata={
                    "turns": {
                        "from": auto_provenance_turn,
                        "to": auto_provenance_turn,
                    },
                },
            ))

        db.commit()
        warnings = _show_warnings(db, content)
    finally:
        db.close()

    lines = content.count("\n") + (1 if content else 0)
    return {
        "id": source.id,
        "source_id": source.id,
        "title": source.title,
        "short_description": source.short_description,
        "keywords": source.keywords,
        "org": _resolve_org(org) or "",
        "visible_to": note_visible_to(_resolve_org(org), source.publication_state),
        "lines": lines,
        "chars": len(content),
        "content": content,
        "attachments": att_records,
        "rich_content": is_rich,
        "warnings": warnings,
        "auto_provenance": (
            {"source_id": auto_provenance_source_id, "turn": auto_provenance_turn}
            if auto_provenance_source_id and auto_provenance_turn else None
        ),
    }


def update_note(
    source_id: str,
    content: str | None = None,
    *,
    title: str | None = None,
    integrate_comments: list[str] | None = None,
    attachments: list[str] | None = None,
    attachment_names: list[str | None] | None = None,
    html_path: str | None = None,
    short_description: str | None = None,
    keywords: str | None = None,
    persona_id: str | None = None,
    session_id: str | None = None,
    org: str | None = None,
    expected_version: int | None = None,
    before_commit: Callable[[Any, int], None] | None = None,
) -> dict:
    """Update a note's body and/or metadata.

    ``expected_version`` is the version the new body was written from. When
    the note has moved past it, nothing is written and
    :class:`note_suggestions.NoteConflict` (``stale_version``) names the
    current one. The check and the write are one transaction. Without it the
    last writer wins, as before. ``before_commit(db, new_version)`` runs in
    that same transaction; raising undoes the whole update.

    Cross-org resolves ``source_id``; refuses peer-origin targets with
    :class:`CrossOrgWriteError`. At least one of ``content``, ``title``,
    ``short_description``, ``keywords`` (or attachments / integrated
    comments) must be provided.

    **Body vs metadata semantics:**

    - When ``content`` is provided, the body is rewritten and a new
      version row is appended to ``note_versions``. The thought row
      backing the source is updated.
    - When ``content`` is ``None``, this is a *metadata-only* update —
      no body write, no version bump, no thought-row touch. Useful for
      changing only the title / short_description / keywords / tags.

    **Title semantics:**

    - ``title="..."`` (non-empty): write that string to the title column.
    - ``title=None`` AND existing title is non-empty: title is preserved
      regardless of body changes.
    - ``title=None`` AND existing title is empty AND ``content`` is
      provided: derive from content's leading ``# heading`` (lazy
      fallback for legacy notes). This branch never fires when content
      is None.

    The auto-rederive on body update is intentionally gone — title is a
    first-class metadata field, not a derived view of the body.

    Returns a dict with ``source_id``, ``org``, ``content`` (when body
    updated), ``new_version`` (when body updated), ``lines`` / ``chars``
    (when body updated), ``integrated``, ``not_found_comments``,
    ``rich_content``, ``attachments``, ``title``, ``short_description``,
    ``keywords``.

    Rich-content notes (``metadata.rich_content == True``) require
    ``html_path`` whenever ``content`` is provided; the dual
    HTML/markdown update keeps the version pair consistent.

    File attachment positions are stable across body-only edits.  Passing
    ``attachments`` replaces the note's positional ``{1}``, ``{2}``, ...
    slot map; omitting it reuses the stored map.  Legacy notes that have
    attachments but no persisted slot order fail safe when a body uses
    placeholders: the caller must re-pass the complete ordered attachment
    list once rather than risk silently binding an image to the wrong slot.
    """
    # Reject pure no-op calls early. At least one mutation must be
    # specified; otherwise the caller is asking for nothing and we'd
    # silently no-op while still claiming success in the response.
    has_body_change = content is not None
    has_metadata_change = (
        title is not None
        or short_description is not None
        or keywords is not None
        or bool(integrate_comments)
        or bool(attachments)
        or html_path is not None
    )
    if not has_body_change and not has_metadata_change:
        raise ValueError(
            "update_note requires at least one of content, title, "
            "short_description, keywords, attachments, html_path, or "
            "integrate_comments"
        )

    # If the caller is doing a metadata-only update, content-shaped
    # operations (attachment placeholder substitution, version bumping,
    # rich-content HTML pairing, comment integration into a new version)
    # are not applicable. Reject mixing these with content=None so the
    # boundary is clean.
    if not has_body_change:
        if attachments or html_path:
            raise ValueError(
                "attachments and html_path require a body update "
                "(content cannot be None)"
            )
        if integrate_comments:
            raise ValueError(
                "integrate_comments requires a body update "
                "(content cannot be None)"
            )

    if (expected_version is not None or before_commit is not None) and not has_body_change:
        raise ValueError("expected_version applies to a body update")

    if title is not None and not title.strip():
        raise ValueError("title cannot be empty when set explicitly")

    # Resolve source cross-org. Scopeless callers auto-derive the write
    # target to the source's home org. Callers with an explicit caller
    # org that mismatches the source's home raise CrossOrgWriteError
    # (per graph://bcce359d-a1d § Cross-org write semantics).
    caller = _resolve_org(org) or ""

    # Try own-org first; if that misses, scan peers (including raw rows
    # so the auto-derive path works even for internal-state peer notes).
    # A moved-stub row (deprecated=1, moved_to_org set) means the live
    # data has relocated to another org — treat it as not-found-here and
    # fall through to peer scan, preferring the forwarding org.
    own_db = _open(org)
    forward: str | None = None
    try:
        resolved: dict | None = own_db.get_source(source_id)
        if resolved is not None and resolved.get("moved_to_org"):
            forward = resolved["moved_to_org"]
            resolved = None
    finally:
        own_db.close()

    origin_org = caller if resolved else ""
    if resolved is None:
        peers = sorted(resolve_peers(caller or None, None))
        if forward:
            # Try the forwarding pointer first, then everyone else.
            peers = [forward] + [p for p in peers if p != forward]
        for peer in peers:
            peer_db = open_peer_db(peer)
            if peer_db is None:
                continue
            hit = peer_db.get_source(source_id)
            if hit is None:
                continue
            # Skip chained moved-stubs in peers — only a live row counts.
            if hit.get("moved_to_org"):
                forward = hit["moved_to_org"]
                continue
            resolved = hit
            origin_org = peer
            break

    if resolved is None:
        raise LookupError(f"No source found matching '{source_id}'")

    # Explicit-mismatch → refuse. Scopeless caller falls through and writes
    # to the source's home.
    if caller and origin_org and origin_org != caller:
        raise CrossOrgWriteError(resolved["id"], origin_org)

    if resolved.get("type") != "note":
        raise ValueError(
            f"can only update notes (source is type {resolved.get('type')!r})"
        )

    src_id = resolved["id"]
    meta = resolved.get("metadata") or {}
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except (json.JSONDecodeError, TypeError):
            meta = {}
    is_rich = bool(meta.get("rich_content"))

    if has_body_change and is_rich and not html_path:
        raise ValueError(
            "rich-content note requires html_path on update "
            "(both markdown and HTML must be updated together)"
        )

    # Write to the source's home org (auto-derive). For scopeless callers
    # the resolved peer DB IS the home. Only when caller + origin are
    # identical does the explicit-org path apply.
    write_org = origin_org or None
    db = _open(write_org)
    att_records: list[dict] = []
    integrated: list[str] = []
    not_found: list[str] = []
    next_version: int | None = None
    try:
        # Everything slow comes first: nobody waits for files.
        html_taken = _take_in_file(db, html_path) if html_path else None
        names = list(attachment_names or [])
        taken = [_take_in_file(db, fp, names[index] if index < len(names) else None)
                 for index, fp in enumerate(attachments or [])]
        if expected_version is not None:
            # Take the write lock before reading the version, so no other
            # writer can save between the check and this write.
            db.conn.execute("BEGIN IMMEDIATE")
            current = max(1, db.get_max_note_version(src_id))
            if current != expected_version:
                raise note_suggestions.NoteConflict(
                    "stale_version",
                    f"the note is at version {current}, not {expected_version}",
                    current_version=current,
                )
        # Defence in depth: the write target must own the actual data,
        # not just a source row. A bare source row without thoughts is
        # a corrupt/orphaned state (moved-stub leak, half-finished
        # migration, manual SQL); refuse to write into it rather than
        # producing a broken metadata-only update.
        thoughts = db.get_thoughts_by_source(src_id)
        if not thoughts:
            raise LookupError(
                f"no thought found for source {src_id[:12]} in "
                f"{write_org or 'caller'} db — refusing to write "
                f"into a source row without backing data"
            )
        thought = thoughts[0]

        if has_body_change:
            metadata_changed = False
            placeholder_slots = _attachment_placeholder_slots(content)
            if attachments:
                missing_slots = sorted(
                    slot
                    for slot in placeholder_slots
                    if slot > len(attachments)
                )
                if missing_slots:
                    raise ValueError(
                        "attachment placeholder slot(s) "
                        + ", ".join(str(slot) for slot in missing_slots)
                        + " have no binding; provide the complete ordered "
                        "--attach list"
                    )
                att_ids = []
                for file in taken:
                    att = _store_attachment_db(db, file, source_id=src_id, persona_id=persona_id,
                                               session_id=session_id, commit=False)
                    att_ids.append(att.id)
                    att_records.append({
                        "id": att.id, "filename": att.filename,
                        "kind": "file", "source_id": src_id,
                    })
                meta[_NOTE_ATTACHMENT_SLOTS_KEY] = att_ids
                metadata_changed = True
            else:
                att_ids = _note_attachment_slots(meta)
                if placeholder_slots and not att_ids:
                    existing_attachment = db.conn.execute(
                        "SELECT 1 FROM attachments "
                        "WHERE source_id = ? LIMIT 1",
                        (src_id,),
                    ).fetchone()
                    if existing_attachment is not None:
                        raise ValueError(
                            "this legacy note has attachments but no stable "
                            "slot order; re-pass the complete ordered "
                            "--attach list once"
                        )

            if att_ids and placeholder_slots:
                missing_slots = sorted(
                    slot for slot in placeholder_slots if slot > len(att_ids)
                )
                if missing_slots:
                    raise ValueError(
                        "attachment placeholder slot(s) "
                        + ", ".join(str(slot) for slot in missing_slots)
                        + " have no binding; provide the complete ordered "
                        "--attach list"
                    )

            content = _bind_attachment_slots(content, att_ids)

            current_max = db.get_max_note_version(src_id)
            if current_max == 0:
                db.insert_note_version(src_id, 1, thought["content"], persona_id=persona_id, session_id=session_id)
                next_version = 2
            else:
                next_version = current_max + 1

            db.insert_note_version(
                src_id, next_version, content, persona_id=persona_id, session_id=session_id,
                created_at=db.next_note_version_time(src_id),
            )

            if html_path:
                html_att = _store_attachment_db(
                    db, html_taken, source_id=f"{src_id}@{next_version}", persona_id=persona_id, session_id=session_id,
                    commit=False,
                )
                att_records.append({
                    "id": html_att.id, "filename": html_att.filename,
                    "kind": "html", "source_id": f"{src_id}@{next_version}",
                })
                if not is_rich:
                    meta["rich_content"] = True
                    metadata_changed = True
                    is_rich = True

            if metadata_changed:
                db.conn.execute(
                    "UPDATE sources SET metadata = ? WHERE id = ?",
                    (json.dumps(meta), src_id),
                )

            db.update_thought_content(thought["id"], content)

            for cid in (integrate_comments or []):
                row = db.conn.execute(
                    "SELECT id FROM note_comments "
                    "WHERE (id = ? OR id LIKE ?) AND source_id = ?",
                    (cid, f"{cid}%", src_id),
                ).fetchone()
                if row:
                    db.integrate_comment(row["id"], commit=False)
                    integrated.append(row["id"])
                else:
                    not_found.append(cid)

        # ── Title update ────────────────────────────────────────────
        # Title is a first-class metadata column. We only rewrite it when
        # the caller is explicit (via ``title=``) or when the existing
        # title is empty AND we have new body content to derive from
        # (lazy fallback for legacy notes that were created without a
        # title). Body edits never silently mutate the title — that was
        # the regression that bricked auto-network notes via the
        # Update Title & Summary action's body-edit dance.
        existing_title = (resolved.get("title") or "").strip()
        if title is not None:
            db.conn.execute(
                "UPDATE sources SET title = ? WHERE id = ?",
                (title, src_id),
            )
        elif has_body_change and not existing_title:
            db.conn.execute(
                "UPDATE sources SET title = ? WHERE id = ?",
                (_title_from_content(content), src_id),
            )

        if short_description is not None:
            db.conn.execute(
                "UPDATE sources SET short_description = ? WHERE id = ?",
                (short_description, src_id),
            )
        if keywords is not None:
            db.conn.execute(
                "UPDATE sources SET keywords = ? WHERE id = ?",
                (keywords, src_id),
            )

        if before_commit is not None:
            before_commit(db, next_version)
        db.commit()
        warnings = _show_warnings(db, content) if has_body_change else []
    finally:
        db.close()

    body_lines = content.count("\n") + (1 if content else 0) if has_body_change else 0
    body_chars = len(content) if has_body_change else 0
    return {
        "new_version": next_version,
        "source_id": src_id,
        "org": origin_org or caller or "",
        "visible_to": note_visible_to(origin_org or caller, resolved.get("publication_state")),
        "lines": body_lines,
        "chars": body_chars,
        "content": content if has_body_change else None,
        "integrated": integrated,
        "not_found_comments": not_found,
        "rich_content": is_rich,
        "warnings": warnings,
        "attachments": att_records,
        "title": title,
        "short_description": short_description,
        "keywords": keywords,
    }


def attach_file(
    file_path: str,
    *,
    source_id: str | None = None,
    turn_number: int | None = None,
    alt_text: str | None = None,
    original_filename: str | None = None,
    org: str | None = None,
) -> dict:
    """Store a file attachment in ``org``'s DB (hash-dedup).

    Returns a dict shaped like the ``attachments`` row: ``id``, ``hash``,
    ``filename``, ``mime_type``, ``size_bytes``, ``file_path``,
    ``source_id``, ``turn_number``, ``alt_text``. Raises
    :class:`FileNotFoundError` if the file does not exist.

    Cross-org: scopeless caller auto-derives to the source's home org;
    explicit caller mismatch raises :class:`CrossOrgWriteError`.
    Attachments travel with their source.

    ``source_id`` may be a unique prefix for CLI ergonomics, but attachment
    rows always store the source's canonical full ID.  Keeping that invariant
    at the service boundary prevents writers using different prefix lengths
    from creating attachment keys that later readers cannot address.
    """
    if source_id:
        write_org = _write_org_for_source(source_id, org=org)
    else:
        write_org = org
    db = _open(write_org)
    try:
        canonical_source_id = source_id
        if source_id:
            resolved = db.resolve_source_strict(source_id)
            if resolved is None:
                raise ValueError(
                    f"no source found matching {source_id!r}; attachment not stored"
                )
            if isinstance(resolved, list):
                candidates = ", ".join(row["id"][:12] for row in resolved[:5])
                raise ValueError(
                    f"multiple sources match {source_id!r} ({candidates}); "
                    "use a longer prefix"
                )
            canonical_source_id = resolved["id"]
        att = _store_attachment_db(
            db,
            file_path,
            source_id=canonical_source_id,
            turn_number=turn_number,
            alt_text=alt_text,
            original_filename=original_filename,
        )
    finally:
        db.close()
    return {
        "id": att.id,
        "hash": att.hash,
        "filename": att.filename,
        "mime_type": att.mime_type,
        "size_bytes": att.size_bytes,
        "file_path": att.file_path,
        "source_id": att.source_id,
        "turn_number": att.turn_number,
        "alt_text": att.alt_text,
    }


def create_edge(
    from_id: str,
    to_id: str,
    *,
    from_type: str = "source",
    to_type: str = "source",
    relation: str = "references",
    turns: tuple[int, int] | None = None,
    note: str | None = None,
    metadata: dict | None = None,
    org: str | None = None,
) -> dict:
    """Create a graph edge in ``org``'s DB.

    Used by :func:`cli.cmd_link` and ``api_graph_link``. Edges live
    in the caller's own org DB even when the target source is peer-origin
    — per the signpost (graph://bcce359d-a1d § Cross-org write semantics),
    edges/beads are caller-owned artifacts that may reference peer IDs.

    Returns the inserted edge row as a dict: ``id``, ``source_id``,
    ``source_type``, ``target_id``, ``target_type``, ``relation``,
    ``metadata``, ``created_at``.
    """
    from .models import Edge as _Edge

    meta = dict(metadata or {})
    if turns is not None:
        meta["turns"] = {"from": int(turns[0]), "to": int(turns[1])}
    if note:
        meta["note"] = note

    edge = _Edge(
        source_id=from_id,
        source_type=from_type,
        target_id=to_id,
        target_type=to_type,
        relation=relation,
        metadata=meta,
    )

    db = _open(org)
    try:
        db.insert_edge(edge)
        db.commit()
    finally:
        db.close()
    return {
        "id": edge.id,
        "source_id": edge.source_id,
        "source_type": edge.source_type,
        "target_id": edge.target_id,
        "target_type": edge.target_type,
        "relation": edge.relation,
        "metadata": edge.metadata,
        "created_at": edge.created_at,
    }


def _queued_original(db: GraphDB, source_id: str, sha256: str) -> dict | None:
    """The newest message of *source_id* that was queued and has these words."""
    rows = db.conn.execute(
        "SELECT id, content FROM thoughts WHERE source_id = ? AND message_id LIKE 'claude-queued-user:%'"
        " ORDER BY turn_number DESC LIMIT 500", (source_id,))
    for row in rows:
        words = row["content"] or ""
        if sha256 in {hashlib.sha256(w.encode("utf-8", "replace")).hexdigest()
                      for w in (words, words.strip(), _unwrap_message(words))}:
            return row
    return None


def persist_corrected_thought(
    *,
    org: str | None,
    session_uuid: str,
    target_message_id: str,
    original_sha256: str,
    corrected_text: str,
    extra_metadata: dict | None = None,
) -> dict | None:
    """Persist an accepted turn correction as a superseding graph thought.

    Inserts a new ``user`` thought into the same session source as the
    original turn — body is *exactly* ``corrected_text``, mirroring the
    contract on the dashboard side that an accepted correction is a full
    replacement of the user message, never a patch or comment. The new
    thought carries ``message_id = supersedes:<target_message_id>`` so a
    second accept call for the same target hits the same row instead of
    duplicating it. A ``supersedes`` edge from the corrected thought to the
    original is also inserted (ignored on conflict — the
    ``edges.UNIQUE(source_id, target_id, relation)`` constraint enforces
    idempotency at the DB level).

    Resolution:

    * The session source is found inside the ``org`` DB by
      ``type='session'`` AND ``metadata.session_uuid == session_uuid``.
    * The original thought is found inside that source by
      ``message_id == target_message_id``, or, for one typed while the session
      worked, by its words: it is stored once, as it was queued, and the page
      may know it by the id it got when it was taken up.

    Fails closed: returns ``None`` (and writes nothing) when either lookup
    misses. Callers should not surface that as an error to the operator —
    the dashboard's accept transition is the source of truth for "the
    correction was accepted"; graph-side persistence is opportunistic.

    Returns ``{"thought_id", "edge_id", "source_id", "message_id",
    "created"}`` on success, where ``created`` is ``False`` for an
    idempotent re-call that found the prior corrected thought.
    """
    from .models import Thought as _Thought, Edge as _Edge

    if not session_uuid or not target_message_id \
            or not original_sha256 or corrected_text is None:
        return None

    derived_message_id = f"supersedes:{target_message_id}"

    db = _open(org)
    try:
        src_row = db.conn.execute(
            "SELECT id FROM sources WHERE type = 'session'"
            " AND json_extract(metadata, '$.session_uuid') = ?"
            " LIMIT 1",
            (session_uuid,),
        ).fetchone()
        if not src_row:
            return None
        source_id = src_row["id"]

        original = db.conn.execute(
            "SELECT id FROM thoughts WHERE source_id = ? AND message_id = ?"
            " LIMIT 1",
            (source_id, target_message_id),
        ).fetchone() or _queued_original(db, source_id, original_sha256)
        if not original:
            return None
        original_thought_id = original["id"]

        existing = db.conn.execute(
            "SELECT id FROM thoughts WHERE source_id = ? AND message_id = ?"
            " LIMIT 1",
            (source_id, derived_message_id),
        ).fetchone()
        if existing:
            existing_id = existing["id"]
            # Edge insert is idempotent via UNIQUE constraint, but call it
            # anyway so a half-applied prior run gets healed.
            edge = _Edge(
                source_id=existing_id,
                source_type="thought",
                target_id=original_thought_id,
                target_type="thought",
                relation="supersedes",
                metadata={
                    "session_uuid": session_uuid,
                    "target_message_id": target_message_id,
                    "original_sha256": original_sha256,
                },
            )
            db.insert_edge(edge)
            db.commit()
            return {
                "thought_id": existing_id,
                "edge_id": edge.id,
                "source_id": source_id,
                "message_id": derived_message_id,
                "created": False,
            }

        next_turn_row = db.conn.execute(
            "SELECT COALESCE(MAX(turn_number), 0) + 1 AS n"
            " FROM thoughts WHERE source_id = ?",
            (source_id,),
        ).fetchone()
        next_turn = int(next_turn_row["n"]) if next_turn_row else 1

        meta: dict = {
            "kind": "turn_correction_supersedes",
            "session_uuid": session_uuid,
            "target_message_id": target_message_id,
            "original_thought_id": original_thought_id,
            "original_sha256": original_sha256,
        }
        if extra_metadata:
            for k, v in extra_metadata.items():
                if v is not None and k not in meta:
                    meta[k] = v

        thought = _Thought(
            source_id=source_id,
            content=corrected_text,
            role="user",
            turn_number=next_turn,
            message_id=derived_message_id,
            metadata=meta,
        )
        db.insert_thought(thought)

        edge = _Edge(
            source_id=thought.id,
            source_type="thought",
            target_id=original_thought_id,
            target_type="thought",
            relation="supersedes",
            metadata={
                "session_uuid": session_uuid,
                "target_message_id": target_message_id,
                "original_sha256": original_sha256,
            },
        )
        db.insert_edge(edge)
        db.commit()

        return {
            "thought_id": thought.id,
            "edge_id": edge.id,
            "source_id": source_id,
            "message_id": derived_message_id,
            "created": True,
        }
    finally:
        db.close()


def get_turn_content(
    source_id: str,
    turn_number: int,
    *,
    org: str | None = None,
) -> str | None:
    """Return the content of a single turn of ``source_id`` (or None).

    Scopeless callers scan every org DB for the source.
    """
    def _probe(db: GraphDB) -> dict | None:
        row = db.conn.execute(
            "SELECT content FROM thoughts WHERE source_id = ? AND turn_number = ? "
            "LIMIT 1",
            (source_id, turn_number),
        ).fetchone()
        # Return as a dict so _scan_orgs_for_row can annotate + return it.
        return {"content": row["content"]} if row else None

    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        hit = _scan_orgs_for_row(_probe)
        return hit["content"] if hit else None
    db = _open(org)
    try:
        row = db.conn.execute(
            "SELECT content FROM thoughts WHERE source_id = ? AND turn_number = ? "
            "LIMIT 1",
            (source_id, turn_number),
        ).fetchone()
        return row["content"] if row else None
    finally:
        db.close()


def stats(
    *,
    org: str | None = None,
) -> dict:
    """Return DB statistics (table counts).

    Scopeless callers sum counts across every org DB.
    """
    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        merged: dict[str, int] = {}
        for _slug, slug_db in _iter_org_dbs():
            for k, v in slug_db.stats().items():
                if isinstance(v, int):
                    merged[k] = merged.get(k, 0) + v
                else:
                    merged.setdefault(k, v)
        return merged
    db = _open(org)
    try:
        return db.stats()
    finally:
        db.close()


def get_tree(
    root: str | None = None,
    *,
    depth: int = 3,
    org: str | None = None,
) -> list[dict]:
    """Return hierarchy tree nodes rooted at ``root`` (or full tree).

    Scopeless callers union across every org DB (trees are org-local, so
    the union preserves per-org structure with each node carrying its
    origin slug).
    """
    resolved_org = _resolve_org(org)
    if _global_scope_active(resolved_org, None):
        return _union_across_orgs(lambda d: d.get_tree(root, depth=depth))
    db = _open(org)
    try:
        return db.get_tree(root, depth=depth)
    finally:
        db.close()


def write_journal_entry(
    data: dict,
    *,
    org: str | None = None,
) -> dict:
    """Write a structured journal entry to ``org``'s DB.

    ``data`` must include ``compact``, ``normal``, ``timestamp_start``,
    ``timestamp_end``. Optional: ``expanded``, ``entry_type``, ``edges``
    (list of ``{target, relation, turn}``). Mirrors ``cli.cmd_journal_write``.

    Returns ``{"source_id": str, "edge_count": int, "org": str}``.
    """
    from .models import Source, Thought, Edge as _Edge, new_id

    for field in ("compact", "normal", "timestamp_start", "timestamp_end"):
        if field not in data:
            raise ValueError(f"missing required field: {field}")

    source_key = f"journal:{new_id()}"
    metadata = {
        "expanded": data.get("expanded", ""),
        "timestamp_start": data["timestamp_start"],
        "timestamp_end": data["timestamp_end"],
        "entry_type": data.get("entry_type", "attention"),
    }
    source_session_id = data.get("source_session_id") or ""
    if source_session_id:
        metadata["source_session_id"] = source_session_id
    src = Source(
        type="journal",
        platform="autonomy",
        title=data["compact"],
        file_path=source_key,
        metadata=metadata,
        created_at=data["timestamp_start"],
    )

    db = _open(org)
    try:
        db.insert_source(src)
        db.insert_thought(Thought(
            source_id=src.id, content=data["normal"], role="user", turn_number=1,
        ))
        edge_count = 0
        for edge_data in data.get("edges", []) or []:
            target = edge_data.get("target")
            if not target:
                continue
            resolved_src = db.get_source(target)
            resolved = resolved_src["id"] if resolved_src else target
            db.insert_edge(_Edge(
                source_id=src.id,
                source_type="source",
                target_id=resolved,
                target_type="source",
                relation=edge_data.get("relation", "drew_from"),
                metadata={"turn": edge_data.get("turn")},
            ))
            edge_count += 1
        db.commit()
    finally:
        db.close()

    return {
        "source_id": src.id,
        "edge_count": edge_count,
        "org": _resolve_org(org) or "",
    }


def get_context(
    source_id: str,
    turn_number: int,
    *,
    window: int = 3,
    org: str | None = None,
) -> dict | None:
    """Return the content of ``turn_number`` plus ``window`` turns on
    either side, cross-org resolved.

    Mirrors the ``graph context`` CLI output in structured form so the
    dashboard ``/api/context/*`` handler and future consumers can stop
    parsing plain-text output.

    Returns ``None`` if the source is not found. Otherwise:

        {"source": {...}, "center_turn": int,
         "turns": [{"turn_number", "role", "content", "created_at"}, ...]}
    """
    source = get_source(source_id, org=org)
    if source is None:
        return None
    origin = source.get("org") or ""
    caller = _resolve_org(org) or ""

    if not origin or origin == caller:
        db: GraphDB | None = _open(org)
        own = True
    else:
        db = open_peer_db(origin)
        own = False
    if db is None:
        return None

    try:
        # ``derivations`` stores the model in ``model`` (not ``role``) so
        # project it to a uniform ``role`` label for the merged result.
        rows = db.conn.execute(
            """SELECT turn_number, role, content, created_at FROM thoughts
               WHERE source_id = ? AND turn_number BETWEEN ? AND ?
               UNION ALL
               SELECT turn_number, COALESCE(model, 'assistant') as role,
                      content, created_at FROM derivations
               WHERE source_id = ? AND turn_number BETWEEN ? AND ?
               ORDER BY turn_number""",
            (source["id"], turn_number - window, turn_number + window,
             source["id"], turn_number - window, turn_number + window),
        ).fetchall()
    finally:
        if own:
            db.close()

    return {
        "source": source,
        "center_turn": turn_number,
        "turns": [
            {
                "turn_number": r["turn_number"],
                "role": r["role"],
                "content": r["content"] or "",
                "created_at": r["created_at"] or "",
            }
            for r in rows
        ],
    }


def read_source_full(
    source_id: str,
    *,
    max_chars: int = 50000,
    org: str | None = None,
    peers: list[str] | None = None,
    around_turn: int | None = None,
    window: int = 5,
    tail_n: int | None = None,
    whole_discussion: bool = False,
) -> dict | None:
    """Return a dashboard-ready full read of a source.

    Mirrors the ``graph read --json --first`` response shape so the
    dashboard ``/api/graph/<id>`` handler (and any other
    full-read consumer) can drop the subprocess fork:

        {"source": {...}, "entries": [{turn, role, content, created_at}, ...],
         "truncated": bool, "total_chars": int}

    Cross-org: own-org full surface first, then peer public surface.

    ``max_chars`` semantics:

    * ``max_chars > 0`` — cap the returned content at this many characters
      across all entries. The default 50000 exists for **LLM-prompt
      callers** (e.g. ``_resolve_primer``) that inject the result into a
      model context window and need a hard upper bound. If the cap is
      hit, ``truncated`` is set to True and the tail of the entries list
      is dropped.
    * ``max_chars <= 0`` — **unbounded**. UI / full-read callers that
      render to a human surface should pass ``max_chars=0`` so the full
      transcript comes back. Joins the existing ``around_turn`` and
      ``tail_n`` cases that bypass the cap.

    When ``around_turn`` is given, only entries with
    ``turn_number BETWEEN around_turn - window AND around_turn + window``
    are returned. The ``max_chars`` cap is not applied inside the window
    (search-result deep links must always render the full slice).

    When ``tail_n`` is given (and ``around_turn`` is not), the last
    ``tail_n`` turns of the source are returned: ``MAX(turn_number)`` is
    resolved server-side, then entries with
    ``turn_number > max - tail_n`` are selected. The ``max_chars`` cap is
    not applied (live-tail readers must see complete trailing turns).
    """
    full = (
        _read_source_full(source_id, max_chars=max_chars, org=org, peers=peers,
        around_turn=around_turn, window=window, tail_n=tail_n,
        whole_discussion=whole_discussion)
    )
    if full is not None:
        for entry in full["entries"]:
            entry["content"] = agent_text(entry["content"], full["source"].get("org"))
    return full


def _read_source_full(
    source_id: str,
    *,
    max_chars: int = 50000,
    org: str | None = None,
    peers: list[str] | None = None,
    around_turn: int | None = None,
    window: int = 5,
    tail_n: int | None = None,
    whole_discussion: bool = False,
) -> dict | None:
    resolved = _resolve_org(org)
    source = get_source(source_id, org=org, peers=peers)
    if source is None:
        return None
    origin = source.get("org") or ""
    caller = resolved or ""
    # Publishing a note publishes its text. The discussion about it stays with
    # its organization (comments are never promoted: graph://8cf067e3-ca3); a
    # peer learns how many comments are open, so it does not take the note for
    # settled. The operator and host terminals read everything, also when they
    # have an organization selected (``whole_discussion``).
    as_peer = not whole_discussion and bool(caller) and caller != "personal" and bool(origin) and origin != caller

    # Empty/matching origin → own-org DB. Peer origin → peer pool handle.
    if not origin or origin == caller:
        db: GraphDB | None = _open(org)
        own = True
    else:
        db = open_peer_db(origin)
        own = False
    if db is None:
        return None

    try:
        if around_turn is not None:
            lo = around_turn - window
            hi = around_turn + window
            rows = db.conn.execute(
                """SELECT turn_number, role, content, created_at FROM thoughts
                   WHERE source_id = ? AND turn_number BETWEEN ? AND ?
                   UNION ALL
                   SELECT turn_number, COALESCE(model, 'assistant') as role,
                          content, created_at FROM derivations
                   WHERE source_id = ? AND turn_number BETWEEN ? AND ?
                   ORDER BY turn_number, created_at""",
                (source["id"], lo, hi, source["id"], lo, hi),
            ).fetchall()
            entries_src = [dict(r) for r in rows]
        elif tail_n is not None and tail_n >= 1:
            max_row = db.conn.execute(
                """SELECT MAX(turn_number) AS m FROM (
                       SELECT turn_number FROM thoughts WHERE source_id = ?
                       UNION ALL
                       SELECT turn_number FROM derivations WHERE source_id = ?
                   )""",
                (source["id"], source["id"]),
            ).fetchone()
            max_turn = max_row["m"] if max_row is not None else None
            if max_turn is None:
                entries_src = []
            else:
                lo = max_turn - tail_n + 1
                rows = db.conn.execute(
                    """SELECT turn_number, role, content, created_at FROM thoughts
                       WHERE source_id = ? AND turn_number >= ?
                       UNION ALL
                       SELECT turn_number, COALESCE(model, 'assistant') as role,
                              content, created_at FROM derivations
                       WHERE source_id = ? AND turn_number >= ?
                       ORDER BY turn_number, created_at""",
                    (source["id"], lo, source["id"], lo),
                ).fetchall()
                entries_src = [dict(r) for r in rows]
        else:
            entries_src = db.get_source_content(source["id"])
        comments_src = (
            db.get_comments(source["id"], include_integrated=True)
            if source.get("type") == "note"
            else []
        )
    finally:
        if own:
            db.close()

    # Sweep peer DBs for comments that landed outside the note's home org.
    # Comments are written to the caller's effective org, which may differ
    # from the note's home when GRAPH_DB is pinned or org context is set.
    extra_comments: list[dict] = []
    if source.get("type") == "note":
        seen_ids = {c["id"] for c in comments_src}
        home_slug = origin or resolved or ""
        for slug, peer_db in _iter_org_dbs():
            if slug == home_slug:
                continue
            for c in peer_db.get_comments(source["id"], include_integrated=True):
                if c["id"] not in seen_ids:
                    extra_comments.append({**dict(c), "_store": slug})
                    seen_ids.add(c["id"])
    withheld = 0
    if as_peer:
        # What the caller's own organization wrote about the note is its own.
        others = [c for c in extra_comments if c["_store"] != caller]
        withheld = sum(not c["integrated"] for c in [*comments_src, *others])
        comments_src, extra_comments = [], [c for c in extra_comments if c["_store"] == caller]
    for c in extra_comments:
        c.pop("_store")

    total_chars = 0
    truncated = False
    skip_cap = (
        around_turn is not None
        or (tail_n is not None and tail_n >= 1)
        or max_chars <= 0
    )
    out_entries: list[dict] = []
    for e in entries_src:
        c = e.get("content") or ""
        if not skip_cap:
            remaining = max_chars - total_chars
            if remaining <= 0:
                truncated = True
                break
            if len(c) > remaining:
                c = c[:remaining]
                truncated = True
        out_entries.append({
            "turn_number": e.get("turn_number"),
            "role": e.get("role"),
            "content": c,
            "created_at": e.get("created_at"),
        })
        total_chars += len(c)

    # Source-wide stats — independent of any windowing/truncation applied
    # to ``entries`` above. These power the ``graph read`` trailer so a
    # partial read still surfaces what the source actually contains
    # (otherwise an agent that pipes through ``head`` or hits
    # ``--max-chars`` can mistake "what fit in my view" for "what's
    # there", which has cost real time in past sessions).
    if origin and origin != caller:
        stats_db = open_peer_db(origin)
        stats_owned = False
    else:
        stats_db = _open(org)
        stats_owned = True
    try:
        stats_row = stats_db.conn.execute(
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
    finally:
        if stats_owned:
            stats_db.close()

    source_chars = int(stats_row["chars"] or 0) if stats_row else 0
    source_newlines = int(stats_row["newlines"] or 0) if stats_row else 0
    entry_count = int(stats_row["entry_count"] or 0) if stats_row else 0
    # Lines = total newlines + 1 per entry (each entry starts a new line).
    source_lines = source_newlines + entry_count
    # Turn count: highest turn number, since turns are 1-indexed. For
    # non-session sources MAX(turn_number) typically equals 1, which is
    # fine — the trailer only surfaces the count for session reads.
    turn_count = int(stats_row["max_turn"] or 0) if stats_row else 0

    return {
        "source": source,
        "entries": out_entries,
        "truncated": truncated,
        "total_chars": total_chars,
        "source_chars": source_chars,
        "source_lines": source_lines,
        "entry_count": entry_count,
        "turn_count": turn_count,
        "comments": sorted(
            [_public_comment(dict(c)) for c in comments_src]
            + [_public_comment(dict(c)) for c in extra_comments],
            key=lambda c: c.get("created_at") or "",
        ),
        **({"comments_withheld": withheld} if as_peer and source.get("type") == "note" else {}),
    }


# ── Helpers ──────────────────────────────────────────────────


#: Messages the platform or another session wrote into a session's user turns.
_MACHINE_MESSAGE_RE = re.compile(
    r"\s*(?:<crosstalk\s|<system-|<local-command|<task-notification|<command-name>"
    r"|\[Summary librarian\] |Session \S+ (?:started in workspace|resumed at) "
    # What a session writes about itself on compaction. It can quote approvals.
    r"|This session is being continued from a previous conversation)"
)


def _unwrap_message(content: str) -> str:
    from tools.dashboard.session_harness import _unwrap_pasted_content
    return _unwrap_pasted_content(content)


def _is_machine_message(content: str | None) -> bool:
    """Whether a user turn was written by the platform or another session.
    Claude Code wraps long or multi-line input in ``<pasted_content>``, the
    operator's dictation and a CrossTalk alike, so look inside the wrapper."""
    from tools.dashboard.session_harness import _is_codex_preamble
    text = _unwrap_message(content or "")
    return bool(_MACHINE_MESSAGE_RE.match(text)) or _is_codex_preamble(text)


def _was_delivered(db: GraphDB, queued) -> bool:
    """A message typed while the session worked is stored when queued and again
    when delivered. Whether *queued* has its delivered copy, which is shown."""
    return db.conn.execute(
        "SELECT 1 FROM thoughts WHERE source_id = ? AND turn_number >= ? AND id <> ? "
        "AND TRIM(content) = TRIM(?) AND COALESCE(message_id, '') NOT LIKE 'claude-queued-user:%' LIMIT 1",
        (queued[2], queued[3], queued[7], queued[1])).fetchone() is not None


def _query_attention(
    db: GraphDB,
    *,
    since: str | None = None,
    search: str | None = None,
    last: int | None = None,
    session: str | None = None,
    context: int = 0,
) -> list[dict]:
    """Internal: scan thoughts for human input across sessions.

    No platform allowlist: ``session_type IN ('terminal', 'chatwith', 'host')
    OR NULL`` already scopes this to human-present sessions regardless of
    which harness/platform produced them. A prior ``s.platform IN
    ('claude-code', 'codex-cli', 'codex-tui')`` condition silently excluded
    every ``platform='claude'`` session (the interactive container-agent
    path, in production since 2026-07-03) from attention entirely.
    """
    conditions = [
        "s.type = 'session'",
        "t.role = 'user'",
        """(json_extract(s.metadata, '$.session_type') IN ('terminal', 'chatwith', 'host')
            OR json_extract(s.metadata, '$.session_type') IS NULL)""",
        # Our own jobs: what one was told is never the operator's. Those read
        # live before 2026-12-23 have no type; the launcher alone names a
        # session like this (agents/dispatcher.py).
        """NOT (json_extract(s.metadata, '$.session_type') IS NULL AND (
            COALESCE(json_extract(s.metadata, '$.container_name'), '') LIKE 'agentic-%'
            OR COALESCE(json_extract(s.metadata, '$.container_name'), '') LIKE 'librarian-%'))""",
    ]
    params: list = []

    if since:
        try:
            secs = _shared_parse_duration(since)
        except ValueError:
            secs = None
        if secs is not None:
            from datetime import datetime, timezone, timedelta
            since_iso = (datetime.now(timezone.utc) - timedelta(seconds=secs)).strftime("%Y-%m-%dT%H:%M:%SZ")
            conditions.append("t.created_at >= ?")
            params.append(since_iso)
        else:
            # Not a duration string — assume a raw ISO8601 timestamp.
            conditions.append("t.created_at >= ?")
            params.append(since)
    if search:
        conditions.append("t.content LIKE ?")
        params.append(f"%{search}%")
    if session:
        # Resolve the caller's session argument to concrete source ids in THIS
        # db, then filter by id. The argument may be a source id (exact or
        # prefix), a session_uuid / rollout stem, a tmux_session, or a codex
        # container name (the tmux name for container agents lives in
        # metadata.container_name). The old filter matched only
        # metadata.session_id, so a tmux name like 'auto-0720-012546' silently
        # returned nothing — the same class of gap that already made attention
        # look empty. Mirror the get_session resolver, plus container_name.
        # One tmux name can map to several rollout sources; span them all.
        srows = db.conn.execute(
            "SELECT id FROM sources WHERE type = 'session' AND ("
            "  id = ?"
            "  OR id LIKE ?"
            "  OR json_extract(metadata, '$.session_id') = ?"
            "  OR json_extract(metadata, '$.session_uuid') = ?"
            "  OR json_extract(metadata, '$.tmux_session') = ?"
            "  OR json_extract(metadata, '$.container_name') = ?"
            ")",
            (session, f"{session}%", session, session, session, session),
        ).fetchall()
        ids = [r[0] for r in srows]
        if not ids:
            # No such session in this org — nothing to contribute (correct for
            # the cross-org union: other orgs may still resolve it).
            return []
        placeholders = ",".join("?" for _ in ids)
        conditions.append(f"s.id IN ({placeholders})")
        params.extend(ids)

    where = " AND ".join(conditions)
    limit_val = last if last else 500

    # Most user turns are machine messages, and telling them apart means reading
    # them. So order the candidates first, then read only until there are enough.
    ids = [r[0] for r in db.conn.execute(f"""
        SELECT t.id FROM thoughts t JOIN sources s ON s.id = t.source_id
        WHERE {where} ORDER BY t.created_at DESC
    """, params)]
    rows: list = []
    step = min(max(200, int(limit_val)), 900)      # SQLite limits variables per query
    for at in range(0, len(ids), step):
        batch = ids[at:at + step]
        found = {r[7]: r for r in db.conn.execute(f"""
            SELECT t.created_at, t.content, t.source_id, t.turn_number,
                   COALESCE(t.message_id, '') LIKE 'claude-queued-user:%' as is_queued,
                   json_extract(s.metadata, '$.session_id') as session_name,
                   json_extract(s.metadata, '$.session_type') as session_type,
                   t.id
            FROM thoughts t JOIN sources s ON s.id = t.source_id
            WHERE t.id IN ({",".join("?" * len(batch))})
        """, batch)}
        for r in (found[i] for i in batch if i in found):
            if _is_machine_message(r[1]) or (r[4] and _was_delivered(db, r)):
                continue
            rows.append(r)
            if len(rows) >= limit_val:
                break
        if len(rows) >= limit_val:
            break

    results = list(reversed(rows)) if last else list(rows)
    items = [
        {
            "created_at": r[0] or "",
            "content": _unwrap_message(r[1] or ""),
            "source_id": r[2] or "",
            "turn_number": r[3],
            "is_queued": bool(r[4]),
            "session_name": r[5] or "host",
            "session_type": r[6] or "host",
        }
        for r in results
    ]

    if context and context > 0:
        for item in items:
            src_id = item["source_id"]
            turn = item["turn_number"]
            if turn is None:
                item["context"] = []
                continue
            derivs = db.conn.execute("""
                SELECT turn_number, content, created_at
                FROM derivations
                WHERE source_id = ? AND turn_number BETWEEN ? AND ?
                ORDER BY turn_number
            """, (src_id, turn, turn + context)).fetchall()
            item["context"] = [
                {"turn": d[0], "content": d[1] or "", "created_at": d[2] or ""}
                for d in derivs
            ]
    return items
