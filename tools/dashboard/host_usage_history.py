"""The history behind the host screen: settled hours and days of each
organization host's usage, in Settings (auto-c6byu; schema
tools/graph/schemas/host_usage.py).

Every SAMPLE_S this dashboard asks each host of each organization it serves
for its usage (fleet_machines.org_host_usage: the organization's view) and adds
it to that host's open hour and day. When a bucket closes it is settled into
one row and never written again, so a restart loses at most the open hour's
samples, never a settled row. vCPU-hours are the vCPUs running at a sample
times the time since the previous one (at most twice the interval, so a gap is
not counted as use).
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from tools.graph.schemas.host_usage import (
    DAY_KEEP_DAYS,
    HOST_USAGE_SCHEMA_REVISION,
    HOST_USAGE_SET_ID,
    HOUR_KEEP_DAYS,
    make_key,
    parse_key,
)

logger = logging.getLogger(__name__)

#: Settled rows kept in memory at most while they can't be saved.
UNSAVED_KEEP = 1_000

SAMPLE_S = 300.0
GIB = 1024 ** 3
_CPU = ("sessions", "other_orgs", "host", "idle")
_MEM = ("sessions", "other_orgs", "arc", "host")


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def hour_of(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H")


def day_of(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")


class Bucket:
    """One host's open hour and day, as the samples arrive."""

    def __init__(self):
        self.hour = None
        self.day = None
        self.last_at: float | None = None

    def add(self, report: dict, at: float) -> list[tuple[str, str, dict]]:
        """Add one usage report taken at *at*; the rows of the buckets it
        closed, ``[(kind, bucket, payload)]``."""
        settled = []
        if self.hour is not None and self.hour["bucket"] != hour_of(at):
            settled.append(("h", self.hour["bucket"], self._hour_payload(at)))
            self.hour = None
        if self.day is not None and self.day["bucket"] != day_of(at):
            settled.append(("d", self.day["bucket"], self._day_payload(at)))
            self.day = None
        dt = 0.0 if self.last_at is None else min(max(0.0, at - self.last_at), 2 * SAMPLE_S)
        self.last_at = at
        if self.hour is None:
            self.hour = {"bucket": hour_of(at), "samples": 0, "cpu": dict.fromkeys(_CPU, 0.0),
                         "memory": dict.fromkeys(_MEM, 0), "total": 0, "pool_alloc": 0,
                         "members": {}, "workspaces": {},
                         "other": {"vcpu_hours": 0.0, "mem_gib_hours": 0.0, "vm_hours": 0.0}}
        if self.day is None:
            self.day = {"bucket": day_of(at), "samples": 0}
        h = self.hour
        h["samples"] += 1
        for k in _CPU:
            h["cpu"][k] += float(((report.get("cpu") or {}).get("consumers") or {}).get(k)
                                 or (report.get("cpu") or {}).get(k) or 0.0)
        mem = report.get("memory") or {}
        for k in _MEM:
            h["memory"][k] += int((mem.get("consumers") or {}).get(k) or 0)
        h["total"] = int(mem.get("total_bytes") or 0)
        h["pool_alloc"] += int(((report.get("disk") or {}).get("pool") or {}).get("alloc") or 0)
        hours = dt / 3600.0
        for s in report.get("sessions") or []:
            if s.get("state") != "running" or not s.get("persona_pub"):
                continue
            vcpu_h = (s.get("vcpu") or 0) * hours
            mem_h = (s.get("mem_bytes") or 0) / GIB * hours
            m = h["members"].setdefault(s["persona_pub"], {"vm_hours": 0.0, "vcpu_hours": 0.0,
                                                           "mem_gib_hours": 0.0, "sessions": set()})
            m["vm_hours"] += hours
            m["vcpu_hours"] += vcpu_h
            m["mem_gib_hours"] += mem_h
            m["sessions"].add(s["session"])
            w = h["workspaces"].setdefault(s.get("workspace") or "", {"vm_hours": 0.0, "vcpu_hours": 0.0,
                                                                       "mem_gib_hours": 0.0})
            w["vm_hours"] += hours
            w["vcpu_hours"] += vcpu_h
            w["mem_gib_hours"] += mem_h
        other = report.get("other_orgs") or {}
        h["other"]["vm_hours"] += (other.get("running") or 0) * hours
        h["other"]["vcpu_hours"] += (other.get("vcpu") or 0) * hours
        h["other"]["mem_gib_hours"] += (other.get("mem_bytes") or 0) / GIB * hours
        d = self.day
        d["samples"] += 1
        d["report"] = report
        return settled

    def _hour_payload(self, at: float) -> dict:
        h = self.hour
        n = h["samples"]
        return {"settled_at": _iso(at), "samples": n,
                "cpu": {k: round(v / n, 2) for k, v in h["cpu"].items()},
                "memory": {**{k: v // n for k, v in h["memory"].items()}, "total": h["total"]},
                "disk": {"pool_alloc": h["pool_alloc"] // n},
                "members": {p: {"vm_hours": round(m["vm_hours"], 3),
                                "vcpu_hours": round(m["vcpu_hours"], 3),
                                "mem_gib_hours": round(m["mem_gib_hours"], 3),
                                "sessions": len(m["sessions"])} for p, m in h["members"].items()},
                "workspaces": {w: {k: round(v, 3) for k, v in x.items()}
                               for w, x in h["workspaces"].items()},
                "other_orgs": {k: round(v, 3) for k, v in h["other"].items()}}

    def _day_payload(self, at: float) -> dict:
        d = self.day
        report = d.get("report") or {}
        held: dict[str, int] = {}
        for s in report.get("sessions") or []:
            if s.get("persona_pub"):
                held[s["persona_pub"]] = held.get(s["persona_pub"], 0) + sum(
                    (s.get("disk") or {}).values())
        disk = report.get("disk") or {}
        start = datetime.strptime(d["bucket"], "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
        runs = [{"at": r.get("at"), "trigger": r.get("trigger"), "tiers": r.get("tiers"),
                 "freed": r.get("freed") or {}}
                for r in report.get("collections") or []
                if start <= float(r.get("at") or 0) < start + 86400]
        return {"settled_at": _iso(at), "samples": d["samples"],
                "members": {p: {"held_bytes": b} for p, b in held.items()},
                "other_orgs": {"held_bytes": (report.get("other_orgs") or {}).get("disk_bytes", 0)},
                "disk": {"pool": disk.get("pool"),
                         "kinds": {k: v.get("bytes") for k, v in (disk.get("kinds") or {}).items()}},
                "collections": runs}


class History:
    """The sampler of this dashboard: one Bucket per (organization, host)."""

    def __init__(self, *, ask=None, hosts=None, write=None, remove=None, keys=None,
                 machine=None, clock=time.time):
        self.buckets: dict[tuple[str, str], Bucket] = {}
        self.ask, self.hosts, self.clock = ask or _ask, hosts or _hosts, clock
        self.write, self.remove, self.keys = write or _write, remove or _remove, keys or _keys
        self.machine = machine or _machine
        #: Settled but not saved: a closed hour is counted once, so it is kept
        #: here and tried again each round until its row is written.
        self.unsaved: dict[tuple[str, str], dict] = {}

    async def sample(self) -> list[str]:
        """One round over every host; the keys it settled."""
        machine = self.machine()
        if not machine:
            return []
        written = []
        for org, host in await asyncio.to_thread(self.hosts):
            status, report = await self.ask(org, host)
            if status != 200:
                continue
            bucket = self.buckets.setdefault((org, host), Bucket())
            for kind, name, payload in bucket.add(report, self.clock()):
                self.unsaved[(org, make_key(kind, name, host, machine))] = payload
        saved = set()
        for org, key in list(self.unsaved):
            try:
                await asyncio.to_thread(self.write, org, key, self.unsaved[(org, key)])
            except Exception as exc:  # noqa: BLE001 - one organization's row stops no other's
                logger.warning("host usage: %s of %r is not saved yet: %s", key, org, exc)
                continue
            del self.unsaved[(org, key)]
            written.append(key)
            saved.add(org)
        while len(self.unsaved) > UNSAVED_KEEP:
            del self.unsaved[next(iter(self.unsaved))]
        for org in sorted(saved):
            await asyncio.to_thread(self.prune, org)
        return written

    def prune(self, org: str) -> int:
        """Remove the organization's hours and days past their retention
        (every writer's: they are all past it)."""
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        cut = {"h": (now - timedelta(days=HOUR_KEEP_DAYS)).strftime("%Y-%m-%dT%H"),
               "d": (now - timedelta(days=DAY_KEEP_DAYS)).strftime("%Y-%m-%d")}
        old = set()
        for key in self.keys(org):
            kind, bucket, _host, _machine = parse_key(key)
            if bucket < cut[kind]:
                old.add(f"{kind}:{bucket}")
        return sum(self.remove(org, prefix) for prefix in sorted(old))


def read(org: str, host: str, *, kind: str, since: str, keys=None, rows=None) -> list[dict]:
    """The settled *kind* (h or d) rows of *host* from bucket *since* on, one
    per bucket (any writer's), oldest first: ``[{bucket, ...payload}]``."""
    out: dict[str, dict] = {}
    for key, payload in (rows or _rows)(org, kind):
        k, bucket, h, _machine = parse_key(key)
        if k == kind and h == host and bucket >= since and bucket not in out:
            out[bucket] = {"bucket": bucket, **payload}
    return [out[b] for b in sorted(out)]


# ---- the real store and hosts ----------------------------------------------

def _hosts() -> list[tuple[str, str]]:
    from tools.dashboard import fleet_machines, org_sync_channels

    orgs = sorted(org_sync_channels.provider()())
    return [(org, h["machine_pub"]) for org in orgs for h in fleet_machines.org_hosts([org])]


async def _ask(org: str, host: str):
    from tools.dashboard import fleet_machines

    return await fleet_machines.org_host_usage(org, host)


def _machine() -> str | None:
    from tools.dashboard import tokens_rollup

    return tokens_rollup.machine_identity()


def _write(org: str, key: str, payload: dict) -> None:
    from tools.graph import ops as graph_ops

    graph_ops.upsert_by_key(HOST_USAGE_SET_ID, HOST_USAGE_SCHEMA_REVISION, key, payload,
                            org=org, state="raw")


def _remove(org: str, prefix: str) -> int:
    from tools.graph import settings_ops

    return settings_ops.remove_settings_by_key_prefix(HOST_USAGE_SET_ID, prefix=prefix, org=org)


def _keys(org: str) -> list[str]:
    from tools.graph import settings_ops

    return [m.key for m in settings_ops.read_set(HOST_USAGE_SET_ID, org=org).members]


def _rows(org: str, kind: str):
    from tools.graph import settings_ops

    for m in settings_ops.read_set(HOST_USAGE_SET_ID, org=org, key_prefix=f"{kind}:").members:
        yield m.key, m.payload if isinstance(m.payload, dict) else dict(m.payload)
