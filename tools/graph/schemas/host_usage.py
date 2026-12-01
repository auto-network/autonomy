"""autonomy.host.usage#1: the settled history of what an organization host's
resources were used by (auto-c6byu; plan "Host utilization + reclaim" 3d,
design Design Studio db9b8aab).

The live figures come from the host (``GET /api/machine/usage``, usage.py,
auto-6ojyn). A dashboard samples them every few minutes and settles a row when
its bucket closes: one per hour (CPU and memory by consumer, VM-hours by member
and by workspace) and one per day (disk by kind, space held by member, the
collector runs). A settled row is written once and never touched again, as the
token rollup does (tokens_rollup.py): Settings is not a write-hot store.

Home: the organization. Every figure is the organization's view of the host
(its own sessions, members and workspaces in detail, every other organization
as one aggregate, as the host answers an organization's caller), so it is the
same for every member and belongs to the organization's members. Members are
named by their org-scoped persona key, never a display name (screens resolve
the label at render).

Key: ``<h|d>:<bucket>:<host>:<machine>``, *bucket* ``YYYY-MM-DDTHH`` (an
hour, UTC) or ``YYYY-MM-DD`` (a day), *host* the host's serving key in the
organization, *machine* the writing dashboard's machine id. The kind and the
bucket lead, so a window is one prefix read; the writer is in the key, so
two members' dashboards sampling the same host never overwrite each other and
a reader takes one row per bucket. Retention is explicit: each writer removes
hours past HOUR_KEEP_DAYS and days past DAY_KEEP_DAYS.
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

SYNOPSIS = {
    "summary": (
        "Settled hourly and daily usage of an organization host as that "
        "organization sees it: CPU, memory and disk by consumer, VM-hours by "
        "member and workspace, collector runs"
    ),
    "nouns": [
        "host", "usage", "history", "utilization", "vm-hours", "disk", "memory",
        "cpu", "reclaim", "collector",
    ],
    "related_set_ids": ["autonomy.machine.collect-run#1"],
}

HOST_USAGE_SET_ID = "autonomy.host.usage"
HOST_USAGE_SCHEMA_REVISION = 1
HOUR_KEEP_DAYS = 8
DAY_KEEP_DAYS = 92


#: Not forced into the operator's own database or this machine: the
#: organization's members read it (see the module docstring).
@publication_band(max="raw")
@home("organization")
@keyed_per_entity(key_strategy="kind:bucket:host:machine")
class HostUsageV1(SettingSchema):
    """One settled hour or day of an organization host's usage, as the
    organization sees it."""

    set_id = HOST_USAGE_SET_ID
    schema_revision = HOST_USAGE_SCHEMA_REVISION

    settled_at: str = field(required=True, description="ISO-8601 instant the bucket was settled.")
    samples: int = field(required=True, description="How many samples the bucket averages.")
    cpu: dict = field(default_factory=dict, description=(
        "Hour: average cores by consumer {sessions, other_orgs, host, idle}."))
    memory: dict = field(default_factory=dict, description=(
        "Hour: average bytes by consumer {sessions, other_orgs, arc, host}, and total."))
    members: dict = field(default_factory=dict, description=(
        "Hour: {persona_pub: {vm_hours, vcpu_hours, mem_gib_hours, sessions}} of this organization's "
        "running sessions; day: {persona_pub: {held_bytes}} of its sessions' disks."))
    workspaces: dict = field(default_factory=dict, description=(
        "Hour: {workspace: {vm_hours, vcpu_hours, mem_gib_hours}} of this organization's sessions."))
    other_orgs: dict = field(default_factory=dict, description=(
        "Every other organization's sessions as one aggregate: hour {vm_hours, vcpu_hours, "
        "mem_gib_hours}; day {held_bytes}."))
    disk: dict = field(default_factory=dict, description=(
        "Hour: {pool_alloc}, the pool's average allocation; day: bytes by kind (usage.py's "
        "kinds) at the bucket's last sample, and the pool."))
    collections: list = field(default_factory=list, description=(
        "Day: the collector runs this organization may see that ended in the bucket: "
        "{at, trigger, tiers, freed: {rule: bytes}}."))

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if isinstance(payload, dict) and int(payload.get("samples") or 0) < 1:
            raise SchemaValidationError("samples must be at least 1")


def make_key(kind: str, bucket: str, host: str, machine: str) -> str:
    if kind not in ("h", "d"):
        raise ValueError(f"kind is h or d, not {kind!r}")
    return f"{kind}:{bucket}:{host}:{machine}"


def parse_key(key: str) -> tuple[str, str, str, str]:
    kind, bucket, host, machine = key.split(":")
    return kind, bucket, host, machine
