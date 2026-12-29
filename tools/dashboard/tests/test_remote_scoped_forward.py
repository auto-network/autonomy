"""Scoped forward (decision graph://ed11c7dc-c52): an organization-bound
caller (an agent's session bearer) reaches the operator's other machines,
limited to its own organization.

The sender stamps the forwarded ``api`` payload with the caller's
organization; the far machine runs the request as an organization-bound
principal of it, never with the operator's authority. Only routes that admit
it are reachable: a route whose session is checked against that organization,
or one whose handler scopes by organization (``org_scoped``). Launch and
runner routes, fleet-only routes and the rest stay operator-only.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, remote_api, unlock_routes
from tools.dashboard import member_message_client as mmc
from tools.dashboard import session_control_client as scc
from tools.dashboard.tests.test_remote_api_authority import (
    MACHINE, OPERATOR, REPLY, Principal, _org, _Pieces)


# ── the sending machine ────────────────────────────────────────────────────


def _sender_app():
    from tools.dashboard import server
    from tools.dashboard.plugins.design_studio.entrypoints import api as designs, home

    return Starlette(routes=[
        Route("/api/design-studio/designs/{design_id}/status", designs.update_design_status, methods=["POST"]),
        Route("/api/design-studio/home/local", home.get_home_local),
        Route("/api/dispatch/limits", server.api_dispatch_limits_get),
        Route("/api/session/{project}/{session_id}/tail", server.api_session_tail),
        Route("/api/session/create", server.api_session_create, methods=["POST"]),
        Route("/api/design/{id}/full", server.api_design_get),
        Route("/api/session/{tmux_name}/output/{path:path}", server.api_session_output),
        Route("/api/session/{tmux_name}", server.api_session_get),
    ], middleware=[Middleware(Principal), Middleware(remote_api.RemoteTargetGuard)])


@pytest.fixture
def sent(monkeypatch):
    payloads = []

    async def fleet_request(machine, op, body=None, *, timeout=15.0, request_body=None):
        payloads.append(dict(body))
        return REPLY, _Pieces(b'{"there": true}')

    async def org_request(target, op, body=None, *, timeout=15.0, request_body=None):
        payloads.append(dict(body))
        return REPLY, _Pieces(b'{"there": true}')

    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    monkeypatch.setattr(scc, "request_streamed", fleet_request)
    monkeypatch.setattr(mmc, "request_streamed", org_request)
    monkeypatch.setattr(remote_api, "target_of", lambda request: (remote_api.FLEET, MACHINE))
    yield payloads
    Principal.principal = None


def _send(method, path, principal):
    Principal.principal = principal
    with TestClient(_sender_app()) as client:
        return client.request(method, path, headers={"X-Autonomy-Machine": "home"},
                              json={} if method == "POST" else None)


@pytest.mark.parametrize("path", ["/api/design/d-1/full",
                                  "/api/session/auto-1/output/plan/PLAN.md",
                                  "/api/session/auto-1",
                                  "/api/session/p/auto-1/tail"])
def test_an_org_session_is_forwarded_limited_to_its_organization(sent, path):
    response = _send("GET", path, _org("alpha"))
    assert response.status_code == 200
    assert [(p["path"], p.get("acting_org")) for p in sent] == [(path, "alpha")]


@pytest.mark.parametrize("method, path", [("GET", "/api/dispatch/limits"),
                                          ("POST", "/api/session/create")])
def test_routes_that_admit_no_scoped_forward_are_refused_before_forwarding(sent, method, path):
    """Admission is opt-in (``org_scoped``): a route that did not declare it
    -- the dispatch limits, a launch -- stays the operator's."""
    response = _send(method, path, _org("alpha"))
    assert response.status_code == 403 and sent == []


@pytest.mark.parametrize("method, path", [("POST", "/api/design-studio/designs/d-1/status"), ("GET", "/api/design-studio/home/local")])
def test_only_the_operator_archives_and_lists_designs_on_another_machine(sent, method, path):
    assert _send(method, path, _org("autonomy")).status_code == 403 and sent == []
    assert _send(method, path, OPERATOR).status_code == 200
    assert len(sent) == 1 and "acting_org" not in sent[0]


def test_the_operators_forward_carries_no_organization(sent):
    assert _send("GET", "/api/design/d-1/full", OPERATOR).status_code == 200
    assert "acting_org" not in sent[0]


def test_unauthenticated_traffic_is_still_refused(sent):
    assert _send("GET", "/api/design/d-1/full", None).status_code == 401 and sent == []


# ── the receiving machine ──────────────────────────────────────────────────


@remote_api.remote("fleet", "org", org_scoped=True)
async def _whoami(request):
    principal = api_auth.principal_from_request(request)
    return JSONResponse({"kind": principal.kind.value, "org": principal.org,
                         "global": principal.global_authority})


@remote_api.remote("fleet", "org")
async def _org_route_no_scope(request):
    return JSONResponse({"ran": True})


@remote_api.remote("fleet")
async def _fleet_only(request):
    return JSONResponse({"ran": True})


@remote_api.remote("fleet", "org", session_field="name", org_scoped=True)
async def _session_route(request):
    return JSONResponse({"ran": request.path_params["name"]})


def _receiver_app():
    async def no_bearer(_token):
        return None

    return Starlette(routes=[
        Route("/api/whoami", _whoami),
        Route("/api/org-unscoped", _org_route_no_scope),
        Route("/api/fleet-only", _fleet_only),
        Route("/api/session/{name}", _session_route),
    ], middleware=[Middleware(api_auth.ApiIdentityMiddleware,
                              authenticate_bearer=no_bearer,
                              verify_cookie=lambda _c: None, cookie_name="c")])


def _dispatch(path, caller):
    async def run():
        reply = await remote_api.dispatch(
            _receiver_app(), {"method": "GET", "path": path}, caller)
        if isinstance(reply, dict):
            return reply, None
        messages = aiter(reply)
        record = json.loads(await anext(messages))
        body = b"".join([m async for m in messages])
        return record, body
    return asyncio.run(run())


SCOPED = remote_api.RemoteCaller(remote_api.FLEET, machine_pub="ca" * 32, org="alpha")
FLEET = remote_api.RemoteCaller(remote_api.FLEET, machine_pub="ca" * 32)


def test_a_scoped_forward_runs_as_its_organization_never_globally():
    record, body = _dispatch("/api/whoami", SCOPED)
    assert record["ok"] and record["result"]["status"] == 200
    assert json.loads(body) == {"kind": "remote_member", "org": "alpha", "global": False}


def test_the_operators_machine_keeps_global_authority():
    record, body = _dispatch("/api/whoami", FLEET)
    assert json.loads(body) == {"kind": "remote_machine", "org": None, "global": True}


@pytest.mark.parametrize("path", ["/api/org-unscoped", "/api/fleet-only"])
def test_a_scoped_forward_reaches_only_routes_that_admit_it(path):
    record, _body = _dispatch(path, SCOPED)
    assert not record["ok"] and record["refusal"] == remote_api.SCOPE_REFUSED
    assert _dispatch(path, FLEET)[0]["ok"]


def test_a_scoped_forward_reaches_only_its_organizations_sessions(monkeypatch):
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db

    rows = {"auto-a": {"org": "alpha"}, "auto-b": {"org": "beta"}}
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: rows.get(name))
    monkeypatch.setattr(session_presence, "session_org", lambda row: row["org"])

    record, body = _dispatch("/api/session/auto-a", SCOPED)
    assert record["result"]["status"] == 200 and json.loads(body) == {"ran": "auto-a"}
    record, body = _dispatch("/api/session/auto-b", SCOPED)
    assert record["result"]["status"] == 404
    assert json.loads(body)["refusal"] == remote_api.NO_SUCH_SESSION


def test_fleet_op_reads_the_organization_from_the_payload(monkeypatch):
    seen = []

    async def dispatch(app, body, caller, request_body=None):
        seen.append(caller)
        return {"ok": True}

    monkeypatch.setattr(remote_api, "dispatch", dispatch)
    op = remote_api.fleet_op(object())
    asyncio.run(op({"method": "GET", "path": "/api/x", "acting_org": "alpha"}, "pe"))
    asyncio.run(op({"method": "GET", "path": "/api/x"}, "pe"))
    asyncio.run(op({"method": "GET", "path": "/api/x", "acting_org": 7}, "pe"))
    assert [c.org for c in seen] == ["alpha", None, None]


# ── the routes that opt in ─────────────────────────────────────────────────


def test_design_reads_admit_a_scoped_forward():
    from tools.dashboard import server
    from tools.dashboard.plugins.design_studio.entrypoints import api

    for endpoint in (api.list_designs, api.get_design_series, api.get_revision_thumbnail,
                     server.api_design_poll, server.api_design_get):
        assert remote_api.scoped_fleet_allowed(remote_api.rule_of(endpoint)), endpoint


def test_session_output_admits_a_scoped_forward():
    """A session's /workspace/output is the primer's cross-session handoff:
    an agent on one machine reads a same-organization session's files on
    another. enforce still checks the named session's organization."""
    from tools.dashboard import server

    rule = remote_api.rule_of(server.api_session_output)
    assert remote_api.scoped_fleet_allowed(rule)
    assert rule.session_field == "tmux_name"


def test_operator_routes_admit_no_scoped_forward():
    """Every route that did not opt in, including the terminal, whose
    handler reads a fleet caller as the operator."""
    from tools.dashboard import server

    for endpoint in (server.api_session_create, server.api_crosstalk_send,
                     server.api_dispatch_limits_get, server.api_terminal_stream,
                     server.api_terminal_input,
                     server.api_session_send, server.api_terminal_kill):
        assert not remote_api.scoped_fleet_allowed(remote_api.rule_of(endpoint)), endpoint


def test_org_scoped_needs_the_org_kind():
    with pytest.raises(ValueError, match="org_scoped"):
        remote_api.remote("fleet", org_scoped=True)


@pytest.mark.parametrize("content_type, kept", [
    ("image/png", "image/png"), ("image/jpeg", "image/jpeg"), ("image/webp", "image/webp"),
    ("image/svg+xml", "application/octet-stream"), ("text/html", "application/octet-stream"),
])
def test_a_forwarded_reply_keeps_raster_images_but_never_script(content_type, kept):
    assert remote_api._reply_headers({"content-type": content_type})["content-type"] == kept


def test_a_scoped_forward_gets_no_terminal_even_if_it_reached_one():
    """Review of 7d51d43bb: the terminal handler let any remote caller in and
    made only an ORG caller read-only, so a scoped forward would have had a
    read-write tmux (and a shell through new-window) on the operator's
    machine. Admission refuses it first; the handler refuses it too."""
    from types import SimpleNamespace

    from tools.dashboard import server

    def request(caller, principal):
        return SimpleNamespace(scope={remote_api.SCOPE_KEY: caller},
                               state=SimpleNamespace(api_principal=principal),
                               method="GET", url=SimpleNamespace(path="/api/terminal/auto-1/stream"))

    scoped = request(SCOPED, api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.REMOTE_MEMBER, subject="ca" * 32, org="alpha"))
    assert server._terminal_refused(scoped).status_code == 403
    operator = request(FLEET, api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.REMOTE_MACHINE, subject="ca" * 32))
    assert server._terminal_refused(operator) is None


def test_session_detail_admits_a_scoped_forward():
    """`graph tail <name>@<machine>` resolves a session through
    GET /api/session/{name}: a session reads a same-organization session on
    another machine by name as it does on its own (parity); the far machine's
    _session_hidden_cross_org still hides another organization's."""
    from tools.dashboard import server

    rule = remote_api.rule_of(server.api_session_get)
    assert remote_api.scoped_fleet_allowed(rule)
    assert rule.session_field == "tmux_name"


def test_session_tail_admits_a_scoped_forward():
    """`graph tail <name>@<machine>` reads through the tail route: a
    same-organization session's transcript on another machine, as locally;
    enforce checks the named session's organization."""
    from tools.dashboard import server

    rule = remote_api.rule_of(server.api_session_tail)
    assert remote_api.scoped_fleet_allowed(rule)
    assert rule.session_field == "session_id"


def test_a_session_started_for_a_member_never_goes_out_as_the_operators(monkeypatch):
    """Another machine would take its request for this operator's."""
    from starlette.requests import Request
    from tools.dashboard import session_visibility
    from tools.dashboard.dao import dashboard_db

    monkeypatch.setattr(session_visibility, "own_personas", lambda org: {"me"})
    monkeypatch.setattr(dashboard_db, "get_session", {"mine": {"owner_persona": None}, "bobs": {"owner_persona": "bob"}}.get)

    def asked(session, target):
        principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject=session, org="alpha")
        request = Request({"type": "http", "headers": [], "query_string": b"", "state": {"api_principal": principal}})
        return remote_api.authorize_forward(request, target, rule=remote_api.rule_of(_session_route))
    for target in ((remote_api.FLEET, "ca" * 32), (remote_api.ORG, {"org": "alpha"})):
        assert asked("mine", target) is None
        assert json.loads(asked("bobs", target).body)["refusal"] == remote_api.NOT_OWNER
