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
    HOME, HOST, SESSION, FakeLife, _call, _create, _grant, _launch, keys,
)

GIB = 1024


class FakeMeasures:
    def __init__(self, mem=64 * GIB, load=4.0, threads=32, pool_free=50.0):
        self.mem, self.load, self.threads_, self.pool_free = mem, load, threads, pool_free
        self.vm_mem: dict[str, int] = {}

    def mem_available_mib(self):
        return self.mem

    def load_15m(self):
        return self.load

    def threads(self):
        return self.threads_

    def pool_free_pct(self):
        return self.pool_free

    def vm_memory_mib(self, vmid):
        return self.vm_mem.get(vmid)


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
                                      remote_api.RemoteCaller(remote_api.FLEET, machine_pub=HOME),
                                      None)
    messages = [m async for m in reply]
    return json.loads(b"".join(messages[1:]))
