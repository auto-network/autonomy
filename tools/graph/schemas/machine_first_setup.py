"""autonomy.machine.first-setup#1: when this dashboard was set up, and by which door.

Written once, when the first identity is created here
(tools/dashboard/first_setup.py), and shown on the sign-in page. Home: the
machine. It is a fact about this computer's dashboard and true on no other.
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
)

FIRST_SETUP_SET_ID = "autonomy.machine.first-setup"
FIRST_SETUP_REVISION = 1
FIRST_SETUP_KEY = "self"
#: local: on this computer. code: with the code, from another device.
#: code-local: with the code, on this computer's own address. open: while
#: sign-in was switched off.
DOORS = ("local", "code", "code-local", "open")

SYNOPSIS = {
    "summary": "When this dashboard was set up, and whether on this computer or with a code",
    "nouns": ["first setup", "set-up", "sign-in page", "machine"],
    "related_set_ids": ["autonomy.machine.identity#1"],
}


@home("machine")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="machine_self")
class MachineFirstSetupV1(SettingSchema):
    """The one row of this dashboard's first set-up."""

    set_id = FIRST_SETUP_SET_ID
    schema_revision = FIRST_SETUP_REVISION

    at: str = field(required=True, description="When, UTC, YYYY-MM-DDTHH:MM:SSZ.")
    door: str = field(required=True, description="local, code, code-local or open.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if isinstance(payload, dict) and payload.get("door") not in DOORS:
            raise SchemaValidationError(f"{cls.__name__}: 'door' must be one of {', '.join(DOORS)}")
