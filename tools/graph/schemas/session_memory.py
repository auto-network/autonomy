"""How much memory a session container may use on this machine.

``autonomy.session.memory-default#1``: the limit of a session whose workspace
and own row set none, as a share of this machine's RAM. ``autonomy.session.
memory-limit#1``: one session's own limit, which survives its restart.

Both are homed on the machine: how much one session may take is a fact about
this computer's RAM, and a session's container runs on one machine. What a
workspace's work needs is the workspace's own field, ``memory_limit_mib``.
:mod:`agents.session_memory` resolves the three.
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
    singleton,
)

DEFAULT_SET_ID = "autonomy.session.memory-default"
LIMIT_SET_ID = "autonomy.session.memory-limit"
SCHEMA_REVISION = 1

#: Half the machine: above everything a session was measured to use (Home and
#: SJC, 2026-12-23), and one runaway still leaves the other half.
DEFAULT_PERCENT = 50
#: No session is granted more than this share, whoever asks: the dashboard and
#: the other sessions keep the rest.
CEILING_PERCENT = 80
#: Below this a harness and one tool don't fit.
MIN_LIMIT_MIB = 1024

SYNOPSIS = {
    "summary": (
        "Memory limit of session containers on this machine: the default "
        "share of RAM, and single sessions' own limits"
    ),
    "nouns": ["memory limit", "RAM", "container limit", "out of memory", "oom"],
    "related_set_ids": ["autonomy.workspace#2", "autonomy.dispatch.limits#1"],
}


def validate_limit_mib(owner: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < MIN_LIMIT_MIB:
        raise SchemaValidationError(
            f"{owner}: a memory limit is a whole number of MiB, at least "
            f"{MIN_LIMIT_MIB}, got {value!r}")


@publication_band(max="raw")
@home("machine")
@singleton(key="default")
class SessionMemoryDefaultV1(SettingSchema):
    """The machine's default limit."""

    set_id = DEFAULT_SET_ID
    schema_revision = SCHEMA_REVISION

    percent: int = field(
        required=True,
        description=(
            "Share of this machine's RAM one session container may use, swap "
            f"included, when nothing else sets its limit: 1 to {CEILING_PERCENT}. "
            f"Without a row: {DEFAULT_PERCENT}."))

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        percent = payload.get("percent") if isinstance(payload, dict) else None
        if isinstance(percent, bool) or not isinstance(percent, int) \
                or not 1 <= percent <= CEILING_PERCENT:
            raise SchemaValidationError(
                f"{cls.__name__}: percent must be 1 to {CEILING_PERCENT}, got {percent!r}")


@publication_band(max="raw")
@home("machine")
@keyed_per_entity(key_strategy="session_name")
class SessionMemoryLimitV1(SettingSchema):
    """One session's own limit."""

    set_id = LIMIT_SET_ID
    schema_revision = SCHEMA_REVISION

    limit_mib: int = field(
        required=True,
        description="Memory this session's container may use, in MiB, swap included.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        validate_limit_mib(cls.__name__, (payload or {}).get("limit_mib"))
