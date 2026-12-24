"""Delivery into a microvm session goes through its host's forwarded send
(graph://11b8d0f1-4b0 §2 rows 3, 25, 26 and §10.1; auto-q92rg, D6).

A microvm session has no pane on this machine. CrossTalk, an identity
refresh and a task notification each reach it as exactly one
``POST /api/session/send`` to its host, carrying the text the local path
would paste; a container session still pastes here. A viewer's send keeps
its client_id in this machine's pending_outbound before the forward, so the
echo in this machine's transcript copy confirms the sending row.
"""

from __future__ import annotations

import asyncio
import functools
import json
import threading

import pytest

from tools.dashboard import pending_outbound, server, session_presence, tmux_route
from tools.dashboard import session_control_client as scc
from tools.dashboard import tmux_send as tmux_send_mod
from tools.dashboard.dao import dashboard_db
from tools.dashboard.tests import remote_loopback

HOME_PUB = "a0" * 32
HOST_PUB = "f3" * 32


#: The host as its organization's fold lists it (auto-yhsbs.7): every call
#: to it is in the organization's scope.
ORG_HOST = {"org": "autonomy", "persona_pub": "d3" * 32, "machine_pub": HOST_PUB}


@pytest.fixture(autouse=True)
def _org_host(monkeypatch):
    from tools.dashboard import fleet_machines

    monkeypatch.setattr(fleet_machines, "org_hosts",
                        lambda orgs=None: [{**ORG_HOST, "machine_id": "e3" * 32}])
VM = "auto-test-designer"       # seeded by conftest.test_db
SENDER = "auto-sender"


def sync(fn):
    @functools.wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return run


class Host:
    """The host service's send route as the transport reaches it."""

    def __init__(self, monkeypatch, status: int = 200, refusal: str | None = None):
        self.sends: list[dict] = []
        self.in_flight_at_forward: list[bool] = []
        self.status, self.refusal = status, refusal
        # The host is reached in its organization (auto-yhsbs.7): the
        # member-message transport, at its organization target.
        from tools.dashboard import member_message_client as mmc

        monkeypatch.setattr(mmc, "request_streamed", self._request)

    async def _request(self, machine, op, body=None, *, timeout=15.0, request_body=None):
        assert (machine, op) == (ORG_HOST, "api")
        raw = bytearray()
        if isinstance(request_body, (bytes, bytearray)):
            raw += request_body
        elif request_body is not None:
            async for chunk in request_body:
                raw += chunk
        sent = json.loads(raw or b"{}")
        self.sends.append({"method": body["method"], "path": body["path"], **sent})
        cid = sent.get("client_id")
        self.in_flight_at_forward.append(
            bool(cid) and pending_outbound.is_in_flight(sent.get("tmux_session"), cid))
        if self.refusal:
            return {"v": 1, "ok": False, "refusal": self.refusal, "at": "peer"}, None
        return await remote_loopback.streamed_json(
            self.status, {"ok": self.status < 400, "tmux_session": sent.get("tmux_session")})


class Panes:
    """This machine's tmux: what would have been pasted here."""

    def __init__(self, monkeypatch):
        self.pasted: list[tuple[str, str]] = []
        paste = lambda target, text: self.pasted.append((target, text))  # noqa: E731
        monkeypatch.setattr(tmux_send_mod, "_tmux_paste", paste)
        monkeypatch.setattr(tmux_send_mod, "_tmux_paste_checked", paste)
        monkeypatch.setattr(tmux_send_mod, "_tmux_enter", lambda target: None)
        monkeypatch.setattr(tmux_send_mod, "_tmux_enter_checked", lambda target: None)
        monkeypatch.setattr(asyncio, "sleep", _no_sleep)


_real_sleep = asyncio.sleep


async def _no_sleep(delay, *args, **kwargs):
    await _real_sleep(0)


@pytest.fixture
def vm(test_app, monkeypatch):
    from tools.dashboard import api_auth

    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(HOME_PUB, "machine-home"))
    real = api_auth.principal_from_request
    operator = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE,
                                     subject="operator")
    monkeypatch.setattr(api_auth, "principal_from_request", lambda r: (
        operator if real(r).kind is api_auth.ApiPrincipalKind.COMPATIBILITY else real(r)))
    monkeypatch.setattr(server, "_crosstalk_auth", lambda request: (SENDER, None))
    monkeypatch.setattr(server.auth_db, "insert_message", lambda *a, **k: None)
    # Nothing is a pane here: a microvm session must not need one.
    monkeypatch.setattr(server, "_tmux_session_exists", lambda name: False)
    pending_outbound.clear_session(VM)
    dashboard_db.set_session_placement(VM, backend="microvm", host="SJC-3",
                                       host_machine_pub=HOST_PUB, grant_id="grant-1",
        host_persona_pub=ORG_HOST["persona_pub"])
    # The host's event stream is up (RemoteEvents.connected), unless a test
    # takes it down.
    reachable = {HOST_PUB}
    monkeypatch.setattr(tmux_route, "_host_connected", lambda pub: pub in reachable)
    yield SimpleVM(Host(monkeypatch), Panes(monkeypatch), reachable)
    pending_outbound.clear_session(VM)


class SimpleVM:
    def __init__(self, host, panes, reachable):
        self.host, self.panes, self.reachable = host, panes, reachable


async def _settled(host: Host, count: int = 1, seen=None) -> None:
    """Fire-and-forget deliveries run as tasks: wait for them to land (at the
    host, or in *seen*), then a little longer, so a second one would show."""
    seen = host.sends if seen is None else seen
    for _ in range(200):
        if len(seen) >= count:
            break
        await _real_sleep(0.01)
    await _real_sleep(0.05)


def _http(app, method, path, body=None):
    return remote_loopback.http(app, method, path, body=body)


@sync
async def test_a_crosstalk_to_a_microvm_session_is_one_forwarded_send(vm, test_app):
    status, _h, out = await _http(test_app, "POST", "/api/crosstalk/send",
                                  {"target": VM, "message": "ping from a peer"})
    assert status == 200, out[:300]
    await _settled(vm.host)
    [sent] = vm.host.sends
    assert (sent["method"], sent["path"], sent["tmux_session"]) == (
        "POST", "/api/session/send", VM)
    assert sent["message"].startswith(f'<crosstalk from="{SENDER}"')
    assert "ping from a peer" in sent["message"]
    assert vm.panes.pasted == []


@sync
async def test_claudes_login_goes_to_no_vm_either(vm, test_app):
    """A VM's send has a path of its own (_send_on_host); the words beside it still go."""
    status, _h, out = await _http(test_app, "POST", "/api/session/send", {"tmux_session": VM, "message": "/login", "client_id": "c-l"})
    assert status == 409 and b"assistant-sign-in" in out and not pending_outbound.is_in_flight(VM, "c-l")
    status, _h, out = await _http(test_app, "POST", "/api/session/send", {"tmux_session": VM, "message": "What does /login do?", "client_id": "c-m"})
    assert status == 200, out[:300]
    await _settled(vm.host)
    assert [s["message"] for s in vm.host.sends] == ["What does /login do?"]


@sync
async def test_a_crosstalk_to_a_vm_whose_host_is_unreachable_is_not_delivered(vm, test_app):
    """§7: an unreachable host is never shown live, so a send to its session
    is not reported delivered (auto-q92rg review item); nothing is sent."""
    vm.reachable.clear()
    status, _h, out = await _http(test_app, "POST", "/api/crosstalk/send",
                                  {"target": VM, "message": "ping from a peer"})
    assert status == 404, out[:300]
    assert b'"delivered": true' not in out and b'"delivered":true' not in out
    await _settled(vm.host)
    assert vm.host.sends == [] and vm.panes.pasted == []
    assert not tmux_route.deliverable(VM)
    vm.reachable.add(HOST_PUB)
    assert tmux_route.deliverable(VM)


def test_with_no_event_streams_a_placed_vm_stays_deliverable(vm, monkeypatch):
    """Outside a dashboard that runs the streams (a CLI, a test), the
    answer is the placement alone, as before."""
    monkeypatch.setattr(tmux_route, "_host_connected", None)
    assert tmux_route.deliverable(VM)


@sync
async def test_an_identity_refresh_is_one_forwarded_send(vm, test_app):
    status, _h, out = await _http(test_app, "POST",
                                  f"/api/session/{VM}/request-identity-refresh", {})
    assert status == 200, out[:300]
    await _settled(vm.host)
    [sent] = vm.host.sends
    assert sent["path"] == "/api/session/send" and sent["tmux_session"] == VM
    assert 'from="dashboard-ui"' in sent["message"]
    assert "graph set-label" in sent["message"]
    assert vm.panes.pasted == []


@sync
async def test_a_task_notification_is_one_forwarded_send(vm, test_app):
    status, _h, out = await _http(test_app, "POST", "/api/session/notify", {
        "tmux_session": VM, "notification_id": "n-1", "kind": "agent-test",
        "status": "passed", "summary": "37 passed"})
    assert status == 200 and json.loads(out)["status"] == "accepted", out[:300]
    await _settled(vm.host)
    [sent] = vm.host.sends
    assert sent["tmux_session"] == VM
    assert sent["message"].startswith("<task-notification>")
    assert "<summary>37 passed</summary>" in sent["message"]
    assert vm.panes.pasted == []


@sync
async def test_a_notification_from_a_thread_forwards_on_the_dashboards_loop(vm, test_app,
                                                                         monkeypatch):
    """The vault-release wake (session_notify.deliver_task_notification_sync)
    runs in a worker thread, where there is no running loop."""
    from tools.dashboard import session_notify

    monkeypatch.setattr(tmux_send_mod, "_loop", asyncio.get_running_loop())
    got = []
    worker = threading.Thread(target=lambda: got.append(
        session_notify.deliver_task_notification_sync(
            VM, "vault-open:1", kind="vault", status="approved", summary="released")))
    worker.start()
    while worker.is_alive():
        await _real_sleep(0.01)
    assert got == ["accepted"]
    await _settled(vm.host)
    [sent] = vm.host.sends
    assert "<summary>released</summary>" in sent["message"]
    assert vm.panes.pasted == []


@sync
async def test_a_container_session_still_pastes_here(vm, test_app, monkeypatch):
    """The backend alone decides: a container row with a stray host still
    pastes here."""
    dashboard_db.set_session_placement(VM, backend="container", host_machine_pub=HOST_PUB)
    monkeypatch.setattr(server, "_tmux_session_exists", lambda name: name == VM)
    status, _h, _out = await _http(test_app, "POST",
                                   f"/api/session/{VM}/request-identity-refresh", {})
    assert status == 200
    await _settled(vm.host, seen=vm.panes.pasted)
    assert vm.host.sends == []
    assert [t for t, _ in vm.panes.pasted] == [VM]


@sync
async def test_a_viewer_send_is_in_flight_here_before_it_is_forwarded(vm, test_app):
    status, _h, out = await _http(test_app, "POST", "/api/session/send",
                                  {"tmux_session": VM, "message": "hello VM", "client_id": "c-1"})
    assert status == 200, out[:300]
    [sent] = vm.host.sends
    assert (sent["message"], sent["client_id"]) == ("hello VM", "c-1")
    assert vm.host.in_flight_at_forward == [True]
    assert dashboard_db.get_session(VM)["last_input_at"]
    # The echo in this machine's transcript copy confirms the sending row:
    # the tailer's match (session_monitor) finds the client_id.
    assert pending_outbound.match_and_consume(VM, "hello VM") == "c-1"


@sync
async def test_a_repeat_while_in_flight_is_not_sent_again(vm, test_app):
    body = {"tmux_session": VM, "message": "once", "client_id": "c-2"}
    await _http(test_app, "POST", "/api/session/send", body)
    status, _h, out = await _http(test_app, "POST", "/api/session/send", body)
    assert status == 200 and json.loads(out)["status"] == "in_flight"
    assert len(vm.host.sends) == 1


@sync
async def test_a_refused_send_can_be_retried(vm, test_app):
    vm.host.refusal = "handshake-failed"
    body = {"tmux_session": VM, "message": "retry me", "client_id": "c-3"}
    status, _h, _out = await _http(test_app, "POST", "/api/session/send", body)
    assert status == 502
    assert not pending_outbound.is_in_flight(VM, "c-3")
    vm.host.refusal = None
    status, _h, _out = await _http(test_app, "POST", "/api/session/send", body)
    assert status == 200 and len(vm.host.sends) == 2


@sync
async def test_a_lost_reply_is_retried_with_the_same_id(vm, test_app):
    """The host may have pasted it: the retry carries the same client_id,
    the guest's send_id, and the guest drops it as a repeat (§10.3)."""
    vm.host.refusal = "reply-lost"
    body = {"tmux_session": VM, "message": "maybe", "client_id": "c-4"}
    await _http(test_app, "POST", "/api/session/send", body)
    assert not pending_outbound.is_in_flight(VM, "c-4")
    vm.host.refusal = None
    status, _h, _out = await _http(test_app, "POST", "/api/session/send", body)
    assert status == 200
    assert [s["client_id"] for s in vm.host.sends] == ["c-4", "c-4"]


def test_a_send_from_a_thread_with_no_loop_is_an_error(vm, monkeypatch):
    monkeypatch.setattr(tmux_send_mod, "_loop", None)
    with pytest.raises(tmux_send_mod.TmuxSendError):
        tmux_send_mod.tmux_send_sync(VM, "nowhere to go")
