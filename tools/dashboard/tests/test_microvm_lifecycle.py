"""A microvm session's liveness comes from its host, never a local probe
(graph://11b8d0f1-4b0 §2 row 13, §5.2, §10.1 "Live state"; auto-43u21, D7).

* The monitors leave a microvm session alone: no tmux or docker probe runs
  for it, and with no pane and no container here it stays LAUNCHING or
  ACTIVE for ten minutes of sweeps.
* The host's events move it through the existing §5.2 chips, forward only;
  harness.exited ends it; a failure fails it with lifecycle_detail.
* When the host's event stream (re)connects, GET /api/session/{s}/vm
  reconciles every live microvm session that host runs.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from tools.dashboard import microvm_lifecycle, remote_api, session_presence
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY

HOME_PUB = "a0" * 32
HOST = "f3" * 32


#: The session's host as its organization's fold lists it (auto-yhsbs.7):
#: every call to it is in the organization's scope, never the fleet.
ORG_HOST = {"org": "autonomy", "persona_pub": "d3" * 32, "machine_pub": HOST}


@pytest.fixture(autouse=True)
def _org_host(monkeypatch):
    from tools.dashboard import fleet_machines

    monkeypatch.setattr(fleet_machines, "org_hosts", lambda orgs=None: [
        {**ORG_HOST, "machine_id": "e3" * 32},
        {**ORG_HOST, "persona_pub": "d4" * 32, "machine_pub": OTHER_HOST, "machine_id": "e4" * 32}])
OTHER_HOST = "f4" * 32


@pytest.fixture
def db(tmp_path, monkeypatch):
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None
    dashboard_db.init_db(tmp_path / "dashboard.db")
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(HOME_PUB, "machine-home"))
    monkeypatch.setattr(STATE_AUTHORITY, "_on_transition", None)
    yield
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None


def _vm(name: str, *, state: str = "ACTIVE", phase: str | None = None,
        host: str = HOST) -> None:
    dashboard_db.insert_session(tmux_name=name, session_type="container", project="p",
                                state="LAUNCHING" if phase else state)
    if phase:
        STATE_AUTHORITY.transition(name, "LAUNCHING", phase=phase, cause="test")
    # As a launch records it (microvm_launch._record): the host's persona
    # key in the session's organization, which finds the host later.
    dashboard_db.set_session_placement(name, backend="microvm", host="SJC-3",
                                       host_machine_pub=host, grant_id=f"g-{name}",
                                       host_persona_pub=ORG_HOST["persona_pub"]
                                       if host == HOST else "d4" * 32)


def _container(name: str) -> None:
    dashboard_db.insert_session(tmux_name=name, session_type="container", project="p")


def _state(name: str) -> tuple:
    row = dashboard_db.get_session(name)
    return row["state"], row["startup_state"]


def _detail(name: str) -> dict:
    return json.loads(dashboard_db.get_session(name)["lifecycle_detail"] or "{}")


# ── no local probe ─────────────────────────────────────────────────────────


@pytest.fixture
def monitor(monkeypatch):
    from tools.dashboard import resource_monitor as rm
    from tools.dashboard import session_monitor as sm

    m = sm.SessionMonitor()
    m._event_bus = AsyncMock()
    m._final_graph_catchup = AsyncMock()
    monkeypatch.setattr(rm.resource_monitor, "on_session_dead", AsyncMock())
    monkeypatch.setattr(sm, "cleanup_session_worktrees", lambda name, **kw: None)
    return m


@pytest.mark.asyncio
async def test_ten_minutes_of_sweeps_leave_a_microvm_session_alone(db, monitor, monkeypatch):
    """No pane and no container here: every local probe would say gone. A
    container session in the same sweeps dies, so the probes did run."""
    from tools.dashboard import session_monitor as sm

    _vm("auto-vm-active")
    _vm("auto-vm-setup", phase="setup_running")
    _container("auto-container")
    probed = []

    class Missing:
        returncode, stdout, stderr = 1, "", "can't find session"

    def run(argv, *a, **kw):
        probed.append(list(argv))
        return Missing()

    monkeypatch.setattr(sm.subprocess, "run", run)
    start = time.time()
    for tick in range(61):                  # every 10 s for 600 s
        rows = dashboard_db.get_live_sessions()
        await monitor._sweep_tmux_liveness(rows, start + tick * 10)
    assert _state("auto-vm-active") == ("ACTIVE", None)
    assert _state("auto-vm-setup") == ("LAUNCHING", "setup_running")
    assert _state("auto-container")[0] == "ENDED"
    touched = {arg for argv in probed for arg in argv}
    assert "auto-vm-active" not in touched and "auto-vm-setup" not in touched
    assert "auto-container" in touched


def test_the_probe_answers_alive_for_a_microvm_session_without_running(db, monkeypatch):
    from tools.dashboard import session_monitor as sm

    _vm("auto-vm")
    monkeypatch.setattr(sm.subprocess, "run",
                        lambda *a, **k: pytest.fail("a local probe ran"))
    assert sm.SessionMonitor._check_tmux("auto-vm") is True


def test_startup_recovery_leaves_a_microvm_launch_to_its_host(db):
    from tools.dashboard import server

    _vm("auto-vm", phase="launching_container")
    dashboard_db.insert_session(tmux_name="auto-c", session_type="container", project="p",
                                state="LAUNCHING")
    STATE_AUTHORITY.transition("auto-c", "LAUNCHING", phase="launching_container", cause="t")
    assert server._recoverable(dashboard_db.get_session("auto-vm")) is False
    assert server._recoverable(dashboard_db.get_session("auto-c")) is True


@pytest.mark.asyncio
async def test_the_terminal_list_never_ends_a_microvm_session(db, monkeypatch):
    from tools.dashboard import server

    _vm("auto-vm")
    monkeypatch.setattr(server, "_list_dashboard_tmux", lambda: [])
    reply = await server.api_terminals(SimpleNamespace(state=SimpleNamespace()))
    assert _state("auto-vm") == ("ACTIVE", None)
    listed = json.loads(reply.body)
    rows = listed if isinstance(listed, list) else listed.get("terminals") or listed
    assert "auto-vm" in json.dumps(rows)       # still listed for the switcher


# ── events ─────────────────────────────────────────────────────────────────


def test_events_walk_the_launch_chips_forward(db):
    _vm("auto-vm", phase="requesting")
    steps = [
        ("vm.state", {"state": "ALLOCATED"}, "preparing_workspace"),
        ("vm.state", {"state": "PREPARING"}, "preparing_workspace"),
        ("vm.state", {"state": "BOOTING"}, "launching_container"),
        ("guest.ready", {"boot_id": "b1", "guest_pub": "x"}, "setup_running"),
        ("setup.exited", {"code": 0, "log_tail": ""}, "harness_starting"),
        ("harness.started", {}, "harness_starting"),
        ("vm.state", {"state": "RUNNING"}, "harness_starting"),
        # A late or replayed event never moves the chip back.
        ("vm.state", {"state": "BOOTING"}, "harness_starting"),
    ]
    for topic, body, chip in steps:
        microvm_lifecycle.apply_event(HOST, topic, {"s": "auto-vm", **body})
        assert _state("auto-vm") == ("LAUNCHING", chip), topic


def test_the_screen_poll_owns_active_and_harness_exit_ends_it(db):
    _vm("auto-vm", phase="harness_starting")
    microvm_lifecycle.apply_event(HOST, "vm.state", {"s": "auto-vm", "state": "RUNNING"})
    assert _state("auto-vm")[0] == "LAUNCHING"        # first response makes it ACTIVE
    STATE_AUTHORITY.set_state("auto-vm", "running")
    microvm_lifecycle.apply_event(HOST, "guest.ready", {"s": "auto-vm"})
    assert _state("auto-vm") == ("ACTIVE", None)
    microvm_lifecycle.apply_event(HOST, "harness.exited", {"s": "auto-vm", "code": 0})
    assert _state("auto-vm")[0] == "ENDED"


def test_a_failed_setup_fails_the_session_with_its_detail(db):
    _vm("auto-vm", phase="setup_running")
    microvm_lifecycle.apply_event(HOST, "setup.exited",
                                  {"s": "auto-vm", "code": 2, "log_tail": "npm ERR! boom"})
    assert _state("auto-vm") == ("FAILED", "setup_failed")
    detail = _detail("auto-vm")
    assert detail["failed_phase"] == "setup_running" and detail["retryable"] is True
    assert "setup exited 2" in detail["reason"] and "npm ERR! boom" in detail["reason"]


def test_a_failed_vm_fails_the_session_with_the_hosts_reason(db):
    _vm("auto-vm", phase="launching_container")
    microvm_lifecycle.apply_event(HOST, "vm.state", {"s": "auto-vm", "state": "FAILED",
                                                     "reason": "kernel panic"})
    assert _state("auto-vm")[0] == "FAILED"
    assert _detail("auto-vm")["reason"] == "kernel panic"
    assert _detail("auto-vm")["failed_phase"] == "launching_container"


def test_stop_and_stopped(db):
    _vm("auto-vm")
    microvm_lifecycle.apply_event(HOST, "vm.state", {"s": "auto-vm", "state": "STOPPING"})
    assert _state("auto-vm") == ("STOPPING", None)
    microvm_lifecycle.apply_event(HOST, "vm.state", {"s": "auto-vm", "state": "STOPPED"})
    assert _state("auto-vm")[0] == "ENDED"


def test_a_host_reports_only_on_its_own_sessions(db):
    _vm("auto-vm")
    _container("auto-c")
    assert not microvm_lifecycle.apply_event(OTHER_HOST, "harness.exited", {"s": "auto-vm"})
    assert not microvm_lifecycle.apply_event(HOST, "harness.exited", {"s": "auto-c"})
    assert not microvm_lifecycle.apply_event(HOST, "harness.exited", {"s": "auto-none"})
    assert _state("auto-vm")[0] == "ACTIVE" and _state("auto-c")[0] == "ACTIVE"


def test_a_terminal_session_stays_terminal(db):
    _vm("auto-vm", phase="setup_running")
    microvm_lifecycle.apply_event(HOST, "vm.state", {"s": "auto-vm", "state": "FAILED"})
    microvm_lifecycle.apply_event(HOST, "harness.exited", {"s": "auto-vm"})
    assert _state("auto-vm")[0] == "FAILED"


def test_a_harness_exit_during_launch_fails_it(db):
    """§7: a harness that exits before the session is ACTIVE is a failed
    launch, not an ended session (auto-43u21 review item 4)."""
    _vm("auto-vm", phase="harness_starting")
    microvm_lifecycle.apply_event(HOST, "harness.exited", {"s": "auto-vm", "code": 1})
    assert _state("auto-vm")[0] == "FAILED"
    assert _detail("auto-vm")["reason"] == "harness exited 1 during launch"
    assert _detail("auto-vm")["failed_phase"] == "harness_starting"


@pytest.mark.parametrize("code", ["abc", 0.4, True, [0]])
def test_a_setup_code_that_is_not_an_integer_is_a_recorded_failure(db, code):
    """Contract S fixes setup.exited's code as an integer: "abc" no longer
    drops the event and 0.4 no longer reads as success (item 3)."""
    _vm("auto-vm", phase="setup_running")
    assert microvm_lifecycle.apply_event(HOST, "setup.exited", {"s": "auto-vm", "code": code})
    assert _state("auto-vm") == ("FAILED", "setup_failed")
    assert "not an integer" in _detail("auto-vm")["reason"]


def test_guest_text_is_bounded_before_it_is_stored(db):
    _vm("auto-vm")
    microvm_lifecycle.apply_event(HOST, "harness.exited", {"s": "auto-vm", "code": "x" * 5000})
    assert _detail("auto-vm") == {}                     # ENDED carries no detail row
    _vm("auto-vm2", phase="launching_container")
    microvm_lifecycle.apply_event(HOST, "vm.state", {"s": "auto-vm2", "state": "FAILED",
                                                     "reason": "r" * 5000})
    assert len(_detail("auto-vm2")["reason"]) == microvm_lifecycle.TEXT_LIMIT


def test_a_report_never_moves_a_row_that_failed_meanwhile_back_to_launching(db):
    """The row an event handler read was LAUNCHING; by the time it writes,
    the start job has failed it. Only resume and retry may enter a launch
    from a terminal state (item 2)."""
    _vm("auto-vm", phase="launching_container")
    stale = dashboard_db.get_session("auto-vm")
    STATE_AUTHORITY.transition("auto-vm", "FAILED", cause="start-job", failed_phase="x")
    assert not microvm_lifecycle._advance(stale, "setup_running", "host:guest.ready")
    assert _state("auto-vm")[0] == "FAILED"
    STATE_AUTHORITY.transition("auto-vm", "LAUNCHING", phase="requesting", cause="t")
    STATE_AUTHORITY.transition("auto-vm", "ACTIVE", cause="t")
    STATE_AUTHORITY.transition("auto-vm", "ENDED", cause="t")
    assert not microvm_lifecycle._advance(stale, "setup_running", "host:guest.ready")
    assert _state("auto-vm")[0] == "ENDED"


# ── reconcile on (re)connect ───────────────────────────────────────────────


class VmRoute:
    """The hosts' GET /api/session/{s}/vm, as the transport reaches them."""

    def __init__(self, monkeypatch, answers: dict):
        self.answers, self.asked = answers, []
        monkeypatch.setattr(remote_api, "call_json", self._call)

    async def _call(self, target, method, path, body=None, **kw):
        self.asked.append((target[1]["machine_pub"], method, path))
        name = path.split("/")[3]
        answer = self.answers.get(name)
        if answer is None:
            return None, None, {"ok": False, "refusal": "unreachable"}
        return answer


@pytest.mark.asyncio
async def test_a_reconnect_reconciles_every_live_session_on_that_host(db, monkeypatch):
    _vm("auto-a", phase="launching_container")
    _vm("auto-b")
    _vm("auto-c", phase="setup_running")
    _vm("auto-gone")
    _vm("auto-elsewhere", host=OTHER_HOST)
    _vm("auto-ended")
    STATE_AUTHORITY.transition("auto-ended", "ENDED", cause="t")
    route = VmRoute(monkeypatch, {
        "auto-a": (200, {"vm_state": "RUNNING", "reason": None, "boot_id": "b",
                         "setup": {"phase": "done", "exit_code": 0, "log_tail": ""}}, {}),
        "auto-b": (200, {"vm_state": "STOPPED", "reason": None, "boot_id": "b",
                         "setup": {"phase": "done", "exit_code": 0, "log_tail": ""}}, {}),
        "auto-c": (200, {"vm_state": "GUEST_READY", "reason": None, "boot_id": "b",
                         "setup": {"phase": "exited", "exit_code": 1, "log_tail": "bad"}}, {}),
        "auto-gone": (404, {"error": "no VM for that session", "refusal": "no-such-session"},
                      {}),
    })
    await microvm_lifecycle.on_connected(HOST)
    assert {p.split("/")[3] for _h, _m, p in route.asked} == {
        "auto-a", "auto-b", "auto-c", "auto-gone"}
    assert all(h == HOST and m == "GET" and p.endswith("/vm") for h, m, p in route.asked)
    assert _state("auto-a") == ("LAUNCHING", "harness_starting")
    assert _state("auto-b")[0] == "ENDED"
    assert _state("auto-c")[0] == "FAILED" and "bad" in _detail("auto-c")["reason"]
    assert _state("auto-gone")[0] == "FAILED"
    assert _detail("auto-gone")["reason"] == \
        "the host refused: no-such-session (no VM for that session)"
    assert _state("auto-elsewhere")[0] == "ACTIVE"


@pytest.mark.asyncio
async def test_any_typed_refusal_fails_the_row_and_an_untyped_answer_does_not(db, monkeypatch):
    _vm("auto-a")
    _vm("auto-b")
    VmRoute(monkeypatch, {
        "auto-a": (403, {"error": "grant revoked", "refusal": "grant-revoked"}, {}),
        "auto-b": (502, {"error": "bad gateway"}, {}),
    })
    assert await microvm_lifecycle.reconcile("auto-a") is True
    assert _state("auto-a")[0] == "FAILED"
    assert _detail("auto-a")["reason"] == "the host refused: grant-revoked (grant revoked)"
    assert await microvm_lifecycle.reconcile("auto-b") is False
    assert _state("auto-b") == ("ACTIVE", None)


@pytest.mark.asyncio
async def test_a_reconcile_makes_up_a_missed_harness_exit(db, monkeypatch):
    """After a reconnect the host's /vm answers GUEST_READY with a reason
    once the harness has exited, or STOPPED once it stopped the VM for it:
    an ACTIVE row ends, a launch fails (items 1 and 4)."""
    _vm("auto-active")
    _vm("auto-launch", phase="harness_starting")
    _vm("auto-stopped-active")
    _vm("auto-stopped-launch", phase="harness_starting")
    exited = {"vm_state": "GUEST_READY", "reason": "harness exited with 0", "boot_id": "b",
              "setup": {"phase": "exited", "exit_code": 0, "log_tail": ""}}
    stopped = {"vm_state": "STOPPED", "reason": None, "boot_id": None, "setup": None}
    VmRoute(monkeypatch, {"auto-active": (200, exited, {}), "auto-launch": (200, exited, {}),
                          "auto-stopped-active": (200, stopped, {}),
                          "auto-stopped-launch": (200, stopped, {})})
    await microvm_lifecycle.on_connected(HOST)
    assert _state("auto-active")[0] == "ENDED"
    assert _state("auto-launch")[0] == "FAILED"
    assert _detail("auto-launch")["reason"] == "harness exited with 0 during launch"
    assert _state("auto-stopped-active")[0] == "ENDED"
    assert _state("auto-stopped-launch")[0] == "FAILED"


@pytest.mark.asyncio
async def test_the_reaper_stops_the_vm_of_an_orphaned_launch(db, monitor, monkeypatch):
    """The reaper's orphaned-launch belt fails the row and Home stops its VM
    through the forwarded kill, as the start job does (review L1, reaper
    path); an orphaned container launch sends no kill to any host."""
    import asyncio

    from tools.dashboard import tmux_send

    _vm("auto-vm", phase="harness_starting")
    dashboard_db.insert_session(tmux_name="auto-c", session_type="container", project="p",
                                state="LAUNCHING")
    STATE_AUTHORITY.transition("auto-c", "LAUNCHING", phase="harness_starting", cause="t")
    dashboard_db.get_conn().execute(
        "UPDATE tmux_sessions SET last_activity = 1 WHERE tmux_name IN ('auto-vm', 'auto-c')")
    # The dashboard's loop is this test's: stop_given_up runs in an executor
    # thread and reaches the host through it, as it does in the dashboard.
    monkeypatch.setattr(tmux_send, "_loop", asyncio.get_running_loop())
    sent = []

    async def host(target, method, path, body=None, **kw):
        sent.append((target, method, path))
        return 200, {"vm_state": "STOPPED"}, {}

    monkeypatch.setattr(remote_api, "call_json", host)
    await monitor._sweep_tmux_liveness(
        [dashboard_db.get_session("auto-vm"), dashboard_db.get_session("auto-c")], time.time())
    for _ in range(200):
        if sent:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.05)
    assert _state("auto-vm")[0] == "FAILED" and _state("auto-c")[0] == "FAILED"
    assert sent == [((remote_api.ORG, ORG_HOST), "POST", "/api/terminal/auto-vm/kill")]


@pytest.mark.asyncio
async def test_an_unanswered_reconcile_changes_nothing(db, monkeypatch):
    _vm("auto-a")
    VmRoute(monkeypatch, {})
    assert await microvm_lifecycle.reconcile("auto-a") is False
    assert _state("auto-a") == ("ACTIVE", None)


# ── the event stream (RemoteEvents) ────────────────────────────────────────


class _Pieces:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._chunks:
            raise StopAsyncIteration
        return self._chunks.pop(0), False


@pytest.mark.asyncio
async def test_the_host_of_a_live_microvm_session_is_streamed(db, monkeypatch):
    from tools.dashboard import fleet_machines
    from tools.dashboard import remote_sessions as rs

    _vm("auto-a")
    _vm("auto-b", host=OTHER_HOST)
    STATE_AUTHORITY.transition("auto-b", "ENDED", cause="t")
    _vm("auto-own", host=HOME_PUB)
    monkeypatch.setattr(fleet_machines, "_context", lambda: (
        session_presence.LocalMachine(HOME_PUB, "machine-home"), {}, {}, {}))
    monkeypatch.setattr(session_presence, "read_presence", lambda **kw: [])
    assert rs.RemoteEvents(MagicMock()).wanted() == {HOST}


@pytest.mark.asyncio
async def test_vm_events_change_the_record_here_and_never_cross_the_bus(db, monkeypatch):
    import asyncio

    from tools.dashboard import remote_sessions as rs

    _vm("auto-a", phase="launching_container")
    connected = []

    async def on_connected(host):
        connected.append(host)

    monkeypatch.setattr(microvm_lifecycle, "on_connected", on_connected)
    bus = MagicMock()
    bus.broadcast = AsyncMock()
    events = rs.RemoteEvents(bus)
    sse = (b'event: guest.ready\ndata: {"s": "auto-a", "boot_id": "b", "guest_pub": "k"}\n\n'
           b'event: setup.exited\ndata: {"s": "auto-a", "code": 0, "log_tail": ""}\n\n')
    await events._stream(HOST, _Pieces([sse]))
    await asyncio.sleep(0)
    assert connected == [HOST]
    assert _state("auto-a") == ("LAUNCHING", "harness_starting")


# ── an unresponsive VM, an unreachable host (auto-2uxol.7) ─────────────────


def _harness(name: str) -> dict:
    return json.loads(dashboard_db.get_session(name)["harness_state"] or "{}")


def test_an_unresponsive_guest_is_recorded_and_cleared_without_a_state_change(db):
    _vm("auto-vm")
    assert microvm_lifecycle.apply_event(HOST, "vm.state", {
        "s": "auto-vm", "state": "RUNNING", "responsive": False, "since": 1763600000})
    assert _harness("auto-vm")["vm_unresponsive_since"] == 1763600000
    assert _state("auto-vm") == ("ACTIVE", None)
    # Repeated: no change.
    assert not microvm_lifecycle.apply_event(HOST, "vm.state", {
        "s": "auto-vm", "state": "RUNNING", "responsive": False, "since": 1763600099})
    assert microvm_lifecycle.apply_event(HOST, "vm.state", {
        "s": "auto-vm", "state": "RUNNING", "responsive": True})
    assert "vm_unresponsive_since" not in _harness("auto-vm")
    assert _state("auto-vm") == ("ACTIVE", None)


@pytest.mark.asyncio
async def test_a_reconcile_carries_the_guest_s_answering_state(db, monkeypatch):
    _vm("auto-vm")
    answer = {"vm_state": "RUNNING", "reason": None, "boot_id": "b", "setup": None,
              "responsive": False, "since": 1763600000}
    VmRoute(monkeypatch, {"auto-vm": (200, answer, {})})
    assert await microvm_lifecycle.reconcile("auto-vm") is True
    assert _harness("auto-vm")["vm_unresponsive_since"] == 1763600000
    VmRoute(monkeypatch, {"auto-vm": (200, {**answer, "responsive": True}, {})})
    assert await microvm_lifecycle.reconcile("auto-vm") is True
    assert "vm_unresponsive_since" not in _harness("auto-vm")
    assert _state("auto-vm")[0] == "ACTIVE"


def test_a_lost_host_stream_is_unreachable_since_it_was_lost():
    from tools.dashboard import remote_sessions as rs

    events = rs.RemoteEvents(MagicMock())
    changes = []
    events.on_live_change = lambda pub, live: changes.append((pub, live))
    assert events.unreachable_since(HOST) is None            # never up: no time to name
    events._set_live(HOST, True)
    assert events.connected(HOST) and events.unreachable_since(HOST) is None
    before = time.time()
    events._set_live(HOST, False)
    assert before <= events.unreachable_since(HOST) <= time.time()
    events._set_live(HOST, True)
    assert events.unreachable_since(HOST) is None
    assert changes == [(HOST, True), (HOST, False), (HOST, True)]


def test_the_registry_shows_a_vm_session_s_host_and_guest_condition(db, monkeypatch):
    """Never live while its host cannot be reached (7eb29bc8 S6): the card
    reads machine_reachable as remote rows carry it."""
    from tools.dashboard import session_monitor as sm
    from tools.dashboard import tmux_route

    _vm("auto-vm")
    down = {HOST: 1763600000.0}
    monkeypatch.setattr(tmux_route, "_host_connected", lambda pub: pub not in down)
    monkeypatch.setattr(tmux_route, "_host_unreachable_since", lambda pub: down.get(pub))
    row = dashboard_db.get_session("auto-vm")
    fields = sm._vm_card_fields(row)
    assert fields["host"] == "SJC-3" and fields["machine_reachable"] is False
    assert fields["machine_unreachable_since"] == 1763600000.0
    down.clear()
    dashboard_db.patch_harness_state("auto-vm", {"vm_unresponsive_since": 1763600100})
    fields = sm._vm_card_fields(dashboard_db.get_session("auto-vm"))
    assert fields["machine_reachable"] is True and fields["machine_unreachable_since"] is None
    assert fields["vm_unresponsive_since"] == 1763600100


# ── the upload phase (auto-typ0k) ─────────────────────────────────────────
# Relaunch #2, 2026-11-20 19:13:29Z: Home's reaper failed auto-1120-141008
# ("no transition for 187s in phase preparing_workspace (budget 120s +
# belt)") while SJC-4 was still receiving its ≥389 MB bundle. The host
# reported ALLOCATED as the upload began; the upload made no transition.


def _backdate(name: str, seconds: float) -> None:
    dashboard_db.get_conn().execute(
        "UPDATE tmux_sessions SET last_activity = ? WHERE tmux_name = ?",
        (time.time() - seconds, name))


@pytest.mark.asyncio
async def test_an_upload_is_never_reaped_and_the_hosts_allocated_waits_for_the_202(db, monitor):
    """The upload has no reaper budget: Home cannot see the host receive (its
    connector buffers the body in seconds), so the create call is the clock.
    A row 10,000 s into its upload is not reaped, and the host's ALLOCATED,
    sent as the upload began, does not move it."""
    _vm("auto-up", phase="requesting")
    microvm_lifecycle.upload_started("auto-up")
    microvm_lifecycle.apply_event(HOST, "vm.state", {"s": "auto-up", "state": "ALLOCATED"})
    assert _state("auto-up") == ("LAUNCHING", "uploading_workspace")
    _backdate("auto-up", 10_000)
    await monitor._sweep_tmux_liveness([dashboard_db.get_session("auto-up")], time.time())
    assert _state("auto-up") == ("LAUNCHING", "uploading_workspace")


@pytest.mark.asyncio
async def test_preparing_workspace_counts_from_the_hosts_202(db, monitor):
    from tools.dashboard.session_lifecycle_worker import REAPER_BELT_MARGIN_S, STEP_TIMEOUTS_S

    budget = STEP_TIMEOUTS_S["preparing_workspace"] + REAPER_BELT_MARGIN_S
    _vm("auto-up", phase="requesting")
    microvm_lifecycle.upload_started("auto-up")
    _backdate("auto-up", 300)                              # a long upload ...
    assert microvm_lifecycle.upload_accepted("auto-up")    # ... then the host's 202
    assert _state("auto-up") == ("LAUNCHING", "preparing_workspace")
    await monitor._sweep_tmux_liveness([dashboard_db.get_session("auto-up")],
                                       time.time() + budget - 5)
    assert _state("auto-up")[0] == "LAUNCHING"             # its budget began at the 202
    await monitor._sweep_tmux_liveness([dashboard_db.get_session("auto-up")],
                                       time.time() + budget + 5)
    assert _state("auto-up")[0] == "FAILED"


def test_a_restart_fails_a_launch_left_in_its_upload_and_nothing_else(db):
    """With no budget on the upload, a launch whose create call died with the
    dashboard would never end: at startup it is failed with a named reason,
    once. A launch past its upload (preparing) is left alone."""
    _vm("auto-up", phase="requesting")
    microvm_lifecycle.upload_started("auto-up")
    _vm("auto-prep", phase="preparing_workspace")
    assert microvm_lifecycle.fail_interrupted_uploads() == ["auto-up"]
    assert _state("auto-up")[0] == "FAILED"
    assert _detail("auto-up")["reason"] == microvm_lifecycle.UPLOAD_INTERRUPTED
    assert _detail("auto-up")["failed_phase"] == "uploading_workspace"
    assert _state("auto-prep") == ("LAUNCHING", "preparing_workspace")


def test_a_later_host_chip_still_advances_a_row_whose_202_never_arrived(db):
    """Only ALLOCATED/PREPARING wait for the 202: BOOTING proves the host has
    the bundle, so a launch whose create reply was lost is not left in the
    upload phase to be reaped with its VM running."""
    _vm("auto-up", phase="requesting")
    microvm_lifecycle.upload_started("auto-up")
    microvm_lifecycle.apply_event(HOST, "vm.state", {"s": "auto-up", "state": "BOOTING"})
    assert _state("auto-up") == ("LAUNCHING", "launching_container")


def test_a_vm_session_is_named_by_its_hosts_label_on_the_vm_seam_never_as_a_remote_machine(
        db, monkeypatch):
    """auto-q6upb (live, 2026-11-20 19:56Z, auto-1120-145458 on SJC-3): the
    session's API record and machine context named Home and no backend or
    host, and the card showed no host tag. From the launch row, the
    registry's VM fields carry the host's key and the label its organization
    gave it (here "Rack-7", not the stored host column), on the VM seam:
    ``host_label``, never ``machine``, which names a remote dashboard
    addressed as name@machine (81e147715). A host without a label gets none."""
    from tools.dashboard import fleet_machines, server, session_presence
    from tools.dashboard import session_monitor as sm

    monkeypatch.setattr(fleet_machines, "org_hosts", lambda orgs=None: [
        {**ORG_HOST, "machine_id": "e3" * 32, "invite_id": "inv-3"},
        {**ORG_HOST, "persona_pub": "d4" * 32, "machine_pub": OTHER_HOST,
         "machine_id": "e4" * 32, "invite_id": "inv-4"}])
    monkeypatch.setattr(fleet_machines, "host_labels", lambda org: {"inv-3": "Rack-7"})
    monkeypatch.setattr(session_presence, "session_org", lambda row: "autonomy")
    _vm("auto-vm")
    _vm("auto-unlabelled", host=OTHER_HOST)

    fields = sm._vm_card_fields(dashboard_db.get_session("auto-vm"))
    assert (fields["host_label"], fields["host_machine_pub"]) == ("Rack-7", HOST)
    assert "machine" not in fields
    # auto-2otuh (operator, 2026-11-24: "The machine context of a micro VM is
    # the home dashboard"): the session's machine context is this dashboard's,
    # launched here; the host only in one placement line, by its label.
    local = session_presence.local_machine()
    where = server._session_machine_context("auto-vm")
    assert (where["machine_pub"], where["remote"]) == (local.machine_pub, False)
    assert where["placement"] == "a Firecracker microVM on the host Rack-7"
    assert "host_label" not in where and "backend" not in where

    bare = sm._vm_card_fields(dashboard_db.get_session("auto-unlabelled"))
    assert "host_label" not in bare and "machine" not in bare
    unlabelled = server._session_machine_context("auto-unlabelled")
    assert unlabelled["machine_pub"] == local.machine_pub
    assert "placement" not in unlabelled          # a host without a label: no line
