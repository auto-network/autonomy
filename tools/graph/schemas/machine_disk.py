"""``autonomy.machine.disk#1``: how much disk a dashboard's machine has left,
one row per machine and day (auto-rxmfi, graph://72807b3c-4b8).

Home: the operator's personal store, not the machine's. The front page warns
of any of their machines whichever of them serves it, also while the machine
in question no longer answers, and a machine-homed row never leaves its
machine. Each machine writes only its own rows; its id is in the key, so no
two writers meet.

Key ``<YYYY-MM-DD>:<machine id>`` (UTC). Today's row is updated once an hour,
so it is the newest value, and stays as that day's value for the trend.
"""

from __future__ import annotations

from tools.graph.schemas.registry import (
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
    singleton,
)

SET_ID = "autonomy.machine.disk"
SCHEMA_REVISION = 1
KEEP_DAYS = 60
DISK_WARNING_SET_ID = "autonomy.machine.disk-warning"
DISK_WARNING_SCHEMA_REVISION = 1

SYNOPSIS = {
    "summary": "Free disk of each of the operator's machines: the newest value and one per day",
    "nouns": ["disk", "free space", "disk full", "machine", "storage"],
    "related_set_ids": ["autonomy.fleet.machine-profile#1", "autonomy.machine.collect-run#1"],
}


@publication_band(max="raw")
@home("personal")
@keyed_per_entity(key_strategy="day:machine_id")
class MachineDiskV1(SettingSchema):
    """One machine's disk on one day, as last measured that day."""

    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    free_bytes: int = field(required=True, description=(
        "Free space on the fuller of the machine's two disks that matter: the "
        "one with the data root and the one Docker keeps its containers on."))
    total_bytes: int = field(required=True, description="Size of that disk.")
    measured_at: float = field(required=True, description="When it was measured, epoch seconds.")
    low: bool = field(required=True, description=(
        "Whether the machine is running out: the front page warns while this is true. "
        "Decided by the machine with its earlier rows, with a margin before it is false again."))


@publication_band(max="raw")
@home("machine")
@singleton
class MachineDiskWarningV1(SettingSchema):
    """The one local session that receives a low-disk notification."""

    set_id = DISK_WARNING_SET_ID
    schema_revision = DISK_WARNING_SCHEMA_REVISION

    session: str = field(required=True, description="Name of the local session to notify.")
