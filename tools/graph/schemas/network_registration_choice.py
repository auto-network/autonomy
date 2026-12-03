"""Whether the person chose to register with auto.network (auto-m2op1).

Registration is explained, opt-in and remembered (operator, 2026-11-30,
graph://dcdba7fe-3f8). The one place it is offered (registry-offer.js) writes
this row on Register and on Not now; every sign-in reads it through the sign-in
preparation (tools/dashboard/registration_choice.py) and prepares the personal
registration, its serving credential and the personal relay work only when the
person opted in. A declined person's sign-in sends nothing to the registry.

One row for the person, ``personal``-homed, so the choice made on one machine
holds on every machine of the fleet and survives a restart. No row is not a
decision: an existing personal ``autonomy.network.binding`` row counts as
opted in (an install that registered before the choice was recorded), and no
binding as not registered. An explicit row wins over the binding: declining
after registering stops the renewals.
"""

from __future__ import annotations

from typing import Any

from .namespace_reservation import _is_rfc3339_millis
from .registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    publication_band,
    singleton,
)

REGISTRATION_CHOICE_SET_ID = "autonomy.network.registration-choice"
REGISTRATION_CHOICE_REVISION = 1
REGISTRATION_CHOICE_KEY = "default"
OPTED_IN = "opted_in"
DECLINED = "declined"
CHOICES = (OPTED_IN, DECLINED)
#: Why the offer was shown (registry-offer.js REASONS).
REASONS = ("reach", "invite", "link")

SYNOPSIS = {
    "summary": "The person's choice to register with auto.network or not, read by every sign-in.",
    "nouns": ["registration", "registry opt-in", "Not now", "auto.network"],
    "related_set_ids": ["autonomy.network.binding#2", "autonomy.dashboard.remote-access#1"],
}


@home("personal")
@publication_band(max="raw")
@singleton(key=REGISTRATION_CHOICE_KEY)
class NetworkRegistrationChoiceV1(SettingSchema):
    """The person's registration choice and when they made it."""

    set_id = REGISTRATION_CHOICE_SET_ID
    schema_revision = REGISTRATION_CHOICE_REVISION

    choice: str = field(required=True, description="opted_in or declined.")
    decided_at: str = field(required=True, description="When the person chose (UTC RFC 3339, milliseconds).")
    reason: str = field(required=False, description="Why the offer was shown: reach, invite or link.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        if payload.get("choice") not in CHOICES:
            raise SchemaValidationError(f"{cls.__name__}: choice must be one of {', '.join(CHOICES)}")
        if not _is_rfc3339_millis(payload.get("decided_at")):
            raise SchemaValidationError(f"{cls.__name__}: decided_at must be UTC RFC 3339 with milliseconds")
        if "reason" in payload and payload["reason"] not in REASONS:
            raise SchemaValidationError(f"{cls.__name__}: reason must be one of {', '.join(REASONS)}")
