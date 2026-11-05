"""``autonomy.machine.workspace-run#1`` — which workspaces have run sessions
ON THIS MACHINE.

Machine-homed: "a session of this workspace ran here" is true on this
computer and false on the next. It decides which organization-shared
folders the machine keeps current (graph://0fba493b-78d rule 8, R26):
nothing syncs to a machine until a workspace that uses the folder has run
there. The dashboard's session table cannot answer it, because expired
sessions are hard-deleted from it; this row outlives them.

One machine store serves every org on the box, so the org is in the key.
Written by session-mount preparation at launch, at most once a day per
workspace, so a launch costs one small write at most.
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

SET_ID = "autonomy.machine.workspace-run"
SCHEMA_REVISION = 1

SYNOPSIS = {
    "summary": (
        "Per-machine record of which <org>:<workspace-id> workspaces have run "
        "sessions here (first and last launch); decides which shared folders "
        "this machine keeps current"
    ),
    "nouns": ["workspace run", "launch history", "shared folder", "kept folder"],
    "related_set_ids": [
        "autonomy.workspace#1",
        "autonomy.workspace.mount#3",
        "autonomy.org.shared-folder#1",
    ],
}


@publication_band(max="raw")
@home("machine")
@keyed_per_entity(
    key_strategy="org:workspace_id",
    key_references={"workspace_id": "autonomy.workspace"},
)
class MachineWorkspaceRunV1(SettingSchema):
    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    first_run_at: int = field(
        required=True, description="Unix seconds a session of the workspace first launched here",
    )
    last_run_at: int = field(
        required=True,
        description="Unix seconds of the latest recorded launch here (refreshed at most daily)",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        first, last = payload.get("first_run_at"), payload.get("last_run_at")
        for name, value in (("first_run_at", first), ("last_run_at", last)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise SchemaValidationError(
                    f"{cls.__name__}: {name!r} must be a non-negative integer"
                )
        if last < first:
            raise SchemaValidationError(
                f"{cls.__name__}: 'last_run_at' must not precede 'first_run_at'"
            )
