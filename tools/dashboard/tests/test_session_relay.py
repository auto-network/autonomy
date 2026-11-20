"""The session relay's receiving half (auto-xnsqb; graph://11b8d0f1-4b0
§3.3, §10.5, §11 P2): Home accepts an ``api`` op carrying
``relayed_session`` only from the host the grant names and only for a live
grant it issued, and authorizes it exactly as that session's bearer would be.

The app here is the dashboard's real authentication boundary: the identity
middleware with ``server.authenticate_session_request`` as its bearer
authenticator, entered through the member-message ``api`` op
(``remote_api.org_op``), the only path a relayed call is accepted on; the
session-control one (``remote_api.fleet_op``) refuses it (auto-yhsbs.5).
"""

from __future__ import annotations

import asyncio
import json

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth, remote_api, session_relay

HOST = "a3" * 32          # the host the grant names (SJC-3)
OTHER_HOST = "a4" * 32    # another of the operator's fleet machines
HOST_PERSONA = "c1" * 32  # the host's persona in the session's organization
OTHER_PERSONA = "c2" * 32
GRANT = "11111111-2222-4333-8444-555555555555"
SESSION = "auto-1106-200000"


def _rows():
    return {
        GRANT: {"tmux_name": SESSION, "state": "ACTIVE", "backend": "microvm",
                "host_machine_pub": HOST, "grant_id": GRANT, "org": "autonomy",
                "host_persona_pub": HOST_PERSONA},
        "ended-grant": {"tmux_name": "auto-ended", "state": "ENDED", "backend": "microvm",
                        "host_machine_pub": HOST, "grant_id": "ended-grant", "org": "autonomy"},
        "failed-grant": {"tmux_name": "auto-failed", "state": "FAILED", "backend": "microvm",
                         "host_machine_pub": HOST, "grant_id": "failed-grant", "org": "autonomy"},
        "orgless-grant": {"tmux_name": "auto-orgless", "state": "ACTIVE", "backend": "microvm",
                          "host_machine_pub": HOST, "grant_id": "orgless-grant", "org": None},
        "hostless-grant": {"tmux_name": "auto-hostless", "state": "ACTIVE",
                           "backend": "microvm", "host_machine_pub": None,
                           "grant_id": "hostless-grant", "org": "autonomy"},
    }


@pytest.fixture(autouse=True)
def records(monkeypatch):
    """The session records, read through the D1 grant lookup."""
    from tools.dashboard import session_presence
    from tools.dashboard.dao import auth_db, dashboard_db

    rows = _rows()
    monkeypatch.setattr(dashboard_db, "get_session_by_grant",
                        lambda grant_id: rows.get(grant_id))
    monkeypatch.setattr(session_presence, "session_org", lambda row: row.get("org"))
    # The organization scope: its store, and the fold's host role holders.
    from tools.dashboard import member_message_client as mmc
    from tools.dashboard import org_authority

    monkeypatch.setattr(mmc, "slug_of", lambda genesis: {"genesis": "autonomy",
                                                          "other-genesis": "other"}.get(genesis))
    hosts = {("autonomy", HOST_PERSONA), ("autonomy", OTHER_PERSONA), ("other", HOST_PERSONA)}
    monkeypatch.setattr(org_authority, "is_host", lambda org, persona, at_head=None:
                        (org, persona) in hosts)
    # A token store that knows one real bearer, so a forged one is visibly
    # not what decided the identity.
    tokens = {}
    monkeypatch.setattr(auth_db, "resolve_token", lambda h: tokens.get(h))
    return rows, tokens


async def whoami(request: Request):
    from tools.dashboard import server

    principal = api_auth.principal_from_request(request)
    identity, err = server.authenticate_session_request(request)
    return JSONResponse({
        "kind": principal.kind.value, "subject": principal.subject,
        "org": principal.org, "global_authority": principal.global_authority,
        "identity": list(identity) if identity else None,
        "auth_error": err.status_code if err is not None else None,
        "saw_authorization": request.headers.get("authorization"),
        "saw_cookie": request.headers.get("cookie"),
        "saw_autonomy": sorted(k for k in request.headers if k.startswith("x-autonomy-")),
        "body": (await request.body()).decode(),
    })


async def crosstalk_send(request: Request):
    """The shape of the CrossTalk send route: the sender is the bearer's
    session, never a body field."""
    from tools.dashboard import server

    sender, err = server._crosstalk_auth(request)
    if err is not None:
        return err
    body = await request.json()
    return JSONResponse({"from": sender, "to": body["target"]})


async def slow(request: Request):
    await asyncio.sleep(0.3)
    return JSONResponse({"waited": True})


def _app():
    from tools.dashboard import server

    return Starlette(routes=[
        Route("/api/whoami", whoami, methods=["GET", "POST"]),
        Route("/api/crosstalk/send", crosstalk_send, methods=["POST"]),
        Route("/api/approvals/slow", slow),
    ], middleware=[Middleware(
        api_auth.ApiIdentityMiddleware,
        authenticate_bearer=server.authenticate_session_request,
        verify_cookie=lambda value: {"sid": "browser"} if value == "operator" else None,
        cookie_name="dash",
    )])


async def _collect(reply):
    if isinstance(reply, dict):
        return reply
    messages = [m async for m in reply]
    record = json.loads(messages[0])
    return {**record, "result": {**record["result"], "body": b"".join(messages[1:])}}


def _op(*, peer=HOST, grant=GRANT, method="GET", path="/api/whoami", headers=None,
        body=b"", query="", via="org", envelope=None, persona=HOST_PERSONA,
        genesis="genesis"):
    from tools.network.relaykit.message_session import body_chunks

    app = _app()
    payload = {"method": method, "path": path, "query": query, "headers": headers or {},
               "relayed_session": envelope if envelope is not None else {"grant_id": grant}}

    async def run():
        chunks = body_chunks(body) if body else None
        if via == "fleet":
            reply = await remote_api.fleet_op(app)(payload, peer, chunks)
        else:
            reply = await remote_api.org_op(app)(payload, {
                "org": genesis, "peer_machine_pub": peer, "persona_pub": persona}, chunks)
        return await _collect(reply)

    return asyncio.run(run())


def _ok(reply):
    assert reply["ok"], reply
    return reply["result"]["status"], json.loads(reply["result"]["body"])


def test_a_relayed_call_runs_as_the_grants_session_exactly_as_its_bearer():
    status, seen = _ok(_op())
    assert status == 200
    # The same principal a local org session's bearer produces: org-bound,
    # never global, never a remote machine or member.
    assert seen["kind"] == api_auth.ApiPrincipalKind.ORG_SESSION.value
    assert (seen["subject"], seen["org"], seen["global_authority"]) == (SESSION, "autonomy", False)
    assert seen["identity"] == [SESSION, "autonomy"]


def test_any_api_route_is_relayed_not_only_remote_ones():
    status, seen = _ok(_op(method="POST", path="/api/crosstalk/send",
                           headers={"content-type": "application/json"},
                           body=json.dumps({"target": "host-1006-005829"}).encode()))
    assert (status, seen) == (200, {"from": SESSION, "to": "host-1006-005829"})


def test_a_forged_authorization_header_is_dropped_and_changes_nothing(records):
    import hashlib

    _rows_, tokens = records
    # A real bearer of another session, and the operator's cookie: neither
    # reaches the app, and the identity is the grant's session.
    tokens[hashlib.sha256(b"stolen").hexdigest()] = ("auto-victim", "autonomy")
    status, seen = _ok(_op(headers={"Authorization": "Bearer stolen", "Cookie": "dash=operator",
                                    "X-Autonomy-Machine": OTHER_HOST,
                                    "X-Autonomy-Session": "auto-victim"}))
    assert status == 200
    assert seen["identity"] == [SESSION, "autonomy"]
    assert seen["kind"] == api_auth.ApiPrincipalKind.ORG_SESSION.value
    assert (seen["saw_authorization"], seen["saw_cookie"], seen["saw_autonomy"]) == (None, None, [])


def test_the_request_body_crosses():
    reply = _op(method="POST", body=b"hello", headers={"content-type": "text/plain"})
    assert _ok(reply)[1]["body"] == "hello"


def test_the_personal_fleet_path_refuses_a_relayed_call():
    """Q10: the grant's own host, over the personal fleet, is refused --
    not run as the session, and not as the machine either. The same call in
    the organization's scope runs (auto-yhsbs.5)."""
    reply = _op(via="fleet")
    assert (reply["ok"], reply["refusal"]) == (False, session_relay.WRONG_HOST)
    assert _ok(_op(via="org"))[0] == 200


def test_a_grant_this_dashboard_did_not_issue_is_refused():
    reply = _op(grant="99999999-0000-4000-8000-000000000000")
    assert reply["refusal"] == session_relay.GRANT_UNKNOWN


@pytest.mark.parametrize("grant", ["ended-grant", "failed-grant"])
def test_an_ended_sessions_grant_is_no_longer_live(grant):
    assert _op(grant=grant)["refusal"] == session_relay.SESSION_ENDED


def test_a_session_with_no_host_on_record_accepts_no_relay():
    assert _op(grant="hostless-grant")["refusal"] == session_relay.WRONG_HOST


def test_a_session_of_no_known_organization_is_refused_never_local():
    # An org-less identity would read as a local caller with global authority.
    assert _op(grant="orgless-grant")["refusal"] == session_relay.NO_ORG


@pytest.mark.parametrize("envelope", [{}, {"grant_id": ""}, {"grant_id": 7}, "grant", [GRANT]])
def test_a_malformed_envelope_is_refused(envelope):
    assert _op(envelope=envelope)["refusal"] == session_relay.MALFORMED


def test_a_non_api_path_is_refused():
    assert _op(path="/session/x")["refusal"] == session_relay.MALFORMED


# ── in the organization's scope (auto-yhsbs.5, decision note d8214670-eb6) ──


def test_a_relayed_call_from_the_grants_host_in_its_organization_runs_as_the_session():
    status, seen = _ok(_op(via="org"))
    assert status == 200
    assert seen["identity"] == [SESSION, "autonomy"]


@pytest.mark.parametrize("why, kw", [
    ("another host of the organization", {"persona": OTHER_PERSONA}),
    ("the host's persona from another serving key", {"peer": OTHER_HOST}),
    ("the same host in another organization", {"genesis": "other-genesis"}),
])
def test_a_relayed_call_from_anyone_but_the_grants_host_is_refused(why, kw):
    reply = _op(via="org", **kw)
    assert (reply["ok"], reply["refusal"]) == (False, session_relay.WRONG_HOST), why


def test_a_session_whose_record_names_no_host_persona_accepts_no_org_relay(records):
    rows, _tokens = records
    rows[GRANT] = {**rows[GRANT], "host_persona_pub": None}
    assert _op(via="org")["refusal"] == session_relay.WRONG_HOST


def test_a_host_caller_is_its_own_kind_and_only_the_host_ledger_route_admits_it(test_app):
    """A host caller is its own kind (T5, Q6): exactly one @remote route on
    the dashboard names it, GET /api/org/host-ledger (auto-jydk0: an
    organization's ledger events, served to its hosts only), and no other
    route admits it."""
    from starlette.routing import Mount

    def walk(routes):
        for route in routes:
            inner = getattr(route, "routes", None)
            if isinstance(route, Mount) and inner is not None:
                yield from walk(inner)
            elif getattr(route, "endpoint", None) is not None:
                yield route

    rules = [(r.path, remote_api.rule_of(r.endpoint)) for r in walk(test_app.router.routes)]
    rules = [(path, rule) for path, rule in rules if rule is not None]
    assert len(rules) > 20
    assert [path for path, rule in rules if remote_api.HOST in rule.kinds] == [
        "/api/org/host-ledger"]


def test_a_long_poll_is_not_cut_off_by_the_remote_api_deadline(monkeypatch):
    # A remote-API dispatch must start its response within the deadline; a
    # relayed session's long poll (?wait=55) must not be.
    monkeypatch.setattr(remote_api, "DISPATCH_TIMEOUT_S", 0.05)
    assert _ok(_op(path="/api/approvals/slow")) == (200, {"waited": True})


def test_an_http_request_cannot_claim_a_relayed_session():
    from starlette.testclient import TestClient

    with TestClient(_app()) as client:
        seen = client.get("/api/whoami", headers={
            "relayed_session": json.dumps({"grant_id": GRANT}),
            "X-Autonomy-Relayed-Session": GRANT}).json()
    assert seen["identity"] is None and seen["auth_error"] == 401
    assert seen["kind"] == api_auth.ApiPrincipalKind.COMPATIBILITY.value


def test_the_grant_is_read_from_the_session_record(tmp_path, monkeypatch):
    """Against the real session record (D1's placement fields), not a stub."""
    from tools.dashboard.dao import dashboard_db

    monkeypatch.undo()   # the real get_session_by_grant and session_org
    dashboard_db.init_db(tmp_path / "dashboard.db")
    dashboard_db.upsert_session(SESSION, "container", "autonomy")
    dashboard_db.set_session_placement(SESSION, backend=dashboard_db.BACKEND_MICROVM,
                                       host="SJC-3", host_machine_pub=HOST, grant_id=GRANT,
                                       host_persona_pub=HOST_PERSONA)
    dashboard_db.upsert_session("auto-gone", "container", "autonomy", is_live=False)
    dashboard_db.set_session_placement("auto-gone", backend=dashboard_db.BACKEND_MICROVM,
                                       host="SJC-3", host_machine_pub=HOST, grant_id="gone",
                                       host_persona_pub=HOST_PERSONA)

    def accept(grant_id, machine=HOST):
        return session_relay.accept_from_host({"grant_id": grant_id}, remote_api.RemoteCaller(
            remote_api.HOST, machine_pub=machine, persona=HOST_PERSONA, org="autonomy"))

    relayed, refusal = accept(GRANT)
    assert refusal is None
    assert (relayed.session, relayed.org) == (SESSION, "autonomy")
    assert accept(GRANT, OTHER_HOST)[1][0] == session_relay.WRONG_HOST
    assert accept("gone")[1][0] == session_relay.SESSION_ENDED
    assert accept("never")[1][0] == session_relay.GRANT_UNKNOWN


def _relayed_request(headers=()):
    from starlette.requests import Request

    relayed = session_relay.RelayedSession(session=SESSION, org="autonomy", grant_id=GRANT,
                                           host_machine_pub=HOST)
    return Request({"type": "http", "method": "GET", "path": "/api/mail/list",
                    "headers": list(headers), session_relay.SCOPE_KEY: relayed})


def test_the_mailbox_resolves_a_relayed_session_through_the_one_resolver():
    from tools.dashboard import mailbox_routes

    assert mailbox_routes._caller(_relayed_request([(b"authorization", b"Bearer forged")])) \
        == (SESSION, "autonomy")
    with pytest.raises(mailbox_routes._Refusal) as exc:
        mailbox_routes._caller(_plain_request())
    assert exc.value.status == 401


def _plain_request():
    from starlette.requests import Request

    return Request({"type": "http", "method": "GET", "path": "/api/mail/list", "headers": []})
