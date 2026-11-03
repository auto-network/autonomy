"""``autonomy.org.private-envelope#1`` — the private-group envelope pool.

One org-homed, append-only set that carries every private
group's record — roster grants, epoch bridges, log events, key control,
class generations and content — as opaque rows (design of record
graph://912cc9da-fb3 §2a). Every replica of the organization stores and
forwards every row; only a group's managers and members open its rows
(``tools.network.storagekit.private_envelope``).

Every row looks the same from outside, which is the whole point:

- the key is 32 random bytes in hex, naming nothing;
- the payload is ``{"ct": base64}``, the sealed bytes exactly one of four
  bucket sizes (512 B, 2 KiB, 8 KiB, 32 KiB), capped at 32 KiB;
- the row is UNSIGNED (``@signer("sealed")``): ``signing_key``,
  ``signature``, ``witness`` and ``terminal_persona`` stay NULL, because a
  settings signature would name the row's author to every replica. The
  authentication is inside the envelope — a signed ledger event, a signed
  key-control record, a signed epoch statement — exactly as for
  ``autonomy.org.ledger-event``.

A non-member learns the pool's row count, sizes and timestamps (decision
D4). Rows are never deprecated, overridden or excluded.

Deletion (designed, operator's mechanism 2026-11-03; not implemented — the
``permanent=True`` flag below stays until the code lands). A row carries a
deletion lock beside its ciphertext: ``del`` = pk_s, the Ed25519 public key
of seed_s = HKDF(D_e, salt=row key, info="row"), where D_e =
HKDF(R_e, info="autonomy/private-delete/v1") is the deletion root of the
row's roster epoch. A holder of R_e signs a tombstone {key, sig} over
"autonomy/private-delete/v1" || genesis id || key; every replica, member or
not, deletes the row only if the signature verifies under its stored lock,
then records and forwards the tombstone. A row and its group.content entry
are deleted together; deleting a private group is deleting every row of
it. The lock links no two rows (D4 holds); the tombstones' timing does.
Registry: ``private_delete_root`` and ``pool_row_deletion_signing_key`` in
tools/network/keyreg/registry.yaml; proof: Tamarin model 16
(tools/network/storagekit/tamarin/VaultPrivateRowDeletion.spthy).
"""

from __future__ import annotations

import base64
import binascii
import re
from typing import Any

from tools.network.storagekit.private_envelope import BUCKETS

from .registry import (
    SchemaValidationError,
    SettingSchema,
    append_only_log,
    home,
    publication_band,
    signer,
)

PRIVATE_ENVELOPE_SET_ID = "autonomy.org.private-envelope"
PRIVATE_ENVELOPE_REVISION = 1
#: The key strategy: 32 random bytes, lowercase hex.
RANDOM_KEY = "random_32_hex"

_KEY_RE = re.compile(r"^[0-9a-f]{64}$")
_CT_LENGTHS = frozenset(len(base64.b64encode(bytes(b))) for b in BUCKETS)

SYNOPSIS = {
    "summary": (
        "The private-group envelope pool: opaque, unsigned, permanent rows "
        "of padded ciphertext that every organization replica stores and "
        "forwards and only a private group's managers and members can open."
    ),
    "nouns": [
        "private group", "envelope pool", "sealed envelope", "roster epoch",
        "roster grant", "opaque row",
    ],
    "related_set_ids": ["autonomy.org.ledger-event#1"],
}


@home("organization")
@publication_band(max="raw")
@append_only_log(key=RANDOM_KEY, strict=True, permanent=True)
@signer("sealed")
class OrgPrivateEnvelopeV1(SettingSchema):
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
    }

    @classmethod
    def validate(cls, payload: Any) -> None:
        if not isinstance(payload, dict) or set(payload) != {"ct"}:
            raise SchemaValidationError(f"{cls.__name__}: payload is exactly {{'ct': base64}}")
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
