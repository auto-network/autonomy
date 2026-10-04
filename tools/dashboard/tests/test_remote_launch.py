"""Remote launch (graph://7eb29bc8-31a §9.2, §9.4, bead auto-8xlgo,
graph://9642ab99-bae T5a): ``POST /api/session/create`` naming another fleet
machine runs that SAME route there through the remote API. There it starts a
workspace session through the dashboard's own create path, records the
handshake-proved machine as its provenance, returns the same session on a
retried operation id, and refuses with typed reasons. The caller's tests run
the real streamed reply end to end in process (remote_loopback)."""

from __future__ import annotations

import asyncio
import json

import pytest

from tools.dashboard import api_auth, remote_api, server
from tools.dashboard import session_control_client as scc
from tools.dashboard import session_presence
from tools.dashboard.dao import dashboard_db
from tools.dashboard.tests import remote_loopback as loop

PEER = "a1" * 32
HERE = session_presence.LocalMachine("b1" * 32, "b2" * 32)
OP_ID = "0f" * 16


class Response:
    def __init__(self, status, payload):
        self.status_code = status
        self.body = json.dumps(payload).encode()


@pytest.fixture
def db(tmp_path, monkeypatch):
    dashboard_db.init_db(tmp_path / "dashboard.db")
    monkeypatch.setattr(session_presence, "local_machine", lambda: HERE)
    monkeypatch.setattr(session_presence, "_machine_names",
                        lambda: {HERE.machine_id: "sjc-2"})
    monkeypatch.setattr(server, "_fleet_launch_lock", None)
    return tmp_path


def _creator(monkeypatch, calls, *, status=202, error=None, code=None):
    """The far machine's own create path, recorded."""
    async def create(body, request=None, provenance=None, **_kw):
        calls.append(body)
        name = f"auto-remote-{len(calls)}"
        if status == 202:
            dashboard_db.upsert_session(name, "container", body["project"])
            if provenance:
                dashboard_db.set_launch_provenance(name, **provenance)
            return Response(202, {"tmux_name": name, "pending": True})
        return Response(status, {"error": error, **({"code": code} if code else {})})

    monkeypatch.setattr(server, "_create_session_from_body", create)


def _launch(body=None, peer=PEER):
    """The far machine's side: a launch the fleet machine *peer* sent
    through the remote API. ``(status, data)``."""
    body = {"operation_id": OP_ID, "project": "autonomy-developer-opus",
            "model": "claude-opus-5-5", **(body or {})}
    caller = remote_api.RemoteCaller(remote_api.FLEET, machine_pub=peer)
    response = asyncio.run(server._create_fleet_caller_session(body, caller))
    return response.status_code, json.loads(response.body)


def test_a_launch_runs_the_local_create_and_records_the_proved_peer(db, monkeypatch):
    calls = []
    _creator(monkeypatch, calls)
    status, data = _launch({"launched_by": "somebody-else", "home_machine": "cc" * 32})
    assert status == 202, data
    assert data == {"tmux_name": "auto-remote-1", "machine_pub": HERE.machine_pub,
                    "machine": "sjc-2"}
    assert calls == [{"type": "container", "project": "autonomy-developer-opus",
                      "model": "claude-opus-5-5"}]
    row = dashboard_db.get_session("auto-remote-1")
    # the machine the handshake proved, never the body's claims
    assert row["home_machine"] == PEER
    assert row["launched_by"] == f"machine:{PEER}"
    assert row["launch_op_id"] == OP_ID


def test_a_retried_operation_returns_the_session_it_already_started(db, monkeypatch):
    calls = []
    _creator(monkeypatch, calls)
    first, second = _launch(), _launch()
    assert len(calls) == 1
    assert second[1]["tmux_name"] == first[1]["tmux_name"]
    assert second[1]["repeated"] is True


@pytest.mark.parametrize("status,error,code,refusal", [
    (400, "Unknown project 'nope'", "unknown-project", scc.WORKSPACE_UNAVAILABLE),
    (500, "Project config error: bad", "workspace-config-error", scc.WORKSPACE_CONFIG_ERROR),
    # The code comes from the create response's ``code`` field, not its prose.
    (400, "Unknown project 'nope'", None, scc.LAUNCH_REFUSED),
    (503, "session lifecycle queue is full", None, scc.LAUNCH_REFUSED),
])
def test_a_create_failure_is_a_typed_refusal_with_its_reason(db, monkeypatch, status, error,
                                                             code, refusal):
    _creator(monkeypatch, [], status=status, error=error, code=code)
    got, data = _launch()
    assert (got, data["refusal"]) == (409, refusal)
    assert error in data["error"]


@pytest.mark.parametrize("body,code", [
    ({"operation_id": "short"}, "bad-operation-id"),
    ({"project": ""}, "missing-project"),
    ({"type": "host"}, "launch-refused"),
])
def test_malformed_launches_are_refused_before_any_create(db, monkeypatch, body, code):
    calls = []
    _creator(monkeypatch, calls)
    status, data = _launch(body)
    assert (status, data["refusal"]) == (400, code)
    assert calls == []


def test_the_presence_row_carries_the_launch_provenance(db, monkeypatch):
    _creator(monkeypatch, [])
    _launch()
    live = [r for r in dashboard_db.get_live_sessions()
            if r["tmux_name"] == "auto-remote-1"]
    rows = session_presence.desired_rows(HERE.machine_id, live)
    assert rows["auto-remote-1"]["home_machine"] == PEER
    assert rows["auto-remote-1"]["launched_by"] == f"machine:{PEER}"


@pytest.mark.parametrize("state", ["FAILED", "ENDED"])
def test_a_retry_of_a_launch_whose_session_died_is_refused_not_repeated(db, monkeypatch, state):
    calls = []
    _creator(monkeypatch, calls)
    _status, first = _launch()
    name = first["tmux_name"]
    conn = dashboard_db.get_conn()
    conn.execute("UPDATE tmux_sessions SET state = ? WHERE tmux_name = ?", (state, name))
    conn.commit()
    status, retry = _launch()
    assert (status, retry["refusal"]) == (409, scc.LAUNCH_OP_SPENT)
    assert name in retry["error"] and state in retry["error"]
    assert len(calls) == 1


# ── the caller: api_session_create with ``machine``, through the remote API ──


@pytest.fixture
def remote(db, monkeypatch):
    """This process is the caller and, through the loopback, the far
    machine PEER, whose create path is recorded."""
    monkeypatch.setattr(api_auth, "require_global_api_authority", lambda request: None)
    monkeypatch.setattr(scc, "resolve_machine",
                        lambda name, **_: PEER if name in ("sjc-2", PEER) else None)
    calls, sent = [], []
    _creator(monkeypatch, calls)
    loop.install(monkeypatch, server.app, calls=sent)
    return calls, sent


def _post(body):
    response = asyncio.run(server._create_remote_session(object(), body))
    return response.status_code, json.loads(response.body)


def test_a_remote_create_runs_the_same_route_there_and_answers_like_a_local_one(remote):
    calls, sent = remote
    status, data = _post({"machine": "sjc-2", "project": "p", "model": "m"})
    assert status == 202, data
    assert sent == [("fleet", PEER, "POST", "/api/session/create")]
    assert calls == [{"type": "container", "project": "p", "model": "m"}]
    assert data == {"tmux_name": "auto-remote-1", "label": "", "type": "container",
                    "pending": True, "machine": "sjc-2", "machine_pub": HERE.machine_pub,
                    "operation_id": data["operation_id"]}
    assert len(data["operation_id"]) == 32
    assert dashboard_db.get_session("auto-remote-1")["home_machine"] == loop.CALLER_MACHINE


def test_a_remote_create_needs_a_workspace_project(remote):
    _calls, sent = remote
    assert _post({"machine": "sjc-2", "type": "host"})[0] == 400
    assert _post({"machine": "sjc-2"})[0] == 400
    assert sent == []


def test_a_refused_launch_carries_the_far_machines_refusal(remote, monkeypatch):
    _creator(monkeypatch, [], status=400, error="Unknown project 'p'", code="unknown-project")
    status, data = _post({"machine": "sjc-2", "project": "p"})
    assert (status, data["refusal"], data["at"]) == (409, scc.WORKSPACE_UNAVAILABLE, "peer")


@pytest.mark.parametrize("refusal", [
    "destination-slot-absent", "handshake-timeout", "connector-call-failed"])
def test_a_machine_that_cannot_be_reached_is_a_502(remote, monkeypatch, refusal):
    loop.refusing(monkeypatch, {"v": 1, "ok": False, "refusal": refusal, "at": "local"})
    status, data = _post({"machine": "sjc-2", "project": "p"})
    assert (status, data["refusal"]) == (502, refusal)


def test_naming_this_machine_creates_locally(remote, monkeypatch):
    _calls, sent = remote
    monkeypatch.setattr(scc, "resolve_machine", lambda name, **_: HERE.machine_pub)
    seen = []

    async def local(body, request=None, **_kw):
        seen.append(body)
        return Response(202, {"tmux_name": "auto-local"})

    monkeypatch.setattr(server, "_create_session_from_body", local)
    assert _post({"machine": "here", "project": "p"})[0] == 202
    assert seen == [{"project": "p"}] and sent == []


def test_a_remote_create_requires_global_authority(remote, monkeypatch):
    from starlette.responses import JSONResponse

    _calls, sent = remote
    monkeypatch.setattr(api_auth, "require_global_api_authority",
                        lambda request: JSONResponse({"error": "no"}, status_code=403))
    assert _post({"machine": "sjc-2", "project": "p"})[0] == 403
    assert sent == []


def test_a_session_principal_reaching_the_remote_create_directly_is_refused(db):
    """Session bearers are routed to their own launch path before this one;
    the remote create stays a fail-closed backstop for them."""
    from types import SimpleNamespace

    request = SimpleNamespace(
        method="POST", url=SimpleNamespace(path="/api/session/create"),
        state=SimpleNamespace(api_principal=api_auth.ApiPrincipal(
            api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-x", org="alpha")))
    response = asyncio.run(server._create_remote_session(
        request, {"machine": "sjc-2", "project": "p"}))
    assert response.status_code == 403
    assert json.loads(response.body)["error"] == "global operator authority required"


def test_a_caller_operation_id_is_used_and_a_bad_one_refused(remote):
    op_id = "ab" * 16
    status, data = _post({"machine": "sjc-2", "project": "p", "operation_id": op_id})
    assert status == 202 and data["operation_id"] == op_id
    assert dashboard_db.get_session(data["tmux_name"])["launch_op_id"] == op_id
    assert _post({"machine": "sjc-2", "project": "p", "operation_id": "nope"})[0] == 400


def test_a_lost_reply_is_retried_with_the_same_id_and_starts_one_session(remote, monkeypatch):
    """The far machine launches, the reply is lost, the retry with the SAME
    operation id returns that session, repeated, and there is one."""
    calls, _sent = remote
    real = scc.request_streamed
    attempts = []

    async def lossy(machine, op, body=None, *, timeout=15.0, request_body=None):
        attempts.append(json.loads(request_body))
        record, pieces = await real(machine, op, body, timeout=timeout,
                                    request_body=request_body)
        if len(attempts) == 1:
            # The far route ran; its reply never arrived.
            async for _piece in pieces:
                pass
            return {"v": 1, "ok": False, "refusal": "reply-lost", "at": "local"}, None
        return record, pieces

    monkeypatch.setattr(scc, "request_streamed", lossy)
    status, data = _post({"machine": "sjc-2", "project": "p"})
    assert status == 202, data
    assert attempts[0]["operation_id"] == attempts[1]["operation_id"]
    assert data["tmux_name"] == "auto-remote-1" and data["repeated"] is True
    assert len(calls) == 1
