"""``autonomy.org.ended-computer``: a member's computer that is theirs no more.

When a person removes a computer, their persona signs one row in each of
their organizations: this key of mine is out. The key is the one that computer
shows in the organization's hello. Every member's computer, and every host,
refuses it from then on (``tools/network/fleet_org_channel.py``).

The persona signs, in the browser, at the removal: a computer's own delegate,
which the removed one holds as well, can write no such row. A row stays for
good. A computer that joins again has a new id, and so another key.
"""

from __future__ import annotations

import re
from typing import Any

from .registry import (
    SchemaValidationError,
    SettingSchema,
    append_only_log,
    field,
    home,
    host_readable,
    publication_band,
    signer,
)

ENDED_COMPUTER_SET_ID = "autonomy.org.ended-computer"
ENDED_COMPUTER_REVISION = 1
_KEY = re.compile(r"[0-9a-f]{64}")

SYNOPSIS = {
    "summary": (
        "The key of a computer its member has removed, signed by that member's "
        "persona. Members' computers and hosts refuse the key at the "
        "organization's hello. Never deleted or changed."
    ),
    "nouns": ["removed computer", "ended key", "serving key", "organization member", "fleet removal"],
    "related_set_ids": ["autonomy.org.fleet-reachability#1", "autonomy.fleet.roster#1"],
}


@host_readable
@home("organization")
@publication_band(min="raw", max="raw")
@append_only_log(key="serving_pub", strict=True, permanent=True)
@signer("persona")
class OrgEndedComputerV1(SettingSchema):
    """One removed computer, keyed by the key it showed in this organization."""

    set_id = ENDED_COMPUTER_SET_ID
    schema_revision = ENDED_COMPUTER_REVISION

    ended_at: str = field(required=True, description="ISO-8601 UTC time of the removal.")
    writer: str | None = field(default=None, description=(
        "The key under which that computer's entries stand in the "
        "organization's store, where it isn't the key of this row. What it "
        "wrote stays its member's."))

    @classmethod
    def validate_keyed(cls, key: Any, payload: Any) -> None:
        if not isinstance(key, str) or not _KEY.fullmatch(key):
            raise SchemaValidationError(f"{cls.__name__}: the key is a public key, 64 lowercase hex")
        writer = payload.get("writer") if isinstance(payload, dict) else None
        if writer is not None and (not isinstance(writer, str) or not _KEY.fullmatch(writer)):
            raise SchemaValidationError(f"{cls.__name__}: writer is a public key, 64 lowercase hex")
