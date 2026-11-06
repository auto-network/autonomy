"""Reading, writing and deleting the private-group envelope pool.

The only I/O over ``autonomy.org.private-envelope`` (graph://912cc9da-fb3
§2a): :func:`append` writes one sealed row under a fresh random key through
the ordinary Settings write path, which leaves the row unsigned for this
sealed-tier set; :func:`rows` reads every row back as ``(key, sealed
bytes)`` for :class:`~tools.network.storagekit.private_envelope.PoolReader`.

Every row carries a deletion lock (§2(h)): :func:`deletion_lock` derives it
from the roster key R_e of the row's epoch and the row's key, and
:func:`delete_row` deletes a row by writing an
``autonomy.org.private-deletion`` record signed with the row's deletion key,
then removing the row. Any replica, member or not, applies a deletion only
when the record verifies against the lock it stores (:func:`verifies`,
:func:`verified_deletion`; ``tools.network.fleet_sync.materialize``).
"""

from __future__ import annotations

import base64
import json
import secrets
import sqlite3

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from tools.graph.schemas.org_private_deletion import (
    PRIVATE_DELETION_REVISION,
    PRIVATE_DELETION_SET_ID,
    record_key,
)
from tools.graph.schemas.org_private_envelope import (
    PRIVATE_ENVELOPE_REVISION,
    PRIVATE_ENVELOPE_SET_ID,
)
from tools.network.idkit import KeyPair
from tools.network.idkit import verify_signature

#: D_e = HKDF(R_e, salt="", info=DELETE_PURPOSE): an epoch's deletion root
#: (registry ``private_delete_root``), and the domain of every record's
#: signed message.
DELETE_PURPOSE = "autonomy/private-delete/v1"


def new_key() -> str:
    """32 random bytes, hex: a row key that names nothing."""
    return secrets.token_hex(32)


def _hkdf(ikm: bytes, *, salt: bytes, info: bytes) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(ikm)


def _deletion_key(roster_key: bytes, key: str) -> KeyPair:
    """The row's deletion keypair (registry ``pool_row_deletion_signing_key``):
    seed_s = HKDF(D_e, salt=s, info="row"), D_e = HKDF(R_e, salt="",
    info=DELETE_PURPOSE). Derived when needed and never stored."""
    if not isinstance(roster_key, (bytes, bytearray)) or len(roster_key) != 32:
        raise ValueError("a deletion lock needs the epoch's 32-byte roster key")
    root = _hkdf(bytes(roster_key), salt=b"", info=DELETE_PURPOSE.encode("ascii"))
    seed = _hkdf(root, salt=bytes.fromhex(key), info=b"row")
    return KeyPair.from_private_hex(seed.hex())


def deletion_lock(roster_key: bytes, key: str) -> str:
    """The lock a row of key *key* under the epoch of *roster_key* stores."""
    return _deletion_key(roster_key, key).public_hex


def deletion_message(genesis_id: str, key: str) -> bytes:
    """What a deletion record signs: DELETE_PURPOSE || G || s (raw bytes)."""
    return DELETE_PURPOSE.encode("ascii") + bytes.fromhex(genesis_id) + bytes.fromhex(key)


def sign_deletion(roster_key: bytes, genesis_id: str, key: str) -> dict:
    """The deletion record's payload for row *key*: ``{row, sig}``."""
    sig = _deletion_key(roster_key, key).sign_hex(deletion_message(genesis_id, key))
    return {"row": key, "sig": sig}


def verifies(lock: str, genesis_id: str | None, key: str, sig: str) -> bool:
    """Whether *sig* deletes the row of *key* that stores *lock*."""
    if not genesis_id:
        return False
    try:
        verify_signature(lock, sig, deletion_message(genesis_id, key))
    except Exception:  # noqa: BLE001 - any malformed or failing signature deletes nothing
        return False
    return True


def stored_records(conn: sqlite3.Connection, key: str) -> list[str]:
    """The signatures of every deletion record this store holds for *key*."""
    out = []
    for (payload,) in conn.execute(
        "SELECT payload FROM settings WHERE set_id = ? AND schema_revision = ? "
        "AND json_extract(payload, '$.row') = ?",
        (PRIVATE_DELETION_SET_ID, PRIVATE_DELETION_REVISION, key),
    ):
        sig = (json.loads(payload) or {}).get("sig")
        if isinstance(sig, str):
            out.append(sig)
    return out


def verified_deletion(conn: sqlite3.Connection, key: str, lock: str,
                      genesis_id: str | None, *, extra: tuple = ()) -> bool:
    """Whether a deletion record held here (or in *extra*, signatures that
    arrive with it) verifies against *lock* for row *key*."""
    return any(verifies(lock, genesis_id, key, sig)
               for sig in (*stored_records(conn, key), *extra))


def append(org: str, sealed: bytes, *, roster_key: bytes) -> str:
    """Append one sealed row, locked from *roster_key* (the R_e it is sealed
    under, or of the epoch it belongs to), to *org*'s pool; returns its key."""
    from tools.graph import settings_ops

    key = new_key()
    settings_ops.add_setting(
        PRIVATE_ENVELOPE_SET_ID, PRIVATE_ENVELOPE_REVISION, key,
        {"ct": base64.b64encode(bytes(sealed)).decode("ascii"),
         "del": deletion_lock(roster_key, key)},
        org=org,
    )
    return key


def delete_row(org: str, key: str, *, roster_key: bytes, genesis_id: str) -> str:
    """Delete pool row *key* (registry ``group.delete_row``): write its
    signed deletion record, then remove the row. The record is written
    first, in its own transaction, so every replica receives it before the
    row's removal from the same origin. Returns the record's key."""
    from tools.graph import settings_ops

    record = sign_deletion(roster_key, genesis_id, key)
    rkey = record_key(record["row"], record["sig"])
    if record["sig"] not in _held_signatures(org, key):
        # Ed25519 is deterministic: a repeated deletion signs the same record.
        settings_ops.add_setting(
            PRIVATE_DELETION_SET_ID, PRIVATE_DELETION_REVISION, rkey, record, org=org,
        )
    settings_ops.delete_locked_row(PRIVATE_ENVELOPE_SET_ID, key, org=org, genesis_id=genesis_id)
    return rkey


def _held_signatures(org: str, key: str) -> list[str]:
    from tools.graph import settings_ops

    db = settings_ops._open(org, for_read=True)
    try:
        return stored_records(db.conn, key)
    finally:
        db.close()


def rows(conn: sqlite3.Connection) -> list:
    """Every pool row in *conn*'s store, in arrival order."""
    out = []
    for key, payload in conn.execute(
        "SELECT key, payload FROM settings WHERE set_id = ? AND schema_revision = ? "
        "ORDER BY rowid",
        (PRIVATE_ENVELOPE_SET_ID, PRIVATE_ENVELOPE_REVISION),
    ):
        out.append((str(key), base64.b64decode(json.loads(payload)["ct"])))
    return out
