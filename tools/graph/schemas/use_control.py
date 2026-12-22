"""``autonomy.use.limit#1`` and ``autonomy.use.stop#1``: how often each kind of
unattended work may start, and which kinds are stopped (auto-mxvol; design
graph://660e51cc-9db). Enforced by ``agents/use_gate.py``.

Both are keyed ``<organization>:<use>``, such as
``autonomy:summary.question-review``: two organizations may give an action the
same name, and each counts and stops on its own. They are homed in the
operator's own store, because a use the operator stops on one machine is
stopped on all of them, and because no organization may read what another one
runs. They are two sets, not one row: a limit is the
operator's choice and a stop is written the moment a limit trips, and one row
would let an edit of the limit on one machine overwrite a stop on another.
The newest stop row wins. Written only by the dashboard, so a session cannot
lift its own limit with ``graph set``.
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
    written_by,
)

USE_LIMIT_SET_ID = "autonomy.use.limit"
USE_LIMIT_REVISION = 1
USE_STOP_SET_ID = "autonomy.use.stop"
USE_STOP_REVISION = 1


@publication_band(min="raw", max="raw")
@home("personal")
@keyed_per_entity(key_strategy="org:use")
@written_by("dashboard")
class UseLimitV1(SettingSchema):
    """The operator's limit for one use in one organization."""

    set_id = USE_LIMIT_SET_ID
    schema_revision = USE_LIMIT_REVISION

    per_hour: int = field(required=True, description="Most starts in any 60 minutes, on each machine")
    per_day: int = field(required=True, description="Most starts in any 24 hours, on each machine")

    @classmethod
    def validate(cls, payload: Any) -> None:
        for name in ("per_hour", "per_day"):
            value = payload.get(name) if isinstance(payload, dict) else None
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 10_000:
                raise SchemaValidationError(f"{cls.__name__}: {name} must be a whole number from 1 to 10000")


@publication_band(min="raw", max="raw")
@home("personal")
@keyed_per_entity(key_strategy="org:use")
@written_by("dashboard")
class UseStopV1(SettingSchema):
    """Whether one use of one organization is stopped, on every machine of the operator."""

    set_id = USE_STOP_SET_ID
    schema_revision = USE_STOP_REVISION

    stopped: bool = field(required=True, description="True: nothing new starts under this use")
    at: float = field(required=True, description="When it was stopped or resumed, epoch seconds; the newest wins")
    by: str = field(required=True, description="'limit', 'operator', or the session that stopped it")
    reason: str = field(default="", description="Why it stopped, in words the operator reads")
    counted_from: float = field(default=0.0, description="Starts before this, epoch seconds, no longer count")
    refs: str = field(required=True, description="Random names, space-separated, that cards use instead of the use's own")
    kind: str = field(default="run", description="run, child_session or call: selects the default limit")
    label: str = field(default="", description="The use's name for a person, when its starter gave one")


SYNOPSIS = {
    "summary": ("How often each kind of unattended agent work may start, and which kinds are "
                "stopped, on every machine of the operator"),
    "nouns": ["use", "limit", "runaway", "stop", "agent spend", "rate limit"],
    "related_set_ids": ["autonomy.dispatch.limits#1"],
}
