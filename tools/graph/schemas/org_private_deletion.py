"""``autonomy.org.private-deletion#1`` — deletion records of the private-group pool.

A row of ``autonomy.org.private-envelope`` is deleted only by one of these
records (graph://912cc9da-fb3 §2(h); registry ``group.delete_row``). A
record names the pool row by its key and carries an Ed25519 signature by the
row's per-row deletion key over "autonomy/private-delete/v1" || G || s, with
G the organization's genesis id and s the row key. Every machine, member or
not, deletes the row only if the signature verifies under the lock the row
stores (``del``): only a holder of the roster key of the row's epoch can
sign one.

The record is the tombstone that replicates. It outlives its row so that a
copy of the row arriving later, from a machine that was offline or from
whoever re-injects it, is refused (``tools.network.fleet_sync.materialize``)
— the same reason the fleet roster keeps its signed KICK entries.

- The key is sha256 over the row key and the signature (raw bytes), so a
  record that verifies nothing cannot occupy the key of one that does, and
  the same record written on two machines converges to one row.
- The row is UNSIGNED (``@signer("sealed")``): the deletion lock is its
  authentication, and any replica can check it without knowing the group.
- A record is never removed by a generic route (``permanent``).

A non-member learns which pool rows are deleted and when (decision D4).
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from .registry import (
    SchemaValidationError,
    SettingSchema,
    append_only_log,
    home,
    publication_band,
    signer,
)

PRIVATE_DELETION_SET_ID = "autonomy.org.private-deletion"
PRIVATE_DELETION_REVISION = 1

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_HEX128 = re.compile(r"^[0-9a-f]{128}$")

SYNOPSIS = {
    "summary": (
        "Deletion records of the private-group envelope pool: each names one "
        "pool row and carries the signature, by that row's deletion key, that "
        "every replica verifies against the row's stored lock before it "
        "deletes the row, and keeps refusing a later copy of it."
    ),
    "nouns": [
        "private group", "deletion record", "pool row tombstone", "deletion lock",
    ],
    "related_set_ids": ["autonomy.org.private-envelope#2"],
}


def record_key(row: str, sig: str) -> str:
    """The record's key: sha256 over the row key and the signature."""
    return hashlib.sha256(bytes.fromhex(row) + bytes.fromhex(sig)).hexdigest()


@home("organization")
@publication_band(max="raw")
@append_only_log(key="private_deletion_sha256", strict=True, permanent=True)
@signer("sealed")
class OrgPrivateDeletionV1(SettingSchema):
    """One signed deletion of one pool row."""

    set_id = PRIVATE_DELETION_SET_ID
    schema_revision = PRIVATE_DELETION_REVISION

    _field_metadata: dict[str, dict] = {
        "row": {
            "type": "string",
            "required": True,
            "max_length": 64,
            "description": "The deleted pool row's key (32 bytes, lowercase hex)",
        },
        "sig": {
            "type": "string",
            "required": True,
            "max_length": 128,
            "description": (
                "Ed25519 signature by the row's deletion key over "
                "'autonomy/private-delete/v1' || genesis id || row key (hex)"
            ),
        },
    }

    @classmethod
    def validate(cls, payload: Any) -> None:
        if not isinstance(payload, dict) or set(payload) != {"row", "sig"}:
            raise SchemaValidationError(f"{cls.__name__}: payload is exactly {{'row', 'sig'}}")
        if not isinstance(payload["row"], str) or not _HEX64.match(payload["row"]):
            raise SchemaValidationError(f"{cls.__name__}: 'row' is a pool row key")
        if not isinstance(payload["sig"], str) or not _HEX128.match(payload["sig"]):
            raise SchemaValidationError(f"{cls.__name__}: 'sig' is 64 bytes of hex")

    @classmethod
    def validate_keyed(cls, key: str, payload: Any) -> None:
        """The key is the record's own digest: a record that verifies nothing
        cannot occupy the key of one that does."""
        cls.validate(payload)
        if key != record_key(payload["row"], payload["sig"]):
            raise SchemaValidationError(
                f"{cls.__name__}: the key is sha256(row || sig) of its own payload")

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        if not _HEX64.match(key or ""):
            raise SchemaValidationError(
                f"{cls.__name__}: keys are sha256(row || sig) in lowercase hex, got {key!r}"
            )
