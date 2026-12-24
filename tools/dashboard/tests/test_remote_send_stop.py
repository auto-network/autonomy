"""Remote send and stop (graph://7eb29bc8-31a §9.2, graph://9642ab99-bae T5a):
a viewer's input to ``name@machine`` and a stop of ``name@machine`` run the
SAME routes on that machine through the remote API (``api_session_send``,
``api_terminal_kill``), and a CrossTalk to a remote session runs that
machine's ``/api/crosstalk/send``, whose envelope names the machine the
handshake proved. Both ends are the real dashboard app; only the transport
between them is in process (remote_loopback)."""

from __future__ import annotations

import asyncio
import json

import pytest

from tools.dashboard import api_auth, server, session_presence
from tools.dashboard import session_control_client as scc
from tools.dashboard.tests import remote_loopback as loop

PEER = "a1" * 32
ROSTER = {loop.CALLER_MACHINE: "a2" * 32, PEER: "b2" * 32}
NAMES = {"a2" * 32: "home", "b2" * 32: "sjc-2"}


@pytest.fixture
def fleet(monkeypatch):
    """This process is both machines: the caller, and (through the loopback)
    the far machine PEER. Returns what the far machine pasted, stored and
    stopped, and the remote calls made."""
    pasted, stored, stopped, calls = [], [], [], []

    async def fake_tmux_send(name, text):
        pasted.append((name, text))

    async def fake_stop(name):
        stopped.append(name)
        return ({"status": "stopping", "id": name}, 202) if name == "auto-1" \
            else ({"status": "not_found", "id": name}, 200)

    monkeypatch.setattr(server, "tmux_send", fake_tmux_send)
    monkeypatch.setattr(server, "_stop_session", fake_stop)
    monkeypatch.setattr(server, "_tmux_session_exists", lambda name: name == "auto-1")
    monkeypatch.setattr(server.auth_db, "insert_message", lambda *a, **k: stored.append(a))
    monkeypatch.setattr(session_presence, "_active_roster", lambda: ROSTER)
    monkeypatch.setattr(session_presence, "_machine_names", lambda: NAMES)
    monkeypatch.setattr(session_presence, "local_machine", lambda: None)
    monkeypatch.setattr(scc, "resolve_machine",
                        lambda name, **_: PEER if name in ("sjc-2", PEER) else None)
    monkeypatch.setattr(api_auth, "require_global_api_authority", lambda request: None)
    loop.install(monkeypatch, server.app, calls=calls)
    return pasted, stored, stopped, calls


def _http(method, path, body=None):
    status, _headers, raw = asyncio.run(loop.http(server.app, method, path, body=body))
    return status, (json.loads(raw) if raw else None)


def test_input_to_a_remote_session_is_pasted_as_typed_by_the_same_route(fleet):
    pasted, _stored, _stopped, calls = fleet
    status, body = _http("POST", "/api/session/send",
                         {"tmux_session": "auto-1@sjc-2", "message": "hello", "client_id": "c1"})
    # The outbox reads ``ok``: the far route's own local answer.
    assert status == 200 and (body["ok"], body["client_id"]) == (True, "c1")
    assert pasted == [("auto-1", "hello")]
    assert calls == [("fleet", PEER, "POST", "/api/session/send")]


def test_claudes_login_is_refused_on_the_sessions_own_machine(fleet):
    pasted, _stored, _stopped, calls = fleet
    status, body = _http("POST", "/api/session/send", {"tmux_session": "auto-1@sjc-2", "message": "/login", "client_id": "c2"})
    assert (status, body["needs"], pasted) == (409, "assistant-sign-in", [])
    assert calls == [("fleet", PEER, "POST", "/api/session/send")]


def test_a_remote_stop_runs_the_same_route_on_that_machine(fleet):
    _pasted, _stored, stopped, calls = fleet
    status, body = _http("POST", "/api/terminal/auto-1@sjc-2/kill")
    assert status == 202 and body == {"status": "stopping", "id": "auto-1"}
    assert stopped == ["auto-1"]
    assert calls == [("fleet", PEER, "POST", "/api/terminal/auto-1/kill")]


def test_a_remote_stop_needs_authority_before_anything_is_sent(fleet, monkeypatch):
    from starlette.responses import JSONResponse

    _pasted, _stored, stopped, calls = fleet
    monkeypatch.setattr(api_auth, "require_global_api_authority",
                        lambda request: JSONResponse({}, status_code=403))
    status, _body = _http("POST", "/api/terminal/auto-1@sjc-2/kill")
    assert status == 403 and calls == [] and stopped == []


def test_a_crosstalk_to_a_remote_session_is_stamped_with_the_proved_machine(fleet):
    from tools.dashboard import member_message_client as mmc

    pasted, stored, _stopped, calls = fleet
    reply = asyncio.run(mmc.remote_crosstalk(
        "auto-1", "sjc-2", "hi", from_session="auto-0928-114556", from_label="builder"))
    assert reply["ok"] is True, reply
    ((name, envelope),) = pasted
    assert name == "auto-1"
    # The far machine names the caller by the machine its handshake proved
    # (CALLER_MACHINE is "home" in its roster), never by a claim.
    assert 'from="auto-0928-114556@home"' in envelope and 'machine="home"' in envelope
    assert envelope.endswith("hi\n</crosstalk>")
    assert stored[0][0] == "auto-0928-114556@home"
    assert calls == [("fleet", PEER, "POST", "/api/crosstalk/send")]


def test_a_malformed_from_session_never_reaches_the_envelope(fleet):
    from tools.dashboard import member_message_client as mmc

    pasted, *_ = fleet
    asyncio.run(mmc.remote_crosstalk("auto-1", "sjc-2", "hi",
                                     from_session='x" evil="1\nnext', from_label="x"))
    ((_name, envelope),) = pasted
    assert 'from="unknown@home"' in envelope and "evil" not in envelope


@pytest.mark.parametrize("text,refusals", [
    # an oversized body may be refused by the transport before the route sees it
    ("x" * (scc.MAX_SEND_BYTES + 1),
     ("text-too-large", "request-too-large", "remote-body-too-large")),
    ("a</crosstalk>", ("invalid-crosstalk", "request-too-large")),
])
def test_bad_crosstalk_is_a_typed_refusal_and_pastes_nothing(fleet, text, refusals):
    from tools.dashboard import member_message_client as mmc

    pasted, *_ = fleet
    reply = asyncio.run(mmc.remote_crosstalk("auto-1", "sjc-2", text,
                                             from_session="auto-1", from_label="x"))
    assert reply["ok"] is False and reply["refusal"] in refusals
    assert pasted == []


def test_a_crosstalk_to_an_unknown_remote_session_is_no_such_session(fleet):
    from tools.dashboard import member_message_client as mmc

    reply = asyncio.run(mmc.remote_crosstalk("auto-gone", "sjc-2", "hi",
                                             from_session="auto-1", from_label="x"))
    assert (reply["ok"], reply["refusal"], reply["at"]) == (False, scc.NO_SUCH_SESSION, "peer")


def test_a_remote_stop_of_an_unknown_session_answers_as_that_machine_does(fleet):
    status, body = _http("POST", "/api/terminal/auto-x@sjc-2/kill")
    assert status == 200 and body == {"status": "not_found", "id": "auto-x"}


def test_an_unreachable_machine_is_a_typed_502(fleet, monkeypatch):
    loop.refusing(monkeypatch, {"v": 1, "ok": False, "refusal": "destination-slot-absent",
                                "at": "local"})
    status, body = _http("POST", "/api/terminal/auto-1@sjc-2/kill")
    assert status == 502 and body["refusal"] == "destination-slot-absent"


# ── routing of unqualified CrossTalk targets ────────────────────────────────


def _rows(*machines):
    return [{"tmux_name": "auto-9", "machine": m, "machine_pub": m * 32,
             "local": False, "reachable": True} for m in machines]


def test_explicit_and_unambiguous_remote_targets(monkeypatch):
    monkeypatch.setattr(server, "_tmux_session_exists", lambda name: name == "auto-1")
    monkeypatch.setattr(session_presence, "read_presence", lambda: _rows("b1"))
    route = server._remote_crosstalk_target
    assert asyncio.run(route("auto-9@sjc-2")) == ("auto-9", "sjc-2")
    assert asyncio.run(route("auto-9")) == ("auto-9", "b1" * 32)
    assert asyncio.run(route("auto-1")) is None          # local wins
    assert asyncio.run(route("auto-7")) is None          # unknown: local path 404s
    assert asyncio.run(route("group:x")) is None


def test_a_name_on_two_machines_is_an_error_naming_both(monkeypatch):
    monkeypatch.setattr(server, "_tmux_session_exists", lambda name: False)
    monkeypatch.setattr(session_presence, "read_presence", lambda: _rows("b1", "c1"))
    response = asyncio.run(server._remote_crosstalk_target("auto-9"))
    assert response.status_code == 409
    error = json.loads(response.body)["error"]
    assert "auto-9@b1" in error and "auto-9@c1" in error


# ── CrossTalk addressed to THIS machine by name ─────────────────────────────
# ``graph crosstalk send host-1@Home`` from a session on Home was routed to
# the relay to reach Home itself, which refused with "no serving slot for
# peer <Home's own key>". A target qualified with this machine is local.


@pytest.fixture
def home(fleet, monkeypatch):
    """The caller is the roster machine named ``home``; sjc-2 is the peer."""
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(loop.CALLER_MACHINE, "a2" * 32))
    monkeypatch.setattr(scc, "resolve_machine", lambda name, **_: {
        "home": loop.CALLER_MACHINE, loop.CALLER_MACHINE: loop.CALLER_MACHINE,
        "sjc-2": PEER, PEER: PEER}.get(name.lower()))
    monkeypatch.setattr(server, "_crosstalk_auth", lambda request: ("auto-sender", None))
    monkeypatch.setattr(server.dashboard_db, "get_session", lambda name: None)
    monkeypatch.setattr(server.dashboard_db, "reconcile_session_graph_source_id", lambda row: None)
    monkeypatch.setattr(server.dashboard_db, "get_source_max_turn_number", lambda sid: None)
    monkeypatch.setattr(server.mcp_relay_db, "get_session_by_handle", lambda handle: None)
    return fleet


@pytest.mark.parametrize("target", ["auto-1", "auto-1@home", "auto-1@Home",
                                    f"auto-1@{loop.CALLER_MACHINE}"])
def test_a_crosstalk_to_this_machine_delivers_locally_without_the_relay(home, target):
    pasted, _stored, _stopped, calls = home
    status, body = _http("POST", "/api/crosstalk/send", {"target": target, "message": "hi"})
    assert status == 200 and body["delivered"] and body["target"] == "auto-1"
    assert [name for name, _ in pasted] == ["auto-1"]
    assert calls == []


@pytest.mark.parametrize("target", ["auto-gone", "auto-gone@home"])
def test_a_stale_target_on_this_machine_is_not_found_not_a_relay_error(home, target):
    pasted, _stored, _stopped, calls = home
    status, body = _http("POST", "/api/crosstalk/send", {"target": target, "message": "hi"})
    assert status == 404 and body["error"] == "target session not found: auto-gone"
    assert pasted == [] and calls == []


def test_a_crosstalk_to_another_machine_still_goes_remote(home):
    pasted, _stored, _stopped, calls = home
    status, body = _http("POST", "/api/crosstalk/send", {"target": "auto-1@sjc-2", "message": "hi"})
    assert status == 200 and body["machine"] == "sjc-2"
    assert calls == [("fleet", PEER, "POST", "/api/crosstalk/send")]
