"""Cross-org read helpers (auto-txg5.4).

Centralises peer-org resolution, peer-DB opening, and merge primitives
(RRF for ranked search, chronological merge for recency feeds). Both
``ops.*`` and ``settings_ops.*`` call into this module so the peer
semantics stay in one place.

Peer-org visibility rules (from graph://bcce359d-a1d):

- Caller's own org DB is the "full surface" — every row is visible.
- Peer-org DBs are the "public surface" —
  ``publication_state IN ('published','canonical')`` only.
- Peer set defaults to *every other org DB under* ``data/orgs/*.db``; an
  operator may pin a narrower list via the
  ``autonomy.org.peer-subscription#1`` Setting in ``personal.db`` keyed
  by the caller's own slug. An **empty** list means "isolated from every
  other organization" — the operator's own stores (``personal``,
  ``machine``) remain peers, since they are not organizations one
  subscribes to; an **absent** Setting means "subscribe to every peer"
  (the default). Consumers MUST distinguish the two.
- ``GRAPH_DB`` env var shorts every routing decision so tests + overrides
  still pin a single DB; peer resolution returns an empty list in that
  mode.

This module never writes — peer DBs are opened ``mode='ro'`` so peer
state cannot be accidentally mutated. Pooled via ``GraphDB.for_org``.
"""

from __future__ import annotations

import functools
import json
import logging
import os
import sqlite3
from pathlib import Path
from typing import Any, Callable, Iterable

from tools.data_paths import resolve_orgs_root

from .db import (
    GraphDB,
    GraphDBNotReady,
    is_org_slug,
    resolve_caller_db_path,
    _pooled_read_handle,
)


# Public so tests can import and assert against it.
PEER_VISIBLE_STATES = ("published", "canonical")
PEER_STATE_SQL_CLAUSE = " AND s.publication_state IN ('published','canonical')"

PEER_SUBSCRIPTION_SET_ID = "autonomy.org.peer-subscription"
PEER_SUBSCRIPTION_REVISION = 1
PERSONAL_DB_SLUG = "personal"
MACHINE_DB_SLUG = "machine"

# RRF tuning per graph://bcce359d-a1d § Merge algorithms.
RRF_K = 60
OWN_ORG_BOOST = 1.5


# ── Peer resolution ──────────────────────────────────────────


def _orgs_root() -> Path:
    """Return ``data/orgs/`` honouring ``AUTONOMY_ORGS_DIR`` override."""
    from .db import DEFAULT_ORGS_DIR  # avoid circular at import time
    return resolve_orgs_root(None, default=DEFAULT_ORGS_DIR)


def list_org_slugs(*, root: Path | str | None = None) -> list[str]:
    """Enumerate org slugs by globbing ``data/orgs/*.db``. Alphabetical.

    Unlike :func:`org_ops.list_orgs`, does not open each DB to read the
    bootstrap row — cross-org reads treat filename as slug truth. This
    matches the peer-lookup side of ``find_references`` (which also
    falls back to ``path.stem`` when the orgs row is missing).
    """
    d = Path(root) if root else _orgs_root()
    if not d.exists():
        return []
    from .db import LOCAL_STORE_SLUGS

    # The local stores are not organizations (auto-35kmy). They live
    # beside this directory, not in it — and until the one-time relocation
    # has run on an older tree, a file still sitting here is STILL not an
    # organization, so enumeration never yields one either way.
    #
    # AND A FILENAME THAT IS NOT A SLUG IS NOT AN ORGANIZATION EITHER. This
    # function's own docstring says cross-org reads "treat filename as slug
    # truth", and nothing checked the filename. On home that made a stray
    # `orgs/2d4b90cb-1e89-452b-82cb-68ca44fd8e52.db` — a uuid where a slug
    # belonged — a first-class PEER of every org on the box, sorting FIRST in
    # every peer list because digits precede letters, so it was OPENED on every
    # cross-org resolution on the machine — READ-ONLY, and that is all
    # enumeration ever did to it. Its seventy settings and fleet_sync_catalog
    # rows came from somewhere else entirely: 35 `autonomy.schema` plus 35
    # `autonomy.schema.synopsis` registrations, every created_at identical at
    # 2026-08-07T19:00:35Z, captured by the catalog as transaction 1. One
    # read-write open five weeks ago ran schema init and wrote all of it; the
    # file has been inert since (sources=0, thoughts=0). So the minting and the
    # writes are ONE act, not two. Which caller passed the uuid that day is not
    # reconstructible and is not claimed. Established by host-0906-222509,
    # 2026-09-10; two earlier versions of this comment — mine, inheriting their
    # first message — said enumeration had "written through" it, which the
    # timestamps disprove. Root cause of the peering, proved in-process:
    #     resolve_peers('anchore', None) ->
    #         ['2d4b90cb-1e89-452b-82cb-68ca44fd8e52', 'autonomy', ...]
    #
    # Filtered rather than raised, deliberately: this runs on the startup path
    # through SessionMonitor._broadcast_registry, and a raise there stopped
    # home from starting a new worker at all. A stray file in a data directory
    # must not be able to do that. Dropping is also safe in the wrong
    # direction — if this ever excluded a real org the symptom is a missing
    # peer, not a dead process — so anything dropped is named once.
    dropped = []
    slugs = []
    for path in sorted(d.glob("*.db")):
        stem = path.stem
        if stem in LOCAL_STORE_SLUGS:
            continue
        if not is_org_slug(stem):
            dropped.append(stem)
            continue
        slugs.append(stem)
    for stem in dropped:
        if stem not in _UNUSABLE_PEERS:
            _UNUSABLE_PEERS.add(stem)
            _logger.warning(
                "cross-org: %s.db is in the orgs directory but %r is not an "
                "organization slug, so it is NOT a peer. THE CONTENTS OF THIS "
                "DIRECTORY ARE THE REGISTRY — a database named by org_uuid "
                "instead of slug was previously enumerated as a first-class "
                "peer of every org here and replicated into. Remove or rename "
                "the file (auto-kou68).", stem, stem,
            )
    return slugs


def all_store_slugs(*, root: Path | str | None = None) -> list[str]:
    """Every store on this machine: organizations plus the operator's local
    stores that exist. For CONTENT scans — find a source wherever it lives,
    union sessions across stores — where the personal and machine stores
    hold rows exactly as organizations do. NOT for settings peer
    resolution: a local store enters a settings read only through
    ``resolve_peers``' explicit own-stores rule (auto-9uj7i), and an
    organization enumeration stays :func:`list_org_slugs`.
    """
    from .db import LOCAL_STORE_SLUGS, _local_store_db_path

    slugs = list(list_org_slugs(root=root))
    for name in LOCAL_STORE_SLUGS:
        if _local_store_db_path(name, root).exists():
            slugs.append(name)
    return sorted(slugs)


def _read_peer_subscription(caller_slug: str) -> list[str] | None:
    """Look up the peer-subscription Setting in ``personal.db``.

    Returns the configured ``peers`` list, or ``None`` when the Setting is
    absent (= default "subscribe to every peer"). Silent on IO errors so
    a missing ``personal.db`` collapses to the default.

    The Setting lives in ``personal.db`` because peer subscription is a
    per-operator preference, not a shared-org policy (see schema doc in
    ``schemas/org_peer_subscription.py``).
    """
    if os.environ.get("GRAPH_DB"):
        # Test-pinned mode: there are no real per-org DBs; skip.
        return None
    try:
        path = resolve_caller_db_path(PERSONAL_DB_SLUG)
    except Exception:
        return None
    if not Path(path).exists():
        return None
    try:
        # A borrowed pooled handle: this runs on every organization read
        # (resolve_peers), and a fresh connection per call was 3,703 opens of
        # personal.db in ten minutes on Home (2026-09-30, auto-dvdzl).
        db = _pooled_read_handle(path)
    except (sqlite3.Error, GraphDBNotReady):
        return None
    try:
        try:
            row = db.conn.execute(
                "SELECT payload, publication_state FROM settings "
                "WHERE set_id = ? AND schema_revision = ? AND key = ? "
                "  AND excludes IS NULL AND deprecated = 0 "
                "ORDER BY CASE publication_state "
                "    WHEN 'canonical' THEN 0 WHEN 'published' THEN 1 "
                "    WHEN 'curated' THEN 2 ELSE 3 END, "
                "  created_at DESC LIMIT 1",
                (PEER_SUBSCRIPTION_SET_ID, PEER_SUBSCRIPTION_REVISION, caller_slug),
            ).fetchone()
        except sqlite3.OperationalError:
            return None
    finally:
        db.close()
    if row is None:
        return None
    try:
        payload = json.loads(row["payload"])
    except (json.JSONDecodeError, TypeError):
        return None
    peers = payload.get("peers") if isinstance(payload, dict) else None
    if not isinstance(peers, list):
        return None
    return [p for p in peers if isinstance(p, str) and p]


def _platform_follow() -> tuple[str, str] | None:
    """``(org_uuid, link_pub)`` of the follow link committed for Autonomy, or
    None. The link's key identifies it; the organization id alone is only what
    a link's envelope says."""
    global _PLATFORM_FOLLOW
    if _PLATFORM_FOLLOW is None:
        try:
            from .curation import allowlist
            from .schemas.org_follow import normalize_link_pub

            block = allowlist.load(allowlist.DEFAULT_AUTONOMY_PATH).follow or {}
            _PLATFORM_FOLLOW = (
                str(block["org_uuid"]), normalize_link_pub(block["link_pub"]))
        except Exception:
            _PLATFORM_FOLLOW = ()
    return _PLATFORM_FOLLOW or None


_PLATFORM_FOLLOW: tuple | None = None


#: ``(what the personal store's files looked like, {slug: follow row})``.
_FOLLOWS: tuple[tuple, dict[str, dict]] | None = None


def _follows() -> dict[str, dict]:
    """Every follow row by slug, kept until the personal store is written.

    Peer selection is on the path of nearly every read, so the rows are read
    again only when the store's file or its write-ahead log has changed: a
    follow that is narrowed holds from the next read on, whichever process
    wrote it. After ``graph follow remove --keep-mirror`` a row is deprecated
    and its last list still counts."""
    global _FOLLOWS
    from .settings_ops import read_set

    try:
        path = str(resolve_caller_db_path(PERSONAL_DB_SLUG))
        seen: list = [path]
        for name in (path, path + "-wal"):
            try:
                stat = os.stat(name)
                seen.append((stat.st_ino, stat.st_size, stat.st_mtime_ns))
            except FileNotFoundError:
                seen.append(None)
        state = tuple(seen)
        if _FOLLOWS is not None and _FOLLOWS[0] == state:
            return _FOLLOWS[1]
        rows: dict[str, dict] = {}
        if state[1] is not None:
            db = _pooled_read_handle(path)
            try:
                for row in db.conn.execute(
                    "SELECT key, payload FROM settings "
                    "WHERE set_id = 'autonomy.org.follow' AND deprecated = 1 "
                    "AND supersedes IS NULL AND excludes IS NULL ORDER BY updated_at",
                ).fetchall():
                    rows[row["key"]] = json.loads(row["payload"])
            finally:
                db.close()
            for member in read_set(
                "autonomy.org.follow", org=PERSONAL_DB_SLUG, peers=[]).members:
                rows[member.key] = dict(member.payload)
        _FOLLOWS = (state, rows)
        return rows
    except Exception:
        _logger.warning("cross-org: the follow rows are unreadable; what is "
                        "followed stays out of reads", exc_info=True)
        return {}


def _org_id(org: str) -> str | None:
    db = open_peer_db(org)
    row = db.conn.execute("SELECT id FROM orgs LIMIT 1").fetchone() if db else None
    return str(row[0]) if row is not None else None


def is_mirror(slug: str) -> bool:
    """Whether store *slug* is another organization's, held because it is
    followed. A store that can't say what it is counts as one's own, unless a
    follow names it: an own organization never goes quiet, and a damaged
    mirror doesn't open."""
    from .db import LOCAL_STORE_SLUGS, _org_type_of

    if not slug or slug in LOCAL_STORE_SLUGS:
        return False
    kind = _org_type_of(slug)
    return kind == "followed" or (kind is None and slug in _follows())


def _packaged(slug: str, *, org_id: Callable[[str], str | None] | None = None,
              follows: Callable[[], dict[str, dict]] | None = None) -> bool:
    """Whether *slug* holds the guides that come with this software: a mirror
    of Autonomy that no follow ever named. A follow always leaves its row, also
    after it was removed, so nobody else's store passes for it."""
    platform = _platform_follow()
    return bool(platform and is_mirror(slug) and slug not in (follows or _follows)()
                and (org_id or _org_id)(slug) == platform[0])


def is_platform_mirror(slug: str) -> bool:
    """Whether *slug* is the mirror of Autonomy's own feed: its follow uses the
    link committed with this software, or it was filled with the guides that
    come with it (:mod:`tools.graph.platform_guides`). What it is called
    decides nothing."""
    if _packaged(slug):
        return True
    row = _follows().get(slug) if is_mirror(slug) else None
    return row is not None and _platform_follow() == (
        row.get("org_uuid"), row.get("link_pub"))


def follow_reaches(
    slug: str, org: str | None, *,
    org_id: Callable[[str], str | None] = _org_id,
    follows: Callable[[], dict[str, dict]] = _follows,
) -> bool:
    """Whether reads of *org* include store *slug*.

    True for every store that is not a followed mirror. A mirror is included
    only for the organizations its follow names (``organizations`` of
    ``autonomy.org.follow#1``); a row that names none reaches nobody, except
    the row of Autonomy's own committed link. A scopeless caller (``None``,
    the operator's own surfaces) is not narrowed.
    """
    if org is None or org == slug or not is_mirror(slug):
        return True
    payload = follows().get(slug)
    if not payload:
        return _packaged(slug, org_id=org_id, follows=follows)
    organizations = payload.get("organizations")
    if organizations is None:
        return _platform_follow() == (
            payload.get("org_uuid"), payload.get("link_pub"))
    if "*" in organizations:
        return True
    if org == PERSONAL_DB_SLUG:
        return PERSONAL_DB_SLUG in organizations
    return org_id(org) in organizations


def resolve_setting_peers(
    org: str | None,
    explicit_peers: list[str] | None,
) -> list[str]:
    """:func:`resolve_peers` for Settings: a followed organization is never one.

    Its notes are material to read. A Setting decides what this node does, so
    another party's row never takes part, whoever the follow is visible to.
    """
    return [p for p in _candidate_peers(org, explicit_peers) if not is_mirror(p)]


def resolve_peers(
    org: str | None,
    explicit_peers: list[str] | None,
    *,
    root: Path | str | None = None,
) -> list[str]:
    """Pick the peer slug list for a call, without the followed organizations
    that *org* was not chosen for (:func:`follow_reaches`).

    Precedence (highest wins):

    1. Explicit ``explicit_peers`` kwarg (call-site override; ``[]`` means
       "isolated", a non-empty list pins the set).
    2. ``autonomy.org.peer-subscription#1`` Setting in ``personal.db``
       keyed by ``org`` — when the Setting declares ``peers``, its value
       decides which ORGANIZATIONS contribute, however many other org DBs
       exist; the operator's own stores (``personal``, ``machine``) are
       appended regardless of what it names (auto-9uj7i).
    3. Default: every other org slug under ``data/orgs/*.db``, minus the
       caller.

    ``GRAPH_DB`` pinning short-circuits to ``[]`` — the pinned DB has no
    peers to route to. Peers that don't exist on disk are dropped
    silently; peer opens would fail later otherwise, and the spec says
    the set of org DBs IS the registry.
    """
    peers = _candidate_peers(org, explicit_peers, root=root)
    # One look at each for the whole list, and none without a mirror.
    once = {"org_id": functools.lru_cache(maxsize=1)(_org_id),
            "follows": functools.lru_cache(maxsize=1)(_follows)}
    return [p for p in peers if follow_reaches(p, org, **once)]


def _candidate_peers(
    org: str | None,
    explicit_peers: list[str] | None,
    *,
    root: Path | str | None = None,
) -> list[str]:
    if explicit_peers is not None:
        return _filter_existing_peers(explicit_peers, org, root=root)

    if os.environ.get("GRAPH_DB"):
        # Pinned path → no peers. Matches what a fresh ``GraphDB(path)``
        # sees: a single DB with no siblings to route into.
        return []

    if org:
        subscribed = _read_peer_subscription(org)
        if subscribed is not None:
            pinned = _filter_existing_peers(subscribed, org, root=root)
            # The operator's own stores are ALWAYS peers, whatever the
            # subscription declares (auto-9uj7i, graph://21a0da9e-1c2). The
            # subscription exists to opt out of other ORGANIZATIONS'
            # published settings; personal.db never leaves the operator's
            # fleet and the machine store never leaves the machine, so
            # neither can carry another user's content into a read and there
            # is nothing for a subscription to protect against. Silently
            # dropping them would deny D4's sovereignty (every personal
            # answer for this org) and break schema metadata (auto-n77vh
            # puts it in the machine store). BOTH, named individually — an
            # "own stores" list derived from a two-store mental model
            # re-adds personal and drops machine. The explicit
            # ``explicit_peers`` kwarg stays literal, because ``peers=[]``
            # deliberately means own-store-only for identity, credential
            # and policy readers.
            return _with_local_stores(pinned, org, root=root)

    # Default: every other org under data/orgs — which since auto-35kmy is
    # ORGANIZATIONS ONLY, so the operator's own stores enter here the same
    # way they enter a pinned subscription: by the explicit rule, never by
    # a glob happening to include them.
    all_slugs = [s for s in list_org_slugs(root=root) if s != (org or "")]
    return _with_local_stores(all_slugs, org, root=root)


def _with_local_stores(
    peers: list[str], org: str | None, *, root: Path | str | None = None,
) -> list[str]:
    """Append the operator's own stores that exist on disk (auto-9uj7i).

    THE one place a local store enters a peer set. Both named
    individually; existence is the store's own file, since neither
    appears in the org enumeration any more (auto-35kmy).
    """
    from .db import _local_store_db_path

    for own in (PERSONAL_DB_SLUG, MACHINE_DB_SLUG):
        if (
            own != org
            and own not in peers
            and _local_store_db_path(own, root).exists()
        ):
            peers.append(own)
    return peers


def _filter_existing_peers(
    peers: Iterable[str],
    org: str | None,
    *,
    root: Path | str | None = None,
) -> list[str]:
    """Drop the caller from ``peers`` and filter to slugs whose DB exists.

    A LOCAL store named explicitly (``personal``, ``machine``) exists when
    its own file does — it is no longer in the org enumeration
    (auto-35kmy), and an explicit mention must stay addressable.
    """
    from .db import LOCAL_STORE_SLUGS, _local_store_db_path

    all_slugs = set(list_org_slugs(root=root))
    out: list[str] = []
    seen: set[str] = set()
    for p in peers:
        if not p or p == org or p in seen:
            continue
        exists = (
            _local_store_db_path(p, root).exists()
            if p in LOCAL_STORE_SLUGS
            else p in all_slugs
        )
        if exists:
            out.append(p)
            seen.add(p)
    return out


# ── Peer-DB opening ──────────────────────────────────────────


#: Peer identifiers already reported as unusable, so a per-tick loop says it
#: once rather than on every broadcast.
_UNUSABLE_PEERS: set = set()
_logger = logging.getLogger(__name__)


def open_peer_db(slug: str) -> GraphDB | None:
    """Open a peer DB read-only via the pool. ``None`` if unopenable.

    Pool keyed on ``(slug, 'ro')``; the returned instance is shared
    across calls for this process lifetime. Callers MUST NOT close it —
    ``GraphDB.close_all_pooled()`` is owned by startup/teardown.
    """
    try:
        return GraphDB.for_org(slug, mode="ro")
    except (FileNotFoundError, GraphDBNotReady):
        # No file, or a file another component created ahead of the graph
        # schema (fleet enrollment writes its join-state table into the
        # machine store before any GraphDB open): no settings to read yet.
        return None
    except ValueError as exc:
        # AN UNUSABLE PEER IDENTIFIER IS NOT A MISSING FILE, and must not be
        # fatal here. `_org_db_path` refuses a slug that cannot be a filename
        # — None, empty, or uuid-shaped — and a peer list naming a UUID is a
        # DATA defect that predates that guard: home's orgs/ still carries the
        # `2d4b90cb-….db` this path had been opening read-only all along, with
        # seventy replicated rows in it.
        #
        # Raising from here froze home's dashboard. This runs inside
        # SessionMonitor._broadcast_registry, so every replacement worker died
        # at startup ("Application startup failed. Exiting.") while the
        # zero-downtime supervisor kept the incumbent serving hours-old code —
        # which also meant no later commit, including the fix, could reach that
        # machine. Found by host-0906-222509 within two minutes of the guard
        # landing, 2026-09-10.
        #
        # Skipping is not hiding: the peer is reported once per process and the
        # underlying subscription row stays broken and findable. Resolving a
        # uuid to a slug here would be worse — it would make the malformed
        # entry work and entrench it.
        if slug not in _UNUSABLE_PEERS:
            _UNUSABLE_PEERS.add(slug)
            # WORDING MATTERS HERE and the first version got it wrong. It
            # said "fix the subscription row", and there is no subscription
            # row: autonomy.org.peer-subscription has ZERO rows in every store
            # on home — personal, machine and all nine org databases — so every
            # read takes resolve_peers precedence 3, "every other org slug
            # under data/orgs/*.db", and the peer list is built from FILENAMES.
            # Measured by host-0906-222509, 2026-09-10. A message sending its
            # reader to hunt a Setting that does not exist is the same defect as
            # the comment that started this whole thread.
            _logger.warning(
                "cross-org: skipping peer %r — it is not a usable organization "
                "slug (%s). The peer list is built from the filenames in "
                "data/orgs/; something minted a database named by org_uuid "
                "instead of slug. Remove or rename that file (auto-kou68). "
                "Reads continue without this peer.", slug, exc,
            )
        return None


# ── Merge primitives ─────────────────────────────────────────


def rrf_merge(
    lists: list[tuple[str, list[dict]]],
    *,
    limit: int,
    own_org: str | None = None,
    key: str = "id",
) -> list[dict]:
    """Reciprocal-rank-fusion merge.

    ``lists`` is ``[(org_slug, ranked_results), ...]``. Each inner list must
    already be sorted from best to worst for its origin. Every returned
    row is annotated with ``org`` (= origin slug) and ``rrf_score``.

    Scoring: ``score = sum over inner lists of boost / (k + rank)`` where
    rank is 1-based. The same row showing up across lists (duplicate
    ``key``) accumulates its contributions — but we only keep the
    first-seen row's metadata (so own-org data beats peer snippets for
    content shape).

    Round 7l source-aware behaviour: when ``key='source_id'`` (or the
    rows expose a ``source_id`` field for any other key choice that
    repeats), all rows belonging to a surviving source are preserved in
    the output, in their original per-org order. The source's RRF score
    is computed once per (org, source) pair using the source's *first
    appearance* as the rank position — so head + excerpt rows from the
    same source contribute exactly once to a score, then ride the
    source's slot together. ``LIMIT`` applies at the source level
    (distinct keys), not the row level.

    Own-org list is boosted by :data:`OWN_ORG_BOOST`. Top ``limit``
    sources returned, with all their rows in tow.
    """
    # Per-source bookkeeping: {key: {"score": float, "rows": [...], "org": str}}
    # Key insertion order is preserved across orgs so the first org to
    # surface a source pins its row metadata (= own-org wins on ties,
    # matching pre-Round-7l behaviour).
    scored: dict[str, dict[str, Any]] = {}
    for org_slug, results in lists:
        boost = OWN_ORG_BOOST if org_slug == own_org else 1.0
        # Within ONE org's list, group rows by source key in their order
        # of first appearance. Rank-position (1-based) is computed over
        # *distinct sources*, not raw rows — so a source's RRF score is
        # set by its position among distinct sources, not by how many
        # rows it emits. That keeps the source-aware contract intact.
        seen_in_org: dict[str, list[dict]] = {}
        order_in_org: list[str] = []
        for row in results:
            k = row.get(key)
            if not k:
                continue
            if k not in seen_in_org:
                seen_in_org[k] = []
                order_in_org.append(k)
            seen_in_org[k].append(row)
        for rank, k in enumerate(order_in_org, start=1):
            contribution = boost / (RRF_K + rank)
            rows_for_source = seen_in_org[k]
            entry = scored.get(k)
            if entry is None:
                # First org to surface this source pins the row payload.
                # Each row gets a copy with org annotation; rrf_score
                # is filled in later (after we've summed across orgs).
                row_copies = []
                for r in rows_for_source:
                    rc = dict(r)
                    rc.setdefault("org", org_slug)
                    row_copies.append(rc)
                scored[k] = {
                    "score": contribution,
                    "rows": row_copies,
                    "org": org_slug,
                }
            else:
                entry["score"] += contribution
    # Source-level sort + LIMIT, then expand back to row-level output.
    sorted_sources = sorted(scored.values(), key=lambda e: -e["score"])
    output: list[dict] = []
    for entry in sorted_sources[:limit]:
        for row in entry["rows"]:
            row["rrf_score"] = entry["score"]
            output.append(row)
    return output


def chronological_merge(
    lists: list[tuple[str, list[dict]]],
    *,
    limit: int,
    time_field: str = "created_at",
    key: str = "source_id",
) -> list[dict]:
    """Merge per-org lists by ``time_field`` DESC. Truncate to ``limit``
    distinct sources (``key`` field). All rows of a surviving source
    are preserved in the output.

    Each incoming row is annotated with ``org`` (= origin slug) before
    merging. Ties on timestamp fall back to insertion order (Python's
    sort is stable), so the DB the row came from determines the tie
    direction — fine for a recency feed.

    Round 7l source-aware behaviour: ``LIMIT`` counts distinct
    ``source_id``s rather than raw rows. A 30-hit session contributes
    one source-slot; its head + tail rows ride that slot together. This
    is the recency-mode counterpart of the source-level LIMIT applied
    by ``rrf_merge`` for relevance mode.
    """
    combined: list[dict] = []
    for org_slug, rows in lists:
        for row in rows:
            rec = dict(row)
            rec.setdefault("org", org_slug)
            combined.append(rec)
    # Stable sort by timestamp DESC. Rows of one source share a
    # ``source_created_at`` value so they cluster naturally.
    combined.sort(key=lambda r: r.get(time_field) or "", reverse=True)
    # Per-source bucket; first-occurrence pins the source's slot order.
    seen: dict[str, list[dict]] = {}
    for row in combined:
        sid = row.get(key) or row.get("id")
        if sid is None:
            # Fall back to row-level inclusion when no source key is
            # present (legacy callers); each such row gets its own slot.
            sid = id(row)
        if sid in seen:
            seen[sid].append(row)
        elif len(seen) < limit:
            seen[sid] = [row]
        # else: drop — we've hit the source-level limit
    output: list[dict] = []
    for rows in seen.values():
        output.extend(rows)
    return output


# ── Cross-org scanning ───────────────────────────────────────


def run_across_orgs(
    org: str | None,
    peers: list[str] | None,
    fetch_own: "callable[[GraphDB], list[dict]]",
    fetch_peer: "callable[[GraphDB, str], list[dict]]",
    *,
    own_db: GraphDB | None = None,
    include_own: bool = True,
) -> list[tuple[str, list[dict]]]:
    """Run a fetcher against own + peers. Returns [(org, results), ...].

    ``fetch_own`` runs on the caller's own open ``GraphDB`` and gets the
    full surface; ``fetch_peer`` runs on each peer's read-only DB and is
    responsible for applying the ``publication_state`` filter. The
    passed-in ``own_db`` is reused when provided (saves an open per
    call), otherwise a fresh one is opened.

    The output order is ``own`` then peers alphabetical — matches the
    spec's fixed scan order for ``graph://uuid`` resolution.
    """
    results: list[tuple[str, list[dict]]] = []

    close_own = False
    if include_own:
        if own_db is None:
            from .ops import _open as _ops_open  # local: avoid circular
            own_db = _ops_open(org)
            close_own = True
        own_slug = org or ""
        try:
            results.append((own_slug, list(fetch_own(own_db))))
        finally:
            if close_own:
                own_db.close()

    for slug in sorted(peers or []):
        peer_db = open_peer_db(slug)
        if peer_db is None:
            continue
        rows = list(fetch_peer(peer_db, slug))
        results.append((slug, rows))

    return results
