"""A microvm session's screen and keys go through its host, and its launch
finishes through the container start job's own last steps
(graph://11b8d0f1-4b0 §5.2, §10.1 screen and keys; auto-wn013, C2 Home side).

* One capture method: a container's pane through ``tmux capture-pane``, a
  microvm session's through ``GET /api/session/{s}/screen``.
* Keystrokes the screen readers ask for reach ``POST /api/session/{s}/keys``.
* The pane poller reaches composer_ready from a real Claude screen read
  through the host, with read_screen_state unchanged, and answers a trust
  dialog through the keys route.
* After harness.started, the start job waits for composer_ready, sends the
  first message through the forwarded send, and the session is ACTIVE.
"""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import pytest

from tools.dashboard import microvm_lifecycle, remote_api, session_presence
from tools.dashboard import tmux_send as ts
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY

HOME = "a0" * 32
HOST = "f3" * 32


#: The session's host as its organization's fold lists it (auto-yhsbs.7):
#: every call to it is in the organization's scope, never the fleet.
ORG_HOST = {"org": "autonomy", "persona_pub": "d3" * 32, "machine_pub": HOST}


@pytest.fixture(autouse=True)
def _org_host(monkeypatch):
    from tools.dashboard import fleet_machines

    monkeypatch.setattr(fleet_machines, "org_hosts",
                        lambda orgs=None: [{**ORG_HOST, "machine_id": "e3" * 32}])
VM = "auto-vm"
SNAPSHOTS = Path(__file__).parent / "fixtures" / "harness_pane_snapshots"


class Host:
    """The host's screen, keys and send routes for VM."""

    def __init__(self, monkeypatch, screen: str = ""):
        self.screen = screen
        self.keys: list[list[str]] = []
        self.sends: list[dict] = []
        self.kills: list[str] = []
        monkeypatch.setattr(remote_api, "call_json", self._call)

    async def _call(self, target, method, path, body=None, **kw):
        assert target == (remote_api.ORG, ORG_HOST)
        if (method, path) == ("GET", f"/api/session/{VM}/screen"):
            return 200, {"text": self.screen, "rows": 50, "cols": 200,
                         "captured_at": "2026-11-06T23:40:00Z"}, {}
        if (method, path) == ("POST", f"/api/session/{VM}/keys"):
            self.keys.append(body["keys"])
            return 200, {"ok": True}, {}
        if (method, path) == ("POST", f"/api/terminal/{VM}/kill"):
            self.kills.append(VM)
            return 200, {"session": VM, "vm_state": "STOPPED"}, {}
        if (method, path) == ("POST", "/api/session/send"):
            self.sends.append(body)
            return 200, {"ok": True}, {}
        raise AssertionError((method, path))


@pytest.fixture
def db(tmp_path, monkeypatch):
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None
    dashboard_db.init_db(tmp_path / "dashboard.db")
    monkeypatch.setattr(STATE_AUTHORITY, "_on_transition", None)
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(HOME, "machine-home"))
    dashboard_db.insert_session(tmux_name=VM, session_type="container", project="p",
                                harness="claude", state="LAUNCHING")
    STATE_AUTHORITY.transition(VM, "LAUNCHING", phase="harness_starting", cause="t")
    dashboard_db.set_session_placement(VM, backend="microvm", host_machine_pub=HOST,
                                       grant_id="g",
        host_persona_pub=ORG_HOST["persona_pub"])
    yield
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None


@pytest.fixture
def no_local_tmux(monkeypatch):
    """No tmux command runs here (tmux_send's own subprocess, not the
    process-wide module)."""
    from types import SimpleNamespace

    from tools.dashboard import server  # noqa: F401  imported before the swap

    monkeypatch.setattr(ts, "subprocess", SimpleNamespace(
        run=lambda *a, **k: pytest.fail(f"local tmux: {a}")))


@pytest.fixture
def dashboard_loop(monkeypatch):
    loop = asyncio.new_event_loop()
    worker = threading.Thread(target=loop.run_forever, daemon=True)
    worker.start()
    monkeypatch.setattr(ts, "_loop", loop)
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    worker.join(5)
    loop.close()


# ── one capture ────────────────────────────────────────────────────────────


def test_a_container_pane_is_one_capture_with_its_flags(monkeypatch):
    seen = []

    class Done:
        returncode, stdout, stderr = 0, "pane text\n", ""

    monkeypatch.setattr(ts.subprocess, "run", lambda argv, **k: seen.append(argv) or Done())
    monkeypatch.setattr(ts.tmux_route, "runtime_host", lambda target: None)
    assert ts.capture_screen("auto-c") == "pane text\n"
    assert ts.capture_screen("auto-c", scrollback=200, join_wrapped=True) == "pane text\n"
    assert [a[-6:] if len(a) > 4 else a for a in seen][0][-4:] == [
        "capture-pane", "-p", "-t", "=auto-c:"]
    assert seen[1][-7:] == ["capture-pane", "-p", "-J", "-S", "-200", "-t", "=auto-c:"]


def test_a_failed_capture_is_screen_unavailable(monkeypatch):
    class Failed:
        returncode, stdout, stderr = 1, "", "can't find session"

    monkeypatch.setattr(ts.subprocess, "run", lambda argv, **k: Failed())
    monkeypatch.setattr(ts.tmux_route, "runtime_host", lambda target: None)
    with pytest.raises(ts.ScreenUnavailable):
        ts.capture_screen("auto-c")
    assert issubclass(ts.ScreenUnavailable, RuntimeError)   # the server's callers catch it


def test_a_microvm_screen_comes_from_its_host(db, monkeypatch, no_local_tmux, dashboard_loop):
    from tools.dashboard import server

    Host(monkeypatch, screen="❯ \n")
    assert asyncio.run(ts.capture_screen_async(VM)) == "❯ \n"
    assert ts.capture_screen(VM) == "❯ \n"                  # from a worker thread
    assert server._run_tmux_capture(VM) == "❯ \n"


def test_a_slow_host_s_screen_is_bounded_by_the_caller_s_timeout(
        db, monkeypatch, no_local_tmux):
    """The pane poller asks with timeout=5 and is one loop over every
    session: a host that does not answer is ScreenUnavailable within that
    bound, never the peer call's own 35 s (auto-wn013 review item 3)."""
    import time

    asked = {}

    async def hangs(target, method, path, body=None, *, timeout=None, **kw):
        asked["timeout"] = timeout
        await asyncio.sleep(30)

    monkeypatch.setattr(remote_api, "call_json", hangs)
    started = time.monotonic()
    with pytest.raises(ts.ScreenUnavailable, match="no answer within 0.2 s"):
        asyncio.run(ts.capture_screen_async(VM, timeout=0.2))
    assert time.monotonic() - started < 5
    assert asked["timeout"] == 0.2


# ── keys ───────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_keystrokes_reach_the_hosts_keys_route(db, monkeypatch, no_local_tmux):
    host = Host(monkeypatch)
    await ts._tmux_send_keys_worker(VM, [{"kind": "key", "value": "Down"},
                                         {"kind": "key", "value": "C-m"},
                                         {"kind": "literal", "value": "y"}])
    assert host.keys == [["Down", "C-m", "y"]]


def test_a_literal_with_no_key_name_is_refused():
    assert ts._literal_key_names("y n") == ["y", "Space", "n"]
    with pytest.raises(ValueError):
        ts._literal_key_names("a;b")


# ── the pane poller ────────────────────────────────────────────────────────


@pytest.fixture
def poller(monkeypatch):
    from tools.dashboard import session_monitor as sm

    m = sm.SessionMonitor()
    m._event_bus = None
    monkeypatch.setattr(m, "SCREEN_POLL_INTERVAL_S", 0.01)
    return m


async def _poll_until(monitor, predicate, timeout=3.0):
    task = asyncio.get_running_loop().create_task(monitor._screen_poll_loop())
    try:
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if predicate():
                return True
            await asyncio.sleep(0.01)
        return False
    finally:
        task.cancel()


def _harness_state() -> dict:
    return json.loads(dashboard_db.get_session(VM)["harness_state"] or "{}")


@pytest.mark.asyncio
async def test_the_poller_reaches_composer_ready_through_the_host(db, monkeypatch, poller,
                                                                  no_local_tmux):
    Host(monkeypatch, screen=(SNAPSHOTS / "claude_composer_ready.txt").read_text())
    poller._screen_poll_armed.add(VM)
    assert await _poll_until(poller, lambda: _harness_state().get("composer_ready"))
    assert VM not in poller._screen_poll_armed


@pytest.mark.asyncio
async def test_the_poller_confirms_a_trust_dialog_through_the_keys_route(
        db, monkeypatch, poller, no_local_tmux):
    host = Host(monkeypatch, screen=(SNAPSHOTS / "claude_trust_dialog.txt").read_text())
    poller._screen_poll_armed.add(VM)
    assert await _poll_until(poller, lambda: bool(host.keys))
    assert _harness_state().get("confirming_trust_prompt")


# ── the start job ──────────────────────────────────────────────────────────


def test_harness_started_enqueues_the_start_job_once_with_the_primer(db, monkeypatch):
    enqueued = []
    monkeypatch.setattr(microvm_lifecycle, "_start_hook",
                        lambda n, c: enqueued.append((n, c)) or True)
    monkeypatch.setattr(microvm_lifecycle, "_started", set())
    monkeypatch.setattr(microvm_lifecycle, "_launches", {})
    microvm_lifecycle.remember_launch(VM, {"project": "p", "primer": "graph://abc",
                                           "harness": "claude", "account": "x"})
    microvm_lifecycle.apply_event(HOST, "harness.started", {"s": VM})
    microvm_lifecycle.apply_event(HOST, "vm.state", {"s": VM, "state": "RUNNING"})
    assert enqueued == [(VM, {"project": "p", "harness": "claude",
                              "primer_url": "graph://abc"})]


def test_a_full_lifecycle_queue_fails_the_launch_and_leaves_it_unstarted(
        db, monkeypatch, dashboard_loop):
    from tools.dashboard import server

    host = Host(monkeypatch)

    monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue", lambda job: False)
    monkeypatch.setattr(microvm_lifecycle, "_start_hook", server._enqueue_microvm_start)
    monkeypatch.setattr(microvm_lifecycle, "_started", set())
    microvm_lifecycle.apply_event(HOST, "harness.started", {"s": VM})
    row = dashboard_db.get_session(VM)
    assert row["state"] == "FAILED"
    detail = json.loads(row["lifecycle_detail"])
    assert detail["reason"] == "session lifecycle queue is full" and detail["retryable"]
    assert VM not in microvm_lifecycle._started
    # Home gave up on it, so its VM is stopped, as a failed container launch
    # is torn down (auto-wn013 review item 1).
    assert host.kills == [VM]


def test_enqueueing_the_start_job_arms_the_pane_poller(db, monkeypatch, dashboard_loop):
    """After a Home restart the poller's armed set is empty; the start job
    waits for the composer only the poller reports, so the enqueue arms it
    (auto-wn013 review item 2)."""
    import time

    from tools.dashboard import server
    from tools.dashboard import session_monitor as sm

    fresh = sm.SessionMonitor()
    monkeypatch.setattr(server, "session_monitor", fresh)
    monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue", lambda job: True)
    assert VM not in fresh._screen_poll_armed
    assert server._enqueue_microvm_start(VM, {"project": "p", "harness": "claude"})
    deadline = time.monotonic() + 2
    while VM not in fresh._screen_poll_armed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert VM in fresh._screen_poll_armed
    # Arming an armed session changes nothing.
    fresh.arm_screen_poll(VM)
    assert VM in fresh._screen_poll_armed


def test_the_start_job_finishes_the_launch_through_the_host(db, monkeypatch, dashboard_loop,
                                                            no_local_tmux):
    from tools.dashboard import server
    from tools.dashboard.session_lifecycle_worker import LifecycleJob

    host = Host(monkeypatch)
    dashboard_db.update_tail_state(VM, harness_state=json.dumps({"composer_ready": True}))
    server._run_microvm_session_start(
        LifecycleJob("start", VM, {"kind": "microvm", "project": "p", "harness": "claude",
                                   "primer_text": "Read graph://plan and start."}),
        STATE_AUTHORITY)
    assert [s["message"] for s in host.sends] == ["Read graph://plan and start."]
    assert host.sends[0]["tmux_session"] == VM
    assert dashboard_db.get_session(VM)["state"] == "ACTIVE"
    assert host.kills == []


def test_a_start_job_that_never_sees_the_composer_fails_with_its_phase(
        db, monkeypatch, dashboard_loop):
    from tools.dashboard import server
    from tools.dashboard.session_lifecycle_worker import LifecycleJob

    host = Host(monkeypatch)

    monkeypatch.setattr(server, "_LIFECYCLE_WAITING_READY_TIMEOUT_S", 0.2)
    server._run_microvm_session_start(
        LifecycleJob("start", VM, {"kind": "microvm", "project": "p", "harness": "claude"}),
        STATE_AUTHORITY)
    row = dashboard_db.get_session(VM)
    assert row["state"] == "FAILED"
    assert json.loads(row["lifecycle_detail"])["failed_phase"] == "waiting_ready"
    # FAILED first, then the VM Home gave up on is stopped (auto-wn013 item 1).
    assert host.kills == [VM]


def test_a_given_up_vm_whose_host_refuses_the_kill_stays_failed(
        db, monkeypatch, dashboard_loop):
    async def refuses(target, method, path, body=None, **kw):
        return None, None, {"ok": False, "refusal": "peer-unreachable"}

    monkeypatch.setattr(remote_api, "call_json", refuses)
    STATE_AUTHORITY.transition(VM, "FAILED", phase="waiting_ready", cause="t")
    assert microvm_lifecycle.stop_given_up(VM) is False
    assert dashboard_db.get_session(VM)["state"] == "FAILED"


def test_a_container_session_is_never_sent_a_vm_kill(db, monkeypatch):
    dashboard_db.set_session_placement(VM, backend="container", host_machine_pub=None,
                                       grant_id=None)
    monkeypatch.setattr(remote_api, "call_json",
                        lambda *a, **k: pytest.fail("no host call for a container"))
    assert microvm_lifecycle.stop_given_up(VM) is False


def test_the_given_up_kill_uses_the_forwarded_kill_s_own_bound(db, monkeypatch, dashboard_loop):
    """No timeout of its own: the call's default, which Home's @remote
    forward of POST /api/terminal/{s}/kill also uses (remote_api.call)."""
    seen = {}

    async def kill(target, method, path, body=None, **kw):
        seen.update(path=path, kw=kw)
        return 200, {"vm_state": "STOPPED"}, {}

    monkeypatch.setattr(remote_api, "call_json", kill)
    bounds = []
    real = ts.run_on_loop

    def spy(coro, timeout):
        bounds.append(timeout)
        return real(coro, timeout)

    monkeypatch.setattr(ts, "run_on_loop", spy)
    assert microvm_lifecycle.stop_given_up(VM) is True
    assert seen == {"path": f"/api/terminal/{VM}/kill", "kw": {}}
    # ... and no bound of its own on the loop either: the call's bound is it.
    assert bounds == [None]
