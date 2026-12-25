"""Org registry — filesystem-as-truth + bootstrap orgs table.

Spec: graph://d970d946-f95 (Org Registry & Identity).
Per-org DB decision: graph://7c296600-19b.
Cross-org rules: graph://bcce359d-a1d.

The set of ``data/orgs/*.db`` files IS the org registry. There is no
separate registry file. Adding an org = creating its DB; removing =
deleting the file (after refusing if Settings elsewhere reference the
slug). Each per-org DB carries a single ``orgs`` row that identifies it.

Rich identity (display name, byline, color, favicon) lives as an
``autonomy.org#1`` Setting in the same DB; the schema for that Setting
is defined by auto-S1, so the bootstrap seed here is best-effort —
silently skipped when the schema is unregistered.
"""

from __future__ import annotations

import json
import logging
import re
import os
import secrets
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any

from tools.data_paths import DATA_ROOT, resolve_orgs_root

from .db import GraphDB, GraphDBMissing, GraphDBNotReady
from . import schemas
from .schemas.registry import SchemaValidationError


logger = logging.getLogger(__name__)

#: Held while an organization's store is made here, and by a joining until the
#: fleet's list has the organization again: one that was left stands there as
#: left till then. Whoever clears away what was left takes it too, or waits
#: for its next round (:func:`fleet_sync_scheduler.forget_kicked_org_scopes`).
COMING_IN = threading.RLock()

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ORGS_DIR = DATA_ROOT / "orgs"

# The organization schema owns these (operator ruling 2026-09-22, single
# owner): a local copy of the identity revision had drifted to 1 while the
# schema was at 3, so every identity row was written two revisions behind and
# the migration's existence probe never found it.
from .schemas.org import (  # noqa: E402
    ORG_REVISION as ORG_IDENTITY_REVISION,
    ORG_SET_ID as ORG_IDENTITY_SET_ID,
    VALID_ORG_TYPES,
)


# ── Errors ───────────────────────────────────────────────────


class OrgError(Exception):
    """Base class for org registry errors."""


class OrgExistsError(OrgError):
    """Slug already in use (existing DB file)."""


class OrgNotFoundError(OrgError):
    """No DB file for the requested slug."""


class OrgReferencedError(OrgError):
    """Removal refused because Settings elsewhere reference the slug."""

    def __init__(self, slug: str, references: list["CrossRef"]):
        self.slug = slug
        self.references = references
        super().__init__(
            f"cannot remove org {slug!r}: "
            f"{len(references)} cross-DB reference(s) "
            f"(use force=True to override)"
        )


# ── Result types ─────────────────────────────────────────────


@dataclass
class OrgRef:
    """Per-org bootstrap row + filesystem location."""
    id: str
    slug: str
    type: str
    created_at: str
    db_path: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CrossRef:
    """A Setting in a peer org's DB that references the slug being acted on."""
    org: str
    db_path: str
    setting_id: str
    set_id: str
    key: str
    reason: str  # 'key_equals' | 'key_prefix' | 'supersedes' | 'payload_org_field'

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class Leftover:
    """A row outside the org's own file that exists only for that org
    (auto-epr2e): removing the file leaves it behind unless it is removed
    too. ``store`` is the local store it lives in (``personal``, which
    fleet sync replicates to every machine of the operator, or
    ``machine``)."""
    store: str
    set_id: str
    key: str
    setting_id: str
    removed: bool = False
    note: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RemovalReport:
    slug: str
    removed: bool
    references: list[CrossRef] = field(default_factory=list)
    backup: str | None = None
    leftovers: list[Leftover] = field(default_factory=list)
    #: The fleet org roster kick this Forget wrote (auto-5pafd), or None for
    #: a Forget acting on a kick another machine wrote.
    kicked: str | None = None

    def to_dict(self) -> dict:
        return {
            "slug": self.slug,
            "removed": self.removed,
            "references": [r.to_dict() for r in self.references],
            "backup": self.backup,
            "leftovers": [r.to_dict() for r in self.leftovers],
            "kicked": self.kicked,
        }


@dataclass
class RenameReport:
    old_slug: str
    new_slug: str
    org: OrgRef
    rewrites: list[CrossRef] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "old_slug": self.old_slug,
            "new_slug": self.new_slug,
            "org": self.org.to_dict(),
            "rewrites": [r.to_dict() for r in self.rewrites],
        }


# ── UUID v7 ──────────────────────────────────────────────────


def uuid7() -> str:
    """Generate a time-ordered UUID v7 in canonical 8-4-4-4-12 hex form.

    48-bit unix-millis timestamp + 74 bits of random + version/variant
    bits per RFC 9562. Time-ordered prefix sorts naturally and stays
    stable across machines for federation.
    """
    ts_ms = int(time.time() * 1000) & 0xFFFFFFFFFFFF
    rand = secrets.token_bytes(10)
    b = bytearray(16)
    b[0] = (ts_ms >> 40) & 0xFF
    b[1] = (ts_ms >> 32) & 0xFF
    b[2] = (ts_ms >> 24) & 0xFF
    b[3] = (ts_ms >> 16) & 0xFF
    b[4] = (ts_ms >> 8) & 0xFF
    b[5] = ts_ms & 0xFF
    b[6] = 0x70 | (rand[0] & 0x0F)
    b[7] = rand[1]
    b[8] = 0x80 | (rand[2] & 0x3F)
    b[9] = rand[3]
    b[10:16] = rand[4:10]
    h = b.hex()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


# ── Helpers ──────────────────────────────────────────────────


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _orgs_dir(root: Path | str | None = None) -> Path:
    return resolve_orgs_root(root, default=DEFAULT_ORGS_DIR)


def _slug_db_path(slug: str, root: Path | str | None = None) -> Path:
    # Routed through db's constructor so the two reserved local-store
    # names resolve to their own home outside data/orgs/ (auto-35kmy) —
    # a second, unrouted copy here is how the personal store would get
    # re-created at the legacy path on a fresh install.
    from .db import _org_db_path

    return _org_db_path(slug, root)


def _validate_slug(slug: str, *, allow_local_store: bool = False) -> None:
    if not isinstance(slug, str) or not slug:
        raise OrgError(f"invalid slug: {slug!r}")
    from .db import LOCAL_STORE_SLUGS

    if slug in LOCAL_STORE_SLUGS and not allow_local_store:
        # Reserved (auto-35kmy): routing is by string, and one string
        # cannot name two stores. After an ORGANIZATION named "personal"
        # existed, org="personal" would have to mean the operator's store
        # to keep every existing call site working AND the new org's store
        # to reach it — no path helper can tell which the caller meant.
        raise OrgError(
            f"{slug!r} is reserved for the operator's local store and "
            f"cannot name an organization"
        )
    if slug != slug.strip():
        raise OrgError(f"slug must not have surrounding whitespace: {slug!r}")
    if any(c in slug for c in "/\\."):
        raise OrgError(f"slug cannot contain '/', '\\', or '.': {slug!r}")
    if not all(c.isalnum() or c in "-_" for c in slug):
        raise OrgError(
            f"slug must be alphanumeric (with - or _): {slug!r}"
        )
    if slug.startswith("-"):
        raise OrgError(f"slug cannot start with '-': {slug!r}")


def _read_orgs_row(db: GraphDB) -> dict | None:
    try:
        row = db.conn.execute(
            "SELECT id, slug, type, created_at FROM orgs LIMIT 1"
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    return dict(row) if row else None


def _open_org_db(path: Path) -> GraphDB:
    return GraphDB(path)


def _open_org_db_ro(path: Path) -> GraphDB:
    """Read-only, no fleet-sync catalog attach, never creates.

    The inventory reads ONE row per store. Opening read-write ran the schema
    init, the catalog attach (PRAGMA table_info per table + trigger-SQL diff)
    and the reconcile backfill on every org store per call — ~14 times a
    second from the gateway supervisor alone, 21% of event-loop stall
    samples on 2026-09-07 (auto-nkxko).
    """
    return GraphDB(path, mode="ro", create=False, attach_fleet_sync=False)


def is_org_file(path: Path | str) -> bool:
    """Whether *path* is an organization store: it carries its ``orgs`` row.

    ONE answer for every enumeration of the orgs directory (auto-iyv7w):
    list_orgs, the fleet sync scheduler's scope discovery and the cross-org
    peer listing. A file there with no orgs row is a STUB (an empty ledger
    left by a creating open, a partial or legacy file), not an organization:
    Home's empty boatlore.db was skipped by list_orgs but discovered as a
    sync scope and pulled every round. Read-only, never creates."""
    return _inventory_read(Path(path)) is not None


def is_stub(path: Path | str) -> bool:
    """Whether *path* can be read and is no organization's store: a file
    somebody made by opening it. False for one that can't be read just now."""
    return _stub_rows(Path(path)) is not None


def _stub_rows(path: Path) -> int | None:
    """How many rows of anybody's a stub holds, None when it is none."""
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=2)) as conn:
            tables = [name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
            if "orgs" in tables and conn.execute("SELECT 1 FROM orgs LIMIT 1").fetchone():
                return None
            return sum(conn.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0] for name in tables
                       if "_fts" not in name and name != "ledger_meta" and not name.startswith("sqlite_"))
    except (sqlite3.Error, OSError):
        return None


def clear_stub(path: Path | str) -> bool:
    """Remove the stub at *path*; one that holds something is put aside
    beside it first. False, and nothing done, when it is no stub. The caller
    holds :data:`COMING_IN`: a store being made has no orgs row yet either."""
    path = Path(path)
    rows = _stub_rows(path)
    if rows is None:
        return False
    kept = _backup_org_db(path) if rows else None
    GraphDB.close_pooled_path(path)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{path}{suffix}").unlink(missing_ok=True)
    if kept is None:
        logger.info("removed %s, an empty stub (no orgs row); no backup kept, it held nothing", path)
    else:
        logger.warning("removed %s, a stub (no orgs row); its %d rows are kept in %s", path, rows, kept)
    return True


#: What reading a store raises that is locked, broken, or not made yet.
STORE_UNREAD = (sqlite3.Error, OSError, GraphDBMissing, GraphDBNotReady)


def store_is_here(slug: str, *, root: Path | str | None = None) -> bool:
    """Whether the organization's store is on this computer, by its file: it
    can be locked, or have no row about itself, and is then in no list."""
    return _slug_db_path(slug, root).exists()


def _inventory_read(path: Path) -> OrgRef | None:
    """The bootstrap row of one store, or None when the file is not (yet) a
    store: no schema, no ``orgs`` table, no row. Read-only, never creates.

    Deliberately NOT memoized: a memo keyed by inode goes stale when a
    deleted store's inode is reused by a recreated one, and any content-
    derived key needs the open it would save. The read-only open is
    sub-millisecond; the storm was the read-write open's schema init and
    catalog attach, which this path never runs.
    """
    try:
        db = _open_org_db_ro(path)
    except (sqlite3.Error, OSError, GraphDBMissing, GraphDBNotReady):
        return None
    try:
        row = _read_orgs_row(db)
    finally:
        db.close()
    if row is None:
        return None
    return OrgRef(
        id=row["id"], slug=row["slug"], type=row["type"],
        created_at=row["created_at"], db_path=str(path),
    )


# ── Read paths ───────────────────────────────────────────────


def local_slug_for_org(name: str, org_uuid: str, *, own: object = None,
                       root: Path | str | None = None) -> str:
    """The local slug for an organization this node joins or follows.

    Keyed by the organization's stable id, never by the name it arrives
    with: a local organization already holding ``org_uuid`` keeps its slug,
    so a follow after a join (and a join after a follow) lands on the same
    file. Otherwise *own*, the short name the organization has where the
    inviter is, so that one organization is called the same everywhere: it is
    somebody else's word, and counts only in the form made here. Without one
    the name lowercased and hyphenated (the founder's own convention). Either
    is disambiguated with the uuid's prefix when a DIFFERENT
    organization already holds it here, or held it before this person left it:
    what they keep for that one (a key of its own, say) lies under its slug.
    The same organization gets its slug back. Names ``_validate_slug`` refuses
    (the operator's local stores) are skipped. The name is a hint: a joined
    org's display name, or the slug a follow link's publisher claims
    (auto-iyxik).
    """
    from .db import LOCAL_STORE_SLUGS, _STRINGIFIED_ABSENCE

    for ref in list_orgs(root=root):
        if ref.id == org_uuid and ref.slug not in LOCAL_STORE_SLUGS:
            return ref.slug
    before = _slugs_before()
    for had, whose in before.items():
        path = _slug_db_path(had, root)
        if whose == {org_uuid} and had not in LOCAL_STORE_SLUGS and (not path.exists() or is_stub(path)):
            return had
    base = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")[:48] or "organization"
    if isinstance(own, str) and len(own) <= 48 and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", own) \
            and own not in LOCAL_STORE_SLUGS and own not in _STRINGIFIED_ABSENCE:
        base = own
    for candidate in (base, f"{base}-{org_uuid[:8]}"):
        if candidate in _STRINGIFIED_ABSENCE or before.get(candidate, set()) - {org_uuid}:
            continue
        try:
            _validate_slug(candidate)
        except OrgError:
            continue
        # Free means NO FILE: a store that exists but cannot be read right now
        # (no bootstrap row yet, busy, locked) is someone's, never ours to
        # take. list_orgs skips such a file, so the uuid scan above cannot
        # vouch for it either.
        if not _slug_db_path(candidate, root).exists():
            return candidate
        existing = get_org(candidate, root=root)
        if existing is not None and existing.id == org_uuid:
            return candidate
    raise ValueError("could not derive a free local slug for the organization")


def _slugs_before() -> dict[str, set[str]]:
    """Which organizations (their ids) ever had each slug on this person's
    computers, those they have left included: the fleet's roster keeps it."""
    from tools.network import fleet_org_roster

    found: dict[str, set[str]] = {}
    for entry in fleet_org_roster.load_entries():
        found.setdefault(entry.org_slug, set()).add(entry.org_id)
    return found


def list_orgs(*, root: Path | str | None = None) -> list[OrgRef]:
    """Enumerate orgs by globbing ``data/orgs/*.db``.

    Sorted alphabetically by slug. Files without a bootstrap orgs row
    (legacy or partial) are skipped silently.
    """
    d = _orgs_dir(root)
    refs: list[OrgRef] = []
    candidate_paths = sorted(d.glob("*.db")) if d.exists() else []
    # The operator's local stores live BESIDE the orgs directory
    # (auto-35kmy) and are walked by name: they are not organizations, but
    # this is the operator's store inventory, and the TYPE column is what
    # tells them apart.
    from .db import LOCAL_STORE_SLUGS, _local_store_db_path

    for name in LOCAL_STORE_SLUGS:
        local = _local_store_db_path(name, root)
        if local.exists() and local not in candidate_paths:
            candidate_paths.append(local)
    for path in candidate_paths:
        # Skip WAL/SHM artifacts that glob('*.db') wouldn't match anyway,
        # plus the rare empty/ancillary file (no bootstrap row → skipped).
        ref = _inventory_read(path)
        if ref is not None:
            refs.append(ref)
    refs.sort(key=lambda r: r.slug)
    return refs


def warm_org_stores(*, root: Path | str | None = None) -> dict:
    """Open every inventory store read-write once and close it.

    A read-write open is where a store's schema migrates to the running
    code's version and where the fleet-sync catalog objects roll forward.
    Until auto-nkxko the inventory listing did this implicitly at every
    dashboard startup (and on every gateway tick); now that listing is
    read-only, this is the explicit, off-loop replacement so a code upgrade
    with a schema bump still leaves every store migrated before its first
    reader hits a new column. Per-store failures are reported, never raised.
    Returns ``{"warmed": [slug, …], "errors": {slug: message}}``.
    """
    warmed: list[str] = []
    errors: dict[str, str] = {}
    seen: set[str] = set()
    targets: list[tuple[str, Path]] = [
        (ref.slug, Path(ref.db_path)) for ref in list_orgs(root=root)
    ]
    # Local stores the inventory skipped because they have no bootstrap row
    # yet — e.g. a machine store another component created ahead of the graph
    # schema. They still need the schema before read-only readers can use them.
    from .db import LOCAL_STORE_SLUGS, _local_store_db_path
    listed = {str(path) for _, path in targets}
    for name in LOCAL_STORE_SLUGS:
        local = _local_store_db_path(name, root)
        if local.exists() and str(local) not in listed:
            targets.append((name, local))
    for slug, path in targets:
        if str(path) in seen:
            continue
        seen.add(str(path))
        try:
            GraphDB(path).close()
            warmed.append(slug)
        except Exception as exc:  # one bad store must not stop the rest
            errors[slug] = f"{type(exc).__name__}: {exc}"
    return {"warmed": warmed, "errors": errors}


def get_org(slug: str, *, root: Path | str | None = None) -> OrgRef | None:
    """Return the bootstrap row for *slug*, or ``None`` if absent."""
    path = _slug_db_path(slug, root)
    if not path.exists():
        return None
    return _inventory_read(path)


def show_org(slug: str, *, root: Path | str | None = None) -> dict | None:
    """Return ``{"org": {...}, "identity": {...} | None}`` or ``None``.

    Identity is the ``autonomy.org`` base row the settings resolver ranks
    first in the org's own DB (absent → None and the cascade falls through
    to the generated fallback at the consumer layer).
    """
    org = get_org(slug, root=root)
    if org is None:
        return None
    # Read-only: show_org only SELECTs the identity Setting. A read-write open
    # runs schema init + the fleet-sync catalog attach, and when it is the
    # first RW open after a trigger/schema bump it recompiles every trigger
    # inline — a 20 s+ loop stall on GET /api/orgs, 2026-09-07 (auto-gwdqq).
    # get_org already confirmed the store exists with a bootstrap row, so the
    # ro open (create=False) is safe.
    db = _open_org_db_ro(Path(org.db_path))
    try:
        rows = db.conn.execute(
            "SELECT rowid AS _rowid, * FROM settings "
            "WHERE set_id = ? AND key = ? AND deprecated = 0",
            (ORG_IDENTITY_SET_ID, slug),
        ).fetchall()
    finally:
        db.close()
    # The row the settings resolver chooses, by its own base ranking: a
    # second copy of the rule (newest created_at) picked a joiner's unsigned
    # seed over the founder's signed charter, which keeps its founding
    # created_at when edited (auto-v7xu9).
    from tools.graph.settings_ops import _rank_candidates

    excluded = {r["excludes"] for r in rows if r["excludes"] is not None}
    bases = [(slug, r) for r in rows
             if r["excludes"] is None and r["supersedes"] is None and r["id"] not in excluded]
    ranked = _rank_candidates(bases, reading_org=slug, now=None)
    row = ranked[0][1] if ranked else None
    identity = None
    if row:
        try:
            payload = json.loads(row["payload"])
        except (json.JSONDecodeError, TypeError):
            payload = {}
        identity = {
            "id": row["id"],
            "set_id": row["set_id"],
            "schema_revision": int(row["schema_revision"]),
            "key": row["key"],
            "payload": payload,
            "publication_state": row["publication_state"],
            "supersedes": row["supersedes"],
            "excludes": row["excludes"],
            "deprecated": bool(row["deprecated"]),
            "successor_id": row["successor_id"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
    return {"org": org.to_dict(), "identity": identity}


def find_references(
    slug: str,
    *,
    root: Path | str | None = None,
    exclude_self: bool = True,
) -> list[CrossRef]:
    """Find Settings in peer-org DBs that reference *slug*.

    Reasons reported:
      * ``key_equals``         — Setting keyed exactly by ``slug``
        (e.g. ``autonomy.org`` keyed by org slug,
        ``autonomy.org.peer-subscription`` keyed by caller slug).
      * ``key_prefix``         — composite key starting with ``<slug>:``.
      * ``supersedes``         — override pointing at a Setting that
        lives inside ``<slug>.db``.
      * ``payload_org_field``  — payload's top-level ``org`` field
        equals ``slug``.

    Each reference is reported separately even when multiple reasons fire
    for the same Setting; this lets callers explain to operators exactly
    what would orphan on ``--force``.
    """
    refs: list[CrossRef] = []
    own_path = _slug_db_path(slug, root)

    own_setting_ids: set[str] = set()
    if own_path.exists():
        try:
            db = _open_org_db(own_path)
            try:
                rows = db.conn.execute(
                    "SELECT id FROM settings"
                ).fetchall()
                own_setting_ids = {r["id"] for r in rows}
            finally:
                db.close()
        except sqlite3.OperationalError:
            pass

    d = _orgs_dir(root)
    if not d.exists():
        return refs
    # References live in the operator's LOCAL stores too — a personal
    # override keyed by this org's slug is exactly the reference this scan
    # exists to surface — and those stores are no longer in the orgs glob
    # (auto-35kmy), so they are walked by name.
    from .db import LOCAL_STORE_SLUGS, _local_store_db_path

    candidate_paths = sorted(d.glob("*.db"))
    for name in LOCAL_STORE_SLUGS:
        local = _local_store_db_path(name, root)
        if local.exists() and local not in candidate_paths:
            candidate_paths.append(local)
    for path in candidate_paths:
        if exclude_self and path == own_path:
            continue
        try:
            db = _open_org_db(path)
        except sqlite3.Error:
            continue
        try:
            org_row = _read_orgs_row(db)
            org_slug = org_row["slug"] if org_row else path.stem
            try:
                rows = db.conn.execute(
                    "SELECT id, set_id, key, payload, supersedes "
                    "FROM settings"
                ).fetchall()
            except sqlite3.OperationalError:
                continue
            for r in rows:
                key = r["key"]
                reasons: list[str] = []
                if isinstance(key, str):
                    if key == slug:
                        reasons.append("key_equals")
                    elif key.startswith(f"{slug}:"):
                        reasons.append("key_prefix")
                if r["supersedes"] and r["supersedes"] in own_setting_ids:
                    reasons.append("supersedes")
                try:
                    payload = json.loads(r["payload"])
                except (json.JSONDecodeError, TypeError):
                    payload = None
                if isinstance(payload, dict) and payload.get("org") == slug:
                    reasons.append("payload_org_field")
                for reason in reasons:
                    refs.append(CrossRef(
                        org=org_slug,
                        db_path=str(path),
                        setting_id=r["id"],
                        set_id=r["set_id"],
                        key=key,
                        reason=reason,
                    ))
        finally:
            db.close()
    return refs


# ── Write paths ──────────────────────────────────────────────


def create_org(
    slug: str,
    *,
    type_: str = "shared",
    identity_payload: dict | None = None,
    identity_state: str = "canonical",
    root: Path | str | None = None,
    org_id: str | None = None,
) -> OrgRef:
    """Create ``data/orgs/<slug>.db`` with bootstrap row + optional seed.

    Delegates DB creation + schema init + bootstrap orgs-row insertion to
    :meth:`GraphDB.create_org_db`; the identity Setting seed layers on top.

    The seed identity Setting requires ``autonomy.org#1`` to be registered
    in the schema registry (auto-S1's deliverable). When unregistered, the
    seed is silently skipped — the cascade falls through to the generated
    fallback until an operator authors canonical identity later.
    """
    # The one legitimate reserved-name creation is provisioning the
    # operator's own store: slug "personal" with the "personal" type.
    _validate_slug(slug, allow_local_store=(slug == "personal" and type_ == "personal"))
    if type_ not in VALID_ORG_TYPES:
        raise OrgError(
            f"invalid type {type_!r}; valid: {VALID_ORG_TYPES}"
        )
    with COMING_IN:
        path = _slug_db_path(slug, root)
        if path.exists() and slug in _slugs_before():
            clear_stub(path)        # left here, and opened again by somebody since
        if path.exists():
            raise OrgExistsError(
                f"org already exists: {slug} ({path})"
            )

        try:
            db = GraphDB.create_org_db(slug, type_=type_, path=path, org_id=org_id)
        except FileExistsError as e:
            raise OrgExistsError(str(e)) from e
        try:
            info = _read_orgs_row(db)
            assert info is not None, "create_org_db did not seed bootstrap row"
            if identity_payload is not None:
                _seed_identity_setting(
                    db, slug, identity_payload, state=identity_state,
                )
        finally:
            db.close()
    return OrgRef(
        id=info["id"], slug=info["slug"], type=info["type"],
        created_at=info["created_at"], db_path=str(path),
    )


def org_id_in_use(org_id: str, *, except_slug: str | None = None,
                  root: Path | str | None = None) -> bool:
    """Whether a local organization other than *except_slug* carries
    *org_id*, live or as a forgotten copy (``<slug>.db.forgotten-*``).

    The check behind a browser-minted founding id (auto-awyxd D1): the id is
    chosen before the store exists, so the shell route refuses one that this
    machine has ever given to another organization."""
    for ref in list_orgs(root=root):
        if ref.id == org_id and ref.slug != except_slug:
            return True
    d = _orgs_dir(root)
    for copy in sorted(d.glob("*.db.forgotten-*")) if d.exists() else []:
        ref = _inventory_read(copy)
        if ref is not None and ref.id == org_id:
            return True
    return False


def create_org_shell(
    slug: str,
    *,
    type_: str = "shared",
    identity_payload: dict | None = None,
    identity_state: str = "canonical",
    root: Path | str | None = None,
    org_id: str | None = None,
) -> OrgRef:
    """Create the organization SHELL for the browser founding ceremony (I1).

    The shell is the org DB + slug + optional identity/branding, with NO
    password, NO server-side founding, and NO key seal: the org root is
    generated and the four founding events are signed in the operator's browser,
    then folded via ``POST /api/network/ledger/found`` with the sealed org-key
    submitted separately. It is the store step of the one creation path
    (founding.js ``createOrganization``), used by onboarding and by the
    ``org_create`` approval.

    Idempotent on an UN-FOUNDED shell (the two-step failure window, auto-jdba4):
    if the org already exists but its ledger has not been folded, the existing
    shell is returned so the browser can retry the ceremony against it. A shell
    whose ledger is already founded is a real conflict (:class:`OrgExistsError`).
    A failed founding therefore never strands a half-org that cannot be
    completed.

    ``org_id`` (a UUID) is the stable id to create the shell under, when the
    caller already holds one -- the ``org_create`` approval freezes it at
    request time so its result names exactly this organization. Absent, the
    id is minted here as before. An existing shell under another id is a
    conflict, never reused.
    """
    from tools.graph.db import _UUID_SLUG
    from tools.network.ledger.store import LedgerStore, org_ledger_db_path

    _validate_slug(slug)
    if type_ not in VALID_ORG_TYPES:
        raise OrgError(f"invalid type {type_!r}; valid: {VALID_ORG_TYPES}")
    if org_id is not None and (not isinstance(org_id, str) or not _UUID_SLUG.match(org_id)):
        raise OrgError("org_id must be a UUID")

    path = _slug_db_path(slug, root)
    if not path.exists():
        return create_org(
            slug, type_=type_, identity_payload=identity_payload,
            identity_state=identity_state, root=root, org_id=org_id,
        )

    # Existing org: reusable as a retry target only if its ledger is UN-FOUNDED.
    ledger_path = org_ledger_db_path(slug, root)
    founded = False
    if ledger_path.exists():
        try:
            with LedgerStore(ledger_path) as store:
                founded = len(store) > 0
        except Exception:
            founded = True  # unreadable ledger -> treat as founded; refuse.
    if founded:
        raise OrgExistsError(f"org already exists and is founded: {slug}")

    existing = get_org(slug, root=root)
    if existing is None:
        raise OrgError(f"org shell {slug!r} vanished during shell-create")
    if org_id is not None and existing.id != org_id:
        raise OrgExistsError(f"org {slug} already exists under another id")
    return existing


@dataclass(frozen=True)
class OrgCeremonyResult:
    """What an organization's founding minted: the result ``graph org
    create`` prints, read back by :func:`founding_result`."""

    org: OrgRef
    root_pub: str
    genesis_id: str
    founder_persona_pub: str
    event_ids: tuple  # the four founding events, in append order

    def to_dict(self) -> dict:
        return {
            "org": self.org.to_dict(),
            "identity": {
                "root_pub": self.root_pub,
                "genesis_id": self.genesis_id,
                "founder_persona_pub": self.founder_persona_pub,
                "event_ids": list(self.event_ids),
            },
        }


def founding_result(slug: str, org_id: str) -> OrgCeremonyResult | None:
    """The founding of org *slug* as this machine holds it, when the store
    carries *org_id* and its ledger holds the four founding events; else None.

    Read back, never minted: the org_create approval reports an organization
    founded through the one creation path (founding.js createOrganization),
    possibly on another of the operator's machines and delivered here by
    fleet sync.
    """
    from tools.network.ledger.store import LedgerStore, org_ledger_db_path

    ref = get_org(slug)
    if ref is None or ref.id != org_id:
        return None
    path = org_ledger_db_path(slug)
    if not path.exists():
        return None
    with LedgerStore(path) as store:
        if len(store) == 0:
            return None
        genesis = store.ledger.genesis
        if genesis.payload.get("org") != org_id:
            return None
        children: dict[str, list] = {}
        for event in store.events():
            for parent in event.parents:
                children.setdefault(parent, []).append(event)
        root_pub = genesis.payload.get("root_pub")
        # The founding chain as found_org_ledger / buildFoundingBatch mint it:
        # owner role, the root's founding invite, the claim that spends it.
        steps = (
            lambda e: e.type == "role.define" and e.payload.get("name") == "owner",
            lambda e: e.type == "invite" and e.payload.get("granted_role") == "owner"
            and e.payload.get("sponsor") == root_pub,
            lambda e: e.type == "member.claim"
            and e.payload.get("invite_ref") == chain[-1].event_id,
        )
        chain = [genesis]
        for matches in steps:
            nxt = [e for e in children.get(chain[-1].event_id, ()) if matches(e)]
            if len(nxt) != 1:
                return None
            chain.append(nxt[0])
    return OrgCeremonyResult(
        org=ref,
        root_pub=genesis.payload["root_pub"],
        genesis_id=genesis.event_id,
        founder_persona_pub=chain[3].payload["persona_pub"],
        event_ids=tuple(e.event_id for e in chain),
    )


def _personal_identity_member():
    """The enrolled personal identity Setting — canonical ``default`` label
    first, first member as the legacy fallback (mirrors identity_routes)."""
    from . import settings_ops
    from .schemas.personal_identity import PERSONAL_IDENTITY_SET_ID

    members = [
        m
        for m in settings_ops.read_owned_set(PERSONAL_IDENTITY_SET_ID, org=None).members
        if isinstance(m.payload, dict)
    ]
    for m in members:
        if m.key == "default":
            return m
    return members[0] if members else None


def _record_persona_setting(
    slug: str,
    genesis_id: str,
    persona_pub: str,
    *,
    source: str,
    invite_ref: str | None = None,
) -> None:
    """Write down which persona this node holds the seed for in *slug*.

    Called at the only moments the value exists without a passphrase: the
    founding ceremony and the join claim. The ledger already records that this
    persona is a member; what it cannot say is which member is us, because
    that depends on who holds which seed.

    ``org=None`` — deliberately, and this is the load-bearing part. That
    resolves to personal.db, this operator's own database. Writing it into the
    org's shared DB would put two members' different personas on one
    (set_id, key, org) row, and each would then read the other's identity.
    """
    from . import settings_ops
    from .schemas.network_identity import (
        NETWORK_PERSONA_REVISION,
        NETWORK_PERSONA_SET_ID,
    )

    payload = {
        "persona_pub": persona_pub,
        "derived_at": _now_iso(),
        "source": source,
    }
    if invite_ref:
        payload["invite_ref"] = invite_ref

    existing = _persona_member(genesis_id)
    if existing is not None:
        stored = existing.payload.get("persona_pub")
        if stored and stored != persona_pub:
            # Deterministic derivation means this cannot happen from the same
            # seed and the same genesis. It means the seed changed underneath
            # us, and silently overwriting would strand every record already
            # attributed to the old persona.
            raise ValueError(
                f"persona for genesis {genesis_id[:16]}… is already recorded as "
                f"{stored[:16]}…, refusing to overwrite with {persona_pub[:16]}…"
            )
        settings_ops.upsert_by_key(
            NETWORK_PERSONA_SET_ID, NETWORK_PERSONA_REVISION, genesis_id,
            payload, org=None,
        )
        return
    settings_ops.add_setting(
        NETWORK_PERSONA_SET_ID, NETWORK_PERSONA_REVISION, genesis_id,
        payload, org=None, state="raw",
    )


def _persona_member(genesis_id: str):
    """The recorded persona row for one genesis, or None."""
    from . import settings_ops
    from .schemas.network_identity import NETWORK_PERSONA_SET_ID

    for member in settings_ops.read_owned_set(
        NETWORK_PERSONA_SET_ID, org=None
    ).members:
        if member.key == genesis_id and isinstance(member.payload, dict):
            return member
    return None


#: Process-lifetime read-through cache for persona_pub_for_org. A hit can
#: never become wrong: persona_pub is the stable member id bound at claim
#: time, fixed forever for a genesis id (a rekey moves the signing key and
#: preserves the member id; a re-founded org has a new genesis and so is a
#: different entry). Misses are NOT cached — the found/join ceremony writes
#: the row that turns a miss into a hit while the process runs, and a
#: cached miss would leave locality silently wrong until restart.
_persona_pub_cache: dict[str, str] = {}


def persona_pub_for_org(genesis_id: str) -> str | None:
    """This node's persona public key in the org with *genesis_id*, or None.

    Takes the genesis id rather than a slug because the genesis IS the
    identifier — a caller that does not know which genesis it means is asking
    an ambiguous question and must not be handed a guess. Resolve a slug to
    its genesis by folding that org's ledger.

    No side effects: never derives, never prompts, never touches the seed.
    Returning None means "not recorded on this node", never "you are not a
    member" — membership is the ledger's answer to give, not this row's.

    Read-through: one personal.db read per genesis id per process, ever
    (see ``_persona_pub_cache`` above for why a hit is safe forever and a
    miss is never cached).
    """
    cached = _persona_pub_cache.get(genesis_id)
    if cached is not None:
        return cached
    member = _persona_member(genesis_id)
    if member is None:
        return None
    pub = member.payload.get("persona_pub")
    if isinstance(pub, str) and pub:
        _persona_pub_cache[genesis_id] = pub
        return pub
    return None


def own_personas() -> dict[str, str]:
    """``{genesis id: persona}`` of every organization this person is known in,
    as their own store has it, in its order."""
    from . import settings_ops
    from .schemas.network_identity import NETWORK_PERSONA_SET_ID
    found = {}
    for member in settings_ops.read_owned_set(NETWORK_PERSONA_SET_ID, org=None).members:
        value = member.payload.get("persona_pub") if isinstance(member.payload, dict) else None
        if isinstance(value, str) and value:
            found[member.key] = value
    return found


#: By the own store's path. Only a persona is remembered: on a new computer this
#: is asked long before there is one.
_first_persona: dict[str, str] = {}


def local_persona_pub() -> str | None:
    """One of the person's personas, which says no more than that it was they:
    not who they are in an organization. What is stored gets that one from the
    store it goes into (:func:`persona_in_store`)."""
    from .db import _org_db_path

    own_store = str(_org_db_path("personal"))
    if own_store not in _first_persona:
        first = next(iter(own_personas().values()), None)
        if first is None:
            return None
        _first_persona[own_store] = first
    return _first_persona[own_store]


def _own_here(conn, own: dict[str, str]) -> tuple[str, str] | None:
    """``(genesis id, persona)`` of the person in the organization whose store
    *conn* is: a ledger's first event lies there under its id."""
    from .schemas.org_ledger_event import ORG_LEDGER_EVENT_SET_ID

    ids = list(own)
    for at in range(0, len(ids), 500):
        some = ids[at:at + 500]
        row = conn.execute(
            f"SELECT key FROM settings WHERE set_id = ? AND key IN ({','.join('?' * len(some))}) LIMIT 1",
            (ORG_LEDGER_EVENT_SET_ID, *some)).fetchone()
        if row is not None:
            return row[0], own[row[0]]
    return None


def own_row_in(org: str) -> tuple[str, str] | None:
    """``(genesis id, persona)`` of the person in *org*, or None when they are
    not known there. Never another organization's."""
    from . import settings_ops
    from .schemas.org_ledger_event import ORG_LEDGER_EVENT_SET_ID

    own = own_personas()
    if not own:
        return None
    db = settings_ops._open_read(org, ORG_LEDGER_EVENT_SET_ID)
    try:
        return _own_here(db.conn, own)
    finally:
        db.close()


def persona_in_store(conn, persona: str | None, *, moved: bool = False) -> str | None:
    """Who *persona* is in the store *conn* a row is about to be written to.

    A person has another persona in each organization, and nobody is to see by
    them that two are one person. So any of the writer's own becomes the one
    they have in that organization, none when they have none there. Another
    member's stays; with a row *moved* here from another organization it goes,
    for it is theirs over there. The person's own space keeps what it is given."""
    if not persona:
        return None
    row = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'orgs'").fetchone()
    kind = conn.execute("SELECT type FROM orgs LIMIT 1").fetchone() if row else None
    if kind is None or kind[0] == "personal":
        return persona
    own = own_personas()
    if persona not in own.values():
        return None if moved else persona
    here = _own_here(conn, own)
    return here[1] if here else None


def _seal_org_root_setting(slug: str, org_root, personal_seed: bytes) -> None:
    """Seal *org_root*'s seed to the owner's derived X25519 key and persist
    the org-key revision-2 Setting (B4 Option B) — shared by the creation
    ceremony and the retrofit's keyless path."""
    from tools.network.idkit.sealing import derive_encapsulation_keypair, seal

    from . import settings_ops
    from .schemas.network_identity import (
        NETWORK_ORG_KEY_REVISION_2,
        NETWORK_ORG_KEY_SET_ID,
        ORG_ROOT_ARMOR_PURPOSE,
    )

    _, recipient_pub = derive_encapsulation_keypair(
        personal_seed, ORG_ROOT_ARMOR_PURPOSE
    )
    sealed = seal(
        bytes.fromhex(org_root.private_hex), recipient_pub, ORG_ROOT_ARMOR_PURPOSE
    )
    settings_ops.add_setting(
        NETWORK_ORG_KEY_SET_ID,
        NETWORK_ORG_KEY_REVISION_2,
        "default",
        {
            "root_pub": org_root.public_hex,
            "sealed_root_key": sealed.hex(),
            "owner_kem_pub": recipient_pub,
            "seal_purpose": ORG_ROOT_ARMOR_PURPOSE,
        },
        org=slug,
        # raw keeps the sealed root key off the cross-org read-through
        # surface: published/canonical rows are what peer orgs compose
        # against, so a canonical org key is readable by every subscribing
        # org. Every reader of this set uses read_owned_set (peers=[]),
        # which returns all states from the owning DB, so raw costs them
        # nothing. Matches the sibling writers, which already default raw.
        state="raw",
    )


#: What the org root signs to authorise re-sealing itself to a new recipient.
#: A distinct domain, so this signature can never be mistaken for a ledger one.
ORG_KEY_RESEAL_DOMAIN = b"autonomy.org-key.reseal.v1\n"


def _validate_sealed_org_key_payload(sealed_payload: dict) -> None:
    """Exact shape of a revision-2 sealed org key. Shared by store and reseal."""
    from .schemas.network_identity import ORG_ROOT_ARMOR_PURPOSE

    if not isinstance(sealed_payload, dict):
        raise OrgError("sealed org-key payload must be an object")
    required = ("root_pub", "sealed_root_key", "owner_kem_pub", "seal_purpose")
    missing = [
        k for k in required
        if not isinstance(sealed_payload.get(k), str) or not sealed_payload.get(k)
    ]
    if missing:
        raise OrgError(f"sealed org-key payload missing/empty fields: {missing}")
    for k in ("root_pub", "sealed_root_key", "owner_kem_pub"):
        try:
            bytes.fromhex(sealed_payload[k])
        except ValueError as e:
            raise OrgError(f"sealed org-key field {k!r} must be hex") from e
    if sealed_payload["seal_purpose"] != ORG_ROOT_ARMOR_PURPOSE:
        raise OrgError(
            f"seal_purpose must be {ORG_ROOT_ARMOR_PURPOSE!r}, "
            f"got {sealed_payload['seal_purpose']!r}"
        )


def current_root_pub(slug: str, *, root: Path | str | None = None) -> str | None:
    """The organization's CURRENT root: the local fold's verified chain, the
    genesis root advanced by every key.rotate that verifies under the
    declared policy (auto-1k1rf). None when the ledger is not founded.

    Ruled 2026-11-21: the ledger is the authority for which root is the
    organization's; the registry binding must agree with it."""
    from tools.network.ledger.store import LedgerStore, org_ledger_db_path

    ledger_path = org_ledger_db_path(slug, root)
    if not ledger_path.exists():
        return None
    with LedgerStore(ledger_path) as store:
        if len(store) == 0:
            return None
        return store.fold().root


def reseal_input(slug: str, sealed_payload: dict) -> bytes:
    """The binding the org root signs to authorise a re-seal.

    Bound to the org, the unchanged root, and the exact new recipient and
    ciphertext, so an authorisation for one re-seal authorises no other.
    """
    from tools.network.idkit.canonical import canonical_json

    return ORG_KEY_RESEAL_DOMAIN + canonical_json(
        {
            "slug": slug,
            "root_pub": sealed_payload["root_pub"],
            "owner_kem_pub": sealed_payload["owner_kem_pub"],
            "sealed_root_key": sealed_payload["sealed_root_key"],
        }
    )


def reseal_org_key(slug: str, sealed_payload: dict, signature_hex: str) -> None:
    """Re-seal a FOUNDED org's root key to a new recipient (auto-t1nek).

    When an owner rotates their personal root, every seal made to the old one
    stops opening for them --- including their own organization's root key.
    They are locked out of something they still own, and the thief who holds
    the old personal root is not.

    This is a RE-WRAP, not a replacement: the org root itself is unchanged, so
    the ledger's commitment to it is untouched. That distinction is enforced
    rather than trusted --- a payload naming a different ``root_pub`` is
    refused, which is what keeps the founding-time lock meaningful.

    The server cannot open the seal, so it cannot tell a genuine re-wrap from
    a blob sealed to an attacker's key. Anyone could otherwise overwrite the
    stored seal and lock the owner out for good. So the ORG ROOT signs the
    exact new payload: only a caller who can already open the org root can
    change who it opens for, which grants no power they did not have.
    """
    from tools.network.idkit.keys import verify_signature

    _validate_sealed_org_key_payload(sealed_payload)
    if get_org(slug) is None:
        raise OrgNotFoundError(f"org does not exist: {slug}")

    current = _current_sealed_org_key(slug)
    if current is None:
        raise OrgError(
            f"org {slug} has no sealed root key to re-seal; store one first"
        )
    # The root this organization's ledger currently names (auto-1k1rf): the
    # stored seal's root, or its successor after a verified key.rotate. The
    # seal is re-made only for that root, and only that root authorizes it.
    committed = current_root_pub(slug) or current["root_pub"]
    if sealed_payload["root_pub"] != committed:
        raise OrgError(
            "a re-seal may not change the org root key: this organization's "
            f"ledger has committed to {committed[:16]}...; replacing "
            "the key itself is a ledger rotation, not a re-seal"
        )
    verify_signature(
        committed, signature_hex, reseal_input(slug, sealed_payload)
    )

    from . import settings_ops
    from .schemas.network_identity import (
        NETWORK_ORG_KEY_REVISION_2,
        NETWORK_ORG_KEY_SET_ID,
        ORG_ROOT_ARMOR_PURPOSE,
    )

    settings_ops.upsert_by_key(
        NETWORK_ORG_KEY_SET_ID,
        NETWORK_ORG_KEY_REVISION_2,
        "default",
        {
            "root_pub": sealed_payload["root_pub"],
            "sealed_root_key": sealed_payload["sealed_root_key"],
            "owner_kem_pub": sealed_payload["owner_kem_pub"],
            "seal_purpose": ORG_ROOT_ARMOR_PURPOSE,
        },
        org=slug,
    )


def _current_sealed_org_key(slug: str) -> dict | None:
    """The org's stored revision-2 sealed root key payload, or None.

    Asks for revision 2 rather than inspecting payloads to work out which
    revision a row is. Both revisions live under the same key -- the stored-row
    uniqueness constraint is ``(set_id, schema_revision, key,
    publication_state)``, so no key can separate them -- and a revision-1 row
    has no upconvert path to 2 by design (``NetworkOrgKeyV2``), so targeting the
    revision drops it as ``no_upconvert_path`` rather than reshaping it. That
    absence of an upconvert chain is exactly what makes revision-targeting the
    right selector here.

    Do NOT generalise this to every reader of the set: only a caller with a
    revision-specific intent should target one. ``get_org_key`` deliberately
    serves either generation to the browser (auto-05tom), and the create-time
    existence check and the ``root_pub`` match are both revision-agnostic.

    KNOWN SUBSTRATE DEFECT, not fixed here. When a revision-1 row and a
    revision-2 row both exist under this key, resolution collapses to one row
    and revision 1 wins, so the sealed key is unreachable: untargeted reads
    return revision 1, and ``target_revision=2`` drops revision 1 as
    ``no_upconvert_path`` and returns nothing. Payload inspection does not help
    either -- the revision-2 payload is never in the result set to inspect --
    so this function returned ``None`` in that case before this change too.
    The consequence is that ``store_sealed_org_key`` refuses a re-seal for
    exactly the organizations that have one, which is the revision-1-to-2
    retrofit path. Reproduction:
    ``/workspace/output/repro-org-key-revision-collapse.py``. Owned by the
    settings substrate, not by this module.
    """
    from . import settings_ops
    from .schemas.network_identity import (
        NETWORK_ORG_KEY_REVISION_2,
        NETWORK_ORG_KEY_SET_ID,
    )

    members = list(settings_ops.read_owned_set(
        NETWORK_ORG_KEY_SET_ID,
        org=slug,
        target_revision=NETWORK_ORG_KEY_REVISION_2,
    ))
    for member in members:
        if isinstance(member.payload, dict):
            return member.payload
    return None


def store_sealed_org_key(slug: str, sealed_payload: dict) -> None:
    """Persist an org root key SEALED IN THE BROWSER (I1) — the client-driven
    counterpart to :func:`_seal_org_root_setting`. The browser generates the org
    root and seals it to the owner's derived encapsulation key locally, then
    submits only the sealed material: no root plaintext and no passphrase ever
    reach the server.

    Stored at ``raw`` (a secret's home): the sealed org key is owner-local and
    must never reach the cross-org read-through surface. Every reader is
    owning-DB-only (``read_owned_set``), so raw is both correct and reader-safe
    — the legacy server-side seal wrote ``canonical`` (harmless only because no
    federated reader exists; the browser path does it right).

    Idempotent (upsert): the seal-first-then-fold retry path may resubmit the
    same sealed key after a founding that failed before the fold, so resubmitting
    must be a no-op.
    """
    from . import settings_ops
    from .schemas.network_identity import (
        NETWORK_ORG_KEY_REVISION_2,
        NETWORK_ORG_KEY_SET_ID,
        ORG_ROOT_ARMOR_PURPOSE,
    )

    _validate_sealed_org_key_payload(sealed_payload)
    if get_org(slug) is None:
        raise OrgNotFoundError(f"org shell does not exist: {slug}")

    # The org root key is LOCKED at founding: idempotent (re)store is allowed
    # only while the ledger is UN-FOUNDED — the seal-first-then-fold window and
    # its retries. Once founded, the ledger has committed to this root and the
    # key can never be replaced (mirrors put_org_key's no-overwrite protection,
    # scoped to the founding window so the retry path still works).
    from tools.network.ledger.store import LedgerStore, org_ledger_db_path

    ledger_path = org_ledger_db_path(slug)
    founded = False
    if ledger_path.exists():
        try:
            with LedgerStore(ledger_path) as store:
                founded = len(store) > 0
        except Exception:
            founded = True  # unreadable ledger -> treat as founded; refuse.
    if founded:
        # Locked, with one exception (auto-1k1rf): after a verified
        # key.rotate the ledger names a new root, and the stored seal of the
        # superseded root is replaced by the seal of exactly that root.
        committed = current_root_pub(slug)
        stored = _current_sealed_org_key(slug)
        rotated_to_this = (
            committed is not None
            and sealed_payload["root_pub"] == committed
            and (stored is None or stored["root_pub"] != committed)
        )
        if not rotated_to_this:
            raise OrgExistsError(
                f"org {slug} is founded — its root key is locked and cannot be replaced"
            )

    settings_ops.upsert_by_key(
        NETWORK_ORG_KEY_SET_ID,
        NETWORK_ORG_KEY_REVISION_2,
        "default",
        {
            "root_pub": sealed_payload["root_pub"],
            "sealed_root_key": sealed_payload["sealed_root_key"],
            "owner_kem_pub": sealed_payload["owner_kem_pub"],
            "seal_purpose": ORG_ROOT_ARMOR_PURPOSE,
        },
        org=slug,
    )


@dataclass
class RetrofitReport:
    """Per-org outcomes of :func:`retrofit_found_ledgers`."""

    outcomes: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"outcomes": list(self.outcomes)}


def _resolve_org_root_for_retrofit(slug: str, personal_password: str, personal_seed: bytes):
    """The org's signing root from its stored key Setting, or a fresh mint.

    Returns ``(org_root, minted)``. Revision-1 legacy armor opens with the
    personal password; revision-2 opens with the owner's derived recipient
    key; no Setting at all mints a fresh independent root (persisted,
    sealed, by the caller). A key that will not open aborts THIS org.
    """
    from tools.network.idkit import KeyPair
    from tools.network.idkit.sealing import derive_encapsulation_keypair
    from tools.network.idkit.sealing import open as seal_open

    from . import settings_ops
    from .schemas.network_identity import (
        NETWORK_ORG_KEY_SET_ID,
        ORG_ROOT_ARMOR_PURPOSE,
    )

    members = [
        m
        for m in settings_ops.read_owned_set(NETWORK_ORG_KEY_SET_ID, org=slug).members
        if isinstance(m.payload, dict)
    ]
    if not members:
        return KeyPair.generate(), True
    payload = members[0].payload
    if not payload.get("sealed_root_key"):
        # There is no other shape. The password-armored org root was retired
        # when org keys moved to the owner-sealed form, and no stored row
        # carries armored_private_key any more. Refusing beats reaching for a
        # reader that would open a v1 blob nobody should still hold.
        raise OrgError(
            f"the stored key for {slug!r} is not in the sealed form — it "
            "predates the owner-sealed org root and must be re-sealed"
        )
    recipient_priv, _ = derive_encapsulation_keypair(
        personal_seed, ORG_ROOT_ARMOR_PURPOSE
    )
    seed = seal_open(
        bytes.fromhex(payload["sealed_root_key"]),
        recipient_priv,
        payload.get("seal_purpose", ORG_ROOT_ARMOR_PURPOSE),
    )
    return KeyPair.from_private_hex(seed.hex()), False


def retrofit_found_ledgers(
    personal_password: str,
    *,
    root: Path | str | None = None,
    now: int | None = None,
) -> RetrofitReport:
    """Found the authority ledger for every existing organization.

    One-time, idempotent (auto-6l3f8): the personal password unlocks the
    owner's root ONCE, up front — a wrong password aborts before any
    organization is touched. Per org: a founded ledger is skipped; a
    keyed org founds under its stored root (legacy password armor or the
    revision-2 seal); a keyless org first mints an independent root
    sealed to the owner (Option B) and then founds identically; a
    partial founding is COMPLETED onto its existing genesis through the
    guarded resume (the only identity-preserving recovery). An org whose
    key will not open is recorded and left unfounded; the run continues.
    """
    from tools.network.idkit.root_factor_policy import open_armor_with_password
    from tools.network.ledger import LedgerStore, org_ledger_db_path
    from tools.network.ledger.found import found_org_ledger, resume_org_founding
    from tools.network.storagekit import credentials as _credentials

    member = _personal_identity_member()
    if member is None or not member.payload.get("armored_private_key"):
        raise OrgError(
            "no personal identity is enrolled; the retrofit founds ledgers "
            "under your personal key"
        )
    personal_kp = open_armor_with_password(
        member.payload["armored_private_key"], personal_password
    )  # wrong password raises HERE, before any org is touched
    personal_seed = bytes.fromhex(personal_kp.private_hex)
    now_ms = int(time.time() * 1000) if now is None else now
    from tools.vault.service import personal_org_persona_recipient

    def org_persona_recipient(genesis_id):
        return personal_org_persona_recipient(personal_kp, genesis_id)

    report = RetrofitReport()
    from .db import LOCAL_STORE_SLUGS

    for org in list_orgs(root=root):
        if org.slug in LOCAL_STORE_SLUGS:
            continue
        entry = {"slug": org.slug, "outcome": None, "genesis_id": None}
        report.outcomes.append(entry)
        try:
            store = LedgerStore(org_ledger_db_path(org.slug, root))
            try:
                state = store.fold() if store.ledger.genesis_id else None
                if state is not None and any(
                    "owner" in m.roles for m in state.members.values()
                ):
                    entry["outcome"] = "skipped_already_founded"
                    entry["genesis_id"] = state.genesis_id
                    continue
                org_root, minted = _resolve_org_root_for_retrofit(
                    org.slug, personal_password, personal_seed
                )
                if minted:
                    _seal_org_root_setting(org.slug, org_root, personal_seed)
                if store.ledger.genesis_id is None:
                    founded = found_org_ledger(
                        store,
                        org_id=org.id,
                        org_root=org_root,
                        personal_root_seed=personal_seed,
                        now=now_ms,
                        # Same closed §5 allowance as the fresh founding
                        # (auto-uh2dp): every founder claim carries a
                        # PersonaKemCredential, retrofit included, with the
                        # founder's ORG persona class recipient (auto-j7zm6).
                        kem_seed=_credentials.derive_kem_seed(personal_seed),
                        org_persona_recipient=org_persona_recipient,
                    )
                else:  # interrupted prior run: guarded, identity-preserving
                    founded = resume_org_founding(
                        store,
                        org_id=org.id,
                        org_root=org_root,
                        personal_root_seed=personal_seed,
                        kem_seed=_credentials.derive_kem_seed(personal_seed),
                        org_persona_recipient=org_persona_recipient,
                    )
                store.refresh_projections()
                entry["outcome"] = "keyed_and_founded" if minted else "founded"
                entry["genesis_id"] = founded.genesis_id
                # Covers BOTH arms above: a fresh founding and a resumed one
                # return the same FoundedLedger shape, so the record is
                # written once here rather than duplicated in each branch.
                _record_persona_setting(
                    org.slug, founded.genesis_id, founded.founder_persona_pub,
                    source="found",
                )
                entry["persona"] = founded.founder_persona_pub
            finally:
                store.close()
        except Exception as e:  # abort THIS org, name it, continue the run
            entry["outcome"] = f"error: {e}"
    return report


def _seed_identity_setting(
    db: GraphDB,
    slug: str,
    payload: dict,
    *,
    state: str = "canonical",
) -> str | None:
    """Insert ``autonomy.org#1`` Setting; skip silently when schema absent.

    Returns the new Setting id on success, ``None`` when the schema is
    unregistered (auto-S1 owns the schema definition; this bead must
    work whether or not that bead has landed).
    """
    try:
        schemas.validate_payload(
            ORG_IDENTITY_SET_ID, ORG_IDENTITY_REVISION, payload,
        )
    except SchemaValidationError:
        return None
    sid = uuid7()
    now = _now_iso()
    expires_at = schemas.cache_expires_at(
        ORG_IDENTITY_SET_ID, ORG_IDENTITY_REVISION, now,
    )
    db.conn.execute(
        "INSERT INTO settings(id, set_id, schema_revision, key, payload, "
        "publication_state, created_at, updated_at, expires_at) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (sid, ORG_IDENTITY_SET_ID, ORG_IDENTITY_REVISION, slug,
         json.dumps(payload), state, now, now, expires_at),
    )
    db.conn.commit()
    return sid


def _org_identity(path: Path) -> tuple[str | None, list[str]]:
    """(genesis id, registry org uuids) of the org whose file is *path*,
    read from that file before it is removed."""
    from tools.network.ledger.store import LedgerStore
    from .schemas.network_identity import NETWORK_BINDING_SET_ID

    with LedgerStore(path) as store:
        genesis = store.ledger.genesis_id
    conn = sqlite3.connect(str(path))
    try:
        rows = conn.execute(
            "SELECT payload FROM settings WHERE set_id = ?", (NETWORK_BINDING_SET_ID,),
        ).fetchall()
    finally:
        conn.close()
    uuids = sorted({json.loads(payload).get("org_uuid") for (payload,) in rows} - {None})
    return genesis, uuids


def _org_leftovers(genesis: str | None, org_uuids: list[str]) -> list[Leftover]:
    """The rows outside the org's file that exist only for it: the
    storage-delegate index keyed by its genesis and the audited-vault key
    that index names (personal store), and per registry org uuid this
    machine's serve-cert row and the machine-vault serving keys
    (``serving-key.<org_uuid>.*``)."""
    from . import settings_ops
    from .schemas.machine_serve_cert import MACHINE_SERVE_CERT_SET_ID
    from .schemas import machine_vault
    from .schemas.machine_vault import MACHINE_VAULT_AUDITED_SET_ID
    from .schemas.network_identity import NETWORK_STORAGE_DELEGATE_SET_ID
    from .schemas.vault_credential import VAULT_AUDITED_SET_ID

    found: list[Leftover] = []
    if genesis:
        index = settings_ops.read_set_key(NETWORK_STORAGE_DELEGATE_SET_ID, genesis, org=None)
        if index is not None:
            found.append(Leftover("personal", NETWORK_STORAGE_DELEGATE_SET_ID, genesis, index["id"]))
            reference = (index.get("payload") or {}).get("key_reference")
            secret = (settings_ops.read_set_key(VAULT_AUDITED_SET_ID, reference, org=None)
                      if reference else None)
            if secret is not None:
                found.append(Leftover("personal", VAULT_AUDITED_SET_ID, reference, secret["id"]))
    for org_uuid in org_uuids:
        cert = settings_ops.read_set_key(MACHINE_SERVE_CERT_SET_ID, org_uuid, org="machine")
        if cert is not None:
            found.append(Leftover("machine", MACHINE_SERVE_CERT_SET_ID, org_uuid, cert["id"]))
        for member in settings_ops.read_set(
            MACHINE_VAULT_AUDITED_SET_ID, org="machine",
            key_prefix=f"{machine_vault.SERVING_KEY_PREFIX}{org_uuid}.",
        ):
            found.append(Leftover("machine", MACHINE_VAULT_AUDITED_SET_ID, member.key, member.id))
    return found


#: Per-organization machine bookkeeping that means nothing once the org is
#: forgotten (auto-9oai6): the install seed its sponsor served this machine
#: (keyed ``<slug>:<kind>:<row>``) and fleet sync's per-scope best-known
#: cursors (keyed ``<slug>``). Forget deletes them in the same request.
def _bookkeeping_set_ids() -> frozenset[str]:
    """Rows that name an org only as bookkeeping about it: removed WITH the
    org, never a reason to refuse removing it.

    The shell's default org (``dashboard.shell.default-org``) is one: first
    run seeds it from the installer's first org, it carries no authority, and
    its resolver falls back to the first listed shared org when the row is
    absent. Counting it as a reference made the installer's org impossible to
    remove through Leave without hand-deleting the row first. What this
    machine knows of the org's workspaces and folders is another.
    """
    from .schemas.dashboard_shell import SHELL_DEFAULT_ORG_SET_ID
    from .schemas.fleet_sync_best_known import FLEET_SYNC_BEST_KNOWN_SET_ID
    from .schemas.org_install_seed import ORG_INSTALL_SEED_SET_ID

    return frozenset({ORG_INSTALL_SEED_SET_ID, FLEET_SYNC_BEST_KNOWN_SET_ID,
                      SHELL_DEFAULT_ORG_SET_ID,
                      "autonomy.workspace.image-build", "dashboard.session.missing-keys-put-away",
                      "autonomy.machine.shared-folder-disabled", "autonomy.machine.shared-folder-suspension",
                      "autonomy.machine.workspace-reach"})


_THEIRS = "kept: it is this person's own (what they set, keep or did for the organization)"


def _peer_scope_rows(slug: str) -> list[Leftover]:
    """Fleet sync's per-scope machine rows for this org, whose key ENDS with
    the scope: the per-peer positions (``<peer>:<scope>``), the per-channel
    telemetry (``<channel>:<direction>:<peer>:<scope>``) and the byte
    traffic (``<transport>:<direction>:<scope>``). The reference scan matches
    a key equal to the slug or starting with ``<slug>:``, so it never names
    these. Counters about an org mean nothing once it is forgotten
    (auto-2rqvu: telemetry and traffic were left behind)."""
    from . import settings_ops
    from .schemas.fleet_counter_baseline import FLEET_COUNTER_BASELINE_SET_ID
    from .schemas.fleet_sync_peer_scope import FLEET_SYNC_PEER_SCOPE_SET_ID
    from .schemas.fleet_sync_telemetry import FLEET_SYNC_TELEMETRY_SET_ID
    from .schemas.fleet_sync_traffic import FLEET_SYNC_TRAFFIC_SET_ID

    return [Leftover("machine", set_id, member.key, member.id)
            for set_id in (FLEET_SYNC_PEER_SCOPE_SET_ID, FLEET_SYNC_TELEMETRY_SET_ID,
                           FLEET_SYNC_TRAFFIC_SET_ID, FLEET_COUNTER_BASELINE_SET_ID)
            for member in settings_ops.read_set(set_id, org="machine")
            if member.key.rpartition(":")[2] == slug]


def _tracker_note(slug: str) -> str:
    return (f"kept: this records which machine holds {slug}'s bead tracker, a "
            f"Dolt database (data/.beads/orgs/{slug}/ on that machine) that Forget "
            f"does not delete")


def _backup_org_db(path: Path) -> Path:
    """A verified copy of *path* beside it, ``<slug>.db.forgotten-<UTC>``
    (outside the ``*.db`` glob, so it is never listed as an org)."""
    from tools.sqlite_snapshot import snapshot

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup, more = path.parent / f"{path.name}.forgotten-{stamp}", 1
    while backup.exists():      # another in the same second: never over it
        more += 1
        backup = path.parent / f"{path.name}.forgotten-{stamp}-{more}"
    snapshot(path, backup)
    return backup


def remove_org(
    slug: str,
    *,
    force: bool = False,
    everywhere: bool = False,
    kick: bool = True,
    root: Path | str | None = None,
) -> RemovalReport:
    """Forget an org on this node: back its file up beside it, then delete
    the file (and WAL/SHM siblings).

    A Forget is a fleet-wide fact (auto-5pafd): after the file is gone it
    writes the fleet org roster's kick for (slug, org id), so no machine of the
    operator's fleet materializes the org again, and every machine that holds
    it forgets its copy at its next round. ``kick=False`` is that machine's
    own Forget, acting on a kick already written.

    Nothing holds back a person who leaves (``everywhere``), nor their other
    machines that follow (``kick=False``). A bare removal, the command in a
    terminal, refuses with :class:`OrgReferencedError` when another
    organization's Settings reference the slug, unless ``force=True``: whoever
    leaves could often not change those, and they only point at nothing then.
    The report lists them either way. What the person's own stores say of it is
    no reason to refuse for anybody: whoever used an organization has such rows
    (each session, a key kept for it), and nobody could leave. They stay, and
    are reported; no other organization gets this slug
    by joining or following (:func:`local_slug_for_org`). Founding takes the
    name the person types and doesn't ask: one founded under the name of one
    they left finds what they kept under it. How far they trusted the
    organization ends with leaving (``organization_trust.left``).

    An organization they only follow is no member's to leave: refused, with the
    command that ends the following.

    The rows outside the file that exist only for this org (auto-epr2e,
    :func:`_org_leftovers`) are reported, and removed only when
    ``everywhere=True``: the personal-store rows replicate through fleet
    sync, so removing them here removes them on every machine of the
    operator. Returns a :class:`RemovalReport` describing what happened.
    """
    from .db import LOCAL_STORE_SLUGS

    if slug in LOCAL_STORE_SLUGS:
        # The reservation covers destruction, not only creation (peer
        # review F6): "remove the org named personal" reaching the
        # operator's identity store — via the DELETE route, graph org rm,
        # or force — must not exist as an operation.
        raise OrgError(
            f"{slug!r} is the operator's local store, not an organization; "
            f"it cannot be removed through the organization surface"
        )
    org = get_org(slug, root=root)
    if org is None:
        raise OrgNotFoundError(f"org not found: {slug}")
    if kick and org.type == "followed":
        raise OrgError(f"you only follow {slug}, you are no member; "
                       f"to stop following: graph follow remove {slug}")
    from .schemas.beads_tracker_home import TRACKER_HOME_SET_ID

    found = find_references(slug, root=root)
    bookkeeping = _bookkeeping_set_ids()
    # The org's own bookkeeping is not a reference to refuse on (auto-9oai6):
    # every installed org has it, so every Forget was refused.
    owned = [r for r in found if r.set_id in bookkeeping]
    tracker = [r for r in found if r.set_id == TRACKER_HOME_SET_ID]
    theirs = [r for r in found if r.org in LOCAL_STORE_SLUGS and r not in owned and r not in tracker]
    refs = [r for r in found if r.org not in LOCAL_STORE_SLUGS and r not in owned and r not in tracker]
    if refs and kick and not (force or everywhere):
        raise OrgReferencedError(slug, refs)
    path = Path(org.db_path)
    backup = _backup_org_db(path)
    genesis, org_uuids = _org_identity(path)
    leftovers = _org_leftovers(genesis, org_uuids)
    bookkept = [Leftover(r.org, r.set_id, r.key, r.setting_id) for r in owned]
    bookkept += _peer_scope_rows(slug)
    leftovers += [Leftover(r.org, r.set_id, r.key, r.setting_id, note=_tracker_note(slug))
                  for r in tracker]
    leftovers += [Leftover(r.org, r.set_id, r.key, r.setting_id, note=_THEIRS) for r in theirs]
    if kick:  # once, where they leave; the word reaches their other computers by itself
        from agents import organization_trust

        organization_trust.left(slug)  # its id is read from the file that goes now
    # Pooled handles must go before the file does (auto-bsc9l): a handle kept
    # open on the unlinked inode keeps answering for this slug, so an org
    # created again under the same name read the OLD database (its sealed key
    # was invisible to registration, which refused the founding).
    GraphDB.close_pooled_path(path)
    for suffix in ("", "-wal", "-shm"):
        sibling = path.parent / f"{path.name}{suffix}"
        if sibling.exists():
            sibling.unlink()
    from . import settings_ops

    for row in bookkept:
        settings_ops.remove_setting(row.setting_id, org=row.store)
        row.removed = True
    leftovers = bookkept + leftovers
    if everywhere:
        for leftover in leftovers:
            if leftover.removed or leftover.note is not None:
                continue
            settings_ops.remove_setting(
                leftover.setting_id, org=None if leftover.store == "personal" else "machine",
            )
            leftover.removed = True
    kicked = None
    if kick:
        from tools.network import fleet_org_roster

        kicked = fleet_org_roster.kick_org(slug, org.id)
    return RemovalReport(slug=slug, removed=True, references=refs,
                         backup=str(backup), leftovers=leftovers, kicked=kicked)


def rename_org(
    slug: str,
    new_slug: str,
    *,
    root: Path | str | None = None,
) -> RenameReport:
    """Move ``data/orgs/<slug>.db`` to ``<new_slug>.db`` and rewrite refs.

    Three-step:
      1. validate, then ``mv`` the file (and WAL/SHM if present),
      2. update the bootstrap orgs row inside the renamed DB,
      3. walk peer DBs and rewrite slug references (keys + payload).

    Bootstrap UUID is preserved.
    """
    from .db import LOCAL_STORE_SLUGS

    if slug in LOCAL_STORE_SLUGS:
        # Renaming the personal store into the organization namespace
        # would make list_org_slugs return it as a peer org — inverting
        # the reach guarantee the store table rests on (peer review F6).
        raise OrgError(
            f"{slug!r} is the operator's local store, not an organization; "
            f"it cannot be renamed into one"
        )
    _validate_slug(new_slug)
    if slug == new_slug:
        raise OrgError("new slug equals current slug")
    org = get_org(slug, root=root)
    if org is None:
        raise OrgNotFoundError(f"org not found: {slug}")
    if get_org(new_slug, root=root) is not None:
        raise OrgExistsError(f"target slug already exists: {new_slug}")
    refs = find_references(slug, root=root)

    old_path = Path(org.db_path)
    new_path = _slug_db_path(new_slug, root)
    # Same rule as remove_org (auto-bsc9l): no pooled handle may outlive the
    # path it was opened on.
    GraphDB.close_pooled_path(old_path)
    old_path.rename(new_path)
    for suffix in ("-wal", "-shm"):
        side_old = old_path.parent / f"{old_path.name}{suffix}"
        if side_old.exists():
            side_old.rename(new_path.parent / f"{new_path.name}{suffix}")

    db = _open_org_db(new_path)
    try:
        db.conn.execute(
            "UPDATE orgs SET slug = ? WHERE slug = ?", (new_slug, slug),
        )
        _rewrite_slug_in_db(db, slug, new_slug)
        db.conn.commit()
    finally:
        db.close()

    for ref in refs:
        try:
            ref_db = _open_org_db(Path(ref.db_path))
        except sqlite3.Error:
            continue
        try:
            _rewrite_slug_in_db(ref_db, slug, new_slug)
            ref_db.conn.commit()
        finally:
            ref_db.close()

    new_org = get_org(new_slug, root=root)
    assert new_org is not None
    return RenameReport(
        old_slug=slug, new_slug=new_slug, org=new_org, rewrites=refs,
    )


def _rewrite_slug_in_db(db: GraphDB, old: str, new: str) -> None:
    """Rewrite slug references inside a single DB.

    Updates Settings rows whose:
      * ``key`` equals ``old`` (rewrites to ``new``)
      * ``key`` starts with ``f"{old}:"`` (composite key prefix)
      * ``payload`` is a JSON object whose top-level ``org`` equals ``old``
    """
    rows = db.conn.execute(
        "SELECT id, key, payload, set_id, schema_revision FROM settings"
    ).fetchall()
    now = _now_iso()
    for r in rows:
        new_key = r["key"]
        if isinstance(r["key"], str):
            if r["key"] == old:
                new_key = new
            elif r["key"].startswith(f"{old}:"):
                new_key = new + r["key"][len(old):]
        try:
            payload = json.loads(r["payload"])
        except (json.JSONDecodeError, TypeError):
            payload = None
        new_payload_str = r["payload"]
        if isinstance(payload, dict) and payload.get("org") == old:
            payload["org"] = new
            new_payload_str = json.dumps(payload)
        if new_key != r["key"] or new_payload_str != r["payload"]:
            expires_at = schemas.cache_expires_at(
                r["set_id"], int(r["schema_revision"]), now,
            )
            db.conn.execute(
                "UPDATE settings SET key = ?, payload = ?, "
                "updated_at = ?, expires_at = ? WHERE id = ?",
                (new_key, new_payload_str, now, expires_at, r["id"]),
            )


# ── First-launch bootstrap ───────────────────────────────────


_AUTONOMY_SEED_PAYLOAD: dict[str, Any] = {
    "name": "Autonomy Network",
    "byline": "AGI platform",
    "color": "#6C63FF",
    "favicon": "/static/icon-192.png",
    "type": "shared",
}

_PERSONAL_SEED_PAYLOAD: dict[str, Any] = {
    "name": "Personal",
    "color": "#A0A0A0",
    "type": "personal",
}


# First-run env overrides (H3, graph://dc310166-911): a fresh deployment
# names its own first shared org instead of inheriting "autonomy".
FIRST_ORG_ENV = "AUTONOMY_FIRST_ORG"
FIRST_ORG_NAME_ENV = "AUTONOMY_FIRST_ORG_NAME"

def resolve_first_org_slug(slug: str | None = None) -> str | None:
    """First-org slug: explicit arg, else env, else None.

    None means no shared org was named, and none is created: the operator
    creates or joins an organization in onboarding, or has none.
    """
    return slug or os.environ.get(FIRST_ORG_ENV) or None


def _first_org_seed(slug: str, display_name: str | None) -> dict[str, Any]:
    if slug == "autonomy" and display_name is None:
        return _AUTONOMY_SEED_PAYLOAD
    name = (
        display_name
        or os.environ.get(FIRST_ORG_NAME_ENV)
        or slug.replace("-", " ").replace("_", " ").title()
    )
    return {"name": name, "type": "shared"}


def ensure_bootstrap_orgs(
    *,
    root: Path | str | None = None,
    first_org: str | None = None,
    first_org_name: str | None = None,
    personal_only: bool = False,
) -> list[OrgRef]:
    """Ensure the first shared org (under ``data/orgs/``) and the personal
    store (``data/personal.db``, beside it — auto-35kmy) exist.

    ``personal_only`` creates just the operator's own store and founds no
    shared org — the invite-join path (auto-8v5ri), where membership
    arrives from the INVITING org's ledger rather than from a local
    creation.

    A shared org is created only when one is named: pass ``first_org``, or
    set ``AUTONOMY_FIRST_ORG`` (display name via ``AUTONOMY_FIRST_ORG_NAME``)
    before first launch. Named none, none is created: the operator creates
    or joins an organization in onboarding, or has none. There is no default
    first organization.

    Idempotent — runs at every dashboard startup; pre-existing DBs are
    left untouched. Identity Setting seed is best-effort (skipped when
    ``autonomy.org#1`` schema is unregistered; auto-S1 owns the schema).

    Existing shared orgs are still reported when none is named: the return
    value is this node's org inventory, and creating nothing must not also
    hide what is there.

    Returns the list of orgs after bootstrap.
    """
    if personal_only:
        return [_ensure_org("personal", "personal", _PERSONAL_SEED_PAYLOAD, root=root)]
    # ``or None`` so a set-but-empty env var means "not named": compose writes
    # ``AUTONOMY_FIRST_ORG: ${VAR:-}``, which delivers '' rather than nothing.
    slug = first_org or os.environ.get(FIRST_ORG_ENV) or None
    if slug is None:
        shared = [o for o in list_orgs(root=root) if o.type == "shared"]
        return shared + [
            _ensure_org("personal", "personal", _PERSONAL_SEED_PAYLOAD, root=root),
        ]
    _validate_slug(slug)
    return [
        _ensure_org(slug, "shared", _first_org_seed(slug, first_org_name), root=root),
        _ensure_org("personal", "personal", _PERSONAL_SEED_PAYLOAD, root=root),
    ]


def _ensure_org(
    slug: str,
    type_: str,
    identity: dict | None,
    *,
    root: Path | str | None = None,
) -> OrgRef:
    existing = get_org(slug, root=root)
    if existing is not None:
        return existing
    return create_org(
        slug, type_=type_, identity_payload=identity, root=root,
    )
