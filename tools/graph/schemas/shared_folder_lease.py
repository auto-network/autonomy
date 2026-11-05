"""The lease on an organization-shared folder (graph://0fba493b-78d v8,
component 2 "Lease").

One row per folder, keyed by folder id, homed in the organization so the
sync loop carries it to every member machine with the folder's other rows.
The row's value IS the lease, ``{session, machine, persona, expires}``:
absent or expired is **Free**; naming a live session is **Held**. It is written only by the host of the holder's machine,
which knows whether the session is alive; a session never writes it.

``expires`` is 300 seconds after the last renewal, and the host renews once
a minute. Release removes the row. When machines that could not reach each
other both claim, the sync loop settles the row on the newest write, and the
host whose claim lost discards its working copy.
"""

from __future__ import annotations

import re
from typing import Any

from tools.graph.schemas.registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
)
from tools.graph.schemas.shared_folder import SHARED_FOLDER_SET_ID

LEASE_SET_ID = "autonomy.org.shared-folder-lease"
LEASE_REVISION = 1

SYNOPSIS = {
    "summary": (
        "The lease on an organization-shared folder: one row per folder naming "
        "the session that may commit, its machine and org persona, and when "
        "the lease expires unless the host renews it. Absent or expired means free."
    ),
    "nouns": ["shared folder", "lease", "writer", "holder"],
    "related_set_ids": [
        "autonomy.org.shared-folder#1",
        "autonomy.org.shared-folder-head#1",
    ],
}

_HEX64 = re.compile(r"[0-9a-f]{64}")
_SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


@home("organization")
@publication_band(max="raw")
@keyed_per_entity(
    key_strategy="folder_id",
    key_references={"folder_id": SHARED_FOLDER_SET_ID},
)
class SharedFolderLeaseV1(SettingSchema):
    """Who holds one shared folder's lease. The key is the folder id."""

    set_id = LEASE_SET_ID
    schema_revision = LEASE_REVISION

    session: str = field(
        required=True, description="The holding session's name (its tmux name)",
    )
    machine: str = field(
        required=True,
        description="64-hex fleet machine id of the holder's machine, whose host writes this row",
    )
    persona: str = field(
        required=True,
        description=(
            "64-hex org persona public key of the holder, so screens show who "
            "holds it; the host identifies its holder by session and machine"
        ),
    )
    expires: int = field(
        required=True,
        description="Unix seconds after which the lease is free unless renewed",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        if not _SESSION.fullmatch(str(payload.get("session", ""))):
            raise SchemaValidationError(f"{cls.__name__}: 'session' must be a session name")
        if not _HEX64.fullmatch(str(payload.get("machine", ""))):
            raise SchemaValidationError(f"{cls.__name__}: 'machine' must be 64 lowercase hex")
        if not _HEX64.fullmatch(str(payload.get("persona", ""))):
            raise SchemaValidationError(f"{cls.__name__}: 'persona' must be 64 lowercase hex")
        expires = payload.get("expires")
        if isinstance(expires, bool) or not isinstance(expires, int) or expires < 0:
            raise SchemaValidationError(f"{cls.__name__}: 'expires' must be an integer >= 0")
