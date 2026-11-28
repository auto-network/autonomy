"""Mission Control on a dashboard that is not the tracker's or the seat's
machine.

* The bead bridge runs bd on the machine holding the organization's
  tracker (``autonomy.beads.tracker-home``) through that machine's
  ``POST /api/beads/bd``, as a session's bd does. Found live on SJC-2
  (2026-11-28): it ran bd locally where no tracker exists, so every
  mission showed no tasks.
* A seat names its session as ``name@machine``. On the machine it names
  it is the bare local name; elsewhere it resolves through the synced
  presence rows and relays to ``name@<machine_pub>``.
"""
from __future__ import annotations

import asyncio
import json
import threading

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import crosstalk_delivery, remote_api, session_presence
from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugins.mission import bridge
from tools.dashboard.plugins.mission.entrypoints import api


@pytest.fixture
def loop():
    """A running event loop on its own thread, as the dashboard's is."""
    lp = asyncio.new_event_loop()
    t = threading.Thread(target=lp.run_forever, daemon=True)
    t.start()
    bridge.bind_loop(lp)
    yield lp
    lp.call_soon_threadsafe(lp.stop)
    t.join(timeout=5)
    bridge.bind_loop(None)


def _remote(monkeypatch, reply):
    calls = []

    async def call_json(target, method, path, body=None, *, query="",
                        timeout=0, acting_org=None):
        calls.append({"target": target, "method": method, "path": path,
                      "body": body, "acting_org": acting_org})
        return reply
    monkeypatch.setattr(remote_api, "call_json", call_json)
    return calls


def test_bd_runs_on_the_trackers_machine(monkeypatch, loop):
    monkeypatch.setattr(bridge, "_tracker_elsewhere", lambda org: "pub-home")
    monkeypatch.setattr(bridge.subprocess, "run", lambda *a, **k: pytest.fail("ran bd here"))
    rows = [{"id": "auto-1", "labels": ["mission:m"]}]
    calls = _remote(monkeypatch, (200, {"stdout": json.dumps(rows), "stderr": "",
                                        "rc": 0, "truncated": False}, {}))
    assert bridge._bd(["list", "--label", "mission:m"], org="autonomy") == rows
    assert calls == [{"target": (remote_api.FLEET, "pub-home"), "method": "POST",
                      "path": "/api/beads/bd",
                      "body": {"args": ["list", "--label", "mission:m", "--json"]},
                      "acting_org": "autonomy"}]


@pytest.mark.parametrize("reply", [
    (200, {"stdout": "", "stderr": "Error: no beads database found", "rc": 1}, {}),
    (200, {"stdout": "[{\"id\": ", "rc": 0, "truncated": True}, {}),
    (None, None, {"ok": False, "refusal": "unknown-machine"}),
    (409, {"error": "no bead tracker for this organization"}, {}),
])
def test_a_failed_remote_bd_is_unavailable_not_a_crash(monkeypatch, loop, reply):
    monkeypatch.setattr(bridge, "_tracker_elsewhere", lambda org: "pub-home")
    _remote(monkeypatch, reply)
    assert bridge._bd(["list"], org="autonomy") is None


def test_bd_runs_here_when_this_machine_holds_the_tracker(monkeypatch):
    monkeypatch.setattr(bridge, "_tracker_elsewhere", lambda org: None)
    monkeypatch.setattr(remote_api, "call_json", lambda *a, **k: pytest.fail("forwarded"))

    class Done:
        returncode, stdout = 0, "[]"
    monkeypatch.setattr(bridge.subprocess, "run", lambda *a, **k: Done())
    assert bridge._bd(["list"], org="autonomy") == []


def test_called_on_the_loop_it_refuses_rather_than_deadlock(monkeypatch):
    monkeypatch.setattr(bridge, "_tracker_elsewhere", lambda org: "pub-home")
    _remote(monkeypatch, (200, {"stdout": "[]", "rc": 0}, {}))

    async def on_loop():
        bridge.bind_loop(asyncio.get_running_loop())
        return bridge._bd(["list"], org="autonomy")
    try:
        assert asyncio.run(on_loop()) is None
    finally:
        bridge.bind_loop(None)


def test_tasks_route_reads_beads_off_the_loop(monkeypatch, loop):
    monkeypatch.setattr(bridge, "_tracker_elsewhere", lambda org: "pub-home")
    rows = [{"id": "auto-1", "title": "t", "status": "open",
             "labels": ["mission:m1", "pillar:install"]}]

    async def call_json(target, method, path, body=None, *, query="", timeout=0,
                        acting_org=None):
        out = rows if body["args"][0] == "list" else []
        return 200, {"stdout": json.dumps(out), "rc": 0}, {}
    monkeypatch.setattr(remote_api, "call_json", call_json)
    monkeypatch.setattr(api, "_owning_org", lambda request, mid: "autonomy")
    monkeypatch.setattr(api.compose, "load_pillars", lambda org, mid: [
        {"pillar_id": "install", "bead_labels": ["pillar:install"]}])
    app = Starlette(routes=[Route("/api/mission/tasks/{mission_id}", api.list_tasks)])
    r = TestClient(app).get("/api/mission/tasks/m1")
    assert r.status_code == 200
    assert [t["id"] for t in r.json()["tasks"]["install"]] == ["auto-1"]


SJC, HOME = "5" * 64, "3" * 64


@pytest.fixture
def fleet(monkeypatch):
    """This machine is SJC; Home is the other roster machine."""
    from tools.dashboard import session_control_client

    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(SJC, "m-sjc"))
    monkeypatch.setattr(session_control_client, "resolve_machine",
                        lambda name, **kw: {"SJC": SJC, "Home": HOME, SJC: SJC,
                                            HOME: HOME, "33333333": HOME}.get(name))


@pytest.mark.parametrize("seat, here", [
    ("auto-1106-230404@SJC", "auto-1106-230404"),
    ("auto-1106-230404@" + SJC, "auto-1106-230404"),
    ("auto-1106-230404", "auto-1106-230404"),
    ("host-1020-220308@Home", "host-1020-220308@" + HOME),
    ("host-1020-220308@33333333", "host-1020-220308@" + HOME),
    ("host-1020-220308@Nowhere", "host-1020-220308@Nowhere"),
    ("", ""),
])
def test_a_seat_resolves_through_the_roster(fleet, seat, here):
    assert api._address_here(seat) == here


def test_session_index_includes_other_machines_sessions(monkeypatch):
    monkeypatch.setattr(dashboard_db, "get_all_sessions", lambda: [
        {"tmux_name": "auto-local", "label": "Local work"},
        {"tmux_name": "auto-dead", "label": "Old"}])
    monkeypatch.setattr(dashboard_db, "get_live_sessions", lambda: [{"tmux_name": "auto-local"}])
    monkeypatch.setattr(session_presence, "remote_status_rows", lambda: [
        {"tmux_name": "host-1020-220308@Home", "label": "Installer", "reachable": True,
         "machine_pub": HOME},
        {"tmux_name": "auto-gone@Home", "label": "", "reachable": False,
         "machine_pub": HOME}])
    assert api._session_index() == {
        "auto-local": {"label": "Local work", "live": True},
        "auto-dead": {"label": "Old", "live": False},
        "host-1020-220308@" + HOME: {"label": "Installer", "live": True},
        "auto-gone@" + HOME: {"label": "", "live": False},
    }


def test_relays_reach_a_seat_on_this_and_on_another_machine(monkeypatch, fleet):
    sent = []

    async def deliver(handle, to, message):
        sent.append(to)
        return {"delivered": True}
    monkeypatch.setattr(api, "_owning_org", lambda request, mid: "autonomy")
    monkeypatch.setattr(api, "_identity", lambda request, org=None: "persona-key")
    monkeypatch.setattr(api.compose, "load_pillars", lambda org, mid: [
        {"pillar_id": "install", "coordinator_session": "auto-coord@SJC"}])
    monkeypatch.setattr(dashboard_db, "session_exists", lambda n: n == "auto-coord")
    monkeypatch.setattr(crosstalk_delivery, "deliver_from_chat", deliver)
    path = "/api/mission/item/{mission_id}/{pillar_id}/{item_id}/reply"
    app = Starlette(routes=[Route(path, api._entry_route(
        lambda org, mid, pid, iid, *, text, by: {"kind": "question",
                                                  "asked_by": "auto-builder@Home"},
        what="question reply"), methods=["POST"])])
    r = TestClient(app).post("/api/mission/item/m1/install/q1/reply", json={"text": "yes"})
    assert r.status_code == 200, r.text
    assert r.json()["relayed"] is True and r.json()["asker_notified"] is True
    assert sent == ["auto-coord", "auto-builder@" + HOME]
