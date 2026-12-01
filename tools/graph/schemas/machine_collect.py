"""autonomy.machine.collect-run#1: the cruft collector runs of this machine, a
dashboard node (auto-o0fuk; collectors tools/fleet/hostsvc/collect.py, run here
by tools/dashboard/node_collect.py).

Home: the machine. A run is a fact about this computer's Docker and files and
is correct on no other, so it replicates nowhere. Key ``<YYYY-MM-DD>:<HHMMSS>``
(UTC, the run's start): the day leads, so a window is one prefix read and
retention removes whole days by prefix (RUN_KEEP_DAYS). A host keeps its own runs
in its collect.json; a host's usage history in Settings is autonomy.host.usage.
"""

from __future__ import annotations

from tools.graph.schemas.registry import (
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
)

SYNOPSIS = {
    "summary": (
        "The cruft collector runs of this machine (a dashboard node): what "
        "each run freed per rule, what it skipped and why"
    ),
    "nouns": ["cruft", "collector", "cleanup", "docker", "reclaim", "disk", "node"],
    "related_set_ids": ["autonomy.host.usage#1"],
}

MACHINE_COLLECT_SET_ID = "autonomy.machine.collect-run"
MACHINE_COLLECT_SCHEMA_REVISION = 1
RUN_KEEP_DAYS = 30


@publication_band(max="raw")
@home("machine")
@keyed_per_entity(key_strategy="day:time")
class MachineCollectRunV1(SettingSchema):
    """One collector run on this machine."""

    set_id = MACHINE_COLLECT_SET_ID
    schema_revision = MACHINE_COLLECT_SCHEMA_REVISION

    trigger: str = field(required=True, description="What started it: start, schedule, image-build, reclaim.")
    tiers: list = field(required=True, description="The tiers it collected (safe, standard, aggressive).")
    finished_at: float = field(required=True, description="When it ended, epoch seconds.")
    freed: dict = field(default_factory=dict, description="Bytes freed per rule.")
    items: list = field(default_factory=list, description="What went: {rule, target, bytes}.")
    skipped: list = field(default_factory=list, description="What a rule left, and why.")
    errors: list = field(default_factory=list, description="A rule's failure: {rule, target?, detail}.")
