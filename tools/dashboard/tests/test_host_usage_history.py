"""The settled history behind the host screen (auto-c6byu): samples become
one row per closed hour and day, written once; retention removes old buckets;
a reader takes one row per bucket."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from tools.dashboard import host_usage_history as hh
from tools.graph.schemas import host_usage

HOST = "c3" * 32
ME = "a1" * 32
OTHER_WRITER = "b2" * 32
P1, P2 = "3e" * 32, "7c" * 32
GIB = 1024 ** 3


def _t(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc).timestamp()


def _report(cpu_sessions=2.0, mem=4 * GIB, running=True):
    return {
        "cpu": {"cpus": 128, "consumers": {"sessions": cpu_sessions, "other_orgs": 1.0, "host": 0.5},
                "idle": 124.5},
        "memory": {"total_bytes": 128 * GIB, "consumers": {"sessions": mem, "other_orgs": GIB,
                                                           "arc": 6 * GIB, "host": 8 * GIB}},
        "sessions": [
            {"session": "auto-a", "persona_pub": P1, "workspace": "widgets",
             "state": "running" if running else "stopped", "vcpu": 16, "mem_bytes": mem,
             "disk": {"session_disk": 2 * GIB, "run": GIB}},
            {"session": "auto-b", "persona_pub": P2, "workspace": "gadgets", "state": "stopped",
             "vcpu": 16, "mem_bytes": None, "disk": {"session_disk": 3 * GIB, "run": 0}}],
        "other_orgs": {"sessions": 1, "running": 1, "vcpu": 32, "mem_bytes": GIB, "disk_bytes": 5 * GIB},
        "disk": {"pool": {"size": 5000 * GIB, "alloc": 90 * GIB},
                 "kinds": {"builder_images": {"bytes": 12 * GIB}, "docker": {"bytes": 46 * GIB}}},
        "collections": [{"at": _t("2026-11-30T10:00"), "trigger": "golden-refresh",
                         "tiers": ["safe"], "freed": {"expired_builders": 58 * GIB}},
                        {"at": _t("2026-11-29T10:00"), "trigger": "schedule", "tiers": ["safe"],
                         "freed": {}}],
    }


def test_an_hour_settles_once_when_it_closes_with_averages_and_vcpu_hours():
    b = hh.Bucket()
    assert b.add(_report(cpu_sessions=2.0), _t("2026-11-30T10:00")) == []
    assert b.add(_report(cpu_sessions=4.0), _t("2026-11-30T10:05")) == []     # 5 min of 16 vCPU
    assert b.add(_report(cpu_sessions=6.0), _t("2026-11-30T10:10")) == []
    [(kind, bucket, row)] = b.add(_report(), _t("2026-11-30T11:00"))          # the hour closes
    assert (kind, bucket) == ("h", "2026-11-30T10")
    assert row["samples"] == 3 and row["cpu"]["sessions"] == 4.0
    assert row["memory"]["sessions"] == 4 * GIB and row["memory"]["total"] == 128 * GIB
    # 16 vCPU for two 5-minute intervals: 2 * 16 * 5/60
    assert row["members"] == {P1: {"vm_hours": round(2 * 5 / 60, 3),
                                   "vcpu_hours": round(2 * 16 * 5 / 60, 3),
                                   "mem_gib_hours": round(2 * 4 * 5 / 60, 3), "sessions": 1}}
    assert row["workspaces"] == {"widgets": {"vm_hours": round(2 * 5 / 60, 3),
                                             "vcpu_hours": round(2 * 16 * 5 / 60, 3),
                                             "mem_gib_hours": round(2 * 4 * 5 / 60, 3)}}
    assert row["other_orgs"]["vcpu_hours"] == round(2 * 32 * 5 / 60, 3)
    assert row["other_orgs"]["vm_hours"] == round(2 * 1 * 5 / 60, 3)
    assert row["disk"] == {"pool_alloc": 90 * GIB}
    host_usage.HostUsageV1.validate(row)


def test_a_gap_between_samples_is_not_counted_as_use():
    b = hh.Bucket()
    b.add(_report(), _t("2026-11-30T10:00"))
    b.add(_report(), _t("2026-11-30T10:50"))          # 50 minutes without a sample
    [(_k, _b, row)] = b.add(_report(), _t("2026-11-30T11:00"))
    assert row["members"][P1]["vcpu_hours"] == round(16 * 2 * hh.SAMPLE_S / 3600, 3)


def test_a_day_settles_disk_held_by_member_and_its_own_collector_runs():
    b = hh.Bucket()
    b.add(_report(), _t("2026-11-30T23:55"))
    settled = b.add(_report(), _t("2026-12-01T00:00"))
    [day] = [r for r in settled if r[0] == "d"]
    _kind, bucket, row = day
    assert bucket == "2026-11-30"
    assert row["members"] == {P1: {"held_bytes": 3 * GIB}, P2: {"held_bytes": 3 * GIB}}
    assert row["other_orgs"] == {"held_bytes": 5 * GIB}
    assert row["disk"]["kinds"] == {"builder_images": 12 * GIB, "docker": 46 * GIB}
    assert [r["trigger"] for r in row["collections"]] == ["golden-refresh"]   # only that day's
    host_usage.HostUsageV1.validate(row)


def test_the_sampler_writes_each_settled_bucket_under_its_own_key_and_prunes():
    written, removed = {}, []
    now = [_t("2026-11-30T10:00")]
    keys = [host_usage.make_key("h", "2026-11-20T01", HOST, OTHER_WRITER),   # past 8 days
            host_usage.make_key("h", "2026-11-29T01", HOST, ME),
            host_usage.make_key("d", "2026-08-01", HOST, ME),               # past 92 days
            host_usage.make_key("d", "2026-11-01", HOST, ME)]

    async def ask(org, host):
        return 200, _report()

    history = hh.History(ask=ask, hosts=lambda: [("boatlore", HOST)],
                         write=lambda org, key, payload: written.__setitem__((org, key), payload),
                         remove=lambda org, prefix: removed.append((org, prefix)) or 1,
                         keys=lambda org: keys, machine=lambda: ME, clock=lambda: now[0])
    assert asyncio.run(history.sample()) == []
    now[0] = _t("2026-11-30T11:00")
    assert asyncio.run(history.sample()) == [host_usage.make_key("h", "2026-11-30T10", HOST, ME)]
    assert removed == [("boatlore", "d:2026-08-01"), ("boatlore", "h:2026-11-20T01")]


def test_a_reader_takes_one_row_per_bucket_from_any_writer():
    rows = [(host_usage.make_key("h", "2026-11-30T10", HOST, ME), {"samples": 12}),
            (host_usage.make_key("h", "2026-11-30T10", HOST, OTHER_WRITER), {"samples": 11}),
            (host_usage.make_key("h", "2026-11-30T09", HOST, OTHER_WRITER), {"samples": 12}),
            (host_usage.make_key("h", "2026-11-30T08", "d4" * 32, ME), {"samples": 12}),
            (host_usage.make_key("h", "2026-11-28T08", HOST, ME), {"samples": 12})]
    out = hh.read("boatlore", HOST, kind="h", since="2026-11-29T11",
                  rows=lambda org, kind: iter(rows))
    assert [r["bucket"] for r in out] == ["2026-11-30T09", "2026-11-30T10"]


def test_a_settled_hour_that_cannot_be_saved_yet_is_kept_and_stops_no_other():
    written, locked = {}, {"boatlore"}
    now = [_t("2026-11-30T10:00")]

    async def ask(org, host):
        return 200, _report()

    def write(org, key, payload):
        if org in locked:
            raise RuntimeError("the vault is locked")
        written[(org, key)] = payload

    history = hh.History(ask=ask, hosts=lambda: [("boatlore", HOST), ("toollibrary", HOST)],
                         write=write, remove=lambda org, prefix: 0, keys=lambda org: [],
                         machine=lambda: ME, clock=lambda: now[0])
    asyncio.run(history.sample())
    now[0] = _t("2026-11-30T11:00")
    key = host_usage.make_key("h", "2026-11-30T10", HOST, ME)
    assert asyncio.run(history.sample()) == [key] and list(written) == [("toollibrary", key)]
    locked.clear()
    now[0] += 300
    assert asyncio.run(history.sample()) == [key]
    assert written[("boatlore", key)] == written[("toollibrary", key)] and history.unsaved == {}
