"""``autonomy.browser.standing#1`` — persistent browser profiles that keep running.

One row per persistent profile the operator opts in, keyed
``<org>/<workspace>/<profile>``. While ``enabled``, a lease on that profile is
a standing lease: going idle and its session ending no longer end it, and the
broker renews its time limit. Website notifications its Chrome shows
(``tools/browser_broker/notifications.py``) are sent to ``target_session`` over
CrossTalk as they arrive; when that session is not live they are stored for it,
and the lease's ``notifications`` command still lists them.

Machine-homed: the profile and its lease live on this computer's disk. The set
declares no organization write-back namespace, so only the store's owner (the
operator, or a host terminal) writes it; an organization session cannot opt a
profile in.
"""

from __future__ import annotations

import re

from .registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
)

SET_ID = "autonomy.browser.standing"
SCHEMA_REVISION = 1

_SESSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}(@[A-Za-z0-9][A-Za-z0-9._-]{0,63})?")

SYNOPSIS = {
    "summary": "Persistent browser profiles kept running, and the session their notifications go to",
    "nouns": ["standing lease", "browser notification", "web push", "notification target"],
    "related_set_ids": ["autonomy.browser.defaults"],
}


def key(org: str, workspace: str, profile: str) -> str:
    return f"{org}/{workspace}/{profile}"


@publication_band(min="raw", max="curated")
@home("machine")
@keyed_per_entity(key_strategy="org/workspace/profile",
                  key_references={"workspace": "autonomy.workspace"})
class BrowserStandingV1(SettingSchema):
    """Shape of an ``autonomy.browser.standing#1`` payload."""

    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    enabled: bool = field(
        required=True,
        description="True keeps leases on this profile running and delivers its notifications.",
    )
    target_session: str = field(
        required=True,
        description=("The session notifications go to: a session name, or name@machine for one "
                     "on another of the operator's machines."),
    )

    @classmethod
    def validate(cls, payload: dict) -> None:
        super().validate(payload)
        target = payload.get("target_session")
        if not isinstance(target, str) or not _SESSION_RE.fullmatch(target):
            raise SchemaValidationError(
                f"{cls.__name__}: target_session must be a session name or name@machine")
