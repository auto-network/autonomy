"""A5 (auto-4w0fb), the logic: the §6.3 capacity rule over injected
measurements, the firecracker block of GET /api/machine/status (§10.2), and
admission in create refusing host-at-capacity with the check and the
measured values."""

from __future__ import annotations

import asyncio
import json

import pytest

from tools.dashboard import remote_api
from tools.fleet.hostsvc import capacity as cap
from tools.fleet.hostsvc import session_api
from tools.fleet.hostsvc.tests.test_session_api import (  # noqa: F401 - fixture
    HOME, HOST, SESSION, _caller, FakeLife, FakeMeasures, _call, _create, _grant, _launch, keys,
)

GIB = 1024


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


@pytest.fixture
def rule(tmp_path):
    measures, clock = FakeMeasures(), Clock()
    return cap.Capacity(measures, state_dir=str(tmp_path / "capacity"), clock=clock), measures, clock


def test_a_host_with_room_admits_and_reports_its_figures(rule):
    capacity, _m, _c = rule
    assert capacity.check("autonomy-developer") is None
    status = capacity.firecracker_status(vms=2)
    assert status["machine_types"] == [{"vcpu": 16, "mem_mib": 16384}, {"vcpu": 32, "mem_mib": 32768}]
    assert status["admits"] == [{"vcpu": 16, "mem_mib": 16384, "ok": True, "check": None},
                                {"vcpu": 32, "mem_mib": 32768, "ok": True, "check": None}]
    assert status["usage"] == {"mem_available_min_15m_mib": 64 * GIB, "reserve_mib": 16 * GIB,
                               "load_15m": 4.0, "threads": 32, "pool_free_pct": 50.0, "vms": 2}


def test_memory_uses_the_lowest_available_in_15_minutes_minus_the_reserve(rule):
    capacity, measures, clock = rule
    measures.mem = 18 * GIB                         # a peak 10 minutes ago
    capacity.sample([])
    clock.t += 600
    measures.mem = 40 * GIB                         # plenty now
    full = capacity.check("w")
    # 18 GiB - 16 GiB reserve = 2 GiB covers the 1 GiB default expectation.
    assert full is None
    measures.mem, clock.t = 16 * GIB + 512, clock.t - 600   # below reserve + 1 GiB
    capacity.sample([])
    clock.t += 600
    measures.mem = 40 * GIB
    full = capacity.check("w")
    assert (full["refusal"], full["check"]) == ("host-at-capacity", "memory")
    assert full["measured"] == {"mem_available_min_15m_mib": 16 * GIB + 512,
                                "reserve_mib": 16 * GIB, "expected_mib": 1024}
    # After the 15-minute window the low sample no longer counts.
    clock.t += cap.MEM_WINDOW_S
    assert capacity.check("w") is None


def test_expected_memory_is_the_workspaces_p90_of_session_peaks_over_7_days(rule):
    capacity, measures, clock = rule
    assert capacity.expected_mib("dev") == cap.DEFAULT_EXPECTED_MIB     # no history: 1 GiB
    for i, peak in enumerate([300, 400, 500, 600, 700, 800, 900, 1000, 3300, 19000]):
        measures.vm_mem[f"fcs-{i}"] = peak
    capacity.sample([{"session": f"s{i}", "vmid": f"fcs-{i}", "workspace": "dev"} for i in range(10)])
    # A session's peak, not its latest reading.
    measures.vm_mem["fcs-0"] = 100
    capacity.sample([{"session": "s0", "vmid": "fcs-0", "workspace": "dev"}])
    assert capacity.expected_mib("dev") == 3300           # nearest-rank p90 of 10
    assert capacity.expected_mib("other") == cap.DEFAULT_EXPECTED_MIB
    measures.mem = 16 * GIB + 3000                         # 3000 MiB over the reserve
    assert capacity.check("dev")["check"] == "memory"
    assert capacity.check("other") is None
    # History older than 7 days is forgotten.
    clock.t += cap.HISTORY_WINDOW_S + 1
    measures.mem = 64 * GIB
    capacity.sample([])
    assert capacity.expected_mib("dev") == cap.DEFAULT_EXPECTED_MIB


def test_cpu_by_load_against_threads_and_disk_by_pool_free(rule):
    capacity, measures, _c = rule
    measures.load = 32.0
    full = capacity.check("w")
    assert (full["check"], full["measured"]) == ("cpu", {"load_15m": 32.0, "threads": 32})
    measures.load, measures.pool_free = 31.9, 10.0
    full = capacity.check("w")
    assert (full["check"], full["measured"]) == ("disk", {"pool_free_pct": 10.0, "min_pct": 10.0})
    status = capacity.firecracker_status(vms=0)
    assert [a["ok"] for a in status["admits"]] == [False, False]
    assert {a["check"] for a in status["admits"]} == {"disk"}


def test_the_checks_run_in_order_memory_cpu_disk(rule):
    capacity, measures, _c = rule
    measures.mem, measures.load, measures.pool_free = 0, 99.0, 0.0
    assert capacity.check("w")["check"] == "memory"
    measures.mem = 64 * GIB
    assert capacity.check("w")["check"] == "cpu"


def test_an_unreadable_vm_memory_is_logged_naming_the_vm_and_skipped(rule, caplog):
    capacity, measures, _c = rule
    measures.vm_mem["fcs-0"] = OSError("No such file: memory.current")
    measures.vm_mem["fcs-1"] = 2000
    with caplog.at_level("ERROR", logger="tools.fleet.hostsvc.capacity"):
        capacity.sample([{"session": "s0", "vmid": "fcs-0", "workspace": "dev"},
                         {"session": "s1", "vmid": "fcs-1", "workspace": "dev"}])
    assert any("fcs-0" in r.getMessage() and "s0" in r.getMessage() for r in caplog.records)
    assert capacity.expected_mib("dev") == 2000          # fcs-0 skipped, fcs-1 kept


def test_a_corrupt_history_refuses_rather_than_reading_as_empty(rule):
    capacity, _m, _c = rule
    import os

    os.makedirs(capacity.state_dir, exist_ok=True)
    with open(capacity._history_path(), "w") as f:
        f.write("{not json")
    full = capacity.check("dev")
    assert (full["refusal"], full["check"]) == ("capacity-history-unreadable", None)
    assert capacity._history_path() in full["error"]
    admits = capacity.firecracker_status(vms=0)["admits"]
    assert [(a["ok"], a.get("refusal")) for a in admits] == [
        (False, "capacity-history-unreadable")] * 2


def test_live_measures_read_the_vm_cgroup_as_the_resource_monitor_does(tmp_path, monkeypatch):
    from tools.dashboard import machine_resources

    vm = tmp_path / "fcs-3"
    vm.mkdir()
    (vm / "memory.current").write_text(str(3 * 1024 ** 3))
    (vm / "memory.stat").write_text("anon 1\ninactive_file %d\nactive_file 5\n" % (1024 ** 3))
    measures = cap.Measures(cgroup_parent=str(tmp_path))
    assert measures.vm_memory_mib("fcs-3") == 2 * 1024      # usage minus inactive_file
    with pytest.raises(OSError):
        measures.vm_memory_mib("fcs-missing")
    monkeypatch.setattr(machine_resources, "_meminfo", lambda: {"MemAvailable": 5 * 1024 ** 3})
    assert measures.mem_available_mib() == 5 * 1024
    monkeypatch.setattr(machine_resources, "_meminfo", lambda: {})
    with pytest.raises(OSError):
        measures.mem_available_mib()


def test_available_memory_counts_what_the_zfs_arc_would_give_back(tmp_path, monkeypatch):
    """SJC-3/SJC-4, 2026-11-30: the kernel counts the ARC as used, and the
    hosts held ~20 GB of it above its floor that the rule could not see. The
    ARC's size above c_min is available; a host without ZFS adds nothing."""
    from tools.dashboard import machine_resources

    arc = tmp_path / "arcstats"
    arc.write_text("12 1 0x01 123 33456 1 2\nname type data\n"
                   f"hits 4 99\nsize 4 {24 * 1024 ** 3}\nc_min 4 {4 * 1024 ** 3}\n")
    monkeypatch.setattr(machine_resources, "_meminfo", lambda: {"MemAvailable": 13 * 1024 ** 3})
    assert cap.Measures(arcstats=str(arc)).mem_available_mib() == (13 + 20) * 1024
    arc.write_text("x\nname type data\nsize 4 1\nc_min 4 5\n")      # below its floor
    assert cap.Measures(arcstats=str(arc)).mem_available_mib() == 13 * 1024
    assert cap.Measures(arcstats=str(tmp_path / "none")).mem_available_mib() == 13 * 1024


def test_a_named_launch_runs_when_it_physically_fits(rule):
    """Operator ruling, 2026-11-30: a launch pinned to this host is not held
    to auto-placement's 15-minute window, 16 GB reserve or load check. It
    needs the available memory now, minus a 4 GB floor, to cover its
    expected memory, and a pool that is not full."""
    capacity, measures, clock = rule
    measures.mem = 14 * GIB                     # SJC-3 at 03:00: under the reserve
    capacity.sample([])
    measures.load = 40.0
    assert capacity.check("w")["check"] == "memory"
    assert capacity.check("w", named=True) is None
    measures.mem = 4 * GIB + 512                # the floor and 1 GiB do not fit
    full = capacity.check("w", named=True)
    assert (full["refusal"], full["check"]) == ("host-at-capacity", "memory")
    assert full["measured"] == {"mem_available_mib": 4 * GIB + 512, "floor_mib": 4 * GIB,
                                "expected_mib": 1024}
    measures.mem, measures.pool_free = 40 * GIB, 5.0
    assert capacity.check("w", named=True)["check"] == "disk"


def test_create_marked_named_is_admitted_where_auto_placement_would_refuse(keys, host):
    _service, life, measures, app = host
    measures.mem = 14 * GIB
    launch = _launch(_grant(keys))
    status, body = _create(app, launch)
    assert (status, body["check"]) == (409, "memory")
    assert _create(app, {**launch, "named": True})[0] == 202


def test_the_history_survives_a_restart(rule, tmp_path):
    capacity, measures, clock = rule
    measures.vm_mem["fcs-0"] = 5000
    capacity.sample([{"session": "s", "vmid": "fcs-0", "workspace": "dev"}])
    again = cap.Capacity(measures, state_dir=capacity.state_dir, clock=clock)
    assert again.expected_mib("dev") == 5000


# ── in the host service ───────────────────────────────────────────────────


@pytest.fixture
def host(tmp_path, rule):
    capacity, measures, _clock = rule
    life = FakeLife()
    service = session_api.SessionService(life, host_machine_pub=HOST,
                                         state_dir=str(tmp_path / "state"), capacity=capacity)
    return service, life, measures, session_api.make_app(service)


def test_create_is_refused_host_at_capacity_naming_the_check_and_retried_later(keys, host):
    _service, life, measures, app = host
    measures.load = 40.0
    launch = _launch(_grant(keys))
    status, body = _create(app, launch)
    assert (status, body["refusal"], body["check"]) == (409, "host-at-capacity", "cpu")
    assert body["measured"] == {"load_15m": 40.0, "threads": 32}
    assert life.starts == []
    # Not remembered: the same operation is admitted once there is room.
    measures.load = 2.0
    assert _create(app, launch)[0] == 202


def test_status_carries_the_firecracker_block(keys, host):
    _service, _life, measures, app = host
    _create(app, _launch(_grant(keys)))
    status, body = _call(app, "GET", "/api/machine/status")
    assert status == 200
    assert body["machine_pub"] == HOST and body["active"] == 1 and "resources" in body
    fc = body["firecracker"]
    assert [a["ok"] for a in fc["admits"]] == [True, True] and fc["usage"]["vms"] == 1
    measures.pool_free = 5.0
    fc = _call(app, "GET", "/api/machine/status")[1]["firecracker"]
    assert [a["check"] for a in fc["admits"]] == ["disk", "disk"]


def test_the_status_admits_a_named_workspace_by_its_own_history(keys, host):
    service, _life, measures, app = host
    measures.vm_mem["fcs-0"] = 20 * GIB
    service.capacity.sample([{"session": "s", "vmid": "fcs-0", "workspace": "big"}])
    measures.mem = 16 * GIB + 4 * GIB
    by_default = _call(app, "GET", "/api/machine/status")[1]["firecracker"]["admits"][0]
    for_big = asyncio.run(_status(app, "workspace=big"))["firecracker"]["admits"][0]
    assert by_default["ok"] is True and (for_big["ok"], for_big["check"]) == (False, "memory")


async def _status(app, query):
    reply = await remote_api.dispatch(app, {"method": "GET", "path": "/api/machine/status",
                                            "query": query, "headers": {}},
                                      _caller(),
                                      None)
    messages = [m async for m in reply]
    return json.loads(b"".join(messages[1:]))


def test_create_with_a_corrupt_history_is_refused_naming_the_file(keys, host):
    service, life, _measures, app = host
    import os

    os.makedirs(service.capacity.state_dir, exist_ok=True)
    with open(service.capacity._history_path(), "w") as f:
        f.write("garbage")
    status, body = _create(app, _launch(_grant(keys)))
    assert (status, body["refusal"]) == (500, "capacity-history-unreadable")
    assert service.capacity._history_path() in body["error"]
    assert life.starts == []


# ── review items of 2026-11-20 (auto-4w0fb: L15) ────────────────────────────

def test_the_15_minute_window_survives_a_restart(rule):
    """§6.3: the lowest MemAvailable of the last 15 minutes, a host-service
    restart included; samples older than the window are not kept."""
    capacity, measures, clock = rule
    measures.mem = 20 * GIB
    capacity.sample([])
    clock.t += 600
    measures.mem = 60 * GIB
    capacity.sample([])
    again = cap.Capacity(measures, state_dir=capacity.state_dir, clock=clock)
    assert again.mem_available_min_15m_mib() == 20 * GIB
    clock.t += 400                                    # the first sample is now 16 min old
    later = cap.Capacity(measures, state_dir=capacity.state_dir, clock=clock)
    assert later.mem_available_min_15m_mib() == 60 * GIB


def test_an_unreadable_samples_file_refuses_and_is_never_rewritten(keys, host):
    """A corrupt window is not taken as empty (trace ruling on 83965547a):
    the memory check refuses capacity-unmeasurable naming the file, sampling
    leaves it as it is, and once it reads again the rule admits."""
    import os

    service, life, measures, app = host
    capacity = service.capacity
    os.makedirs(capacity.state_dir, exist_ok=True)
    with open(capacity._samples_path(), "w") as f:
        f.write("garbage")
    again = cap.Capacity(measures, state_dir=capacity.state_dir, clock=capacity.clock)
    refusal = again.check("autonomy-developer")
    assert (refusal["refusal"], refusal["check"]) == (cap.UNMEASURABLE, "memory")
    assert again._samples_path() in refusal["error"]
    with pytest.raises(OSError):
        again.sample([])
    with open(again._samples_path()) as f:
        assert f.read() == "garbage"
    service.capacity = again
    status, body = _create(app, _launch(_grant(keys)))
    assert (status, body["refusal"], body["check"]) == (500, cap.UNMEASURABLE, "memory")
    os.unlink(again._samples_path())
    assert again.check("autonomy-developer") is None
    assert _create(app, _launch(_grant(keys)))[0] == 202


@pytest.mark.parametrize("which,check,exc", [
    ("mem_available_mib", "memory", OSError("MemAvailable not in /proc/meminfo")),
    ("load_15m", "cpu", OSError("no loadavg")),
    ("pool_free_pct", "disk", __import__("subprocess").CalledProcessError(
        1, ["zpool", "list"], stderr="cannot open 'data': no such pool")),
    ("pool_free_pct", "disk", IndexError("list index out of range")),
])
def test_a_measurement_that_fails_is_a_typed_refusal_naming_its_check(
        keys, host, which, check, exc):
    """Register P7: /proc or zpool failing refuses capacity-unmeasurable
    with the check, never an untyped 500; status shows it; a retry may
    succeed once the host measures again."""
    service, life, measures, app = host

    def broken():
        raise exc

    setattr(measures, which, broken)
    refusal = service.capacity.check("autonomy-developer")
    assert (refusal["refusal"], refusal["check"]) == (cap.UNMEASURABLE, check)
    launch = _launch(_grant(keys))
    status, body = _create(app, launch)
    assert (status, body["refusal"], body["check"]) == (500, cap.UNMEASURABLE, check)
    assert type(exc).__name__ in body["error"] and life.starts == []
    status, reply = _call(app, "GET", "/api/machine/status")
    fc = reply["firecracker"]
    assert status == 200
    assert [(a["ok"], a["check"], a.get("refusal")) for a in fc["admits"]] == \
        [(False, check, cap.UNMEASURABLE)] * 2
    figure = {"memory": "mem_available_min_15m_mib", "cpu": "load_15m",
              "disk": "pool_free_pct"}[check]
    assert fc["usage"][figure] is None
    delattr(measures, which)                          # the class's measurement again
    assert _create(app, launch)[0] == 202
