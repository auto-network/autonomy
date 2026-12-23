"""A join request is kept on the computer that answered the newcomer. The
inviter sees and approves it from any computer of their own, a computer whose
person could not approve it doesn't answer the invitation, and the newcomer's
question gets the ledger's answer from every computer."""
from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import (
    api_auth, claim_service, connector_key_resolution as ckr, network_routes,
    org_membership_routes, remote_api, session_control_client as scc, unlock_routes,
)
from tools.dashboard.tests._member_removal_kit import admit
from tools.dashboard.tests.test_org_membership_routes import (  # noqa: F401
    BEARER, JOINER_SEED, NOW_MS, SAM_SEED, _bearer_invite, _viewer, founded,
)
from tools.dashboard.tests.test_remote_api_authority import (
    OPERATOR, REPLY, Principal, _org, _Pieces,
)
from tools.network.idkit.persona import derive_persona
from tools.network.ledger.events import HLC, make_event

MACHINE = "b1" * 32
OTHER = "d1" * 32
KEY = "c" * 64
APPROVALS = ["/api/network/ledger/admission", f"/api/network/ledger/claim/{KEY}/approval",
             "/api/network/membership-checkpoint"]


@pytest.fixture
def ledger(founded, monkeypatch):  # noqa: F811
    from tools.network.ledger import store as ledger_store_module

    monkeypatch.setattr(claim_service, "org_ledger_db_path", ledger_store_module.org_ledger_db_path)
    return founded


def _member_role(store, founder, requires="admin-ack"):
    store.append(make_event(
        founder, {"type": "role.define", "name": "member", "scope_set": [],
                  "claim_requires": requires, "version": 1},
        list(store.heads()), HLC(NOW_MS + 1_500, 0)))


def _invite(store, founder, role="member", max_uses=None):
    import hashlib

    payload = {"type": "invite", "granted_role": role, "sponsor": founder.public_hex,
               "expiry": int(time.time() * 1000) + 86_400_000,
               "token_hash": hashlib.sha256(BEARER.encode()).hexdigest()}
    if max_uses is not None:
        payload["max_uses"] = max_uses
    return store.append(make_event(founder, payload, list(store.heads()), HLC(NOW_MS + 5_000, 0)))


def _staged(store, record, invite_id, seed=SAM_SEED):
    joiner = derive_persona(seed, record.genesis_id)
    claim = make_event(joiner, {
        "type": "member.claim", "invite_ref": invite_id, "persona_pub": joiner.public_hex,
        "profile": {"display_name": "Sam"}, "approvals": [], "token": BEARER,
    }, list(store.heads()), HLC(NOW_MS + 6_000, 0))
    store.stage_pending_claim(claim, now=int(time.time() * 1000))
    return joiner


# ── who answers an invitation ─────────────────────────────────────────


def test_only_a_computer_whose_person_may_approve_answers(ledger, monkeypatch):
    store, record, founder = ledger
    _member_role(store, founder)
    riley = derive_persona(JOINER_SEED, record.genesis_id)
    admit(store, founder, riley, NOW_MS + 2_000, role="member")
    invite = _invite(store, founder)

    _viewer(monkeypatch, founder.public_hex)
    assert claim_service.may_answer("testorg", invite) is True
    _viewer(monkeypatch, riley.public_hex)
    assert claim_service.may_answer("testorg", invite) is False
    # Nothing known about this computer's person: answered as before.
    _viewer(monkeypatch, None)
    assert claim_service.may_answer("testorg", invite) is True
    assert claim_service.may_answer("no-such-org", invite) is True


def test_the_resolver_refuses_and_says_nothing_about_rights(monkeypatch):
    grant = {"target_type": "org:join", "channel_pub": "x", "invite_ref": "e" * 64}
    monkeypatch.setattr(ckr, "_authorized_grant", lambda request: ("t" * 32, "org", grant, "g"))
    monkeypatch.setattr(claim_service, "may_answer", lambda org, ref: False)
    reply = ckr.respond({"token": "t" * 32})
    assert reply == {"ok": False, "not_served": True, "error": "link key resolution refused"}

    server = socket.create_server(("127.0.0.1", 0))

    def answer():
        conn, _ = server.accept()
        with conn:
            conn.makefile("rb").readline()
            conn.sendall(json.dumps(reply).encode() + b"\n")

    threading.Thread(target=answer, daemon=True).start()
    monkeypatch.setattr(ckr, "record", lambda _id: {
        "payload": {"resolver_port": server.getsockname()[1]}})
    from tools.network.registry.relay import FAILOVER_CODES
    from tools.network.relaykit.close_codes import ChannelNotServed, classify_connector_error

    with pytest.raises(ChannelNotServed) as refused:
        asyncio.run(ckr.client({"credential_id": "c", "auth": "a"})("t" * 32, "g"))
    server.close()
    code, words = classify_connector_error(refused.value)
    assert code in FAILOVER_CODES           # the relay tries the next computer
    assert words == "this computer can't answer right now"


# ── what the newcomer is told ─────────────────────────────────────────


def test_a_request_approved_on_the_other_computer_is_admitted_here_too(ledger):
    store, record, founder = ledger
    _member_role(store, founder)
    invite = _invite(store, founder, max_uses=5)
    sam = _staged(store, record, invite)
    assert claim_service.status("testorg", invite, sam.public_hex)["status"] == "pending"
    [row] = store.list_pending_claims()
    from tools.network.ledger import approval_signing_input
    approval = {"key": founder.public_hex,
                "sig": founder.sign_hex(approval_signing_input("member.claim", row["body"]))}
    # The admission arrives by sync: the staged row here is not dropped.
    store.append(make_event(founder, {
        "type": "member.admission", "claim": row["wire"], "approvals": [approval],
    }, list(store.heads()), HLC(NOW_MS + 7_000, 0)))
    assert store.list_pending_claims()
    assert claim_service.status("testorg", invite, sam.public_hex) == {"status": "admitted"}
    with TestClient(Starlette(routes=org_membership_routes.ROUTES)) as client:
        assert client.get("/api/orgs/testorg/membership").json()["pending_claims"] == []


def test_a_withdrawn_invitation_ends_the_waiting(ledger):
    store, record, founder = ledger
    _member_role(store, founder)
    invite = _invite(store, founder)
    sam = _staged(store, record, invite)
    store.append(make_event(founder, {"type": "revoke", "target_event": invite},
                            list(store.heads()), HLC(NOW_MS + 7_000, 0)))
    assert claim_service.status("testorg", invite, sam.public_hex) == {
        "status": "rejected", "reason": "invite-withdrawn"}


# ── the requests of the person's other computers ──────────────────────


def test_the_other_computers_requests_are_listed_and_a_silent_one_is_named(monkeypatch):
    from tools.dashboard import fleet_machines

    monkeypatch.setattr(org_membership_routes.api_auth, "require_global_api_authority", lambda r: None)
    monkeypatch.setattr(fleet_machines, "other_machines", lambda: [
        {"machine_pub": MACHINE, "label": "Home"}, {"machine_pub": OTHER, "label": "Laptop"}])
    asked = []

    async def call_json(target, method, path, *, timeout):
        asked.append((target, method, path))
        if target[1] == OTHER:
            return None, None, {"ok": False, "refusal": "unreachable"}
        return 200, {"genesis_id": "g", "requests": [{"claim_key": KEY}]}, {"ok": True}

    monkeypatch.setattr(remote_api, "call_json", call_json)
    with TestClient(Starlette(routes=org_membership_routes.ROUTES)) as client:
        body = client.get("/api/orgs/boatlore/join-requests/elsewhere").json()
    assert body["machines"] == [
        {"machine_pub": MACHINE, "label": "Home", "reachable": True, "genesis_id": "g",
         "requests": [{"claim_key": KEY}]},
        {"machine_pub": OTHER, "label": "Laptop", "reachable": False, "genesis_id": None,
         "requests": []}]
    assert set(asked) == {(("fleet", m), "GET", "/api/orgs/boatlore/join-requests")
                          for m in (MACHINE, OTHER)}


# ── approving there: only the same person, only their own computers ───


def _app():
    return Starlette(routes=[*org_membership_routes.ROUTES, *(
        r for r in network_routes.ROUTES if isinstance(r, Route)
        and r.path in ("/api/network/ledger/admission",
                       "/api/network/ledger/claim/{claim_key}/approval",
                       "/api/network/membership-checkpoint"))],
        middleware=[Middleware(Principal), Middleware(remote_api.RemoteTargetGuard)])


@pytest.fixture
def sent(monkeypatch):
    out = []

    async def fleet_request(machine, op, body=None, *, timeout=15.0, request_body=None):
        out.append((machine, body["path"]))
        return REPLY, _Pieces(b'{"there": true}')

    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    monkeypatch.setattr(scc, "request_streamed", fleet_request)
    monkeypatch.setattr(remote_api, "target_of", lambda request: (remote_api.FLEET, MACHINE))
    yield out
    Principal.principal = None


def _post(path, principal, origin="http://testserver"):
    Principal.principal = principal
    with TestClient(_app()) as client:
        return client.post(path, json={}, headers={
            "X-Autonomy-Machine": MACHINE, "Origin": origin, "Sec-Fetch-Site":
            "same-origin" if origin == "http://testserver" else "cross-site"})


@pytest.mark.parametrize("path", APPROVALS)
def test_the_signed_in_person_approves_on_their_other_computer(sent, path):
    assert _post(path, OPERATOR).status_code == 200
    assert sent == [(MACHINE, path)]


@pytest.mark.parametrize("path", APPROVALS)
def test_nobody_else_sends_an_approval_there(sent, path):
    assert _post(path, _org("alpha")).status_code == 403      # a session
    assert _post(path, None).status_code == 401               # not signed in
    assert _post(path, OPERATOR, origin="https://elsewhere.example").status_code == 403
    assert sent == []


@pytest.mark.parametrize("method, path", [
    *(("POST", p) for p in APPROVALS), ("GET", "/api/orgs/alpha/join-requests")])
def test_another_members_computer_is_refused(method, path):
    member = remote_api.RemoteCaller("org", machine_pub=OTHER, persona="c1" * 32, org="alpha")

    async def run():
        reply = await remote_api.dispatch(
            _app(), {"method": method, "path": path, "query": "", "headers": {}}, member, None)
        return reply if isinstance(reply, dict) else json.loads([m async for m in reply][0])

    assert asyncio.run(run())["refusal"] == remote_api.SCOPE_REFUSED
