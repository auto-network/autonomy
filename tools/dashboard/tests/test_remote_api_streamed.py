"""Streamed ``api`` replies end to end (graph://9642ab99-bae T4).

Every hop is the real one: the caller's ``@remote`` route forwards
(remote_api.forward) over the caller dashboard's local stream
(connector_link) to its connector, which carries the request on the one peer
connection through a live relay to the target's connector, which hands it
over its local stream to the target dashboard, which runs the route through
the app (remote_api.dispatch). The response comes back the same way, as it
is produced: a large body arrives intact while small requests still answer,
a server-sent event stream arrives event by event, and a caller that goes
away cancels the route on the far machine. Both scopes: the personal fleet
(session-control/1) and an organization (member-message/1).
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import os
import tempfile
import time

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from tools.dashboard import connector_link, remote_api
from tools.dashboard import link_serving_supervisor as sup
from tools.dashboard import member_message_client as mmc
from tools.dashboard import session_control_client as scc
from tools.network import fleet_roster, member_message, session_control
from tools.network.idkit import KeyPair
from tools.network.relaykit import local_stream
from tools.network.relaykit.fleet_stream_wire import (
    CAP_FLEET_DIRECTED_STREAM,
    CAP_MEMBER_MESSAGE,
    CAP_SESSION_CONTROL,
)
from tools.network.tests import test_member_message_relay as member_harness
from tools.network.tests import test_session_control_relay as fleet_harness
from tools.network.tests.test_fleet_org_channel import ORG as GENESIS, Node
from tools.network.tests.test_fleet_relay_carrier import _free_port, _live_registry, _register

BIG = os.urandom(3 * 1024 * 1024 + 12345)
AUTH = "ctl-auth"


# ── the app both dashboards run ─────────────────────────────────────────────

#: The far route's progress: events produced, and set when it was cancelled.
sse_state: dict = {"sent": 0, "cancelled": None}


@remote_api.remote("fleet", "org")
async def big(request: Request):
    return Response(BIG, media_type="application/octet-stream")


@remote_api.remote("fleet", "org")
async def small(request: Request):
    return JSONResponse({"n": request.query_params.get("n")})


@remote_api.remote("fleet", "org")
async def events(request: Request):
    async def gen():
        try:
            for i in range(1000):
                sse_state["sent"] = i + 1
                yield f"data: {i}\n\n".encode()
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            sse_state["cancelled"].set()
            raise
    return StreamingResponse(gen(), media_type="text/event-stream")


upload_state: dict = {"received": 0, "stopped": None}


@remote_api.remote("fleet", "org", max_body=None)
async def upload(request: Request):
    digest, size = hashlib.sha256(), 0
    try:
        async for chunk in request.stream():
            digest.update(chunk)
            size += len(chunk)
            upload_state["received"] = size
    except BaseException:
        upload_state["stopped"].set()
        raise
    return JSONResponse({"size": size, "sha256": digest.hexdigest()})


APP = Starlette(routes=[Route("/api/t/big", big), Route("/api/t/small", small),
                        Route("/api/t/events", events),
                        Route("/api/t/upload", upload, methods=["POST"])])
UPLOAD = os.urandom(10 * 1024 * 1024 + 11)


async def _asgi(app, path: str, *, disconnect: asyncio.Event | None = None,
                method: str = "GET", body=None):
    """Drive *app* like an HTTP client: ``(status, headers, body pieces)``
    where pieces is a queue filled as the response body arrives (None at
    the end). Setting *disconnect* makes the client go away."""
    pieces: asyncio.Queue = asyncio.Queue()
    started = asyncio.get_running_loop().create_future()
    sent = False
    disconnect = disconnect or asyncio.Event()

    chunks = None
    if isinstance(body, bytes):
        chunks = iter([body[i:i + 65536] for i in range(0, len(body), 65536)])
    elif body is not None:
        chunks = body                      # an endless iterator: a client mid-upload

    async def receive():
        nonlocal sent
        if chunks is not None and not sent:
            if disconnect.is_set():
                return {"type": "http.disconnect"}
            try:
                piece = next(chunks)
            except StopIteration:
                sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await asyncio.sleep(0)
            return {"type": "http.request", "body": piece, "more_body": True}
        if not sent:
            sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            started.set_result((message["status"], {
                k.decode(): v.decode() for k, v in message.get("headers") or []}))
        elif message["type"] == "http.response.body":
            if message.get("body"):
                await pieces.put(message["body"])
            if not message.get("more_body"):
                await pieces.put(None)

    path, _, query = path.partition("?")
    headers = [(b"host", b"caller")]
    if isinstance(body, bytes):
        headers.append((b"content-length", str(len(body)).encode()))
    elif body is not None:
        headers.append((b"transfer-encoding", b"chunked"))
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
             "method": method, "scheme": "https", "path": path, "raw_path": path.encode(),
             "root_path": "", "query_string": query.encode(),
             "headers": headers, "client": ("127.0.0.1", 1),
             "server": ("caller", 443), "app": app}
    task = asyncio.create_task(app(scope, receive, send))
    status, headers = await asyncio.wait_for(started, 15)
    return status, headers, pieces, task


async def _drain(pieces) -> bytes:
    out = bytearray()
    while (piece := await pieces.get()) is not None:
        out += piece
    return bytes(out)


# ── the dashboards' local streams ───────────────────────────────────────────


async def _caller_stream(connector, runtime):
    """The caller's connector end of its local stream: the dashboard's
    session-control-request ops (link_serving._dashboard_request, reduced)."""
    path = os.path.join(tempfile.mkdtemp(), "a.sock")

    async def handle(_token, body):
        request = json.loads(body)
        reply = await session_control.handle_dashboard(
            connector, runtime, request["op"], request["args"],
            request_body=getattr(body, "rest", None))
        return reply if not isinstance(reply, dict) else json.dumps(reply).encode()

    async def hold(stream):
        await stream.run()

    return path, await local_stream.serve(path, AUTH, handle, hold)


async def _target_stream(link: session_control.DashboardLink):
    """The target dashboard attached to its connector's local stream,
    answering with remote_api through the client modules' op tables."""
    path = os.path.join(tempfile.mkdtemp(), "b.sock")
    server = await local_stream.serve(path, AUTH, lambda t, b: b"{}", link.hold)
    dashboard = await local_stream.LocalStream.connect(
        path, AUTH, functools.partial(connector_link._answer, "target"))
    task = asyncio.create_task(dashboard.run())
    for _ in range(100):
        if link.stream is not None:
            break
        await asyncio.sleep(0.01)
    return server, dashboard, task


@pytest.fixture(autouse=True)
def _wiring(monkeypatch):
    monkeypatch.setattr(connector_link, "_handlers", {})
    monkeypatch.setattr(connector_link, "_links", {})
    monkeypatch.setitem(scc.OPS, "api", remote_api.fleet_op(APP))
    monkeypatch.setitem(mmc.OPS, "api", remote_api.org_op(APP))
    monkeypatch.setattr(scc, "_inbound_slots", None)
    connector_link.register("session-control", scc.answer)
    connector_link.register("member-message", mmc.answer)
    monkeypatch.setattr(remote_api, "authorize_forward", lambda request, target, **_: None)
    sse_state["sent"] = 0


async def _exercise(monkeypatch, target, pairs=None):
    """The T4 claims through the caller's @remote routes, *target* being
    where remote_api.target_of says each request runs."""
    monkeypatch.setattr(remote_api, "target_of", lambda request: target)

    # A large body arrives intact, streamed: it starts arriving before it has
    # all been produced, and small requests answer while it is in flight.
    status, headers, pieces, task = await _asgi(APP, "/api/t/big")
    assert status == 200 and headers["content-type"] == "application/octet-stream"
    first = await asyncio.wait_for(pieces.get(), 10)
    assert first is not None and len(first) < len(BIG)
    smalls = await asyncio.wait_for(asyncio.gather(*[
        _asgi(APP, f"/api/t/small?n={i}") for i in range(5)]), 10)
    for i, (s_status, _h, s_pieces, s_task) in enumerate(smalls):
        assert s_status == 200 and json.loads(await _drain(s_pieces)) == {"n": str(i)}
        await s_task
    body = first + await asyncio.wait_for(_drain(pieces), 30)
    await task
    assert hashlib.sha256(body).digest() == hashlib.sha256(BIG).digest()
    if pairs is not None:
        # All of it rode ONE peer connection: the relay's own pair count.
        assert pairs() == 1

    # A server-sent event stream arrives event by event while it is still
    # being produced; the caller going away stops the route on the far side.
    sse_state["cancelled"] = asyncio.Event()
    disconnect = asyncio.Event()
    status, headers, pieces, task = await _asgi(APP, "/api/t/events", disconnect=disconnect)
    assert status == 200 and headers["content-type"].startswith("text/event-stream")
    got = b""
    while got.count(b"\n\n") < 3:
        got += await asyncio.wait_for(pieces.get(), 5)
    assert got.startswith(b"data: 0\n\ndata: 1\n\ndata: 2\n\n")
    assert sse_state["sent"] < 50          # events arrive as produced, not at the end
    # A request while the event stream is open rides the same connection
    # (graph://9642ab99-bae T5b): the relay's own pair count.
    s_status, _h, s_pieces, s_task = await _asgi(APP, "/api/t/small?n=sse")
    assert s_status == 200 and json.loads(await _drain(s_pieces)) == {"n": "sse"}
    await s_task
    if pairs is not None:
        assert pairs() == 1
    disconnect.set()
    await asyncio.wait_for(sse_state["cancelled"].wait(), 10)
    stopped_at = sse_state["sent"]
    await asyncio.sleep(0.3)
    assert sse_state["sent"] == stopped_at
    await asyncio.wait_for(task, 5)

    # A 10 MB request body arrives byte-exact, streamed as chunks on the
    # request's id, while small requests answer, all on the one pair.
    upload_state["stopped"] = asyncio.Event()
    up = asyncio.create_task(_asgi(APP, "/api/t/upload", method="POST", body=UPLOAD))
    smalls = await asyncio.wait_for(asyncio.gather(*[
        _asgi(APP, f"/api/t/small?n=u{i}") for i in range(5)]), 10)
    for i, (s_status, _h, s_pieces, s_task) in enumerate(smalls):
        assert s_status == 200 and json.loads(await _drain(s_pieces)) == {"n": f"u{i}"}
        await s_task
    u_status, _h, u_pieces, u_task = await asyncio.wait_for(up, 60)
    assert u_status == 200
    assert json.loads(await _drain(u_pieces)) == {
        "size": len(UPLOAD), "sha256": hashlib.sha256(UPLOAD).hexdigest()}
    await u_task
    if pairs is not None:
        assert pairs() == 1

    # A client that goes away mid-body cancels the upload on the far
    # machine: the route stops reading, and the connection serves on.
    def endless():
        while True:
            yield b"z" * 65536

    upload_state["received"] = 0
    gone = asyncio.Event()
    cut = asyncio.create_task(_asgi(APP, "/api/t/upload", method="POST", body=endless(),
                                    disconnect=gone))
    for _ in range(500):
        if upload_state["received"] > 1024 * 1024:
            break
        await asyncio.sleep(0.01)
    assert upload_state["received"] > 1024 * 1024
    gone.set()
    await asyncio.wait_for(upload_state["stopped"].wait(), 10)
    cut.cancel()
    await asyncio.gather(cut, return_exceptions=True)
    status, _h, pieces, task = await _asgi(APP, "/api/t/small?n=after")
    assert status == 200 and json.loads(await _drain(pieces)) == {"n": "after"}
    await task


def test_a_large_body_and_an_sse_stream_arrive_streamed_in_the_fleet_scope(monkeypatch):
    root = KeyPair.generate()
    port = _free_port()
    with _live_registry(port) as app:
        asyncio.run(_fleet(root, port, monkeypatch, app.state.directed_streams))


async def _fleet(root, port, monkeypatch, relay):
    _register(port, root)
    machine_a, machine_b = KeyPair.generate(), KeyPair.generate()
    id_a, id_b = "a1" * 32, "b1" * 32
    roster = (
        fleet_roster.enroll(root, machine_id=id_a, machine_pub=machine_a.public_hex, seq=0),
        fleet_roster.enroll(root, machine_id=id_b, machine_pub=machine_b.public_hex, seq=0),
    )
    caps = (CAP_FLEET_DIRECTED_STREAM, CAP_SESSION_CONTROL)
    runtime_a = fleet_harness.Runtime(root, machine_a, id_a, roster)
    runtime_b = fleet_harness.Runtime(root, machine_b, id_b, roster)
    link_b = session_control.DashboardLink()
    broker_b = session_control.InboundBroker(link=link_b)
    a, task_a = await fleet_harness._connector(
        port, root, machine_a, runtime_a, session_control.InboundBroker(), caps=caps)
    b, task_b = await fleet_harness._connector(port, root, machine_b, runtime_b, broker_b,
                                               caps=caps)
    path_a, server_a = await _caller_stream(a, runtime_a)
    server_b, dashboard_b, dash_task = await _target_stream(link_b)
    monkeypatch.setattr(sup, "local_stream_endpoint", lambda scope: (path_a, AUTH))
    monkeypatch.setattr(scc, "resolve_machine", lambda name: name)
    try:
        await _exercise(monkeypatch, (remote_api.FLEET, machine_b.public_hex),
                        pairs=lambda: relay.snapshot()["pairs"])
    finally:
        await connector_link.Holder(lambda: []).stop()
        await dashboard_b.close()
        dash_task.cancel()
        server_a.close()
        server_b.close()
        await fleet_harness._stop(a, task_a)
        await fleet_harness._stop(b, task_b)


def test_a_large_body_and_an_sse_stream_arrive_streamed_in_the_org_scope(monkeypatch):
    root = KeyPair.generate()
    port = _free_port()
    with _live_registry(port) as app:
        asyncio.run(_org(root, port, monkeypatch, app.state.directed_streams))


async def _org(root, port, monkeypatch, relay):
    _register(port, root)
    # Neither member is a host: org_op reads that from the fold at each call
    # (T8), and this organization has no ledger here.
    from tools.dashboard import org_authority

    monkeypatch.setattr(org_authority, "is_host", lambda org, persona, at_head=None: False)
    alice, bob = KeyPair.generate(), KeyPair.generate()
    members = [alice.public_hex, bob.public_hex]
    node_a, node_b = Node(alice, members), Node(bob, members)
    roster = (
        fleet_roster.enroll(root, machine_pub=node_a.machine.public_hex, seq=0),
        fleet_roster.enroll(root, machine_pub=node_b.machine.public_hex, seq=0),
    )
    caps = (CAP_FLEET_DIRECTED_STREAM, CAP_MEMBER_MESSAGE)
    runtime_a = member_harness.Runtime(node_a, root, roster)
    runtime_b = member_harness.Runtime(node_b, root, roster)
    link_b = session_control.DashboardLink()
    broker_b = session_control.InboundBroker(link=link_b)
    a, task_a = await member_harness._connector(
        port, root, node_a, runtime_a, session_control.InboundBroker(), caps=caps)
    b, task_b = await member_harness._connector(port, root, node_b, runtime_b, broker_b,
                                                caps=caps)
    path_a, server_a = await _caller_stream(a, runtime_a)
    server_b, dashboard_b, dash_task = await _target_stream(link_b)
    monkeypatch.setattr(sup, "local_stream_endpoint", lambda scope: (path_a, AUTH))
    monkeypatch.setattr(mmc, "genesis_of", lambda slug: GENESIS)
    monkeypatch.setattr(mmc, "slug_of", lambda genesis: "acme")
    try:
        await _exercise(monkeypatch, (remote_api.ORG, {"org": "acme", "persona_pub": bob.public_hex,
                                          "machine_pub": node_b.machine.public_hex}),
                        pairs=lambda: relay.snapshot()["pairs"])
    finally:
        await connector_link.Holder(lambda: []).stop()
        await dashboard_b.close()
        dash_task.cancel()
        server_a.close()
        server_b.close()
        await member_harness._stop(a, task_a)
        await member_harness._stop(b, task_b)


@pytest.mark.parametrize("kind, passes", [("text/event-stream", 2), ("application/octet-stream", 4)])
def test_another_machines_stream_ends_with_the_sign_in_here(monkeypatch, kind, passes):
    """A terminal passed through; a file that is being sent is not cut."""
    from tools.dashboard import unlock_routes
    from tools.dashboard.tests.remote_loopback import Pieces

    monkeypatch.setattr(unlock_routes, "request_sid", lambda request: "s1")
    monkeypatch.setattr(unlock_routes, "_ended_sids", set())
    request = Request({"type": "http", "method": "GET", "path": "/api/terminal/a/stream",
                       "query_string": b"", "headers": []})

    async def far():
        for n in range(4):
            if n == 2:
                unlock_routes._ended_sids.add("s1")
            yield f"data: {n}\n\n".encode()

    async def run():
        pieces = Pieces(far())
        reply = await remote_api.relayed_response(
            request, {"ok": True, "result": {"status": 200, "headers": {"content-type": kind}}}, pieces)
        return [piece async for piece in reply.body_iterator], pieces.cancelled

    got, cancelled = asyncio.run(run())
    assert len(got) == passes and cancelled


def test_a_caller_gone_before_the_reply_starts_ends_the_stream_over_there():
    """The browser left while the far machine was still answering: nobody
    reads the stream, so it is cancelled rather than left open there."""
    from tools.dashboard.tests.remote_loopback import Pieces

    request = Request({"type": "http", "method": "GET", "path": "/api/terminal/a/stream",
                       "query_string": b"", "headers": []})

    async def far():
        while True:
            yield b"data: x\n\n"
            await asyncio.sleep(0.01)

    async def gone():
        return {"type": "http.disconnect"}

    async def send(message):
        await asyncio.sleep(0)

    async def run():
        pieces = Pieces(far())
        reply = await remote_api.relayed_response(
            request, {"ok": True, "result": {
                "status": 200, "headers": {"content-type": "text/event-stream"}}}, pieces)
        await asyncio.wait_for(reply({"type": "http"}, gone, send), 5)
        return pieces.cancelled

    assert asyncio.run(run())
