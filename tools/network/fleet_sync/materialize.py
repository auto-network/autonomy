"""Apply converged logical mutations to a real GraphDB schema.

This module applies the wire codec to the logical graph rather than merely
round-tripping an invented object model. Swept and streamed records first
converge in a ``MutationInbox``; only its winners are applied here.
"""

from __future__ import annotations

from dataclasses import dataclass
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from typing import Callable, Iterable

from .codec import CanonicalValue, Mutation, encode_value
from .policies import PolicyKind, TABLE_POLICIES


class SecondaryIdentityConflict(ValueError):
    """An arriving row is new under the replication key but collides with a
    local row on a different unique column.

    Skippable, like a foreign-key orphan: the batch continues and the row is
    quarantined for a human. Treating it as fatal deadlocks the scope,
    because nothing applies, the watermark never advances, and the same batch
    is re-served indefinitely.
    """


class MaterializationError(ValueError):
    """The logical graph cannot be represented safely in the target DB."""


class ForeignKeyOrphanError(MaterializationError):
    """A NOT-NULL foreign key points at a parent absent from the whole
    transfer — referentially-orphaned debris, not a fresh conflict.

    The canonical example is a ``thoughts`` row whose ``sources`` conversation
    was deleted long ago without cascading (SQLite ships with foreign keys
    OFF, so such orphans accumulate silently in a source database and then
    surface only when a strict receiver replays them). Because ``_TABLE_ORDER``
    loads every parent table before its children, an insert that still fails a
    foreign key means the parent is genuinely not in the transfer at all.
    The receiver skips and quarantines the row rather than aborting the entire
    transfer over origin-side referential debris."""


@dataclass(frozen=True)
class MaterializationReport:
    applied: int
    deleted: int
    pending_attachments: tuple[str, ...]
    #: (table, address) of rows skipped as foreign-key orphans (see
    #: ForeignKeyOrphanError). Excluded from ``applied``; the caller must also
    #: exclude them from the winner-catalog install and the base/winner count
    #: invariants, and quarantine them for later repair.
    skipped_orphans: tuple[tuple[str, tuple], ...] = ()
    #: (table, address, reason) of rows not stored, WITH the reason -- the
    #: channel to use whenever the cause is known, because the unreasoned
    #: ``skipped_orphans`` path is filed as ``fk_orphan`` by default.
    #: Reasons: ``settings_signature_invalid`` (envelope failed to verify
    #: against its own signing key; never stored, never forwarded),
    #: ``settings_signature_pending`` (no organization genesis known to this
    #: store yet, so the record could not be rebuilt; parked for the drain),
    #: ``secondary_identity_conflict`` (see SecondaryIdentityConflict), and
    #: ``settings_permanent_row`` (a tombstone for a permanent row, not applied).
    #: Named ``rejected_signatures`` for its original signed-settings use;
    #: the field now carries every reasoned rejection.
    rejected_signatures: tuple[tuple[str, tuple, str], ...] = ()


class ContentAddressedBlobStore:
    """Verify and atomically install attachment bytes below one local root."""

    def __init__(self, root: Path, fetch: Callable[[str], bytes | None]) -> None:
        self.root = root
        self.fetch = fetch

    def materialize(self, digest: str, size: int, filename: str) -> Path | None:
        suffix = Path(filename).suffix[:16]
        target = self.root / digest[:2] / f"{digest}{suffix}"
        if target.is_file() and self._valid(target, digest, size):
            return target
        payload = self.fetch(digest)
        if payload is None:
            return None
        if len(payload) != size or hashlib.sha256(payload).hexdigest() != digest:
            raise MaterializationError(f"attachment bytes do not match {digest}")
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f".{digest}.", dir=target.parent)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return target

    def adopt(
        self, digest: str, size: int, filename: str, source: Path
    ) -> Path:
        """Verify a received temporary file and install it content-addressed.

        The transfer layer streams into ``source`` chunk by chunk; adoption
        is the single verification and atomic-placement step. Raises on any
        mismatch and never leaves a partial file at the target.
        """
        source = Path(source)
        if not self._valid(source, digest, size):
            raise MaterializationError(
                f"adopted attachment bytes do not match {digest}"
            )
        suffix = Path(filename).suffix[:16]
        target = self.root / digest[:2] / f"{digest}{suffix}"
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, target)
        return target

    @staticmethod
    def _valid(path: Path, digest: str, size: int) -> bool:
        if path.stat().st_size != size:
            return False
        return hashlib.sha256(path.read_bytes()).hexdigest() == digest


def local_attachment_bytes(
    conn: sqlite3.Connection, digest: str
) -> bytes | None:
    """Bytes for a content digest already present on this machine, or None.

    Resolves through the local ``attachments`` table (``hash`` →
    ``file_path``). The store re-verifies size and digest before installing,
    so this only locates candidates and never vouches for them.
    """
    rows = conn.execute(
        "SELECT file_path FROM attachments WHERE hash=?", (digest,)
    ).fetchall()
    for (file_path,) in rows:
        if not file_path:
            continue
        path = Path(str(file_path))
        try:
            if path.is_file():
                return path.read_bytes()
        except OSError:
            continue
    return None


def production_blob_store(
    db_path: Path, *, extra_source: Path | None = None
) -> ContentAddressedBlobStore:
    """The machine's attachment store for sync realization.

    Installs verified bytes content-addressed under
    ``<db dir>/uploads/fleet``, and fetches from bytes this machine already
    holds: the databases' own ``attachments`` rows whose files exist locally.
    Network fetch is deliberately absent here — a digest no local file
    satisfies stays pending and quarantines, and the attachment transport
    drains that backlog separately.
    """
    db_path = Path(db_path)
    root = db_path.parent / "uploads" / "fleet"

    def fetch(digest: str) -> bytes | None:
        for candidate in (extra_source, db_path):
            if candidate is None or not Path(candidate).exists():
                continue
            source = sqlite3.connect(
                f"file:{Path(candidate)}?mode=ro", uri=True
            )
            try:
                payload = local_attachment_bytes(source, digest)
            except sqlite3.Error:
                continue
            finally:
                source.close()
            if payload is not None:
                return payload
        return None

    return ContentAddressedBlobStore(root, fetch)


# Parents precede children. Tables without declared foreign keys are still
# placed after the content they describe so failures are understandable.
_TABLE_ORDER = (
    "sources", "nodes", "tags", "threads",
    "root_anchors", "vault_factors", "policy_classes", "vault_secrets",
    "vault_content_bodies", "keycontrol_state", "keycontrol_grant",
    "keycontrol_credential",
    "keycontrol_bridge", "vault_content_objects", "settings",
    "thoughts", "derivations", "claims", "edges",
    "node_refs", "note_comments", "note_reads", "captures", "attachments",
    "note_versions",
)


def _sql_value(value: CanonicalValue, *, json_column: bool = False) -> object:
    if json_column:
        # Symmetric with snapshot._json_value's decode side: a JSON column round
        # trips through json.dumps for ANY value — object, array, string,
        # number, bool — not only dict/list. None maps to SQL NULL (which
        # _json_value returns without parsing), matching the read side exactly.
        # Without this, a scalar JSON value (e.g. a vault-sealed settings
        # payload, which is a JSON string literal) is written to the column
        # unquoted and fails to re-parse on the next read, silently corrupting
        # the value on every sync.
        if value is None:
            return None
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"))
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"))
    if isinstance(value, bool):
        return int(value)
    return value


def _row(mutation: Mutation) -> dict[str, object]:
    json_columns = TABLE_POLICIES[mutation.table].json_columns
    return {
        key: _sql_value(value, json_column=key in json_columns)
        for key, value in mutation.values
    }


def _where(columns: tuple[str, ...], row: dict[str, object]) -> tuple[str, list[object]]:
    terms: list[str] = []
    values: list[object] = []
    for column in columns:
        value = row[column]
        if value is None:
            terms.append(f'"{column}" IS NULL')
        else:
            terms.append(f'"{column}" = ?')
            values.append(value)
    return " AND ".join(terms), values


def _edge_id(mutation: Mutation) -> str:
    return "fleet-edge-" + hashlib.sha256(
        encode_value([mutation.table, list(mutation.address)])
    ).hexdigest()[:32]


def _settings_tombstone_target(mutation: Mutation) -> tuple[str, list[object]]:
    """The WHERE clause selecting the stored row a settings tombstone deletes.

    The fifth logical address component is a synthetic row role; a SIGNED
    row's address carries a sixth, its signer slot (the terminal persona),
    and the tombstone must delete that slot only. Zipping the five-column
    policy key strictly against the six-part address raised ValueError on the
    first tombstone of a signed row (live 2026-09-29 18:37Z: SJC-2's autonomy
    pull failed every round behind Home's deletion of one signed row)."""
    address = tuple(mutation.address)
    if len(address) not in (5, 6):
        raise MaterializationError(
            f"settings tombstone address has {len(address)} parts: {address!r}"
        )
    role = str(address[4])
    if role != "base":
        try:
            row_id = role.rsplit(":", 1)[1]
        except IndexError as exc:
            raise MaterializationError(
                f"invalid settings tombstone role: {role}"
            ) from exc
        return "id=?", [row_id]
    clauses = ["set_id=?", "schema_revision=?", '"key"=?', "publication_state=?",
               "supersedes IS NULL", "excludes IS NULL"]
    params: list[object] = list(address[:4])
    if len(address) == 6:
        clauses.append("terminal_persona=?")
        params.append(address[5])
    else:
        clauses.append("terminal_persona IS NULL")
    return " AND ".join(clauses), params


def _tombstones_permanent_row(conn: sqlite3.Connection, mutation: Mutation) -> bool:
    """Whether a settings tombstone would delete a row its schema declares
    permanent (``@append_only_log(permanent=True)``, auto-fiavo).

    The set and revision are read from the STORED row the tombstone selects,
    which is the base address itself for the base form and the row named by
    id for a patch: a tombstone for a row not stored here deletes nothing, so
    it is unaffected. The writer refuses these deletions; this is the same
    refusal at ingest, so a peer running older code cannot remove one."""
    from tools.graph import schemas

    where, params = _settings_tombstone_target(mutation)
    for set_id, revision in conn.execute(
        "SELECT set_id, schema_revision FROM settings WHERE " + where, params,
    ):
        if schemas.declared_permanent(str(set_id), int(revision)):
            return True
    return False


def _refused_unsigned(row: dict[str, object], require_signed: bool, genesis: str | None) -> bool:
    """Whether *row* is refused for carrying no signature."""
    return (
        row.get("signature") is None and require_signed and genesis is not None
        and row.get("set_id") != LEDGER_EVENT_SET_ID and not _declared_sealed(row)
    )


def _tombstones_signed_for_unsigned(conn: sqlite3.Connection, mutation: Mutation,
                                    refused: list[dict[str, object]]) -> bool:
    """Whether a settings tombstone would delete a signed row in favour of one
    of *refused*, the unsigned rows of its batch: the same row rewritten in
    place, or the new row of the same key."""
    if not refused:
        return False
    where, params = _settings_tombstone_target(mutation)
    for row_id, set_id, key, signature in conn.execute(
        'SELECT id, set_id, "key", signature FROM settings WHERE ' + where, params,
    ):
        if signature is not None and any(
            str(row.get("id")) == str(row_id) or (
                (row.get("set_id"), row.get("key")) == (set_id, key)
                and not (row.get("supersedes") or row.get("excludes")))
            for row in refused
        ):
            return True
    return False


def _batch_records(conn: sqlite3.Connection, mutations: Iterable[Mutation],
                   genesis: str | None) -> dict[tuple[str, str], list[str]]:
    """``{(records set id, row key): [sig, ...]}`` of the deletion records
    arriving in this batch: a tombstone is judged before the writes of its
    batch apply, so the records it travels with are read here. A record
    counts only if this batch will store it: it passes exactly the checks
    that admit an unsigned sealed row (:func:`_admits_sealed`)."""
    out: dict[tuple[str, str], list[str]] = {}
    for mutation in mutations:
        if mutation.tombstone:
            continue
        row = _row(mutation)
        if not _admits_sealed(conn, row, genesis):
            continue
        payload = json.loads(str(row["payload"]))
        if isinstance(payload, dict) and isinstance(payload.get("row"), str) \
                and isinstance(payload.get("sig"), str):
            out.setdefault((str(row["set_id"]), payload["row"]), []).append(payload["sig"])
    return out


def _admits_sealed(conn: sqlite3.Connection, row: dict[str, object],
                   genesis: str | None) -> bool:
    """Whether materialize stores *row* as an unsigned sealed row: no
    signature, a registered ``@signer("sealed")`` revision, no layer, not
    deprecated where permanent, and a payload and key its schema admits."""
    return (
        row.get("signature") is None and _declared_sealed(row)
        and not (row.get("supersedes") or row.get("excludes"))
        and not (row.get("deprecated") and _declared_permanent(row))
        and _sealed_row_verdict(conn, row, genesis, {}) is None
    )


def _locked_tombstone_verdict(conn: sqlite3.Connection, mutation: Mutation,
                              genesis: str | None,
                              batch: dict[tuple[str, str], list[str]]) -> str | None:
    """None to apply a settings tombstone as usual; else why it is refused.

    A row of a set declaring ``append_only_log(deletion_lock=)`` is deleted
    only when a deletion record held here, or arriving with the tombstone,
    verifies against the lock the STORED row carries. A tombstone for such a
    row not stored here is refused: applying it would install a winner at the
    row's address that no one has shown to be authorized."""
    from tools.graph import schemas
    from tools.network.storagekit import private_pool

    address = tuple(mutation.address)
    where, params = _settings_tombstone_target(mutation)
    stored = conn.execute(
        "SELECT set_id, schema_revision, key, payload FROM settings WHERE " + where, params,
    ).fetchall()
    if not stored:
        if str(address[4]) == "base" and schemas.declared_deletion_lock(
                str(address[0]), int(address[1])) is not None:
            return DELETION_UNVERIFIED_REASON
        return None
    for set_id, revision, key, payload in stored:
        records = schemas.declared_deletion_lock(str(set_id), int(revision))
        if records is None:
            continue
        lock = (json.loads(payload) or {}).get("del")
        if not isinstance(lock, str) or not private_pool.verified_deletion(
                conn, str(key), lock, genesis,
                extra=tuple(batch.get((records, str(key)), ()))):
            return DELETION_UNVERIFIED_REASON
    return None


def _sealed_row_verdict(conn: sqlite3.Connection, row: dict[str, object],
                        genesis: str | None,
                        batch: dict[tuple[str, str], list[str]]) -> str | None:
    """Why an arriving row of a ``@signer("sealed")`` set is refused, or
    None. Its schema judges its payload and key (nothing else can: the row is
    unsigned); a row of a deletion-locked set is refused when a deletion
    record verifies against its own lock."""
    from tools.graph import schemas
    from tools.network.storagekit import private_pool

    set_id, revision, key = str(row["set_id"]), int(row["schema_revision"]), str(row["key"])
    try:
        payload = json.loads(str(row.get("payload") or "null"))
        schemas.validate_payload(set_id, revision, payload)
        schemas.validate_key(set_id, revision, key)
        schemas.validate_keyed_payload(set_id, revision, key, payload)
    except (ValueError, schemas.SchemaValidationError):
        return SEALED_ROW_INVALID_REASON
    records = schemas.declared_deletion_lock(set_id, revision)
    if records is not None and private_pool.verified_deletion(
            conn, key, payload["del"], genesis, extra=tuple(batch.get((records, key), ()))):
        return ROW_DELETED_REASON
    return None


def _declared_permanent(row: dict[str, object]) -> bool:
    from tools.graph import schemas

    return schemas.declared_permanent(str(row["set_id"]), int(row["schema_revision"]))


def _declared_strict(row: dict[str, object]) -> bool:
    from tools.graph import schemas

    return schemas.declared_strict_append_only(str(row["set_id"]), int(row["schema_revision"]))


def _declared_sealed(row: dict[str, object]) -> bool:
    """Whether *row*'s set declares ``@signer("sealed")``: its rows are
    unsigned by design, their authentication inside the envelope
    (graph://912cc9da-fb3 §2a), so the unsigned refusal never applies."""
    from tools.graph import schemas

    return schemas.declared_signer(str(row["set_id"]), int(row["schema_revision"])) == "sealed"


def _delete(conn: sqlite3.Connection, mutation: Mutation) -> None:
    policy = TABLE_POLICIES[mutation.table]
    if policy.kind in {PolicyKind.IMMUTABLE, PolicyKind.IMMUTABLE_PRUNABLE}:
        raise MaterializationError(
            f"immutable table does not accept tombstones: {mutation.table}"
        )
    if mutation.table == "note_versions":
        source_id, created_at, content_hash = mutation.address
        rows = conn.execute(
            "SELECT id,content FROM note_versions WHERE source_id=? AND created_at=?",
            (source_id, created_at),
        ).fetchall()
        for row_id, content in rows:
            if hashlib.sha256(str(content).encode()).hexdigest() == content_hash:
                conn.execute("DELETE FROM note_versions WHERE id=?", (row_id,))
        return
    row = _row(mutation)
    if mutation.table == "settings":
        where, params = _settings_tombstone_target(mutation)
        conn.execute("DELETE FROM settings WHERE " + where, params)
        return
    # Tombstones carry no values, so their logical address supplies keys.
    if not row:
        row = dict(zip(policy.key, mutation.address, strict=True))
    where, params = _where(policy.key, row)
    conn.execute(f'DELETE FROM "{mutation.table}" WHERE {where}', params)


def _apply_note_versions(conn: sqlite3.Connection, mutations: list[Mutation]) -> int:
    applied = 0
    for mutation in mutations:
        if mutation.tombstone:
            _delete(conn, mutation)
            continue
        row = _row(mutation)
        duplicate = conn.execute(
            "SELECT id,content FROM note_versions WHERE source_id=? AND created_at=?",
            (row["source_id"], row["created_at"]),
        ).fetchall()
        digest = str(mutation.address[2])
        matching_ids = [
            int(item[0]) for item in duplicate
            if hashlib.sha256(str(item[1]).encode()).hexdigest() == digest
        ]
        if matching_ids:
            # The address deliberately excludes receiver-local id/version, but
            # provenance remains canonical content and may differ between two
            # candidates at the same logical address. Install the winning
            # provenance instead of treating content identity alone as a full
            # idempotency match.
            keep_id = min(matching_ids)
            for duplicate_id in matching_ids:
                if duplicate_id != keep_id:
                    conn.execute("DELETE FROM note_versions WHERE id=?", (duplicate_id,))
            assignments = ",".join(f'"{column}"=?' for column in sorted(row))
            conn.execute(
                f"UPDATE note_versions SET {assignments} WHERE id=?",
                [row[column] for column in sorted(row)] + [keep_id],
            )
            applied += 1
            continue
        # A temporary negative version cannot collide with authored versions.
        temporary_version = -1 - conn.execute(
            "SELECT COUNT(*) FROM note_versions WHERE source_id=?",
            (row["source_id"],),
        ).fetchone()[0]
        # ``id`` and display ``version`` are intentionally receiver-local, but
        # every other column is canonical replicated content. Build from the
        # logical row so provenance columns added to the schema cannot be
        # silently dropped by a hard-coded legacy column list.
        row["version"] = temporary_version
        _insert(conn, "note_versions", row)
        applied += 1

    source_ids = {str(m.address[0]) for m in mutations}
    for source_id in source_ids:
        rows = conn.execute(
            "SELECT id,created_at,content FROM note_versions WHERE source_id=?",
            (source_id,),
        ).fetchall()
        ordered = sorted(rows, key=lambda item: (
            str(item[1]), hashlib.sha256(str(item[2]).encode()).hexdigest()
        ))
        # Move out of the positive unique namespace before assigning display order.
        for offset, (row_id, _, _) in enumerate(ordered, 1):
            conn.execute("UPDATE note_versions SET version=? WHERE id=?",
                         (-1_000_000 - offset, row_id))
        for version, (row_id, _, _) in enumerate(ordered, 1):
            conn.execute("UPDATE note_versions SET version=? WHERE id=?",
                         (version, row_id))
    return applied


def _upsert(conn: sqlite3.Connection, mutation: Mutation, row: dict[str, object]) -> None:
    policy = TABLE_POLICIES[mutation.table]
    if mutation.table == "edges":
        row["id"] = _edge_id(mutation)
    if mutation.table == "sources":
        row["file_path"] = None

    key_columns = policy.key
    if mutation.table == "settings":
        # Slot identity, including override/exclusion role, is resolved in the
        # envelope. Personal rows have no signer slot.
        role = str(mutation.address[4])
        clauses = ["set_id=?", "schema_revision=?", '"key"=?',
                   "publication_state=?"]
        params: list[object] = list(mutation.address[:4])
        # One slot per signer: only the same persona's row is replaced.
        if len(mutation.address) > 5:
            clauses.append("terminal_persona=?")
            params.append(mutation.address[5])
        else:
            clauses.append("terminal_persona IS NULL")
        if role == "base":
            clauses.extend(["supersedes IS NULL", "excludes IS NULL"])
        elif role.startswith("supersedes:"):
            # Each override/exclusion patch is its OWN logical row, identified by
            # its own id (the role suffix embeds it, as _live_row's non-base
            # branch relies on). Scope the pre-insert delete to that id — without
            # it, the delete matches every sibling patch sharing the same
            # supersedes/excludes TARGET, so materializing one wipes out the
            # others: only the last-processed survives, silently dropping real
            # override history and leaving the winner catalog pointing at a row
            # the staged DB no longer holds ("missing live row" at install).
            clauses.extend(["supersedes=?", "id=?"])
            params.append(row["supersedes"])
            params.append(row["id"])
        elif role.startswith("excludes:"):
            clauses.extend(["excludes=?", "id=?"])
            params.append(row["excludes"])
            params.append(row["id"])
        else:
            raise MaterializationError(f"unknown settings row role: {role}")
        # One unit: the slot delete must not survive a refused insert, or a
        # quarantined arrival would leave its address empty. A SAVEPOINT
        # outside a transaction would open one that RELEASE then commits,
        # splitting the batch, so make sure the batch's transaction is open.
        if not conn.in_transaction:
            conn.execute("BEGIN")
        conn.execute("SAVEPOINT settings_upsert")
        try:
            conn.execute("DELETE FROM settings WHERE " + " AND ".join(clauses), params)
            _insert(conn, mutation.table, row)
        except sqlite3.IntegrityError as exc:
            conn.execute("ROLLBACK TO settings_upsert")
            conn.execute("RELEASE settings_upsert")
            if "UNIQUE constraint failed" not in str(exc):
                raise
            # The row's id is still held at another address here. An address
            # move replicates as insert-new + tombstone-old in ONE transaction
            # and materialize() applies the tombstone first, so reaching this
            # means the old address did not lose: a local row there won
            # last-writer-wins. Quarantine the arriving row rather than abort
            # the batch, which would replay forever (auto-pmw2v).
            raise SecondaryIdentityConflict(
                f"settings row at {mutation.address!r} reuses id {row.get('id')!r} "
                f"held at another local address: {exc}"
            ) from exc
        except BaseException:
            conn.execute("ROLLBACK TO settings_upsert")
            conn.execute("RELEASE settings_upsert")
            raise
        conn.execute("RELEASE settings_upsert")
        return

    where, params = _where(key_columns, row)
    existing = conn.execute(
        f'SELECT * FROM "{mutation.table}" WHERE {where}', params
    ).fetchone()
    if existing is None:
        _validate_immutable_row(mutation.table, row)
        try:
            _insert(conn, mutation.table, row)
        except sqlite3.IntegrityError as exc:
            if "FOREIGN KEY constraint failed" in str(exc):
                raise ForeignKeyOrphanError(
                    f"{mutation.table} row at {mutation.address!r} references a "
                    f"parent absent from the transfer: {exc}"
                ) from exc
            if "UNIQUE constraint failed" in str(exc):
                # The arriving row is distinct under the REPLICATION key but
                # collides with a local row on some OTHER unique column. That
                # is unmergeable here -- this layer cannot know which of the
                # two identities is the real one -- but it must not be fatal.
                # Aborting the batch means nothing applies, the watermark
                # never advances, and the identical batch replays forever: a
                # single junk row blocked 2.8M rows of real content for a day
                # (entities.canonical_name, 2026-09-08). Quarantine it and let
                # the rest of the batch through, exactly as a foreign-key
                # orphan is handled.
                raise SecondaryIdentityConflict(
                    f"{mutation.table} row at {mutation.address!r} collides "
                    f"with a local row on a unique column: {exc}"
                ) from exc
            raise MaterializationError(
                f"{mutation.table} row at {mutation.address!r} could not be "
                f"applied: {exc}"
            ) from exc
        return
    if policy.kind in {PolicyKind.IMMUTABLE, PolicyKind.IMMUTABLE_PRUNABLE}:
        _merge_immutable_row(conn, mutation.table, where, params, row, existing)
        return
    assignments = ",".join(f'"{column}"=?' for column in sorted(row))
    values = [row[column] for column in sorted(row)]
    conn.execute(
        f'UPDATE "{mutation.table}" SET {assignments} WHERE {where}',
        values + params,
    )


def _validate_immutable_row(table: str, row: dict[str, object]) -> None:
    if table != "vault_content_bodies":
        return
    body = row.get("body")
    digest = row.get("ciphertext_hash")
    size = row.get("size_bytes")
    if not isinstance(body, bytes) or not isinstance(digest, str):
        raise MaterializationError("vault ciphertext body has invalid storage types")
    if not isinstance(size, int) or isinstance(size, bool):
        raise MaterializationError("vault ciphertext size has invalid storage type")
    if len(body) != size or hashlib.sha256(body).hexdigest() != digest:
        raise MaterializationError("vault ciphertext body does not match its hash/size")


def _merge_immutable_row(
    conn: sqlite3.Connection,
    table: str,
    where: str,
    params: list[object],
    incoming: dict[str, object],
    existing_raw: sqlite3.Row | tuple[object, ...],
) -> None:
    """Insert-once semantics, with one explicitly local nullable body."""

    columns = [str(item[1]) for item in conn.execute(f'PRAGMA table_info("{table}")')]
    existing = dict(zip(columns, existing_raw, strict=True))
    if set(existing) != set(incoming):
        raise MaterializationError(f"immutable {table} row has incomplete columns")
    _validate_immutable_row(table, incoming)
    if existing == incoming:
        return
    policy = TABLE_POLICIES[table]
    if policy.kind is PolicyKind.IMMUTABLE_PRUNABLE:
        non_wire = set(existing) - {"wire"}
        if all(existing[column] == incoming[column] for column in non_wire):
            old_wire = existing["wire"]
            new_wire = incoming["wire"]
            if old_wire is None and new_wire is not None:
                conn.execute(f'UPDATE "{table}" SET wire=? WHERE {where}', [new_wire] + params)
                return
            if old_wire is not None and new_wire is None:
                # A remote/local prune cannot erase a body this peer holds.
                return
    raise MaterializationError(
        f"immutable {table} row conflicts at its logical address"
    )


def _finish_vault_materialization(conn: sqlite3.Connection) -> None:
    missing = conn.execute(
        "SELECT object_id,revision_id FROM vault_content_objects o "
        "WHERE NOT EXISTS (SELECT 1 FROM vault_content_bodies b "
        "WHERE b.ciphertext_hash=o.ciphertext_hash) LIMIT 1"
    ).fetchone()
    if missing is not None:
        raise MaterializationError(
            "vault content object references a missing ciphertext body"
        )
    conn.execute("DELETE FROM vault_state_object_counts")
    conn.execute(
        "INSERT INTO vault_state_object_counts(storage_state_id,object_count) "
        "SELECT storage_state_id,COUNT(*) FROM vault_content_objects "
        "GROUP BY storage_state_id"
    )


def _insert(conn: sqlite3.Connection, table: str, row: dict[str, object]) -> None:
    columns = sorted(row)
    names = ",".join(f'"{column}"' for column in columns)
    placeholders = ",".join("?" for _ in columns)
    conn.execute(
        f'INSERT INTO "{table}"({names}) VALUES({placeholders})',
        [row[column] for column in columns],
    )


LEDGER_EVENT_SET_ID = "autonomy.org.ledger-event"
FLEET_ROSTER_SET_ID = "autonomy.fleet.roster"
_CONNECTION_SETS = ("autonomy.fleet.connection-cert", "autonomy.fleet.ended-connection")
PERSONAL_IDENTITY_SET_ID = "autonomy.identity.personal"


def store_genesis_id(conn: sqlite3.Connection) -> str | None:
    """The organization genesis id this store knows, or None.

    Founder and member stores alike hold it as an ``autonomy.org.ledger-event``
    settings row whose wire is the genesis event and whose key is that
    event's id: events are Settings rows, the only place a ledger stores them.
    """
    try:
        rows = conn.execute(
            'SELECT "key",payload FROM settings WHERE set_id=?',
            (LEDGER_EVENT_SET_ID,),
        ).fetchall()
    except sqlite3.Error:
        return None
    for key, payload in rows:
        if _payload_is_genesis(payload):
            return str(key)
    return None


def genesis_from_mutations(mutations: Iterable[Mutation]) -> str | None:
    for mutation in mutations:
        if mutation.tombstone or not mutation.address:
            continue
        if mutation.address[0] != LEDGER_EVENT_SET_ID:
            continue
        values = dict(mutation.values)
        if _payload_is_genesis(values.get("payload")):
            return str(mutation.address[2])
    return None


def _payload_is_genesis(payload: object) -> bool:
    try:
        if isinstance(payload, str):
            payload = json.loads(payload)
        wire = payload.get("wire") if isinstance(payload, dict) else None
        if isinstance(wire, str):
            wire = json.loads(wire)
        return isinstance(wire, dict) and isinstance(wire.get("payload"), dict) \
            and wire["payload"].get("type") == "genesis"
    except (ValueError, AttributeError, TypeError):
        return False


def _wire_is_private_charter(payload: object) -> bool:
    """Whether a ledger-event row's payload carries a private group charter."""
    from tools.network.storagekit.groups import private_charter_payload

    try:
        if isinstance(payload, str):
            payload = json.loads(payload)
        wire = payload.get("wire") if isinstance(payload, dict) else None
        event = json.loads(wire) if isinstance(wire, str) else None
    except (ValueError, TypeError):
        return False
    return isinstance(event, dict) and private_charter_payload(event.get("payload"))


#: Quarantine reasons the boundary files a signed settings row under.
#: ``settings_signature_invalid`` and ``settings_signer_stale`` are
#: judgements on signed bytes and the slot they target: never written,
#: never forwarded, never retried. ``settings_signature_pending`` (no
#: genesis here yet) and every ``settings_signer_*`` verdict (the fold
#: does not yet, or no longer, authorize the key) are parked WITH their
#: frame and re-judged by the drain each round: a claim or delegation
#: that arrives later can turn a refusal into a landing, and a store
#: whose fold lags must not diverge permanently from one that is current.
SIGNATURE_FINAL_REASONS = ("settings_signature_invalid", "settings_signer_stale")
SIGNER_PENDING_PREFIX = "settings_signer_"
UNSIGNED_REASON = "settings_unsigned"
#: A tombstone that came with an unsigned row refused here (UNSIGNED_REASON)
#: and would delete the signed row that one was to replace: what is refused
#: changes nothing, so the signed row stays, the deletion is not entered in the
#: catalog and never forwarded. Final: the writer's next signed statement is
#: newer and takes the slot. LIMIT: a row written unsigned twice before anybody
#: pulled leaves only the deletion in the first transaction (a row overwritten
#: later is not served), and a store taken page by page may bring the deletion
#: and the row on different pages. Nothing tells such a deletion from a rightful
#: one; the writer carries both cases (settings_ops._keep_signed).
UNSIGNED_REPLACEMENT_REASON = "settings_unsigned_replacement"
#: A tombstone that would delete a row its schema declares permanent
#: (``@append_only_log(permanent=True)``: the fleet rosters). Final: the row
#: stays, and the tombstone is never applied or retried.
PERMANENT_ROW_REASON = "settings_permanent_row"
#: An arriving override or exclusion of a row whose set declares a strict
#: append-only log: it would replace or hide a log row. The writer refuses
#: these locally; an unsigned sealed pool row has no signature to judge, so
#: ingest refuses them too (graph://912cc9da-fb3 §2a). Final.
STRICT_LAYER_REASON = "settings_strict_append_only_layer"
#: An arriving personal identity row names a root other than the held one.
PERSONAL_ROOT_CHANGED_REASON = "personal_root_changed"
#: An arriving ledger-event row whose wire is a private group charter: a
#: private group's log never enters the replicated ledger (design
#: graph://912cc9da-fb3 §2a). Final: never stored, so never forwarded.
PRIVATE_GROUP_CHARTER_REASON = "ledger_private_group_charter"
#: THIS code could not rebuild the envelope (EnvelopeFormatError): a
#: receiver whose encoder is behind the writer's, not a bad signature.
#: Drainable: a code update turns it into a landing. Live 2026-09-29
#: 18:59-19:06Z: SJC-2, still on the pre-float encoder, parked 14,362
#: valid rows Home had signed with float payloads under the FINAL reason
#: and could never take them back.
ENVELOPE_UNREADABLE_REASON = "settings_envelope_unreadable"
#: A tombstone for a row whose set declares a deletion lock
#: (``append_only_log(deletion_lock=)``: the private-group pool) that no
#: admitted deletion record verifies against the row this store holds, or for
#: such a row this store does not hold. A writer stores the record and removes
#: the row in ONE transaction, so an authorized removal always arrives with
#: its record; when the row is not here yet, the record is stored and refuses
#: the row on arrival (ROW_DELETED_REASON). Final: never a catalog winner, so
#: it can block no row it could not delete (graph://912cc9da-fb3 §2(h)).
DELETION_UNVERIFIED_REASON = "settings_deletion_unverified"
#: An arriving row of a deletion-locked set for which a deletion record held
#: here verifies against the arriving row's own lock: the row was deleted, and
#: a later copy is refused forever (TLA+ PrivateSlotSync NoResurrection).
ROW_DELETED_REASON = "settings_row_deleted"
#: An arriving row of a ``@signer("sealed")`` set whose payload or key its
#: schema refuses (a pool row without its deletion lock, a deletion record
#: under another record's key). Final.
SEALED_ROW_INVALID_REASON = "settings_sealed_row_invalid"

#: Refuse an UNSIGNED settings row arriving for a founded organization
#: store (settings_unsigned). On since the one-time signing pass (S4)
#: migrated every store on the fleet (2026-09-29: Home and SJC-2 read zero
#: unsigned rows outside the ledger-event set and the two member-profile
#: rows no delegate may sign); before that it was off, or a founded store
#: would have refused the whole pre-migration population. Ledger event
#: rows are exempt always: they are self-signed in their wire and are what
#: the fold is built from. So are rows of a ``@signer("sealed")`` set (the
#: private-group envelope pool), authenticated inside their ciphertext.
REQUIRE_SIGNED_ORG_ROWS = True


def store_is_organization(conn: sqlite3.Connection) -> bool:
    """Whether *conn*'s store is an ORGANIZATION store: the only kind whose
    settings rows are signed (design of record graph://21a0da9e-1c2, "What
    is signed": personal crosses only the operator's own fleet and the
    machine store crosses nothing, so neither is). The rule the write side
    uses (settings_ops.prepare_signer: ``org in LOCAL_STORE_KEYS`` writes
    unsigned), applied to the store's own name. A genesis in the store is
    NOT the test: the personal store carries the persona's own ledger-event
    rows and so has one — judging by it refused every unsigned personal row
    in both directions from 2026-09-29 19:39Z (auto-qrmlg.6 S4's flag) until
    01:14Z the next day, cursors advancing, nothing reporting it."""
    from tools.data_paths import LOCAL_STORE_KEYS

    for _seq, name, path in conn.execute("PRAGMA database_list"):
        if name == "main":
            return Path(str(path)).stem not in LOCAL_STORE_KEYS if path else False
    return False   # pragma: no cover


def _store_stem(conn: sqlite3.Connection) -> str | None:
    for _seq, name, path in conn.execute("PRAGMA database_list"):
        if name == "main":
            return Path(str(path)).stem if path else None
    return None   # pragma: no cover


def _persona_signature_required(
    conn: sqlite3.Connection, row: dict[str, object], organization_store: bool,
    personal_store: bool,
) -> bool:
    """Whether *row* needs its member's persona signature to enter this
    store (auto-r2lpw.15): the predicate the write API applies, here at
    ingest. Only organization stores and the personal store are asked; the
    machine store crosses nothing."""
    if not (organization_store or personal_store) or row.get("set_id") == LEDGER_EVENT_SET_ID:
        return False
    from tools.network.settingskit.authority import persona_signature_required

    return persona_signature_required(
        conn, organization_store=organization_store, set_id=str(row["set_id"]),
        schema_revision=int(row["schema_revision"]), key=str(row["key"]),
        row_id=None if row.get("id") is None else str(row["id"]),
        stored_payload=_stored_payload(row),
    )


def _held_organization_rows(conn: sqlite3.Connection, mutations, table: str,
                            organization_store: bool) -> dict:
    """``{address: held payload or None}`` for each write in *mutations* to
    an organization secret or secured-layer generation set, read from this
    store as the batch found it (auto-r2lpw.11)."""
    if table != "settings" or not organization_store:
        return {}
    from tools.network.settingskit.authority import held_payload, organization_secret_kind

    held = {}
    for m in mutations:
        if m.tombstone:
            continue
        row = _row(m)
        if organization_secret_kind(str(row["set_id"]), int(row["schema_revision"])) is not None:
            held[tuple(m.address)] = held_payload(
                conn, set_id=str(row["set_id"]), key=str(row["key"]),
                row_id=None if row.get("id") is None else str(row["id"]))
    return held


def _organization_write_verdict(conn: sqlite3.Connection, row: dict[str, object], fold,
                                held) -> str | None:
    """The write API's organization-secret rule, at ingest: None to write,
    else a signer quarantine reason, re-judged on later drains as the other
    signer refusals are (auto-r2lpw.11)."""
    from tools.network.settingskit.authority import organization_write_refused, store_fold_at

    reason = organization_write_refused(
        fold, set_id=str(row["set_id"]), schema_revision=int(row["schema_revision"]),
        key=str(row["key"]), signer_persona=str(row.get("terminal_persona") or ""),
        incoming=_stored_payload(row), held=held,
        # Built only when the rule needs a fold at a cited frontier (a
        # secured-layer generation). Built eagerly, it re-read and re-verified
        # the whole ledger for every signed row applied (P0 run 5).
        fold_at=lambda heads: store_fold_at(conn)(heads),
    )
    return None if reason is None else SIGNER_PENDING_PREFIX + reason.removeprefix("signer_")


def _stored_payload(row: dict[str, object]):
    """The incoming row's stored payload (a vaulted row's locator), decoded
    from its column; None when it carries none."""
    payload = row.get("payload")
    if isinstance(payload, (bytes, str)):
        return json.loads(payload)
    return payload


def _verify_settings_row(row: dict[str, object], genesis: str | None) -> str | None:
    """Step 1 only: None when the row's envelope verifies against its own
    signing key; otherwise the quarantine reason. Steps 2 to 6 are
    :func:`_judge_settings_row`."""
    if genesis is None:
        return "settings_signature_pending"
    from tools.network.idkit.errors import SignatureError
    from tools.network.settingskit.envelope import (
        EnvelopeFormatError, record_from_row, verify_record,
    )

    try:
        record = record_from_row(row, genesis)
    except (EnvelopeFormatError, ValueError, TypeError, KeyError):
        return ENVELOPE_UNREADABLE_REASON
    try:
        verify_record(record, str(row["signature"]))
    except EnvelopeFormatError:
        return ENVELOPE_UNREADABLE_REASON
    except (SignatureError, ValueError, TypeError, KeyError):
        return "settings_signature_invalid"
    return None


def _held_personal_root(conn: sqlite3.Connection) -> str | None:
    """The personal root this store's identity row names, or None."""
    identity = conn.execute(
        "SELECT payload FROM settings WHERE set_id = ? AND deprecated = 0 "
        "ORDER BY key != 'default', key LIMIT 1",
        (PERSONAL_IDENTITY_SET_ID,),
    ).fetchone()
    return json.loads(identity[0]).get("root_pub") if identity else None


def _verify_identity_row(conn: sqlite3.Connection, row: dict[str, object]) -> str | None:
    """An arriving personal identity row may not name a different root from
    the one this store already holds (R2): every root check here anchors at
    that row, and a root rotation is re-provisioned on each machine, never
    synced. None to write; otherwise the rejection reason."""
    held = _held_personal_root(conn)
    arriving = json.loads(str(row["payload"])).get("root_pub")
    if held and arriving and arriving != held:
        return PERSONAL_ROOT_CHANGED_REASON
    return None


def _verify_roster_row(conn: sqlite3.Connection, row: dict[str, object]) -> str | None:
    """A fleet roster entry carries its own personal-root signature in its
    payload, not the settings envelope. It is verified here, once, as it
    arrives, so a fleet member cannot add a machine the root never signed
    for; readers never verify it again. None when it verifies; otherwise the
    quarantine reason (pending until this store holds the personal root)."""
    from tools.network import fleet_roster

    root_pub = _held_personal_root(conn)
    if not root_pub:
        return "settings_signature_pending"
    try:
        entry = fleet_roster._entry_from_payload(json.loads(str(row["payload"])))
        fleet_roster.verify(entry, anchor_root_pub=root_pub)
    except (fleet_roster.FleetRosterError, ValueError, TypeError, KeyError):
        return "settings_signature_invalid"
    if row.get("key") != entry.entry_id:
        # The log is keyed by content id; a signed entry stored under
        # another entry's key would replace it, a kick among them (N7).
        return "settings_signature_invalid"
    return None


def _verify_connection_row(conn: sqlite3.Connection, row: dict[str, object]) -> str | None:
    """Like a roster entry: the row carries the personal root's own signature,
    checked once, as it arrives (schemas/fleet_connection.py). Which computer a
    key belongs to is not part of it: a key stays with the computer it was
    first recorded for, and that record is written before the key is used."""
    from tools.graph.schemas import fleet_connection

    root_pub = _held_personal_root(conn)
    if not root_pub:
        return "settings_signature_pending"
    try:
        payload = json.loads(str(row["payload"]))
        fleet_connection.check(str(row["set_id"]), row.get("key"), payload, root_pub=root_pub)
        for (held,) in conn.execute("SELECT payload FROM settings WHERE set_id = ? AND key = ?",
                                    (row["set_id"], row["key"])):
            if json.loads(held)["machine_id"] != payload["machine_id"]:
                return "settings_signature_invalid"
    except (ValueError, TypeError, KeyError):
        return "settings_signature_invalid"
    return None


def _judge_settings_row(conn: sqlite3.Connection, row: dict[str, object], fold) -> str | None:
    """Steps 2 to 6 of the boundary (design of record, "Verification, at
    the boundaries") for a row whose signature already verified. *fold* is
    the store's own fold (None: no ledger folds here yet, so every verdict
    is pending). Returns the quarantine reason, or None to write."""
    from tools.network.settingskit.authority import judge_row

    if fold is None:
        return SIGNER_PENDING_PREFIX + "unknown"
    verdict = judge_row(fold, row)
    if not verdict.ok:
        return SIGNER_PENDING_PREFIX + verdict.reason.removeprefix("signer_")
    # The stored terminal persona is the slot the row occupies. It must be
    # the persona the fold resolves the key to: a valid key naming another
    # member's persona would otherwise replace that member's row.
    if str(row.get("terminal_persona") or "") != verdict.persona:
        return SIGNER_PENDING_PREFIX + "persona_mismatch"
    # Step 6: the per-signer freshness floor. The row replaces the same
    # persona's row in this slot (see _upsert); a statement not newer than
    # the one held there is a replay and is refused.
    clauses = ["set_id=?", "schema_revision=?", '"key"=?', "publication_state=?",
               "terminal_persona=?"]
    params: list[object] = [row["set_id"], row["schema_revision"], row["key"],
                            row["publication_state"], row.get("terminal_persona")]
    if row.get("supersedes") is not None or row.get("excludes") is not None:
        clauses.append("id=?")
        params.append(row["id"])
    else:
        clauses.extend(["supersedes IS NULL", "excludes IS NULL"])
    held = conn.execute(
        "SELECT signed_at FROM settings WHERE " + " AND ".join(clauses), params,
    ).fetchone()
    if held is not None and held[0] is not None and row.get("signed_at") is not None \
            and int(row["signed_at"]) <= int(held[0]):
        return "settings_signer_stale"
    return None


def materialize(
    conn: sqlite3.Connection,
    mutations: Iterable[Mutation],
    *,
    blob_store: ContentAddressedBlobStore | None = None,
    manage_transaction: bool = True,
    require_signed: bool | None = None,
) -> MaterializationReport:
    """Apply already-converged winners as one foreign-key-safe transaction.

    *require_signed* (default :data:`REQUIRE_SIGNED_ORG_ROWS`) refuses an
    unsigned settings row for a founded organization store.
    """
    if require_signed is None:
        require_signed = REQUIRE_SIGNED_ORG_ROWS
    organization_store = store_is_organization(conn)
    if require_signed and not organization_store:
        require_signed = False   # personal and machine rows are unsigned by design
    personal_store = _store_stem(conn) == "personal"

    grouped: dict[str, list[Mutation]] = {table: [] for table in _TABLE_ORDER}
    for mutation in mutations:
        if mutation.table not in grouped:
            raise MaterializationError(f"no materializer for {mutation.table}")
        grouped[mutation.table].append(mutation)

    applied = 0
    deleted = 0
    pending: list[str] = []
    skipped: list[tuple[str, tuple]] = []
    rejected: list[tuple[str, tuple, str]] = []
    # The envelope of a signed settings row covers the organization's genesis
    # id. Read it once: from this store's own ledger, from ledger events
    # already replicated into it, or from a genesis event inside this very
    # batch (a joiner's bootstrap carries both in one pass).
    genesis = store_genesis_id(conn) or genesis_from_mutations(grouped["settings"])
    if personal_store and not organization_store:
        # The personal store has no ledger: a persona-signed personal row is
        # addressed to the personal genesis id of the bound persona_personal
        # (auto-r2lpw.16), never to the leftover August ledger's genesis.
        # Read only when a signed row arrives.
        genesis = None
        if any(not m.tombstone and dict(m.values).get("signature") is not None
               for m in grouped["settings"]):
            from tools.network.settingskit.authority import store_fold

            view = store_fold(conn)
            genesis = view.genesis_id if view is not None else None
    transaction = conn if manage_transaction else nullcontext()
    with transaction:
        for table in _TABLE_ORDER:
            table_mutations = grouped[table]
            if table == "note_versions":
                applied += _apply_note_versions(conn, table_mutations)
                deleted += sum(m.tombstone for m in table_mutations)
                continue
            # Tombstones first. An address move (a settings row promoted
            # raw -> curated, say) replicates as an insert at the new address
            # and a tombstone at the old one under ONE row id; applying them
            # in operation order inserts the id while the old row still holds
            # it, and UNIQUE(settings.id) aborts the whole pull, every round
            # (auto-pmw2v). A tombstone moves ahead only when no write in the
            # batch targets its own address, so an address's own operations
            # keep their order and its final state is unchanged.
            written = {tuple(m.address) for m in table_mutations if not m.tombstone}
            # Which writes need their member's persona signature, judged
            # against the store as this batch found it: a replacement
            # arrives as the old row's tombstone and the new row, and the
            # tombstone is applied first (auto-r2lpw.15).
            persona_required = {
                tuple(m.address) for m in table_mutations
                if table == "settings" and not m.tombstone
                and _persona_signature_required(conn, _row(m), organization_store, personal_store)
            }
            # The live row each organization secret or generation would
            # replace, read before the tombstones apply for the same reason
            # (auto-r2lpw.11: a replacement is judged by the held row's
            # audience).
            held_rows = _held_organization_rows(conn, table_mutations, table, organization_store)
            # Among the writes, ledger event rows go first: a signed row that
            # arrives in the same batch as the claim or delegation that
            # authorizes it is judged against a fold that already holds them.
            ordered = sorted(
                table_mutations,
                key=lambda m: (
                    not (m.tombstone and tuple(m.address) not in written),
                    not (table == "settings" and m.address and m.address[0] == LEDGER_EVENT_SET_ID),
                ),
            )
            records = _batch_records(conn, table_mutations, genesis) if table == "settings" else {}
            refused_unsigned = [
                row for row in (_row(m) for m in table_mutations if not m.tombstone)
                if _refused_unsigned(row, require_signed, genesis)
            ] if table == "settings" else []
            for mutation in ordered:
                if mutation.tombstone:
                    if table == "settings" and _tombstones_signed_for_unsigned(
                            conn, mutation, refused_unsigned):
                        rejected.append((
                            mutation.table, tuple(mutation.address), UNSIGNED_REPLACEMENT_REASON,
                        ))
                        continue
                    if table == "settings":
                        verdict = _locked_tombstone_verdict(conn, mutation, genesis, records)
                        if verdict is not None:
                            rejected.append((mutation.table, tuple(mutation.address), verdict))
                            continue
                    if table == "settings" and _tombstones_permanent_row(conn, mutation):
                        rejected.append((
                            mutation.table, tuple(mutation.address),
                            PERMANENT_ROW_REASON,
                        ))
                        continue
                    _delete(conn, mutation)
                    deleted += 1
                    continue
                row = _row(mutation)
                if table == "settings" and row.get("deprecated") and _declared_permanent(row):
                    # A permanent row is never retired: the deprecate the
                    # writer refuses is refused here too (N2).
                    rejected.append((mutation.table, tuple(mutation.address), PERMANENT_ROW_REASON))
                    continue
                if table == "settings" and (row.get("supersedes") or row.get("excludes")) \
                        and _declared_strict(row):
                    rejected.append((mutation.table, tuple(mutation.address), STRICT_LAYER_REASON))
                    continue
                if table == "settings" and row.get("signature") is None and _declared_sealed(row):
                    verdict = _sealed_row_verdict(conn, row, genesis, records)
                    if verdict is not None:
                        rejected.append((mutation.table, tuple(mutation.address), verdict))
                        continue
                if table == "settings" and row.get("set_id") == PERSONAL_IDENTITY_SET_ID:
                    verdict = _verify_identity_row(conn, row)
                    if verdict is not None:
                        rejected.append((mutation.table, tuple(mutation.address), verdict))
                        continue
                if table == "settings" and row.get("set_id") == LEDGER_EVENT_SET_ID \
                        and _wire_is_private_charter(row.get("payload")):
                    rejected.append((
                        mutation.table, tuple(mutation.address), PRIVATE_GROUP_CHARTER_REASON,
                    ))
                    continue
                if table == "settings" and row.get("set_id") == FLEET_ROSTER_SET_ID:
                    verdict = _verify_roster_row(conn, row)
                    if verdict is not None:
                        rejected.append(
                            (mutation.table, tuple(mutation.address), verdict)
                        )
                        continue
                if table == "settings" and row.get("set_id") in _CONNECTION_SETS:
                    verdict = _verify_connection_row(conn, row)
                    if verdict is not None:
                        rejected.append(
                            (mutation.table, tuple(mutation.address), verdict)
                        )
                        continue
                if table == "settings" and row.get("signature") is not None:
                    verdict = _verify_settings_row(row, genesis)
                    if verdict is None:
                        # The fold is read lazily, once per batch, and only
                        # when a signed row needs it; a ledger row applied
                        # earlier in this batch changes the depth and is
                        # folded in (authority.store_fold).
                        from tools.network.settingskit.authority import store_fold

                        fold = store_fold(conn)
                        verdict = _judge_settings_row(conn, row, fold)
                        if verdict is None and tuple(mutation.address) in persona_required:
                            from tools.network.settingskit.authority import persona_signed

                            if not persona_signed(fold, str(row["signing_key"])):
                                verdict = SIGNER_PENDING_PREFIX + "tier_persona_required"
                        if verdict is None and tuple(mutation.address) in held_rows:
                            verdict = _organization_write_verdict(
                                conn, row, fold, held_rows[tuple(mutation.address)])
                    if verdict is not None:
                        rejected.append(
                            (mutation.table, tuple(mutation.address), verdict)
                        )
                        continue
                elif (
                    table == "settings" and _refused_unsigned(row, require_signed, genesis)
                ) or tuple(mutation.address) in persona_required:
                    rejected.append((mutation.table, tuple(mutation.address), UNSIGNED_REASON))
                    continue
                if table == "attachments":
                    if blob_store is None:
                        pending.append(str(row["id"]))
                        continue
                    path = blob_store.materialize(
                        str(row["hash"]), int(row["size_bytes"]),
                        str(row["filename"]),
                    )
                    if path is None:
                        pending.append(str(row["id"]))
                        continue
                    row["file_path"] = str(path)
                try:
                    _upsert(conn, mutation, row)
                except ForeignKeyOrphanError:
                    # A NOT-NULL parent is absent from the whole transfer:
                    # skip the row, record it for the caller to exclude and
                    # to quarantine. A statement-level
                    # constraint abort leaves the transaction usable, so the
                    # rest of the batch still applies.
                    skipped.append((mutation.table, tuple(mutation.address)))
                    continue
                except SecondaryIdentityConflict:
                    # Skippable like an orphan, but recorded through the
                    # REASONED channel so quarantine says what actually
                    # happened. The unreasoned path defaults every skip to
                    # "fk_orphan", which would file this under a cause it does
                    # not have -- the same class of lie as a scan that reports
                    # absence when it could not look.
                    rejected.append((
                        mutation.table, tuple(mutation.address),
                        "secondary_identity_conflict",
                    ))
                    continue
                applied += 1
        _finish_vault_materialization(conn)
    return MaterializationReport(
        applied, deleted, tuple(sorted(pending)), tuple(skipped),
        tuple(rejected),
    )
