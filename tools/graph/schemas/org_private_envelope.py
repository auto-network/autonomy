"""``autonomy.org.private-envelope#2`` — the private-group envelope pool.

One org-homed, append-only set that carries every private
group's record — roster grants, epoch bridges, log events, key control,
class generations and content — as opaque rows (design of record
graph://912cc9da-fb3 §2a). Every replica of the organization stores and
forwards every row; only a group's managers and members open its rows
(``tools.network.storagekit.private_envelope``).

Every row looks the same from outside, which is the whole point:

- the key is 32 random bytes in hex, naming nothing;
- the payload is ``{"ct": base64, "del": hex}``: the sealed bytes, exactly
  one of four bucket sizes (512 B, 2 KiB, 8 KiB, 32 KiB), and the row's
  deletion lock;
- the row is UNSIGNED (``@signer("sealed")``): ``signing_key``,
  ``signature``, ``witness`` and ``terminal_persona`` stay NULL, because a
  settings signature would name the row's author to every replica. The
  authentication is inside the envelope — a signed ledger event, a signed
  key-control record, a signed epoch statement — exactly as for
  ``autonomy.org.ledger-event``.

A non-member learns the pool's row count, sizes and timestamps (decision
D4). Rows are never deprecated, overridden, excluded or replaced.

Deletion (operator's mechanism, 2026-11-03; graph://912cc9da-fb3 §2(h)).
``del`` = pk_s, the Ed25519 public key of seed_s = HKDF(D_e, salt=row key,
info="row"), where D_e = HKDF(R_e, salt="", info="autonomy/private-delete/v1")
is the deletion root of the row's roster epoch
(``tools.network.storagekit.private_pool.deletion_lock``). A holder of R_e
signs a deletion record of ``autonomy.org.private-deletion`` over
"autonomy/private-delete/v1" || genesis id || key; every replica, member or
not, deletes the row only if the signature verifies under its stored lock,
and refuses a later copy of a row it holds a verifying record for. That is
the only deletion (``append_only_log(deletion_lock=...)``): no generic route
removes a row, at the writer or at ingest. The lock links no two rows (D4
holds); the records' timing does. Registry: ``private_delete_root``,
``pool_row_deletion_seed``, ``pool_row_deletion_signing_key`` and
``group.delete_row`` in tools/network/keyreg/registry.yaml; proof: Tamarin
model 16 (tools/network/storagekit/tamarin/VaultPrivateRowDeletion.spthy).

Revision 1 rows (no lock) are neither read nor accepted.
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any

from tools.network.storagekit.private_envelope import BUCKETS

from .org_private_deletion import PRIVATE_DELETION_SET_ID
from .registry import (
    SchemaValidationError,
    SettingSchema,
    append_only_log,
    home,
    publication_band,
    signer,
)

PRIVATE_ENVELOPE_SET_ID = "autonomy.org.private-envelope"
PRIVATE_ENVELOPE_REVISION = 2
#: The key strategy: 32 random bytes, lowercase hex.
RANDOM_KEY = "random_32_hex"

_KEY_RE = re.compile(r"^[0-9a-f]{64}$")
_LOCK_RE = _KEY_RE
_CT_LENGTHS = frozenset(len(base64.b64encode(bytes(b))) for b in BUCKETS)

SYNOPSIS = {
    "summary": (
        "The private-group envelope pool: opaque, unsigned rows of padded "
        "ciphertext that every organization replica stores and forwards and "
        "only a private group's managers and members can open, each deleted "
        "only by a record that verifies against its own deletion lock."
    ),
    "nouns": [
        "private group", "envelope pool", "sealed envelope", "roster epoch",
        "roster grant", "opaque row",
    ],
    "related_set_ids": ["autonomy.org.ledger-event#1", "autonomy.org.private-deletion#1"],
}


@home("organization")
@publication_band(max="raw")
@append_only_log(key=RANDOM_KEY, strict=True, deletion_lock=PRIVATE_DELETION_SET_ID)
@signer("sealed")
class OrgPrivateEnvelopeV2(SettingSchema):
    """One sealed envelope of the pool."""

    set_id = PRIVATE_ENVELOPE_SET_ID
    schema_revision = PRIVATE_ENVELOPE_REVISION

    _field_metadata: dict[str, dict] = {
        "ct": {
            "type": "string",
            "required": True,
            "max_length": max(_CT_LENGTHS),
            "description": (
                "base64 of the sealed row (enc || ciphertext), exactly one of "
                "the four bucket sizes"
            ),
        },
        "del": {
            "type": "string",
            "required": True,
            "max_length": 64,
            "description": (
                "the row's deletion lock: the Ed25519 public key (hex) a "
                "deletion record's signature must verify under"
            ),
        },
    }

    @classmethod
    def validate(cls, payload: Any) -> None:
        if not isinstance(payload, dict) or set(payload) != {"ct", "del"}:
            raise SchemaValidationError(
                f"{cls.__name__}: payload is exactly {{'ct': base64, 'del': hex}}")
        lock = payload["del"]
        if not isinstance(lock, str) or not _LOCK_RE.match(lock):
            raise SchemaValidationError(
                f"{cls.__name__}: 'del' is the row's 32-byte deletion lock in lowercase hex")
        ct = payload["ct"]
        if not isinstance(ct, str) or len(ct) not in _CT_LENGTHS:
            raise SchemaValidationError(
                f"{cls.__name__}: 'ct' must be base64 of one of {list(BUCKETS)} bytes"
            )
        try:
            raw = base64.b64decode(ct, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise SchemaValidationError(f"{cls.__name__}: 'ct' is not base64") from exc
        if len(raw) not in BUCKETS:
            raise SchemaValidationError(
                f"{cls.__name__}: 'ct' must be base64 of one of {list(BUCKETS)} bytes"
            )

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        if not _KEY_RE.match(key or ""):
            raise SchemaValidationError(
                f"{cls.__name__}: keys are 32 random bytes in lowercase hex, got {key!r}"
            )
