"""Machine chooser and remote Active cards, backend (bead auto-mje3g):
resource sampling, the launch targets list, remote session rows and the
viewer's explicit unreachable signal."""

from __future__ import annotations

import asyncio

import pytest

from tools.dashboard import (
    fleet_machines,
    machine_resources,
    remote_view,
    server,
    session_presence,
)
from tools.dashboard.dao import dashboard_db

HOME = session_presence.LocalMachine("a1" * 32, "a2" * 32)
SJC = "b1" * 32
ROSTER = {HOME.machine_pub: "a2" * 32, SJC: "b2" * 32}
NAMES = {"a2" * 32: "home", "b2" * 32: "sjc-2"}


@pytest.fixture(autouse=True)
def _fresh_cache(monkeypatch):
    # No organization host unless a test names one (auto-yhsbs.7).
    monkeypatch.setattr(fleet_machines, "org_hosts", lambda orgs=None: [])
    fleet_machines._cache.clear()
    fleet_machines._inflight.clear()
    yield
    fleet_machines._cache.clear()


# ── sampling ────────────────────────────────────────────────────────────────


def _meminfo(tmp_path, total_kb, avail_kb):
    p = tmp_path / "meminfo"
    p.write_text(f"MemTotal: {total_kb} kB\nMemFree: 1 kB\nMemAvailable: {avail_kb} kB\n")
    return p


def test_sample_reads_meminfo_disk_and_load(tmp_path):
    out = machine_resources.sample(
        tmp_path, meminfo=_meminfo(tmp_path, 32 * 1024 * 1024, 12 * 1024 * 1024),
        cgroup=tmp_path / "no-cgroup")
    assert out["ram_total_gb"] == 32.0 and out["ram_free_gb"] == 12.0
    assert out["ram_limited"] is False
    assert out["disk_total_gb"] > 0 and out["cpus"] >= 1
    assert isinstance(out["load_1m"], float)


def test_a_cgroup_memory_limit_is_the_total(tmp_path):
    cg = tmp_path / "cg"
    cg.mkdir()
    (cg / "memory.max").write_text(str(8 * 1024 ** 3))
    (cg / "memory.current").write_text(str(3 * 1024 ** 3))
    out = machine_resources.sample(
        tmp_path, meminfo=_meminfo(tmp_path, 64 * 1024 * 1024, 40 * 1024 * 1024), cgroup=cg)
    assert (out["ram_total_gb"], out["ram_free_gb"], out["ram_limited"]) == (8.0, 5.0, True)


def test_reclaimable_file_cache_counts_as_free_under_a_limit(tmp_path):
    cg = tmp_path / "cg"
    cg.mkdir()
    (cg / "memory.max").write_text(str(8 * 1024 ** 3))
    (cg / "memory.current").write_text(str(6 * 1024 ** 3))
    (cg / "memory.stat").write_text(f"anon 1\ninactive_file {2 * 1024 ** 3}\nactive_file 5\n")
    out = machine_resources.sample(
        tmp_path, meminfo=_meminfo(tmp_path, 64 * 1024 * 1024, 40 * 1024 * 1024), cgroup=cg)
    assert out["ram_free_gb"] == 4.0


def test_an_unlimited_cgroup_leaves_meminfo(tmp_path):
    cg = tmp_path / "cg"
    cg.mkdir()
    (cg / "memory.max").write_text("max")
    (cg / "memory.current").write_text("1")
    out = machine_resources.sample(
        tmp_path, meminfo=_meminfo(tmp_path, 16 * 1024 * 1024, 4 * 1024 * 1024), cgroup=cg)
    assert out["ram_total_gb"] == 16.0 and out["ram_limited"] is False


# ── the ops ─────────────────────────────────────────────────────────────────


def test_status_is_the_far_machines_own_route_through_the_remote_api(monkeypatch):
    from tools.dashboard import api_auth, fleet_enrollment_routes
    from tools.dashboard.tests import remote_loopback as loop

    monkeypatch.setattr(fleet_enrollment_routes, "_reachability_cache", None)     # another test's dashboard leaves its own
    monkeypatch.setattr(session_presence, "local_machine", lambda: HOME)
    monkeypatch.setattr(session_presence, "_machine_names", lambda: NAMES)
    monkeypatch.setattr(dashboard_db, "get_live_sessions", lambda: [{}, {}, {}])
    monkeypatch.setattr(machine_resources, "sample", lambda: {"ram_free_gb": 1.5})
    monkeypatch.setattr(api_auth, "require_global_api_authority", lambda request: None)
    monkeypatch.setattr(server, "_resolved_dispatch_limits", lambda: {"bead_max_concurrent": 2})
    calls = []
    loop.install(monkeypatch, server.app, calls=calls)
    reply = asyncio.run(fleet_machines.remote_status(SJC))
    assert reply == {"v": 1, "ok": True, "result": {
        "discovery": None,  # this test process holds no reachability cache
        "machine_pub": HOME.machine_pub, "machine_id": HOME.machine_id, "label": "home",
        "active": 3, "live_sessions": 3, "resources": {"ram_free_gb": 1.5},
        "dispatch_limits": {"bead_max_concurrent": 2}}}
    assert calls == [("fleet", SJC, "GET", "/api/machine/status")]


def test_a_signed_out_machine_tells_its_peer_why_over_the_remote_api(monkeypatch):
    """auto-2a69z: SJC-2's registry refused it, so Home cannot discover it.
    Its own status, read through the remote API (the relay, not the
    registry), carries the refusal, and Home's pause watch reads it as the
    reason -- the only way "sign in on SJC-2" is ever said on Home."""
    from tools.dashboard import api_auth, fleet_pause_watch
    from tools.dashboard.tests import remote_loopback as loop
    from tools.network import fleet_verdict

    body = '{"error":"cert_expired"}'
    monkeypatch.setattr(session_presence, "local_machine", lambda: HOME)
    monkeypatch.setattr(session_presence, "_machine_names", lambda: NAMES)
    monkeypatch.setattr(dashboard_db, "get_live_sessions", lambda: [])
    monkeypatch.setattr(machine_resources, "sample", lambda: {})
    monkeypatch.setattr(api_auth, "require_global_api_authority", lambda request: None)
    monkeypatch.setattr(server, "_resolved_dispatch_limits", lambda: {})
    monkeypatch.setattr(fleet_verdict, "_local_discovery_state", lambda: {
        "cred": {"state": "active"},
        "announce": {"at": 1.0, "ok": False, "http_status": 403, "body": body,
                     "error": "HTTPStatusError", "addrs": ["ws://private:9410"]},
        "lookup": {"at": 1.0, "ok": False, "resolved": 0, "of": 1,
                   "errors": {"b" * 64: {"http_status": 403, "body": body}}},
    })
    loop.install(monkeypatch, server.app, calls=[])
    said = asyncio.run(fleet_pause_watch._ask(SJC))
    assert said["ok"] is True
    assert said["refusal"] == {"step": "announce", "http_status": 403,
                               "detail": f"HTTP 403: {body}"}
    reply = asyncio.run(fleet_machines.remote_status(SJC))
    summary = reply["result"]["discovery"]
    assert summary["announce"] == {"at": 1.0, "ok": False, "http_status": 403}
    assert "ws://private" not in str(summary)  # no addresses leave the machine


def test_a_peer_whose_status_call_fails_has_no_reason(monkeypatch):
    from tools.dashboard import fleet_pause_watch

    async def refused(pub, timeout=None):
        return {"v": 1, "ok": False, "refusal": "slot-lookup-failed", "detail": "no slot"}

    monkeypatch.setattr(fleet_machines, "remote_status", refused)
    said = asyncio.run(fleet_pause_watch._ask(SJC))
    assert said["ok"] is False and "slot-lookup-failed" in said["error"]


# ── Home: launch targets and remote rows ────────────────────────────────────


@pytest.fixture
def home(monkeypatch):
    monkeypatch.setattr(fleet_machines, "_context",
                        lambda: (HOME, ROSTER, NAMES, {SJC: 1_800_000_000}))
    monkeypatch.setattr(dashboard_db, "get_live_sessions", lambda: [{}, {}])
    monkeypatch.setattr(machine_resources, "sample",
                        lambda: {"ram_free_gb": 11.6, "ram_total_gb": 31.2,
                                 "disk_free_gb": 184.0, "load_1m": 3.1, "cpus": 16})
    from types import SimpleNamespace

    state = SimpleNamespace(calls=[], replies={})

    async def fake_status(machine, *, timeout=15.0, target=None):
        state.calls.append((machine, "status"))
        return state.replies["status"]

    monkeypatch.setattr(fleet_machines, "remote_status", fake_status)
    return state


def test_launch_targets_put_this_machine_first_and_ask_the_rest(home):
    home.replies = {"status": {"v": 1, "ok": True, "result": {
        "live_sessions": 2, "resources": {"ram_free_gb": 47.3, "disk_free_gb": 812.0,
                                          "load_1m": 1.4, "cpus": 32}}}}
    targets = asyncio.run(fleet_machines.launch_targets())
    assert [t["label"] for t in targets] == ["home", "sjc-2"]
    assert targets[0]["local"] is True and targets[0]["live_sessions"] == 2
    assert targets[0]["ram_free_gb"] == 11.6
    assert targets[1] == {"machine_pub": SJC, "label": "sjc-2", "local": False,
                          "reachable": True, "state": "reachable", "unreachable_since": None,
                          "live_sessions": 2, "ram_free_gb": 47.3,
                          "disk_free_gb": 812.0, "load_1m": 1.4, "cpus": 32}
    assert home.calls == [(SJC, "status")]


def test_an_unanswering_machine_is_unreachable_since_its_last_pull(home):
    home.replies = {"status": {"v": 1, "ok": False,
                                            "refusal": "destination-slot-absent"}}
    targets = asyncio.run(fleet_machines.launch_targets())
    assert targets[1]["reachable"] is False and targets[1]["state"] == "unreachable"
    assert targets[1]["unreachable_since"] == 1_800_000_000
    assert targets[1]["refusal"] == "destination-slot-absent"


@pytest.mark.parametrize("refusal, at", [
    ("session-control-not-negotiated", "local"),
    ("session-control-not-granted", "local"),
    ("session-control-not-granted", "peer"),
    ("peer-scope-missing", "peer"),
    ("own-delegation-expired", "local"),
])
def test_a_missing_capability_or_grant_is_not_enabled_not_unreachable(home, refusal, at):
    home.replies = {"status": {"v": 1, "ok": False, "refusal": refusal,
                               "detail": "why", "at": at}}
    targets = asyncio.run(fleet_machines.launch_targets())
    # The code, its detail and where it was decided all reach the chooser.
    assert (targets[1]["state"], targets[1]["reason"], targets[1]["detail"],
            targets[1]["at"]) == ("not_enabled", refusal, "why", at)


@pytest.mark.parametrize("refusal", [
    "destination-slot-absent", "slot-lookup-failed", "handshake-timeout",
    "reply-timeout", "peer-closed-in-handshake", "connector-call-failed",
])
def test_a_machine_that_cannot_be_reached_is_unreachable(home, refusal):
    home.replies = {"status": {"v": 1, "ok": False, "refusal": refusal}}
    targets = asyncio.run(fleet_machines.launch_targets())
    assert (targets[1]["state"], targets[1]["reason"]) == ("unreachable", refusal)


def test_concurrent_and_repeated_asks_share_one_request(home):
    home.replies = {"status": {"v": 1, "ok": True, "result": {"live_sessions": 1}}}

    async def run():
        await asyncio.gather(fleet_machines.launch_targets(), fleet_machines.launch_targets())
        await fleet_machines.launch_targets()

    asyncio.run(run())
    assert home.calls == [(SJC, "status")]


def test_no_other_machine_means_only_this_one(monkeypatch):
    monkeypatch.setattr(fleet_machines, "_context",
                        lambda: (HOME, {HOME.machine_pub: "a2" * 32}, NAMES, {}))
    monkeypatch.setattr(dashboard_db, "get_live_sessions", lambda: [])
    monkeypatch.setattr(machine_resources, "sample", lambda: {})
    targets = asyncio.run(fleet_machines.launch_targets())
    assert [t["label"] for t in targets] == ["home"]


# ── the viewer's refusal states ─────────────────────────────────────────────


def test_which_refusals_are_timeouts():
    for code in ("reply-timeout", "handshake-timeout", "remote-dispatch-timeout"):
        assert remote_view.refusal_state(code) == "timeout"
    # this machine's own call to its connector ran out of time
    assert remote_view.refusal_state(
        "connector-call-failed", "TimeoutError: timed out") == "timeout"
    assert remote_view.refusal_state(
        "connector-call-failed", "ConnectionRefusedError: no listener") == "unreachable"
    assert remote_view.refusal_state("destination-slot-absent") == "unreachable"
    assert remote_view.refusal_state("reply-lost") == "unreachable"
    assert remote_view.refusal_state("session-control-not-granted") == "not_enabled"


def test_a_vm_sessions_host_is_found_by_its_recorded_persona_not_its_workspace(monkeypatch):
    """SJC-3, 2026-11-29: closing auto-1129-204044 answered 502
    "unknown-machine" for SJC-3's own key. Its organization was looked up
    from its workspace at call time, and that workspace had been removed.
    The host is now found by the persona key its placement recorded at
    launch, in whichever organization lists it; a host no organization lists
    any more (revoked) is not called."""
    from tools.dashboard import remote_api
    from tools.dashboard.dao import dashboard_db

    hosts = [{"org": "acme", "persona_pub": "p" * 64, "machine_pub": "m" * 64, "machine_id": "i"},
             {"org": "other", "persona_pub": "q" * 64, "machine_pub": "m" * 64, "machine_id": "i"}]
    monkeypatch.setattr(fleet_machines, "org_hosts", lambda orgs=None: list(hosts))
    placements = {"auto-gone": {"backend": "microvm", "host_machine_pub": "m" * 64,
                                "host_persona_pub": "p" * 64}}
    monkeypatch.setattr(dashboard_db, "get_session_placement", lambda name: placements.get(name))
    # No workspace lookup happens at all: the session row is never read.
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: (_ for _ in ()).throw(
        AssertionError("the workspace must not decide the host")))
    assert fleet_machines.session_host_target("auto-gone", "m" * 64) == (
        remote_api.ORG, {"org": "acme", "persona_pub": "p" * 64, "machine_pub": "m" * 64})
    hosts.pop(0)                                              # revoked in acme
    assert fleet_machines.session_host_target("auto-gone", "m" * 64) == ("unknown", "m" * 64)
    assert fleet_machines.session_host_target("auto-none", "m" * 64) == ("unknown", "m" * 64)


def test_a_computer_in_no_fleet_has_no_other_computers(monkeypatch):
    """As after a fresh install, before anything is enrolled."""
    from tools.dashboard import fleet_machines
    from tools.dashboard.session_presence import LocalMachine
    for local, roster, others in ((None, {}, []), (LocalMachine("aa", "m1"), {"aa": "m1"}, []),
                                  (LocalMachine("aa", "m1"), {"aa": "m1", "bb": "m2"}, [{"machine_pub": "bb", "label": "Barn"}])):
        monkeypatch.setattr(fleet_machines, "_context", lambda: (local, roster, {"m2": "Barn"}, {}))
        assert fleet_machines.other_machines() == others
    monkeypatch.setattr(fleet_machines, "_context", lambda: (None, {"aa": "m1"}, {}, {}))
    with pytest.raises(LookupError):
        fleet_machines.other_machines()
