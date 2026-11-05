"""``autonomy.machine.shared-folder-suspension#1`` — a shared folder this
machine has stopped trying to update.

Operator decision (graph://0fba493b-78d v10): a failed update retries after
30 s, doubling to 10 minutes; after 10 retries the folder is suspended on
this machine. Only a manual Resume restarts it -- the Shared mounts screen
or ``graph folder resume <folder>``, both through one route -- and a new
head does not.

Machine-homed: the suspension is a fact about this machine's attempts, and
it must survive a dashboard restart, or a restart would resume what only
the operator may. One machine store serves every org on the box, so the
org is in the key. Resume removes the row.
"""

from __future__ import annotations

from typing import Any

from .registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
)

SET_ID = "autonomy.machine.shared-folder-suspension"
SCHEMA_REVISION = 1

#: The closed list of reasons a shared folder's update can fail with.
REASONS = (
    "no_holders", "holder_refused", "transfer_failed", "transfer_unavailable",
    "apply_failed", "disk_full", "snapshot_tool_failed", "head_unreadable",
)

SYNOPSIS = {
    "summary": (
        "Per-machine record that a shared folder's updates were suspended "
        "here after repeated failures (reason, attempts, time); removed by "
        "a manual Resume"
    ),
    "nouns": ["shared folder", "suspended", "resume", "sync failure"],
    "related_set_ids": [
        "autonomy.org.shared-folder#1",
        "autonomy.org.shared-folder-head#1",
    ],
}


@publication_band(max="raw")
@home("machine")
@keyed_per_entity(
    key_strategy="org:folder_id",
    key_references={"folder_id": "autonomy.org.shared-folder"},
)
class MachineSharedFolderSuspensionV1(SettingSchema):
    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    reason: str = field(
        required=True, enum=list(REASONS),
        description="Why the last attempt failed",
    )
    detail: str = field(
        required=False, description="The last failure's message, for the operator",
    )
    failures: int = field(
        required=True, description="Failed attempts in a row when it was suspended",
    )
    suspended_at: int = field(
        required=True, description="Unix seconds it was suspended",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        if payload.get("reason") not in REASONS:
            raise SchemaValidationError(f"{cls.__name__}: 'reason' must be one of {list(REASONS)}")
        for name in ("failures", "suspended_at"):
            value = payload.get(name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise SchemaValidationError(f"{cls.__name__}: {name!r} must be a non-negative integer")
        detail = payload.get("detail")
        if detail is not None and (not isinstance(detail, str) or len(detail) > 2000):
            raise SchemaValidationError(f"{cls.__name__}: 'detail' must be at most 2000 characters")
