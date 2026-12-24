"""What the operator allowed a workspace to have of this machine beyond its
own container, and what it ran then (agents/machine_reach.py).

A row lies in the machine's own store: it never travels, and what arrives from
another machine or member can't make one. Only the dashboard's own code writes
it, on the operator's tap in Central.
"""

from __future__ import annotations

from typing import Any

from tools.graph.schemas.registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
    singleton,
    written_by,
)

SET_ID = "autonomy.machine.workspace-reach"
SCHEMA_REVISION = 1

SYNOPSIS = {
    "summary": ("What the operator allowed each workspace to have of this machine beyond its own container: "
                "all rights for nested Docker, the machine's network, its folders"),
    "nouns": ["privileged", "nested docker", "dind", "host network", "workspace permission", "operator approval"],
    "related_set_ids": ["autonomy.workspace#2"],
}


def row_key(org: str, workspace: str) -> str:
    return f"{org}:{workspace}"


@publication_band(max="raw")
@written_by("dashboard")
@home("machine")
@singleton(key="default")
class WorkspaceReachAskedV1(SettingSchema):
    """That this machine has asked once for all workspaces that had such rights when it learned to ask."""

    set_id = "autonomy.machine.workspace-reach-asked"
    schema_revision = SCHEMA_REVISION

    asked: int = field(required=True, description="How many workspaces it asked about")
    approval_id: str = field(required=True, description="The request, empty when there was nothing to ask")


@publication_band(max="raw")
@written_by("dashboard")
@home("machine")
@keyed_per_entity(key_strategy="org:workspace")
class WorkspaceReachV1(SettingSchema):
    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    may: list = field(required=True, description="What it may have, as agents/machine_reach.py names it; empty after a no")
    asked: list = field(required=True, description="What they were asked about: a no is one to this, not to something else later")
    runs: str = field(required=True, description="What it ran then: agents/machine_reach.py's mark of its image, build recipe and start script")
    said_at: str = field(required=True, description="When the operator said it (ISO time)")
    approval_id: str = field(required=True, description="The request in Central they answered")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        from agents.machine_reach import is_reach

        may, asked = (payload or {}).get("may"), (payload or {}).get("asked")
        if not all(isinstance(said, list) and all(map(is_reach, said)) for said in (may, asked)) or not set(may) <= set(asked):
            raise SchemaValidationError(f"{cls.__name__}: may and asked list what a workspace can have of the machine, got {may!r} of {asked!r}")
