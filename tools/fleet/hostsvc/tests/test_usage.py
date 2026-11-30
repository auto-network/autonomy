"""GET /api/machine/usage: what this host's disk, memory and CPU are used by,
attributed by organization and member (auto-6ojyn)."""

from __future__ import annotations

import subprocess

import pytest

from tools.fleet.hostsvc import session_api, usage
from tools.fleet.hostsvc.tests.test_session_api import FakeLife, FakeMeasures, capacity_for

A = "a0" * 32          # the caller's organization
B = "b1" * 32          # another organization on the same host
GIB = 1024 ** 3
PERSONA_A = "3e" * 32
PERSONA_B = "7c" * 32


@pytest.mark.parametrize("name, expected", [
    ("data/fc/golden/session-builder-c1825492a12a", ("builder_images", None, "session-builder-c1825492a12a")),
    ("data/fc/golden/node-docker-c7377c6a1dbf5", ("node_images", None, "node-docker-c7377c6a1dbf5")),
    ("data/fc/golden/node-2026.10.02-9fe288e2", ("node_images", None, "node-2026.10.02-9fe288e2")),
    (f"data/fc/golden/{A}/widgets-5c1e2a3b4d5f", ("workspace_images", A, "widgets-5c1e2a3b4d5f")),
    ("data/fc/golden/widgets", ("workspace_images", None, "widgets")),
    (f"data/fc/golden/{A}", None),
    ("data/fc/golden", None),
    ("data/fc/session/disk/677741b8-6444-4f66-87df-686bfb483f4d",
     ("session_disks", None, "677741b8-6444-4f66-87df-686bfb483f4d")),
    ("data/fc/session/run/fcs-1", ("run", None, "fcs-1")),
    ("data/fc/session/run/fcs-1/root", None),
    ("data/fc/vm/vm12", ("test_node_vms", None, "vm12")),
    (f"data/fc/folders/{A}/workbench", ("folders", A, "workbench")),
    (f"data/fc/folders-img/{A}/workbench", ("folders", A, "workbench")),
    (f"data/fc/folders-img/{A}/workbench/m0123456789abcdef", None),
    ("data/fc/guest/g-0123456789abcdef", ("drives", None, "g-0123456789abcdef")),
    ("data/fc/platform/p-85eef0964eda", ("drives", None, "p-85eef0964eda")),
    ("data/docker", ("docker", None, "docker")),
    ("data/docker/0ao8cdccs4fr6q4dpdjnhbb1m", None),
])
def test_each_dataset_is_one_kind_and_owner(name, expected):
    assert usage.classify(name) == expected


@pytest.mark.parametrize("text, expected", [
    ("42.14GB", 42_140_000_000), ("914.8kB", 914_800), ("0B", 0),
    ("12.6GB (29%)", 12_600_000_000), ("57.97GB (100%)", 57_970_000_000)])
def test_docker_sizes_read_as_docker_prints_them(text, expected):
    assert usage.docker_bytes(text) == expected


DATASETS = {
    "data/fc": 0, "data/fc/golden": 0,
    "data/fc/golden/session-builder-c1825492a12a": 26 * GIB,
    "data/fc/golden/node-docker-c7377c6a1dbf5": 36 * GIB,
    f"data/fc/golden/{A}": 6 * GIB,
    f"data/fc/golden/{A}/widgets-5c1e2a3b4d5f": 3 * GIB,
    f"data/fc/golden/{B}/gadgets-aaaaaaaaaaaa": 3 * GIB,
    "data/fc/session/disk/disk-a": 2 * GIB,          # the caller's running session
    "data/fc/session/disk/disk-a2": 1 * GIB,         # the caller's stopped session
    "data/fc/session/disk/disk-b": 4 * GIB,          # another organization's
    "data/fc/session/disk/disk-orphan": 1 * GIB,     # no record names it
    "data/fc/session/run/fcs-0": 5 * GIB,
    "data/fc/session/run/fcs-1": 7 * GIB,
    f"data/fc/folders/{A}/workbench": GIB // 2,
    f"data/fc/folders-img/{A}/workbench": GIB // 4,
    f"data/fc/folders/{B}/storage": GIB,
    "data/fc/guest/g-0123456789abcdef": 64 * 1024 ** 2,
    "data/docker": 46 * GIB,
}
POOL_ALLOC = 200 * GIB
DOCKER_DF = ("Images\t97\t42.14GB\t12.6GB (29%)\nContainers\t1\t914.8kB\t0B (0%)\n"
             "Local Volumes\t73\t57.97GB\t57.97GB (100%)\nBuild Cache\t1352\t49.12GB\t8.699GB\n")


class UsageLife:
    """The host as usage reads it: zfs, zpool, docker and du answers, two
    running VMs (one per organization) with their cgroups."""

    def __init__(self, tmp):
        self.cgroup_parent = str(tmp / "cgroup")
        self.calls = []
        for vmid, usec, mem in (("fcs-0", 1_000_000, 3 * GIB), ("fcs-1", 2_000_000, 5 * GIB)):
            d = tmp / "cgroup" / vmid
            d.mkdir(parents=True)
            (d / "cpu.stat").write_text(f"usage_usec {usec}\nuser_usec 0\n")
            (d / "memory.current").write_text(f"{mem}\n")
            (d / "memory.stat").write_text("inactive_file 0\n")

    def status(self):
        return [{"session": "auto-a", "vmid": "fcs-0", "running": True},
                {"session": "auto-b", "vmid": "fcs-1", "running": True}]

    def run(self, argv, check=True):
        self.calls.append(argv)
        if argv[:2] == ["zfs", "list"]:
            root = argv[-1]
            out = "".join(f"{n}\t{u}\n" for n, u in DATASETS.items()
                          if n == root or n.startswith(root + "/"))
        elif argv[:2] == ["zpool", "list"]:
            out = f"{2000 * GIB}\t{POOL_ALLOC}\t{2000 * GIB - POOL_ALLOC}\n"
        elif "docker" in argv:
            out = DOCKER_DF
        elif "du" in argv:
            out = f"{1600 * 1024 ** 2}\t{argv[-1]}\n"
        else:
            raise AssertionError(argv)
        return subprocess.CompletedProcess(argv, 0, out, "")


def _record(org, persona, workspace, disk_id, *, stopped=False):
    record = {"created_at": 1000.0, "grant": {
        "org": org, "persona_pub": persona, "workspace": workspace,
        "size": {"vcpu": 16, "mem_mib": 16384},
        "disk": {"session_disk_id": disk_id, "session_gib": 16, "scratch_gib": 64}}}
    if stopped:
        record["stopped"] = {"status": "killed", "kept": f"data/fc/session/disk/{disk_id}"}
    return record


RECORDS = [("auto-a", _record(A, PERSONA_A, "widgets", "disk-a")),
           ("auto-a2", _record(A, PERSONA_A, "widgets", "disk-a2", stopped=True)),
           ("auto-b", _record(B, PERSONA_B, "gadgets", "disk-b")),
           ("auto-gone", _record(A, PERSONA_A, "widgets", "disk-destroyed", stopped=True))]


@pytest.fixture
def host(tmp_path):
    """A Usage over UsageLife whose sleep advances the clock 2 s and moves
    the counters: the host busy 32 of 128 cores, fcs-0 at 1.5 cores, fcs-1 at 4."""
    life = UsageLife(tmp_path)
    proc = tmp_path / "proc"
    proc.mkdir()
    (proc / "meminfo").write_text("MemTotal:       131072000 kB\nMemAvailable:    65536000 kB\n")
    stat = proc / "stat"
    # user nice system idle iowait irq softirq steal: total 1000, idle 800
    stat.write_text("cpu  150 0 50 750 50 0 0 0 0 0\n")
    arc = tmp_path / "arcstats"
    arc.write_text("13 1 0x01 1 2 3 4\nname type data\n"
                   f"size 4 {24 * GIB}\nc_min 4 {4 * GIB}\n")
    measures = FakeMeasures()
    measures.arcstats = str(arc)
    now = [5000.0]

    def sleep(seconds):
        now[0] += 2.0
        # +1000 ticks, 250 of them busy: 128 * 0.25 = 32 cores busy
        stat.write_text("cpu  350 0 100 1450 100 0 0 0 0 0\n")
        for vmid, usec in (("fcs-0", 1_000_000 + 3_000_000), ("fcs-1", 2_000_000 + 8_000_000)):
            (tmp_path / "cgroup" / vmid / "cpu.stat").write_text(f"usage_usec {usec}\n")

    report = usage.Usage(life, lambda: RECORDS, measures, clock=lambda: now[0], sleep=sleep,
                         proc=str(proc), root_fs=str(tmp_path))
    return report, life


def test_the_callers_sessions_carry_org_member_and_workspace_and_others_are_one_aggregate(
        host, monkeypatch):
    monkeypatch.setattr(usage.os, "cpu_count", lambda: 128)
    report, _life = host
    out = report.report(A)
    rows = {s["session"]: s for s in out["sessions"]}
    assert set(rows) == {"auto-a", "auto-a2"}            # auto-gone holds nothing here
    assert rows["auto-a"] == {
        "session": "auto-a", "org": A, "persona_pub": PERSONA_A, "workspace": "widgets",
        "state": "running", "created_at": 1000.0, "vcpu": 16, "mem_mib": 16384,
        "cpu_cores": 1.5, "mem_bytes": 3 * GIB,
        "disk": {"session_disk": 2 * GIB, "run": 5 * GIB}}
    assert rows["auto-a2"]["state"] == "stopped"
    assert rows["auto-a2"]["disk"] == {"session_disk": GIB, "run": 0}
    assert rows["auto-a2"]["cpu_cores"] is None and rows["auto-a2"]["mem_bytes"] is None
    # the other organization: counts and sums, never its session, member or workspace
    assert out["other_orgs"] == {"sessions": 1, "running": 1, "vcpu": 16, "mem_mib": 16384,
                                 "mem_bytes": 5 * GIB, "cpu_cores": 4.0, "disk_bytes": 11 * GIB}
    assert PERSONA_B not in repr(out) and "gadgets" not in repr(out) and "auto-b" not in repr(out)


def test_disk_by_kind_matches_the_datasets_and_hides_other_organizations_items(host):
    report, _life = host
    kinds = report.report(A)["disk"]["kinds"]
    assert kinds["builder_images"]["bytes"] == 26 * GIB
    assert kinds["node_images"]["items"] == [{"name": "node-docker-c7377c6a1dbf5", "bytes": 36 * GIB}]
    ws = kinds["workspace_images"]
    assert (ws["bytes"], ws["count"]) == (6 * GIB, 2)
    assert ws["items"] == [{"name": "widgets-5c1e2a3b4d5f", "bytes": 3 * GIB, "org": A}]
    assert ws["other_orgs"] == {"bytes": 3 * GIB, "count": 1}
    disks = kinds["session_disks"]
    assert disks["bytes"] == 8 * GIB and disks["other_orgs"] == {"bytes": 4 * GIB, "count": 1}
    assert {i["name"]: i.get("session") for i in disks["items"]} == {
        "disk-a": "auto-a", "disk-a2": "auto-a2", "disk-orphan": None}
    assert kinds["run"]["other_orgs"] == {"bytes": 7 * GIB, "count": 1}
    assert kinds["folders"]["items"] == [{"name": "workbench", "bytes": GIB // 2, "org": A},
                                         {"name": "workbench", "bytes": GIB // 4, "org": A}]
    assert kinds["drives"]["bytes"] == 64 * 1024 ** 2
    assert kinds["docker"]["bytes"] == 46 * GIB
    assert kinds["docker"]["breakdown"]["build_cache"] == {
        "bytes": 49_120_000_000, "reclaimable": 8_699_000_000, "count": 1352}
    classified = sum(u for n, u in DATASETS.items() if usage.classify(n))
    assert kinds["other"]["bytes"] == POOL_ALLOC - classified
    assert sum(k["bytes"] for k in kinds.values()) == POOL_ALLOC


def test_memory_and_cpu_by_consumer(host, monkeypatch):
    monkeypatch.setattr(usage.os, "cpu_count", lambda: 128)
    report, _life = host
    out = report.report(A)
    mem = out["memory"]
    used = (131072000 - 65536000) * 1024
    assert mem["consumers"] == {"sessions": 3 * GIB, "other_orgs": 5 * GIB, "arc": 24 * GIB,
                                "host": used - 8 * GIB - 24 * GIB}
    assert mem["arc_reclaimable_bytes"] == 20 * GIB
    cpu = out["cpu"]
    assert cpu["interval_s"] == 2.0
    assert cpu["consumers"] == {"sessions": 1.5, "other_orgs": 4.0, "host": 32 - 5.5}
    assert cpu["idle"] == 96.0


def test_a_caller_of_no_organization_sees_every_session_as_aggregate(host):
    report, _life = host
    out = report.report(None)
    assert out["sessions"] == [] and out["other_orgs"]["sessions"] == 3


def test_the_directories_are_read_at_most_every_five_minutes(host):
    report, life = host
    report.report(A)
    report.report(A)
    assert sum(1 for argv in life.calls if "du" in argv) == len(usage.FILES)


def test_the_route_answers_the_calling_organization(tmp_path, monkeypatch):
    service = session_api.SessionService(FakeLife(), host_machine_pub="aa" * 32,
                                         state_dir=str(tmp_path), capacity=capacity_for(tmp_path))
    seen = []
    monkeypatch.setattr(service, "usage", lambda org: seen.append(org) or {"ok": True})
    from tools.fleet.hostsvc.tests.test_session_api import ORG, _call
    status, body = _call(session_api.make_app(service), "GET", "/api/machine/usage")
    assert (status, body, seen) == (200, {"ok": True}, [ORG])


def test_the_status_disk_meter_reads_the_pool(tmp_path):
    service = session_api.SessionService(FakeLife(), host_machine_pub="aa" * 32,
                                         state_dir=str(tmp_path),
                                         capacity=capacity_for(tmp_path, FakeMeasures(pool_free=25.0)))
    resources = service.status()["resources"]
    assert (resources["disk_total_gb"], resources["disk_free_gb"]) == (2000.0, 500.0)
