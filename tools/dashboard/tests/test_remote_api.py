"""The remote API (design graph://b76a496e-a2d): @remote routes run on another
machine through one ``api`` op, and the receiver enforces the route's kinds
and session rules before the handler runs."""

from __future__ import annotations

import asyncio
import time
import json

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, remote_api, route_policy
from tools.dashboard import session_control_client as scc

MACHINE = "b1" * 32
PERSONA = "c1" * 32
OTHER = "d1" * 32


@remote_api.remote("fleet")
async def fleet_only(request: Request):
    return JSONResponse({"ran": "fleet_only"})


@remote_api.remote("fleet", "org", session_field="id")
async def stop(request: Request):
    return JSONResponse({"stopped": request.path_params["id"]})


@remote_api.remote("fleet", "org", session_field="tmux_session")
async def send(request: Request):
    return JSONResponse({"sent": (await request.json())["tmux_session"]})


@remote_api.remote("fleet", "org", check_is_runner=True)
async def launch(request: Request):
    return JSONResponse({"launched": True})


@remote_api.remote("fleet", "org")
async def size(request: Request):
    return JSONResponse({"size": len(await request.body())})


@remote_api.remote("fleet", "org")
async def lenient(request: Request):
    """A route that answers whatever reading its body raises (the common
    ``try: await request.json() except Exception: return 400`` shape)."""
    try:
        body = await request.body()
    except Exception:
        return JSONResponse({"error": "bad body"}, status_code=400)
    return JSONResponse({"size": len(body)})


@remote_api.remote("fleet", "org", max_body=None)
async def sink(request: Request):
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
    return JSONResponse({"size": total})


async def plain(request: Request):
    return JSONResponse({"ran": "plain"})


async def plugin_plain(request: Request):
    return JSONResponse({"ran": "plugin"})


@remote_api.remote("fleet")
async def plugin_remote(request: Request):
    return JSONResponse({"ran": "plugin remote"})


APP = Starlette(routes=[
    Mount("/api/plugins/demo", routes=[Route("/plain", plugin_plain),
                                       Route("/remote", plugin_remote)]),
    Route("/api/limits", fleet_only),
    Route("/api/terminal/{id}/kill", stop, methods=["POST"]),
    Route("/api/session/send", send, methods=["POST"]),
    Route("/api/session/create", launch, methods=["POST"]),
    Route("/api/size", size, methods=["POST"]),
    Route("/api/lenient", lenient, methods=["POST"]),
    Route("/api/sink", sink, methods=["POST"]),
    Route("/api/plain", plain),
], middleware=[Middleware(remote_api.RemoteTargetGuard)])


async def _collect(reply):
    """A dispatch result as the caller sees it: a refusal record as is, a
    streamed response as its record with the body joined in."""
    if isinstance(reply, dict):
        return reply
    messages = [m async for m in reply]
    record = json.loads(messages[0])
    return {**record, "result": {**record["result"], "body": b"".join(messages[1:])}}


def _dispatch(method, path, caller, body=b"", headers=None):
    from tools.network.relaykit.message_session import body_chunks

    payload = {"method": method, "path": path, "query": "", "headers": headers or {}}

    async def run():
        # A RequestBody is handed over as the channel would; anything else
        # (bytes, an async iterator) as bounded chunks.
        chunks = body if hasattr(body, "discard") else (body_chunks(body) if body else None)
        return await _collect(await remote_api.dispatch(APP, payload, caller, chunks))

    return asyncio.run(run())


def _result(reply):
    assert reply["ok"], reply
    r = reply["result"]
    return r["status"], json.loads(r["body"])


class _Pieces:
    """The rest of a streamed reply, as message_session.Reply presents it."""

    def __init__(self, *pieces):
        self._pieces = list(pieces)
        self.cancelled = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._pieces:
            raise StopAsyncIteration
        piece = self._pieces.pop(0)
        return piece, not self._pieces

    async def cancel(self):
        self.cancelled = True


FLEET = remote_api.RemoteCaller("fleet", machine_pub=MACHINE)
MEMBER = remote_api.RemoteCaller("org", machine_pub=MACHINE, persona=PERSONA, org="alpha")


def _sessions(monkeypatch, rows):
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db

    monkeypatch.setattr(dashboard_db, "get_session", lambda name: rows.get(name))
    monkeypatch.setattr(session_presence, "session_org", lambda row: row.get("org"))


def test_a_fleet_caller_runs_a_decorated_route():
    assert _result(_dispatch("GET", "/api/limits", FLEET)) == (200, {"ran": "fleet_only"})


def test_an_undecorated_route_is_refused_on_the_receiver():
    reply = _dispatch("GET", "/api/plain", FLEET)
    assert reply["refusal"] == remote_api.ROUTE_NOT_REMOTE


def test_a_member_is_refused_a_fleet_only_route():
    assert _dispatch("GET", "/api/limits", MEMBER)["refusal"] == remote_api.SCOPE_REFUSED


def test_stop_is_the_launching_members_only(monkeypatch):
    _sessions(monkeypatch, {
        "auto-mine": {"org": "alpha", "owner_persona": PERSONA},
        "auto-theirs": {"org": "alpha", "owner_persona": OTHER},
        "auto-personal": {"org": None, "owner_persona": None},
    })
    assert _result(_dispatch("POST", "/api/terminal/auto-mine/kill", MEMBER))[0] == 200
    status, body = _result(_dispatch("POST", "/api/terminal/auto-theirs/kill", MEMBER))
    assert (status, body["refusal"]) == (403, remote_api.NOT_OWNER)
    status, body = _result(_dispatch("POST", "/api/terminal/auto-personal/kill", MEMBER))
    assert (status, body["refusal"]) == (404, remote_api.NO_SUCH_SESSION)
    # The operator's own machine skips the session rules.
    assert _result(_dispatch("POST", "/api/terminal/auto-theirs/kill", FLEET))[0] == 200


def test_send_is_the_sessions_own_member_only(monkeypatch):
    _sessions(monkeypatch, {"auto-mine": {"org": "alpha", "owner_persona": PERSONA},
                            "auto-theirs": {"org": "alpha", "owner_persona": OTHER},
                            "auto-operators": {"org": "alpha", "owner_persona": None},
                            "auto-else": {"org": "beta", "owner_persona": PERSONA}})

    def send(name, caller=MEMBER):
        return _result(_dispatch("POST", "/api/session/send", caller, json.dumps({"tmux_session": name}).encode(),
                                 {"content-type": "application/json"}))
    assert send("auto-mine") == (200, {"sent": "auto-mine"})
    for name in ("auto-theirs", "auto-operators"):
        assert (send(name)[0], send(name)[1]["refusal"]) == (403, remote_api.NOT_OWNER)
        assert send(name, FLEET) == (200, {"sent": name})
    assert send("auto-else")[1]["refusal"] == remote_api.NO_SUCH_SESSION


def _session_routes():
    """Every route of the dashboard, its plugins included, that a member may call and that names a session."""
    from tools.dashboard import server

    def walk(routes, prefix=""):
        for r in routes:
            if getattr(r, "routes", None) and not hasattr(r, "endpoint"):
                yield from walk(r.routes, prefix + r.path)
            elif (rule := remote_api.rule_of(getattr(r, "endpoint", None))) and remote_api.ORG in rule.kinds and rule.session_field:
                yield (prefix + r.path, *sorted(r.methods or ())), rule
    return dict(walk(server.app.routes))


def test_every_route_that_names_a_session_asks_whose_it_is(monkeypatch):
    from types import SimpleNamespace

    _sessions(monkeypatch, {"mine": {"org": "alpha", "owner_persona": PERSONA}, "theirs": {"org": "alpha", "owner_persona": OTHER},
                            "operators": {"org": "alpha", "owner_persona": None}})
    routes = _session_routes()
    paths = {path for path, *_methods in routes}
    assert {"/api/session/send", "/api/session/{tmux_name}/output/{path:path}", "/api/session/{project}/{session_id}/tail"} <= paths
    assert any("terminal" in p and "stream" in p for p in paths) and any("summary" in p for p in paths)
    # Reading and writing on one path are two routes, and both ask.
    assert sum(path == "/api/session/{tmux_name}/uploads" for path, *_methods in routes) == 2

    def asked(rule, name, caller):
        request = SimpleNamespace(path_params={rule.session_field: name}, scope={})
        answer = asyncio.run(remote_api.enforce(rule, request, caller))
        return answer and json.loads(answer.body)["refusal"]
    forwarded = remote_api.RemoteCaller("fleet", machine_pub=MACHINE, org="alpha")
    for path, rule in routes.items():
        assert asked(rule, "mine", MEMBER) is None, path
        assert asked(rule, "theirs", MEMBER) == asked(rule, "operators", MEMBER) == remote_api.NOT_OWNER, path
        assert asked(rule, "theirs", FLEET) is None, path
        if remote_api.scoped_fleet_allowed(rule):
            assert asked(rule, "operators", forwarded) is None and asked(rule, "theirs", forwarded) == remote_api.NOT_OWNER, path


def test_launch_needs_a_live_runner_offer(monkeypatch):
    from tools.dashboard import org_runners

    monkeypatch.setattr(org_runners, "offered_here", lambda slug: False)
    status, body = _result(_dispatch("POST", "/api/session/create", MEMBER))
    assert (status, body["refusal"]) == (403, remote_api.RUNNER_NOT_OFFERED)
    monkeypatch.setattr(org_runners, "offered_here", lambda slug: slug == "alpha")
    assert _result(_dispatch("POST", "/api/session/create", MEMBER)) == (200, {"launched": True})


def test_the_caller_forwards_to_the_named_machine_and_relays_the_reply(monkeypatch):
    sent = []

    async def fake_request(machine, op, body=None, *, timeout=15.0, request_body=None):
        sent.append((machine, op, body["method"], body["path"], body["query"]))
        return {"v": 1, "ok": True, "result": {
            "status": 200, "headers": {"content-type": "application/json"}}}, \
            _Pieces(b'{"there": ', b"true}", b"")

    monkeypatch.setattr(remote_api, "target_of", lambda request: ("fleet", MACHINE))
    monkeypatch.setattr(scc, "request_streamed", fake_request)
    with TestClient(APP) as client:
        response = client.get("/api/limits?_machine=sjc-2&x=1")
    assert response.status_code == 200 and response.json() == {"there": True}
    assert sent == [(MACHINE, "api", "GET", "/api/limits", "x=1")]


def test_no_target_or_this_machine_runs_here(monkeypatch):
    monkeypatch.setattr(remote_api, "target_of", lambda request: None)
    with TestClient(APP) as client:
        assert client.get("/api/limits").json() == {"ran": "fleet_only"}


def test_a_target_on_an_undecorated_route_is_refused_not_run_here():
    with TestClient(APP) as client:
        response = client.get("/api/plain", headers={"X-Autonomy-Machine": "sjc-2"})
    assert (response.status_code, response.json()["refusal"]) == (404, remote_api.ROUTE_NOT_REMOTE)


def test_the_marker_survives_route_policy_wrapping():
    wrapped = route_policy._guarded(stop, "/api/terminal/{id}/kill", plugin=False)
    assert remote_api.rule_of(wrapped) == remote_api.rule_of(stop)


def test_the_identity_middleware_classifies_the_proved_caller():
    middleware = api_auth.ApiIdentityMiddleware(
        APP, authenticate_bearer=lambda *a, **k: None, verify_cookie=lambda *a: None,
        cookie_name="c")

    def classify(caller):
        scope = {"type": "http", "method": "GET", "path": "/api/limits", "headers": [],
                 "query_string": b"", remote_api.SCOPE_KEY: caller}
        return middleware._classify(Request(scope), None)

    fleet, fleet_org = classify(FLEET)
    assert fleet.kind is api_auth.ApiPrincipalKind.REMOTE_MACHINE and fleet.global_authority
    member, member_org = classify(MEMBER)
    assert member.org_bound and not member.global_authority
    assert (member_org, member.persona_id) == ("alpha", PERSONA)


def test_an_org_runner_target_forwards_over_member_message(monkeypatch):
    from tools.dashboard import member_message_client as mmc

    runner = {"org": "alpha", "persona_pub": PERSONA, "machine_pub": MACHINE}
    sent = []

    async def fake_request(target, op, body=None, *, timeout=15.0, request_body=None):
        sent.append((target, op, body["method"], body["path"]))
        return {"v": 1, "ok": True, "result": {
            "status": 200, "headers": {"content-type": "application/json"}}}, \
            _Pieces(b'{"runner": true}')

    monkeypatch.setattr(remote_api, "target_of", lambda request: ("org", runner))
    monkeypatch.setattr(mmc, "request_streamed", fake_request)
    with TestClient(APP) as client:
        response = client.post("/api/terminal/auto-9/kill", headers={"X-Autonomy-Machine": MACHINE})
    assert response.json() == {"runner": True}
    assert sent == [(runner, "api", "POST", "/api/terminal/auto-9/kill")]


def test_a_name_that_is_neither_a_machine_nor_a_runner_is_refused(monkeypatch):
    monkeypatch.setattr(remote_api, "target_of", lambda request: ("unknown", "nowhere"))
    with TestClient(APP) as client:
        response = client.get("/api/limits", headers={"X-Autonomy-Machine": "nowhere"})
    assert response.status_code == 404


def test_the_org_op_runs_as_the_member_the_hello_proved(monkeypatch):
    from tools.dashboard import member_message_client as mmc

    from tools.dashboard import org_authority

    monkeypatch.setattr(mmc, "slug_of", lambda genesis: "alpha" if genesis == "g" else None)
    hosts = set()
    monkeypatch.setattr(org_authority, "is_host",
                        lambda org, persona, at_head=None: (org, persona) in hosts)
    _sessions(monkeypatch, {"auto-theirs": {"org": "alpha", "owner_persona": OTHER}})
    op = remote_api.org_op(APP)
    proved = {"org": "g", "persona_pub": PERSONA, "peer_machine_pub": MACHINE}
    payload = {"method": "POST", "path": "/api/terminal/auto-theirs/kill", "query": "",
               "headers": {}, "body": ""}
    async def run(body, who):
        return await _collect(await op(body, who))

    reply = asyncio.run(run(payload, proved))
    assert _result(reply)[1]["refusal"] == remote_api.NOT_OWNER
    # A fleet-only route is not open to a member.
    reply = asyncio.run(run({**payload, "method": "GET", "path": "/api/limits"}, proved))
    assert reply["refusal"] == remote_api.SCOPE_REFUSED
    assert asyncio.run(run(payload, {**proved, "org": "unknown"}))["refusal"] == "unknown-organization"
    # The same persona holding the host role is a host caller (auto-yhsbs.5):
    # refused by the route a member reaches, since no route names the host kind.
    hosts.add(("alpha", PERSONA))
    reply = asyncio.run(run(payload, proved))
    assert reply["refusal"] == remote_api.SCOPE_REFUSED
    assert "host caller" in reply["detail"]
    # "Is a host" comes from the ledger: unreadable, the call is refused.
    def unreadable(org, persona, at_head=None):
        raise OSError("no ledger")

    monkeypatch.setattr(org_authority, "is_host", unreadable)
    assert asyncio.run(run(payload, proved))["refusal"] == "ledger-unreadable"


def _sessions(monkeypatch, rows):  # noqa: F811 -- same helper, visible above
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db

    monkeypatch.setattr(dashboard_db, "get_session", lambda name: rows.get(name))
    monkeypatch.setattr(session_presence, "session_org", lambda row: row.get("org"))


def test_a_mounted_plugin_route_is_refused_unless_decorated(monkeypatch):
    with TestClient(APP) as client:
        refused = client.get("/api/plugins/demo/plain?_machine=sjc-2")
        assert (refused.status_code, refused.json()["refusal"]) == (404, remote_api.ROUTE_NOT_REMOTE)
        # Nothing matched at all: refused too, never run here.
        assert client.get("/api/nothing?_machine=sjc-2").status_code == 404
    # A decorated mounted route is found through the Mount on the receiver.
    assert _result(_dispatch("GET", "/api/plugins/demo/remote", FLEET)) == (200, {"ran": "plugin remote"})


def test_only_the_exact_machine_parameter_names_a_target():
    def names(query):
        return remote_api._names_target({"headers": [], "query_string": query.encode()})

    assert names("_machine=sjc-2") and names("a=1&_machine=x")
    assert not names("foo_machine=x") and not names("sub_machine=y&z=1")



def test_a_peer_that_answers_with_one_message_is_refused_not_relayed(monkeypatch):
    """A far machine that predates streamed replies answers with one record
    (its body inline): the caller says so rather than serving a body it
    never received."""
    async def old_peer(machine, op, body=None, *, timeout=15.0, request_body=None):
        return {"v": 1, "ok": True, "result": {"status": 200, "headers": {}, "body": "e30="}}, None

    monkeypatch.setattr(remote_api, "target_of", lambda request: ("fleet", MACHINE))
    monkeypatch.setattr(scc, "request_streamed", old_peer)
    with TestClient(APP) as client:
        response = client.get("/api/limits?_machine=sjc-2")
    assert (response.status_code, response.json()["refusal"]) == (502, remote_api.REPLY_NOT_STREAMED)


def test_a_route_that_does_not_start_its_response_in_time_is_refused(monkeypatch):
    monkeypatch.setattr(remote_api, "DISPATCH_TIMEOUT_S", 0.2)

    async def stuck(scope, receive, send):
        await asyncio.sleep(5)

    async def run():
        return await remote_api._StreamedResponse(stuck, {}, b"").start()

    assert asyncio.run(run())["refusal"] == remote_api.DISPATCH_TIMEOUT


# ── the request body's bound ────────────────────────────────────────────────

PIECE = 64 * 1024


def _counted(total: int):
    """*total* bytes as PIECE-sized chunks, counting how many the receiver
    pulled: what the far caller had to send and this side had to hold."""
    pulled = {"n": 0}

    async def chunks():
        for at in range(0, total, PIECE):
            pulled["n"] += 1
            yield b"x" * min(PIECE, total - at)

    return chunks(), pulled


def _arrived(total: int):
    """A body of *total* bytes that has all arrived at the channel already
    (a fast sender), as the channel hands it to dispatch."""
    from tools.network.relaykit.message_session import RequestBody

    body = RequestBody()
    for at in range(0, total, PIECE):
        body._put(b"x" * min(PIECE, total - at), at + PIECE >= total)
    return body


def test_a_body_over_the_cap_is_refused_and_not_pulled_past_it():
    chunks, pulled = _counted(4 * 1024 * 1024)
    reply = _dispatch("POST", "/api/size", MEMBER, body=chunks)
    assert reply["refusal"] == remote_api.BODY_TOO_LARGE
    assert remote_api.refused_response(reply).status_code == 413
    # The chunk that crossed the cap was the last one pulled; the rest of
    # the 4 MiB was never taken from the stream.
    assert pulled["n"] == remote_api.MAX_BODY_BYTES // PIECE + 1


def test_a_body_over_the_cap_that_already_arrived_is_dropped_not_held():
    body = _arrived(4 * 1024 * 1024)
    reply = _dispatch("POST", "/api/size", MEMBER, body=body)
    assert reply["refusal"] == remote_api.BODY_TOO_LARGE
    assert body._items.qsize() == 0            # what had queued up is freed
    body._put(b"x" * PIECE, False)
    assert body._items.qsize() == 0            # and what still arrives is dropped


def test_a_route_that_swallows_the_error_is_still_refused():
    chunks, pulled = _counted(4 * 1024 * 1024)
    reply = _dispatch("POST", "/api/lenient", MEMBER, body=chunks)
    assert reply["refusal"] == remote_api.BODY_TOO_LARGE
    assert pulled["n"] == remote_api.MAX_BODY_BYTES // PIECE + 1


def test_a_body_up_to_the_cap_arrives_whole():
    at_cap = remote_api.MAX_BODY_BYTES
    assert _result(_dispatch("POST", "/api/size", MEMBER, body=_arrived(at_cap))) == (
        200, {"size": at_cap})
    assert _result(_dispatch("POST", "/api/lenient", MEMBER, body=b"x" * 1000)) == (
        200, {"size": 1000})


def test_a_streaming_route_declares_itself_unbounded():
    chunks, pulled = _counted(4 * 1024 * 1024)
    assert _result(_dispatch("POST", "/api/sink", MEMBER, body=chunks)) == (
        200, {"size": 4 * 1024 * 1024})
    assert pulled["n"] == 64
    assert remote_api.rule_of(sink).max_body is None
    assert remote_api.rule_of(size).max_body == remote_api.MAX_BODY_BYTES


def test_the_body_of_a_refused_or_unread_request_is_dropped():
    # Refused before any route runs: the body is never read, so it is dropped.
    body = _arrived(PIECE)
    reply = _dispatch("GET", "/api/plain", FLEET, body=body)
    assert reply["refusal"] == remote_api.ROUTE_NOT_REMOTE
    body._put(b"x" * PIECE, False)
    assert body._items.qsize() == 0
    # A route that answers without reading its body: dropped once it is over.
    body = _arrived(10 * PIECE)
    assert _result(_dispatch("GET", "/api/limits", FLEET, body=body)) == (200, {"ran": "fleet_only"})
    assert body._items.qsize() == 0
    body._put(b"x" * PIECE, False)
    assert body._items.qsize() == 0


# ── a long upload, and a stalled one (auto-cmenl) ──────────────────────────


def _paced(pieces: int, gap: float, stall_at: int | None = None, stall: float = 0.0):
    """A body of *pieces* pieces arriving *gap* apart (the far side's pace),
    with one silence of *stall* before piece *stall_at*."""
    async def chunks():
        for n in range(pieces):
            await asyncio.sleep(stall if n == stall_at else gap)
            yield b"x" * PIECE

    return chunks()


def test_an_upload_that_keeps_arriving_is_served_and_one_that_stops_is_refused_as_stalled(
        monkeypatch):
    """auto-cmenl (the demo, 2026-11-20 18:40Z: SJC-4 refused Home's create
    'remote-dispatch-timeout: no response within 30s' while the launch
    bundle was still arriving). Scaled 1:100 (30 s -> 0.3 s): a body arriving
    over 0.35 s, a piece every 0.05 s, then finishing, is served; a body silent
    for 0.31 s is refused remote-body-stalled, naming what arrived."""
    monkeypatch.setattr(remote_api, "DISPATCH_TIMEOUT_S", 0.3)
    monkeypatch.setattr(remote_api, "BODY_STALL_S", 0.3)
    assert _result(_dispatch("POST", "/api/sink", MEMBER, body=_paced(7, 0.05))) == (
        200, {"size": 7 * PIECE})
    reply = _dispatch("POST", "/api/sink", MEMBER, body=_paced(4, 0.01, stall_at=2, stall=0.31))
    assert reply["refusal"] == remote_api.BODY_STALLED, reply
    assert f"{2 * PIECE} bytes received" in reply["detail"]


def test_a_call_whose_body_keeps_being_taken_waits_and_one_whose_body_stops_is_refused(
        monkeypatch):
    """auto-cmenl, Home's side: call() waited a flat DISPATCH_TIMEOUT_S + 5
    (35 s) for the reply, counting the pair open and the whole upload. Now,
    for a streamed body, it waits while the body keeps being taken and from
    its end; one whose body stops being taken for BODY_STALL_S is refused
    remote-body-stalled at local. Scaled 1:100, as the host-side test."""
    from tools.dashboard import member_message_client

    monkeypatch.setattr(remote_api, "DISPATCH_TIMEOUT_S", 0.3)
    monkeypatch.setattr(remote_api, "BODY_STALL_S", 0.3)
    paces = {"gap": 0.05, "stall_at": None}

    async def far_side(target, op, payload, *, timeout, request_body=None):
        # The far route takes the body at its own pace, then answers; the
        # layer's own wait is *timeout* from the request, as reply.next is.
        began, size, n = time.monotonic(), 0, 0
        async for piece in request_body:
            size += len(piece)
            n += 1
            await asyncio.sleep(0.31 if n == paces["stall_at"] else paces["gap"])
        if time.monotonic() - began > timeout:
            return {"v": 1, "ok": False, "refusal": "reply-timeout", "at": "local"}, None
        return {"v": 1, "ok": True, "result": {"status": 200, "size": size}}, None

    monkeypatch.setattr(member_message_client, "request_streamed", far_side)

    async def body():
        for _ in range(7):
            yield b"x" * PIECE

    target = (remote_api.ORG, {"org": "o", "persona_pub": "p", "machine_pub": "m"})
    record, _rest = asyncio.run(remote_api.call(target, "POST", "/api/x", body=body(),
                                                timeout=0.3))
    assert record["ok"] and record["result"]["size"] == 7 * PIECE, record     # over 0.35 s

    paces.update(gap=0.01, stall_at=2)
    record, rest = asyncio.run(remote_api.call(target, "POST", "/api/x", body=body(),
                                               timeout=0.3))
    assert (record["refusal"], record["at"], rest) == (remote_api.BODY_STALLED, "local", None)
    assert f"{2 * PIECE} bytes sent" in record["detail"]


def test_a_body_buffered_at_once_and_delivered_slowly_is_waited_for_until_the_far_side_answers(
        monkeypatch):
    """auto-rmwim, the shape that broke live (relaunch #2): this machine's
    connector takes the whole body at once into an unbounded buffer, the
    relay delivers it at ~1.7 MiB/s, and the host answers only after delivery
    (143 MiB took 86.5 s; Home gave up 35 s after its own handoff). Scaled
    1:100 (timeouts 0.3 s): handed off at once, delivered over 0.8 s, then
    answered. call() waits for the answer and is not refused reply-timeout."""
    from tools.dashboard import member_message_client

    monkeypatch.setattr(remote_api, "DISPATCH_TIMEOUT_S", 0.3)
    monkeypatch.setattr(remote_api, "BODY_STALL_S", 0.3)
    total = 32 * PIECE                         # 2 MiB, delivered over 0.8 s:
    rate = total / 0.8                         # the live 1.7 MiB/s x 86 s, scaled down

    async def connector(target, op, payload, *, timeout, request_body=None):
        buffered = [piece async for piece in request_body]   # unbounded, at once
        delivered = 0
        for piece in buffered:                               # the relay's pace
            await asyncio.sleep(len(piece) / rate)
            delivered += len(piece)
        return {"v": 1, "ok": True, "result": {"status": 202, "delivered": delivered}}, None

    monkeypatch.setattr(member_message_client, "request_streamed", connector)

    async def body():
        for _ in range(total // PIECE):
            yield b"x" * PIECE

    target = (remote_api.ORG, {"org": "o", "persona_pub": "p", "machine_pub": "m"})
    record, _rest = asyncio.run(remote_api.call(target, "POST", "/api/x", body=body(),
                                                timeout=0.3))
    assert record.get("ok") and record["result"]["delivered"] == total, record


def test_the_list_of_files_sent_is_the_sessions_persons_only(monkeypatch):
    """The route as it is served, with a file really sent. A session another
    person has and one that isn't there answer alike: no files. So nobody
    learns that it exists, and nothing of it is read."""
    from types import SimpleNamespace

    from tools.dashboard import server

    _sessions(monkeypatch, {"operators": {"org": "alpha", "owner_persona": None}, "theirs": {"org": "alpha", "owner_persona": OTHER},
                            "mine": {"org": "alpha", "owner_persona": PERSONA}})
    monkeypatch.setattr("tools.dashboard.org_identity.session_org_slug", lambda row: row.get("org"))
    read = []

    def rows(*_args, where_payload, **_kw):
        read.append(where_payload["target_session"])
        return SimpleNamespace(members=[SimpleNamespace(key="k", payload={**where_payload, "filename": "plan.pdf"})])
    monkeypatch.setattr(server.settings_ops, "read_set", rows)
    [route] = [r for r in server.app.routes if getattr(r, "path", "") == "/api/session/{tmux_name}/uploads" and "GET" in r.methods]
    member = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.REMOTE_MEMBER, subject=MACHINE, org="alpha", persona_id=PERSONA)

    def asked(name):
        answer = asyncio.run(route.endpoint(Request({
            "type": "http", "method": "GET", "path": f"/api/session/{name}/uploads", "query_string": b"", "headers": [],
            "path_params": {"tmux_name": name}, "state": {"api_principal": member}, remote_api.SCOPE_KEY: MEMBER})))
        return answer.status_code, json.loads(answer.body)
    for name in ("operators", "theirs", "nobodys"):
        assert asked(name) == (200, {"uploads": []})
    assert read == []
    assert asked("mine")[1]["uploads"][0]["payload"]["filename"] == "plan.pdf"
