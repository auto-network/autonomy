"""Schema: ``dashboard.onboarding.state#1`` — what first-run onboarding recorded.

One row, ``machine``-homed. Every dashboard is installed and onboarded on
its own computer, so each one has its own onboarding state: a second machine
joining later is onboarded there, and a row carried to it would claim a
finish that never happened on it.

``vault_remote_unlock`` belongs here for the same reason. The Your vault step
asks whether THIS dashboard, after it restarts with its vault cold, accepts
remote sign-ins that unlock it, or waits for the operator on this computer.
The threat it answers is a stolen device impersonating this dashboard, and
the restart it governs is this process's. The operator's other machines each
answer for themselves, so it is not a personal preference.

The field records the operator's choice; it switches nothing on by itself.
Anything that later reads it to act must treat a missing or unreadable value
as ``local_only``, the stricter answer, or ask the question again; never as
``allowed``.

Written only by the dashboard, in process, for the operator's own request to
``POST /api/onboarding/state`` (tools/dashboard/onboarding_state.py):
``@written_by("dashboard")`` refuses every generic Settings write, so no
session sets it with ``graph set`` past that route.
"""

from __future__ import annotations

from typing import Any

from .registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    publication_band,
    singleton,
    written_by,
)

SET_ID = "dashboard.onboarding.state"
SCHEMA_REVISION = 1
KEY = "default"

ORG_STEPS = ("skipped", "created")
VAULT_REMOTE_UNLOCK = ("allowed", "local_only")

SYNOPSIS = {
    "summary": (
        "First-run onboarding on this machine: whether the organization step "
        "was skipped or done, when onboarding finished, and the operator's "
        "choice about remote unlock after a restart."
    ),
    "nouns": ["onboarding", "welcome", "first run", "remote unlock", "vault"],
    "related_set_ids": [],
}

_TIMES = ("org_step_at", "finished_at", "vault_remote_unlock_at", "address_waiting", "fleet_joined_at")


@written_by("dashboard")
@home("machine")
@publication_band(min="raw", max="raw")
@singleton(key=KEY)
class OnboardingStateV1(SettingSchema):
    """What first-run onboarding recorded on this machine."""

    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    org_step: str = field(required=False, enum=list(ORG_STEPS),
                          description="The organization step: skipped ('Just me for now') or created")
    org_step_at: str = field(required=False, description="UTC ISO time org_step was recorded")
    finished_at: str = field(required=False, description="UTC ISO time onboarding finished")
    vault_remote_unlock: str = field(
        required=False, enum=list(VAULT_REMOTE_UNLOCK),
        description="After a restart with the vault cold: remote sign-ins may unlock it "
                    "(allowed), or only after the operator authenticates here (local_only). "
                    "A reader acting on it treats missing or unreadable as local_only.")
    vault_remote_unlock_at: str = field(required=False,
                                        description="UTC ISO time the choice was recorded")
    address_waiting: str = field(
        required=False,
        description="The address the person went on without ('Go on here' in the set-up): until it "
                    "is opened or put away, the front page says when it is ready. Absent otherwise.")

    fleet_joined_at: str = field(
        required=False,
        description="UTC ISO time this computer joined the person's other computer (one's own "
                    "second computer): until everything has come from there it waits, not the set-up.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        if not isinstance(payload, dict):
            raise SchemaValidationError(f"{cls.__name__}: payload must be a dict")
        extra = set(payload) - set(cls._field_metadata)
        if extra:
            raise SchemaValidationError(f"{cls.__name__}: unknown field(s): {sorted(extra)}")
        if "org_step" in payload and payload["org_step"] not in ORG_STEPS:
            raise SchemaValidationError(f"{cls.__name__}: org_step must be one of {ORG_STEPS}")
        if "vault_remote_unlock" in payload and payload["vault_remote_unlock"] not in VAULT_REMOTE_UNLOCK:
            raise SchemaValidationError(
                f"{cls.__name__}: vault_remote_unlock must be one of {VAULT_REMOTE_UNLOCK}")
        for name in _TIMES:
            if name in payload and not isinstance(payload[name], str):
                raise SchemaValidationError(f"{cls.__name__}: {name} must be a string")
