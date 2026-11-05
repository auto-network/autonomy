"""``autonomy.machine.shared-folder-disabled#1`` — a shared folder this
machine does not keep.

Operator decision (graph://0fba493b-78d v12): every machine keeps every
shared folder of every organization it syncs, in the background; a folder
is enabled by default, new folders included. A per-machine toggle on the
Shared mounts screen disables one: this machine stops syncing it, deletes
its copy and indexes and stops serving it. Enabling it again pulls the
whole folder. A row here means disabled; enabling removes the row.

Machine-homed: what this machine keeps is a fact about this machine, and it
must survive a restart. One machine store serves every org on the box, so
the org is in the key.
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

SET_ID = "autonomy.machine.shared-folder-disabled"
SCHEMA_REVISION = 1

SYNOPSIS = {
    "summary": (
        "Per-machine record of the shared folders disabled on this machine "
        "(not synced, copy deleted, not served); enabled by default"
    ),
    "nouns": ["shared folder", "disabled", "enabled", "per-machine toggle"],
    "related_set_ids": ["autonomy.org.shared-folder#1"],
}


@publication_band(max="raw")
@home("machine")
@keyed_per_entity(
    key_strategy="org:folder_id",
    key_references={"folder_id": "autonomy.org.shared-folder"},
)
class MachineSharedFolderDisabledV1(SettingSchema):
    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    disabled_at: int = field(
        required=True, description="Unix seconds the folder was disabled on this machine",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        value = payload.get("disabled_at")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise SchemaValidationError(f"{cls.__name__}: 'disabled_at' must be a non-negative integer")
