"""Reading and writing the private-group envelope pool.

The only I/O over ``autonomy.org.private-envelope`` (graph://912cc9da-fb3
§2a): :func:`append` writes one sealed row under a fresh random key through
the ordinary Settings write path, which leaves the row unsigned for this
sealed-tier set; :func:`rows` reads every row back as ``(key, sealed
bytes)`` for :class:`~tools.network.storagekit.private_envelope.PoolReader`.

Rows are appended, never rewritten. Deleting one is designed, not built: a
tombstone signed with the row's per-row deletion key, accepted by any
replica against the lock the row stores (``del``), described in
``tools.graph.schemas.org_private_envelope`` and proved in Tamarin model 16.
"""

from __future__ import annotations

import base64
import json
import secrets
import sqlite3

from tools.graph.schemas.org_private_envelope import (
    PRIVATE_ENVELOPE_REVISION,
    PRIVATE_ENVELOPE_SET_ID,
)


def new_key() -> str:
    """32 random bytes, hex: a row key that names nothing."""
    return secrets.token_hex(32)


def append(org: str, sealed: bytes) -> str:
    """Append one sealed row to *org*'s pool; returns its key."""
    from tools.graph import settings_ops

    key = new_key()
    settings_ops.add_setting(
        PRIVATE_ENVELOPE_SET_ID, PRIVATE_ENVELOPE_REVISION, key,
        {"ct": base64.b64encode(bytes(sealed)).decode("ascii")}, org=org,
    )
    return key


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
