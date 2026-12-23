"""C5 (auto-6mvel): the session relay end to end in one process. A client
inside the "VM" calls the real guest agent's 127.0.0.1:8080; the guest
forwards the connection unread to the host service's relay socket; the
relay forwards the request to the grant's dashboard as the api op with
relayed_session, in the organization's scope, and the dashboard is D3's real
receiver (remote_api.org_op -> session_relay -> the identity middleware and
server.authenticate_session_request). Only the organization channel between
host and dashboard is faked (auto-yhsbs.5). Needs tmux (the guest agent)."""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import json
import time

import pytest

from tools.dashboard import api_auth, microvm_launch, remote_api
from tools.fleet.hostsvc import guest_link, relay as host_relay, session_api
from tools.fleet.hostsvc.tests.test_runtime_api import guest  # noqa: F401 - fixture
from tools.fleet.hostsvc.tests.test_session_api import (  # noqa: F401 - fixture
    BUNDLE, HOME, HOST, ORG, PERSONA, _caller, SESSION, FakeLife, FakeMeasures, _grant, _launch, keys,
)


#: The host's persona in the organization: with HOST (its serving key there),
#: what the org hello proves of it to the member's dashboard.
HOST_PERSONA = "a4" * 32
#: Every host the organization's fold admits: this one, and another.
OTHER_HOST_PERSONA = "a5" * 32
HOSTS = (HOST_PERSONA, OTHER_HOST_PERSONA)
SLUG = "autonomy"


def _as_host(home, payload, body, persona=HOST_PERSONA, machine=HOST):
    """The member's dashboard's org op (remote_api.org_op), called as the
    org channel delivers a call from *machine*/*persona* in ORG."""
    return remote_api.org_op(home)(
        payload, {"org": ORG, "persona_pub": persona, "peer_machine_pub": machine}, body)


def _home_app():
    """D3's receiving app: the dashboard's identity middleware and session
    resolver, and three routes a session calls."""
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from tools.dashboard import server

    async def whoami(request):
        principal = api_auth.principal_from_request(request)
        identity, _err = server.authenticate_session_request(request)
        return JSONResponse({"kind": principal.kind.value,
                             "identity": list(identity) if identity else None,
                             "saw_authorization": request.headers.get("authorization"),
                             "body": (await request.body()).decode()})

    async def send(request):
        sender, err = server._crosstalk_auth(request)
        if err is not None:
            return err
        return JSONResponse({"from": sender, "to": (await request.json())["target"]})

    async def slow(request):
        await asyncio.sleep(1.5)
        return JSONResponse({"waited": True})

    return Starlette(routes=[
        Route("/api/whoami", whoami, methods=["GET", "POST"]),
        Route("/api/crosstalk/send", send, methods=["POST"]),
        Route("/api/approvals/slow", slow),
    ], middleware=[Middleware(api_auth.ApiIdentityMiddleware,
                              authenticate_bearer=server.authenticate_session_request,
                              verify_cookie=lambda v: None, cookie_name="dash")])


class _Rest:
    """A streamed reply's remaining pieces, as the transport hands them."""

    def __init__(self, reply, pieces):
        self.reply, self.pieces = reply, pieces

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        async for piece in self.pieces:
            yield piece, False

    async def cancel(self):
        await self.reply._stop()


@pytest.fixture
def stack(keys, guest, tmp_path, monkeypatch):
    from tools.dashboard import session_presence
    from tools.dashboard.dao import auth_db, dashboard_db

    home = _home_app()
    state = {"down": False, "calls": []}

    async def forward(grant, payload, body):
        state["calls"].append((grant["dashboard_machine_pub"], payload))
        if state["down"]:
            return {"v": 1, "ok": False, "refusal": "connector-call-failed", "at": "local"}, None
        if state.get("not_admitted", 0) > 0:         # the dashboard reloading
            state["not_admitted"] -= 1
            return {"v": 1, "ok": False, "refusal": "member-message-not-a-member", "at": "peer",
                    "detail": "the peer was not admitted by this organization's hello"}, None
        if state.get("tunnel_down", 0) > 0:          # this host's tunnel coming up
            state["tunnel_down"] -= 1
            return {"v": 1, "ok": False, "refusal": host_relay.TUNNEL_DOWN, "at": "local"}, None
        # The grant's member, at its dashboard's serving key, in its org.
        assert (grant["org"], grant["persona_pub"], grant["dashboard_machine_pub"]) == (
            ORG, PERSONA, HOME)

        # The body arrives streamed (an async iterator), never held whole.
        assert body is None or hasattr(body, "__aiter__")
        state["bodies"] = state.get("bodies", 0) + (body is not None)
        reply = await _as_host(home, payload, body)
        if isinstance(reply, dict):
            return reply, None
        pieces = reply.__aiter__()
        first = json.loads(await anext(pieces))
        return first, _Rest(reply, pieces)

    app = session_api.build(FakeLife(), host_machine_pub=HOST, measures=FakeMeasures(),
                            connector=guest_link.UnixDirConnector({SESSION: guest["vsock"]}),
                            state_dir=str(tmp_path / "state"), forward=forward)
    service = app.state.service

    def by_grant(grant_id):
        record = service.session(SESSION)
        if record is None or record["grant"]["grant_id"] != grant_id:
            return None
        return {"tmux_name": SESSION, "state": "ACTIVE", "backend": "microvm",
                "host_machine_pub": HOST, "host_persona_pub": HOST_PERSONA,
                "grant_id": grant_id, "project": "autonomy"}

    monkeypatch.setattr(dashboard_db, "get_session_by_grant", by_grant)
    monkeypatch.setattr(session_presence, "session_org", lambda row: SLUG)
    # The dashboard's store of ORG, and its fold: HOST_PERSONA holds the host role.
    from tools.dashboard import member_message_client, org_authority

    monkeypatch.setattr(member_message_client, "slug_of",
                        lambda genesis: SLUG if genesis == ORG else None)
    monkeypatch.setattr(org_authority, "is_host",
                        lambda slug, persona, at_head=None: slug == SLUG and persona in HOSTS)
    tokens = {hashlib.sha256(b"stolen").hexdigest(): ("auto-victim", "autonomy")}
    monkeypatch.setattr(auth_db, "resolve_token", lambda h: tokens.get(h))
    return app, service, state, guest


def _from_vm(port, method, path, body=None, headers=None):
    """A call from inside the VM to GRAPH_API (the guest's 8080)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    started = time.monotonic()
    conn.request(method, path, body=body, headers=headers or {})
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, json.loads(data), time.monotonic() - started


def _run(stack, keys, steps):
    """Create the session through the host app, then run *steps* (blocking
    calls from the VM) on an executor while the relay serves in this loop."""
    app, service, state, guest = stack
    content_type, pieces = microvm_launch.multipart(_launch(_grant(keys)), BUNDLE)

    async def main():
        reply = await remote_api.dispatch(app, {
            "method": "POST", "path": "/api/session/create", "query": "",
            "headers": {"content-type": content_type}},
            _caller(), pieces())
        assert json.loads([m async for m in reply][0])["result"]["status"] == 202
        return await asyncio.get_running_loop().run_in_executor(None, steps)

    try:
        return asyncio.run(main())
    finally:
        for ctl in list(app.state.guests.controls.values()):
            ctl.sock.close()


def test_a_call_from_the_vm_runs_as_its_session_and_a_forged_bearer_changes_nothing(stack, keys):
    port = stack[3]["relay_port"]

    def steps():
        who = _from_vm(port, "GET", "/api/whoami",
                       headers={"Authorization": "Bearer stolen", "Cookie": "dash=operator",
                                "X-Autonomy-Machine": "c0" * 32})
        sent = _from_vm(port, "POST", "/api/crosstalk/send",
                        body=json.dumps({"target": "host-1006-005829"}),
                        headers={"Content-Type": "application/json"})
        return who, sent

    (status, who, _t), (status2, sent, _t2) = _run(stack, keys, steps)
    assert status == 200
    assert who["identity"] == [SESSION, "autonomy"]
    assert who["kind"] == api_auth.ApiPrincipalKind.ORG_SESSION.value
    assert who["saw_authorization"] is None
    assert (status2, sent) == (200, {"from": SESSION, "to": "host-1006-005829"})
    # The envelope named the grant; nothing but the allowed headers crossed.
    _machine, payload = stack[2]["calls"][-1]
    assert set(payload["relayed_session"]) == {"grant_id"}
    assert set(payload["headers"]) <= set(remote_api.REQUEST_HEADERS)


def test_a_long_poll_is_streamed_back_whole(stack, keys, monkeypatch):
    monkeypatch.setattr(remote_api, "DISPATCH_TIMEOUT_S", 0.05)
    port = stack[3]["relay_port"]
    status, body, took = _run(stack, keys, lambda: _from_vm(port, "GET", "/api/approvals/slow"))
    assert (status, body) == (200, {"waited": True}) and took >= 1.4


def test_with_the_dashboard_unreachable_the_vm_gets_503_within_a_second(stack, keys):
    port = stack[3]["relay_port"]
    state = stack[2]

    def steps():
        assert _from_vm(port, "GET", "/api/whoami")[0] == 200
        state["down"] = True                       # the transport refuses
        refused = _from_vm(port, "GET", "/api/whoami")
        state["down"] = False
        back = _from_vm(port, "GET", "/api/whoami")
        return refused, back

    (status, body, took), back = _run(stack, keys, steps)
    assert (status, body["refusal"]) == (503, host_relay.UNREACHABLE)
    assert body["since"].endswith("Z") and took < 1.0
    assert back[0] == 200


def test_a_call_waits_for_this_hosts_own_tunnel_to_come_up(stack, keys):
    """auto-2j2lf (SJC-4 2026-11-30 08:45:20): just after the host service
    starts, its own tunnel is not up for a moment; a call then waits for it
    (nothing of it was sent) instead of being refused 503. A dashboard that
    does not answer is still refused at once (the test above)."""
    port = stack[3]["relay_port"]
    state = stack[2]

    def steps():
        assert _from_vm(port, "GET", "/api/whoami")[0] == 200
        state["tunnel_down"] = 2                   # refused twice, then up
        before = len(state["calls"])
        got = _from_vm(port, "POST", "/api/whoami", b'{"x": 1}')
        return got, len(state["calls"]) - before

    (status, _body, took), tries = _run(stack, keys, steps)
    assert status == 200 and tries == 3 and took < 5.0


def test_a_call_waits_while_a_reloading_dashboard_readmits_this_host(stack, keys):
    """Home 2026-12-01: for ~20 s after a merge reloaded the dashboard, VM
    calls got 502 "the peer was not admitted by this organization's hello".
    Refused at admission, before any handler, the call now waits it out."""
    port = stack[3]["relay_port"]
    state = stack[2]

    def steps():
        assert _from_vm(port, "GET", "/api/whoami")[0] == 200
        state["not_admitted"] = 2                  # refused twice, then admitted
        before = len(state["calls"])
        got = _from_vm(port, "POST", "/api/whoami", b'{"x": 1}')
        return got, len(state["calls"]) - before

    (status, _body, took), tries = _run(stack, keys, steps)
    assert status == 200 and tries == 3 and took < 5.0


def test_a_dashboard_that_never_readmits_gets_a_plain_503(stack, keys, monkeypatch):
    monkeypatch.setattr(host_relay, "TUNNEL_WAIT_S", 1.0)
    port = stack[3]["relay_port"]
    state = stack[2]

    def steps():
        assert _from_vm(port, "GET", "/api/whoami")[0] == 200
        state["not_admitted"] = 1000
        return _from_vm(port, "GET", "/api/whoami")

    status, body, took = _run(stack, keys, steps)
    assert (status, body["refusal"]) == (503, host_relay.NOT_ADMITTING)
    assert body["cause"] == "member-message-not-a-member"
    assert "restarting" in body["error"] and took < 5.0


def test_a_stopped_session_or_a_missing_grant_is_refused(stack, keys):
    port = stack[3]["relay_port"]
    service = stack[1]

    def steps():
        # The start sequence (this bundle is not a tar) records its failure
        # first; change the record only once it is done with it.
        deadline = time.time() + 10
        while not (service.session(SESSION) or {}).get("failed"):
            assert time.time() < deadline
            time.sleep(0.05)
        record = service.session(SESSION)
        service.save_session(SESSION, {**record, "stopped": {"vm_state": "STOPPED"}})
        stopped = _from_vm(port, "GET", "/api/whoami")
        service._forget(SESSION)
        missing = _from_vm(port, "GET", "/api/whoami")
        return stopped, missing

    (s1, b1, _), (s2, b2, _) = _run(stack, keys, steps)
    assert (s1, b1["refusal"]) == (409, host_relay.STOPPED)
    assert (s2, b2["refusal"]) == (403, host_relay.NO_GRANT)


def test_a_revoked_grants_relayed_calls_are_refused(stack, keys):
    """auto-vpom7: the mid-run re-check point (graph://11b8d0f1-4b0 §10.2):
    every relayed call is checked against the host's revocations, before the
    stop has ended the VM."""
    port = stack[3]["relay_port"]
    service = stack[1]

    def steps():
        deadline = time.time() + 10
        while not (service.session(SESSION) or {}).get("failed"):
            assert time.time() < deadline
            time.sleep(0.05)
        service._revoke_grants([service.session(SESSION)["grant"]], "x")
        return _from_vm(port, "GET", "/api/whoami")

    status, body, _ = _run(stack, keys, steps)
    assert (status, body["refusal"]) == (403, session_api.GRANT_REVOKED)


def test_a_restarted_host_service_reopens_a_running_sessions_relay(stack, keys, tmp_path):
    """P10: a host-service update must not cut a running session off. A
    new service object over the same records and the same running VM
    reopens its relay (and guest watch), and the VM's calls answer again."""
    app, service, state, guest = stack
    port = guest["relay_port"]
    content_type, pieces = microvm_launch.multipart(_launch(_grant(keys)), BUNDLE)

    async def main():
        reply = await remote_api.dispatch(app, {
            "method": "POST", "path": "/api/session/create", "query": "",
            "headers": {"content-type": content_type}},
            _caller(), pieces())
        assert json.loads([m async for m in reply][0])["result"]["status"] == 202
        loop = asyncio.get_running_loop()
        assert (await loop.run_in_executor(None, _from_vm, port, "GET", "/api/whoami"))[0] == 200
        # The old service process goes away: its listener with it.
        await app.state.relay.close(SESSION)
        for ctl in list(app.state.guests.controls.values()):
            ctl.sock.close()
        # A call made while no host service is there waits for it (auto-2j2lf)…
        held = loop.run_in_executor(None, _from_vm, port, "GET", "/api/whoami")
        await asyncio.sleep(1.0)
        # …while a new one comes up over the same records and VM, as serve() builds it.
        again = session_api.build(service.life, host_machine_pub=HOST, measures=FakeMeasures(),
                                  connector=app.state.relay.connector,
                                  state_dir=service.state_dir,
                                  forward=app.state.relay.forward)
        reopened = await session_api.reopen_sessions(again)
        gone = await held
        back = await loop.run_in_executor(None, _from_vm, port, "GET", "/api/whoami")
        for ctl in list(again.state.guests.controls.values()):
            ctl.sock.close()
        return gone, reopened, back

    gone, reopened, back = asyncio.run(main())
    # The call made during the restart landed once the new service was there.
    assert (gone[0], gone[1]["identity"]) == (200, [SESSION, "autonomy"]) and gone[2] >= 0.9
    assert reopened == [SESSION]
    assert (back[0], back[1]["identity"]) == (200, [SESSION, "autonomy"])


def test_a_reply_that_starts_late_comes_back_whole_through_the_org_channel(
        stack, keys, monkeypatch):
    """The relay's own transport call (org_serving.HostOrgServing.forward)
    puts no bound on the reply's start: a reply starting after remote_api's
    dispatch timeout (patched short) comes back whole. It is the request to
    the grant's member in the grant's organization over that organization's
    connector; the faked channel enforces the timeout it is given on the
    first record, as the real one does."""
    import math
    import types

    from tools.fleet.hostsvc import org_serving
    from tools.network import session_control as sc

    app, _service, state, guest = stack
    home = _home_app()
    seen = {}
    connector = object()

    async def request(conn, runtime, *, machine_pub, op, body, timeout, scope, persona_pub,
                      request_body=None):
        seen.update(connector=conn, machine_pub=machine_pub, op=op, timeout=timeout,
                    scope=scope, persona_pub=persona_pub)
        reply = await _as_host(home, body, request_body)
        if isinstance(reply, dict):
            return reply
        pieces = reply.__aiter__()
        first = await asyncio.wait_for(anext(pieces), timeout)
        return sc.StreamedReply(json.loads(first), _Rest(reply, pieces))

    monkeypatch.setattr(sc, "request", request)
    serving = org_serving.HostOrgServing(app, None)
    serving.served[ORG] = types.SimpleNamespace(connector=connector)
    app.state.relay.forward = serving.forward
    port = guest["relay_port"]

    def late():
        # Short only for the call this is about: the session it needs is made before, and may take longer.
        monkeypatch.setattr(remote_api, "DISPATCH_TIMEOUT_S", 0.05)
        return _from_vm(port, "GET", "/api/approvals/slow")
    status, body, took = _run(stack, keys, late)
    assert (status, body) == (200, {"waited": True}) and took >= 1.4
    assert seen["timeout"] == math.inf
    assert (seen["connector"], seen["machine_pub"], seen["persona_pub"], seen["op"]) == (
        connector, HOME, PERSONA, "api")
    assert seen["scope"].genesis == ORG


def test_with_no_channel_to_the_organization_the_vm_gets_503_at_once(stack, keys):
    """A host that does not serve the session's organization has no path to
    its dashboard -- no personal-fleet fallback: the VM's call is refused as
    the dashboard unreachable (P8)."""
    from tools.fleet.hostsvc import org_serving

    app, _service, _state, guest = stack
    app.state.relay.forward = org_serving.HostOrgServing(app, None).forward
    port = guest["relay_port"]
    status, body, _took = _run(stack, keys, lambda: _from_vm(port, "GET", "/api/whoami"))
    assert (status, body["refusal"]) == (503, host_relay.UNREACHABLE)


def test_a_relayed_call_is_refused_from_anyone_but_the_sessions_host(stack, keys):
    """The member's dashboard accepts a relayed session call only from the
    host its record names, by serving key and persona (auto-yhsbs.5)."""
    from tools.dashboard import session_relay

    app, service, _state, _guest = stack
    _run(stack, keys, lambda: None)
    grant_id = service.session(SESSION)["grant"]["grant_id"]
    payload = {"method": "GET", "path": "/api/whoami", "query": "", "headers": {},
               session_relay.ENVELOPE_FIELD: {"grant_id": grant_id}}
    home = _home_app()

    async def ask(**who):
        reply = await _as_host(home, payload, None, **who)
        if isinstance(reply, dict):
            return reply
        return json.loads([m async for m in reply][0])

    # Its host is answered; another of the organization's hosts, or its own
    # persona at another key, is not.
    assert asyncio.run(ask())["result"]["status"] == 200
    for who in ({"persona": OTHER_HOST_PERSONA}, {"machine": "a6" * 32}):
        assert asyncio.run(ask(**who))["refusal"] == session_relay.WRONG_HOST, who


# ---- review items of 2026-11-20 (auto-6mvel: S2, S3) -------------------------

def _raw(port, data: bytes, *, timeout=20):
    """Bytes from inside the VM to GRAPH_API, and the reply as http.client
    reads it: (status, body) or None when the connection was closed with
    no reply."""
    import socket

    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    try:
        sock.sendall(data)
        resp = http.client.HTTPResponse(sock)
        try:
            resp.begin()
        except (http.client.RemoteDisconnected, ConnectionError):
            return None
        return resp.status, resp.read()
    finally:
        sock.close()


def test_a_chunked_body_and_an_encoded_path_reach_home_as_a_local_request_would(stack, keys):
    """P1: h11 reads the framing; §10.1: the body is streamed; the path is
    percent-decoded, as a local request's scope path is."""
    port = stack[3]["relay_port"]
    raw = (b"POST /api/who%61mi HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n"
           b"Content-Type: text/plain\r\n\r\n5\r\nhello\r\n6\r\n world\r\n0\r\n\r\n")
    status, body = _run(stack, keys, lambda: _raw(port, raw))
    assert status == 200 and json.loads(body)["body"] == "hello world"
    _machine, payload = stack[2]["calls"][-1]
    assert payload["path"] == "/api/whoami"


def test_a_large_body_is_streamed_not_held(stack, keys):
    port = stack[3]["relay_port"]
    big = b"a" * (4 * 1024 * 1024)
    status, body, _t = _run(stack, keys, lambda: _from_vm(
        port, "POST", "/api/whoami", body=big, headers={"Content-Type": "text/plain"}))
    assert status == 200 and len(body["body"]) == len(big)
    assert stack[2]["bodies"] == 1                  # forwarded as an iterator


def test_a_request_that_is_not_http_or_has_an_oversized_head_is_refused(stack, keys):
    port = stack[3]["relay_port"]

    def steps():
        garbage = _raw(port, b"GARBAGE\r\n\r\n")
        huge = _raw(port, b"GET /api/whoami HTTP/1.1\r\nHost: x\r\nX-Pad: "
                    + b"p" * (host_relay.MAX_HEAD + 2 * host_relay.READ_CHUNK)
                    + b"\r\n\r\n")
        return garbage, huge

    garbage, huge = _run(stack, keys, steps)
    assert garbage[0] == 400 and json.loads(garbage[1])["refusal"] == "bad-request"
    assert huge[0] == 431
    assert not any(p["path"] != "/api/session/create" for _m, p in stack[2]["calls"])


def test_an_idle_connection_is_closed(stack, keys, monkeypatch):
    monkeypatch.setattr(host_relay, "IDLE_S", 0.5)
    port = stack[3]["relay_port"]

    def steps():
        t0 = time.monotonic()
        reply = _raw(port, b"GET /api/whoami HTTP/1.1\r\n")      # and then nothing
        return reply, time.monotonic() - t0

    reply, took = _run(stack, keys, steps)
    assert reply is None and took < 5


def test_a_vm_holds_at_most_max_connections(stack, keys, monkeypatch):
    import socket

    monkeypatch.setattr(host_relay, "MAX_CONNECTIONS", 2)
    port = stack[3]["relay_port"]

    def steps():
        held = []
        for _ in range(2):
            s = socket.create_connection(("127.0.0.1", port), timeout=10)
            s.sendall(b"GET /api/whoami HTTP/1.1\r\n")
            held.append(s)
        time.sleep(0.5)
        third = _raw(port, b"GET /api/whoami HTTP/1.1\r\nHost: x\r\n\r\n", timeout=5)
        for s in held:
            s.close()
        time.sleep(0.5)
        after = _raw(port, b"GET /api/whoami HTTP/1.1\r\nHost: x\r\n\r\n")
        return third, after

    third, after = _run(stack, keys, steps)
    assert third is None and after[0] == 200


class _DirConnector:
    def __init__(self, path, owner=None):
        self.path, self.owner = path, owner

    def relay_path(self, session):
        return self.path

    def relay_owner(self, session):
        return self.owner


def test_a_recreated_vm_gets_a_fresh_listener(tmp_path):
    """Item 7: a VM re-created without a kill has a new jail, so a new
    relay socket; the listener on the old one is replaced."""
    import os

    path = str(tmp_path / "v.sock_6000")
    relay = host_relay.Relay(None, _DirConnector(path))

    async def run():
        await relay.open(SESSION)
        first = relay.servers[SESSION]
        await relay.open(SESSION)
        same = relay.servers[SESSION] is first
        os.unlink(path)                    # the old jail is gone
        open(path, "w").close()            # a new VM's file in its place
        os.unlink(path)
        await relay.open(SESSION)
        fresh = relay.servers[SESSION] is not first and os.path.exists(path)
        await relay.close(SESSION)
        return same, fresh

    assert asyncio.run(run()) == (True, True)


@pytest.mark.skipif(__import__("os").geteuid() != 0, reason="chown needs root")
def test_the_relay_socket_belongs_to_the_vms_uid(tmp_path):
    """I10: Firecracker, jailed as uid 30000+slot, can connect to it."""
    import os

    path = str(tmp_path / "v.sock_6000")
    relay = host_relay.Relay(None, _DirConnector(path, owner=30007))

    async def run():
        await relay.open(SESSION)
        st = os.stat(path)
        await relay.close(SESSION)
        return st.st_uid, st.st_mode & 0o777

    assert asyncio.run(run()) == (30007, 0o600)


def test_a_failed_stop_keeps_the_relay_of_a_vm_that_may_still_run(keys, tmp_path):
    from tools.fleet.hostsvc.tests.test_session_api import _call, capacity_for
    from tools.fleet.hostsvc.vmlife import HostError

    class Relay:
        def __init__(self):
            self.opened, self.closed, self.closed_soon = [], [], []

        async def open(self, name):
            self.opened.append(name)

        async def close(self, name):
            self.closed.append(name)

        def close_soon(self, name):          # the stop path's (relay.Relay's), from a thread
            self.closed_soon.append(name)

    life = FakeLife()
    service = session_api.SessionService(life, host_machine_pub=HOST, state_dir=str(tmp_path),
                                         capacity=capacity_for(tmp_path))
    relay = Relay()
    app = session_api.make_app(service, relay=relay)
    assert _call(app, "POST", "/api/session/create", launch=_launch(_grant(keys)))[0] == 202
    real = life.stop
    life.stop = lambda s: (_ for _ in ()).throw(HostError("stop-incomplete", "unit active"))
    status, body = _call(app, "POST", f"/api/terminal/{SESSION}/kill")
    assert (status, body["refusal"]) == (500, "stop-incomplete")
    assert relay.closed == relay.closed_soon == []
    life.stop = real
    assert _call(app, "POST", f"/api/terminal/{SESSION}/kill")[0] == 200
    # The host's one stop (session_api.stop_session) closes the relay from
    # its worker thread: close_soon, on the relay's own loop.
    assert relay.closed_soon == [SESSION] and relay.closed == []


def test_a_guest_cannot_grow_the_hosts_event_table_with_invented_names():
    """S2 (P6): only contract V's event names are kept."""
    import socket

    host_end, guest_end = socket.socketpair()
    guest_end.sendall(guest_link.encode({"v": 1, "event": "hello", "seq": 0,
                                         "body": {"boot_id": "b"}}))
    for n in range(200):
        guest_end.sendall(guest_link.encode({"v": 1, "event": f"made-up-{n}", "seq": n + 1,
                                             "body": {}}))
    guest_end.sendall(guest_link.encode({"v": 1, "event": "harness.started", "seq": 999,
                                         "body": {}}))
    ctl = guest_link.Control(host_end)
    deadline = time.time() + 5
    while "harness.started" not in ctl.events:
        assert time.time() < deadline
        time.sleep(0.02)
    assert set(ctl.events) == {"hello", "harness.started"}
    guest_end.close()


def test_admission_refusals_are_member_messages_admission_codes():
    from tools.network import member_message as mm

    assert host_relay.ADMISSION_REFUSALS == {
        mm.UNARMED, mm.NO_ORG_CHANNEL, mm.NOT_ORG_ADMITTED, mm.NOT_A_MEMBER}
