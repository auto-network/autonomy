"""How much memory a session container may use on this machine.

``autonomy.session.memory-default#1``: the limit of a session whose workspace
and own row set none. ``autonomy.session.
memory-limit#1``: one session's own limit, which survives its restart.

Both are homed on the machine: how much one session may take is a fact about
this computer's RAM, and a session's container runs on one machine. What a
workspace asks for is the workspace's own field, ``memory_limit_mib``.
:mod:`agents.session_memory` resolves the three.

Written by the dashboard alone, through the memory routes, which ask for the
operator's authority: a session that could write these rows would raise its
own limit at its next start.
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
    written_by,
)

DEFAULT_SET_ID = "autonomy.session.memory-default"
LIMIT_SET_ID = "autonomy.session.memory-limit"
SCHEMA_REVISION = 1

#: Without a row: a quarter of the RAM, at most 16 and at least 8 GiB, but
#: never above half of it (:func:`default_limit_mib`).
DEFAULT_MAX_GIB = 16
DEFAULT_MIN_GIB = 8
#: No session is granted more than this share, whoever asks: the dashboard and
#: the other sessions keep the rest.
CEILING_PERCENT = 80
#: Below this a harness and one tool don't fit.
MIN_LIMIT_MIB = 1024

SYNOPSIS = {
    "summary": (
        "Memory limit of session containers on this machine: the default, "
        "and single sessions' own limits"
    ),
    "nouns": ["memory limit", "RAM", "container limit", "out of memory", "oom"],
    "related_set_ids": ["autonomy.workspace#2", "autonomy.dispatch.limits#1"],
}


def default_limit_mib(machine_mib: int) -> int:
    """The default on a machine with this much RAM, in whole GiB: 12 of 47,
    16 of 125, 8 of 16."""
    gib = machine_mib / 1024
    limit = min(max(gib / 4, DEFAULT_MIN_GIB), DEFAULT_MAX_GIB, gib / 2)
    return max(round(limit) * 1024, MIN_LIMIT_MIB)


def validate_limit_mib(owner: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < MIN_LIMIT_MIB:
        raise SchemaValidationError(
            f"{owner}: a memory limit is a whole number of MiB, at least "
            f"{MIN_LIMIT_MIB}, got {value!r}")


@publication_band(max="raw")
@written_by("dashboard")
@home("machine")
@singleton(key="default")
class SessionMemoryDefaultV1(SettingSchema):
    """The machine's default limit."""

    set_id = DEFAULT_SET_ID
    schema_revision = SCHEMA_REVISION

    limit_mib: int = field(
        required=True,
        description=(
            "Memory one session container may use on this machine, in MiB, swap "
            "included, when nothing else sets its limit. Without a row: a quarter "
            f"of its RAM, {DEFAULT_MIN_GIB} to {DEFAULT_MAX_GIB} GiB, never above half."))

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        validate_limit_mib(cls.__name__, (payload or {}).get("limit_mib"))


@publication_band(max="raw")
@written_by("dashboard")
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
