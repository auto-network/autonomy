"""org_invite as a Central approval (tools/dashboard/org_invite_central.py,
auto-yhsbs.10): a session asks the operator to invite a host by its persona
key; the operator's dialog mints the key-bound invitation and publishes its
join link; the session's held GET answers with the invite event id and the
code ``hostsvc join --invitation`` takes.

Against the real ApprovalService (in-memory store), the real bridge and the
real approvals HTTP routes, over a real founded organization ledger and its
real link-grant rows. The browser ceremony's two writes -- the signed invite
event and the published org:join grant row -- are made here as the browser
and the link executor make them.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from tools.dashboard import api_auth, approvals_routes, attention_routes
from tools.dashboard import org_invite_central as central
from tools.dashboard.approval_http_bridge import ApprovalHttpBridge, ApprovalHttpRegistry
from tools.dashboard.approval_kind_registry import build_production_registry
from tools.dashboard.approval_service import (
    ApprovalService,
    HumanApprovalActor,
    InMemoryApprovalStore,
)
from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.network_identity import (
    NETWORK_BINDING_REVISION,
    NETWORK_BINDING_SET_ID,
    NETWORK_LINK_GRANT_REVISION,
    NETWORK_LINK_GRANT_SET_ID,
)
from tools.network.idkit import KeyPair
from tools.network.invitation import decode_invitation
from tools.network.ledger import HLC, LedgerStore, make_event, org_ledger_db_path
from tools.network.ledger.found import found_org_ledger

DECIDER = "a" * 64
ORG = "ember"
ORG_UUID = "019c0000-0000-7000-8000-000000000a10"
#: A second organization on this node, founded with no host role.
BARE = "anchore"
BARE_UUID = "019c0000-0000-7000-8000-000000000a11"
#: The org_uuid of each organization's auto.network binding: what the relay
#: connector signs the link handshake with. Not the genesis uuid (A4.10).
ORG_REGISTRY_UUID = "2d4b90cb-0000-4000-8000-000000000a10"
BARE_REGISTRY_UUID = "00000000-0000-4000-8000-000000000a11"
#: A third organization, founded here but never registered on auto.network.
LOOSE = "loose"
LOOSE_UUID = "019c0000-0000-7000-8000-000000000a12"
HOST = KeyPair.generate()
HOST_PUB = HOST.public_hex
SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="auto-1")
#: An agent session scoped to ORG.
ORG_SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-2", org=ORG)
GRANT = "c0ffee00" * 4
CHANNEL_PUB = "9a" * 32


@pytest.fixture
def env(tmp_path, monkeypatch):
    GraphDB.close_all_pooled()
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    GraphDB.create_org_db(ORG, root=orgs, org_id=ORG_UUID).close()
    GraphDB.create_org_db(BARE, root=orgs, org_id=BARE_UUID).close()
    GraphDB.create_org_db(LOOSE, root=orgs, org_id=LOOSE_UUID).close()
    root_key = KeyPair.generate()
    clock = SimpleNamespace(ts=int(time.time() * 1000) - 120_000)

    def emit(store, payload):
        clock.ts += 1_000
        return store.append(make_event(root_key, payload, sorted(store.heads()), HLC(clock.ts)))

    with LedgerStore(org_ledger_db_path(ORG)) as store:
        found_org_ledger(store, org_id=ORG_UUID, org_root=root_key,
                         personal_root_seed=bytes(range(32)), now=clock.ts)
        emit(store, {"type": "role.define", "name": "host", "scope_set": ["host:serve"],
                     "claim_requires": "self", "version": 1})
    with LedgerStore(org_ledger_db_path(BARE)) as store:
        found_org_ledger(store, org_id=BARE_UUID, org_root=KeyPair.generate(),
                         personal_root_seed=bytes(range(32, 64)), now=clock.ts)
    with LedgerStore(org_ledger_db_path(LOOSE)) as store:
        found_org_ledger(store, org_id=LOOSE_UUID, org_root=KeyPair.generate(),
                         personal_root_seed=bytes(range(64, 96)), now=clock.ts)
    for slug, registry_uuid in ((ORG, ORG_REGISTRY_UUID), (BARE, BARE_REGISTRY_UUID)):
        settings_ops.add_setting(NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION, "auto.network", {
            "org_uuid": registry_uuid, "root_pub": root_key.public_hex,
            "registry_url": "https://auto.network", "recovery_policy": {"mode": "none"},
            "binding_expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                time.gmtime(time.time() + 86_400)),
        }, org=slug)

    registry = build_production_registry(runtimes={central.KIND: central.build_approval_runtime()})
    approvals = ApprovalService(
        registry=registry, store=InMemoryApprovalStore(),
        personal_root_resolver=lambda: DECIDER,
        session_label_resolver=lambda s: f"{s} · Host setup")
    desk = central.OrgInviteDesk(approvals=approvals)
    bridge = ApprovalHttpBridge(approvals=approvals, registry=ApprovalHttpRegistry(
        approvals=registry, adapters={central.KIND: central.build_http_adapter(desk)}))

    principal = SimpleNamespace(value=SESSION)

    async def stamp(request, call_next):
        request.state.api_principal = principal.value
        return await call_next(request)

    app = Starlette(routes=approvals_routes.ROUTES)
    app.add_middleware(BaseHTTPMiddleware, dispatch=stamp)
    monkeypatch.setattr(approvals_routes, "_approval_http_bridge", lambda: bridge)

    def invite(invitee=HOST_PUB, role="host", at=None, binding=None):
        """The signed key-bound invite the dialog's mintOrgInvite appends,
        stamped at *at* (ms; now when omitted). *binding* replaces the
        invite_pub binding (a bearer's token_hash, or nothing)."""
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            clock.ts = at if at is not None else max(clock.ts, int(time.time() * 1000)) + 1
            return store.append(make_event(root_key, {
                "type": "invite", "granted_role": role,
                "expiry": int(time.time() * 1000) + 7 * 86_400_000,
                "sponsor": root_key.public_hex,
                **({"invite_pub": invitee} if binding is None else binding),
            }, sorted(store.heads()), HLC(clock.ts)))

    def publish(invite_ref, grant=GRANT):
        """The org:join grant row the link executor writes on publish."""
        settings_ops.add_setting(NETWORK_LINK_GRANT_SET_ID, NETWORK_LINK_GRANT_REVISION, grant, {
            "token": grant, "url": f"https://relay.auto.network/l/{grant}",
            "target_uuid": ORG_UUID, "target_type": "org:join", "invite_ref": invite_ref,
            "channel_pub": CHANNEL_PUB, "meta": {"label": "SJC-3"},
            "subject": {"kind": "operator", "id": "op-1"},
            "issued_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }, org=ORG)

    def join(invite_ref):
        """The host's own claim of *invite_ref*, signed by its persona key."""
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            clock.ts = max(clock.ts, int(time.time() * 1000)) + 1
            return store.append(make_event(HOST, {
                "type": "member.claim", "invite_ref": invite_ref, "persona_pub": HOST_PUB,
                "profile": {}, "approvals": []}, sorted(store.heads()), HLC(clock.ts)))

    with TestClient(app) as client:
        yield SimpleNamespace(client=client, approvals=approvals, invite=invite, publish=publish,
                              principal=principal, join=join, desk=desk)
    GraphDB.close_all_pooled()


def _queue(env, **request):
    body = {"org_slug": ORG, "label": "SJC-3", "invitee_pub": HOST_PUB, **request}
    body = {k: v for k, v in body.items() if v is not None}
    return env.client.post("/api/approvals", json={"kind": "org_invite", "request": body})


def _result(env, approval_id):
    response = env.client.get(f"/api/approvals/{approval_id}?wait=0")
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _grant(env, approval_id):
    env.approvals.decide(approval_id, HumanApprovalActor._verified(DECIDER),
                         outcome="granted", decision={})


def test_the_grant_answers_with_the_invitation_once_minted_and_published(env):
    """The session's wait: nothing on the Grant alone, nothing while the
    invitation has no published link, then the invite id and the key-bound
    code hostsvc join takes. The code names the organization by its
    auto.network binding's org_uuid, which the relay signs the handshake
    with, never by the genesis uuid (A4.10: hostsvc join failed SERVER_HELLO)."""
    queued = _queue(env)
    assert queued.status_code == 200, queued.text
    approval = queued.json()["id"]
    _grant(env, approval)
    assert _result(env, approval) is None
    invite_id = env.invite()
    assert _result(env, approval) is None              # minted, link not published
    env.publish(invite_id)
    result = _result(env, approval)
    assert result["approved"] is True and result["execution"]["invite_id"] == invite_id
    code = decode_invitation(result["execution"]["invitation"])
    assert (code.key_bound, code.org, code.invite_ref, code.channel_token, code.channel_pub) == (
        True, ORG_REGISTRY_UUID, invite_id, GRANT, CHANNEL_PUB)
    assert code.org != ORG_UUID


def test_an_invitation_minted_before_the_request_is_never_its_answer(env):
    """An earlier invitation to the same host is not this approval's: a
    Grant must wait for the invitation its own dialog mints."""
    earlier = env.invite(at=int(time.time() * 1000) - 60_000)
    env.publish(earlier, grant="0a1d" * 8)
    approval = _queue(env).json()["id"]
    _grant(env, approval)
    assert _result(env, approval) is None


@pytest.mark.parametrize("change, reason", [
    ({"invitee_pub": "ab" * 31}, "invitee_pub"),
    ({"org_slug": "nowhere"}, "no founded authority ledger"),
    ({"org_slug": LOOSE}, "not registered on auto.network"),
])
def test_only_a_persona_key_in_a_founded_organization_is_queued(env, change, reason):
    """The invitation is bound to the key the request names, in an
    organization this machine holds the ledger of and that is registered on
    auto.network (its join link and code need the binding); the valid
    request is queued."""
    queued = _queue(env)
    assert queued.status_code == 200, queued.text
    refused = _queue(env, **change)
    assert refused.status_code != 200 and reason in refused.text, refused.text


def test_production_composition_claims_the_kind():
    runtime = attention_routes.approval_runtime()
    assert runtime.approval_http.migrated_kind(central.KIND)
    assert central.KIND in runtime.inbox_texts
    assert central.KIND in runtime.operator_result_projectors


def test_a_join_link_is_published_for_a_bearer_or_a_key_bound_invitation_never_an_unbound_one(env):
    """The publish check (link_approvals._org_join_request) was relaxed from
    bearer-only so the dialog can publish a host's key-bound invitation. A
    bearer invitation and a key-bound one are accepted; an invitation bound
    to neither is refused -- by the ledger's own schema, before it can exist
    to be published."""
    import hashlib

    from tools.dashboard import link_approvals
    from tools.network.ledger.errors import SchemaError

    def publish_check(invite_id):
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            expiry = store.get(invite_id).payload["expiry"]
        return link_approvals._org_join_request({
            "org": ORG, "target_uuid": ORG_UUID, "target_type": "org:join",
            "invite_ref": invite_id, "expires_at": expiry, "meta": {"label": "SJC-3"}})

    assert publish_check(env.invite())["org_uuid"] == ORG_UUID                      # key-bound
    assert publish_check(env.invite(binding={
        "token_hash": hashlib.sha256(b"bearer").hexdigest()}))["org_uuid"] == ORG_UUID  # bearer
    with pytest.raises(SchemaError):
        env.invite(binding={})                                                      # neither


def test_an_organization_session_invites_only_into_its_own_organization(env):
    """approval_org.settle_org: a session scoped to one organization cannot
    ask for a host in another; in its own (named or omitted) it can."""
    env.principal.value = ORG_SESSION
    refused = _queue(env, org_slug=BARE)
    assert refused.status_code != 200 and "its own organization" in refused.text, refused.text
    assert _queue(env).status_code == 200
    assert _queue(env, org_slug=None).status_code == 200


def test_an_organization_without_the_host_role_has_it_defined_by_the_approval(env):
    """The approval defines the host role first where the organization has
    none: the request freezes that, and only there."""
    def frozen(slug):
        queued = _queue(env, org_slug=slug)
        assert queued.status_code == 200, queued.text
        status = env.approvals.status(queued.json()["id"])
        return status.request.payload["request"]["define_host_role"]

    assert (frozen(BARE), frozen(ORG)) == (True, False)


def test_a_request_filed_before_the_binding_uuid_was_frozen_reads_it_from_the_binding(env):
    """A request queued before A4.10 froze no registry_org_uuid. Its code
    still names the organization by its binding's org_uuid, read now, and
    never falls back to the genesis uuid."""
    approval = _queue(env).json()["id"]
    request = env.approvals.store._requests[approval].payload["request"]
    assert request.pop("registry_org_uuid") == ORG_REGISTRY_UUID     # frozen by this version
    _grant(env, approval)
    env.publish(env.invite())
    code = decode_invitation(_result(env, approval)["execution"]["invitation"])
    assert code.org == ORG_REGISTRY_UUID


def test_a_key_that_is_already_a_member_is_not_invited_again(env):
    """auto-f7brg: a second invitation to a host that had already joined
    folded live, and Membership listed it as open. A request for a key that
    is a member is refused; a new host's key is queued."""
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        member = next(iter(store.fold(now=int(time.time() * 1000)).members))
    refused = _queue(env, invitee_pub=member)
    assert refused.status_code != 200 and "already a member" in refused.text, refused.text
    assert _queue(env).status_code == 200


def test_the_answer_stays_the_invitation_the_host_joined_through(env):
    """auto-f7brg, live: both SJC-3 approvals' results moved to a second
    invitation minted after SJC-3 had joined. The read-back took only live
    invitations, newest first: the claimed one dropped out and the stray one
    took its place. The answer is the approval's own invitation, and it stays
    that one after the host joins and after any later mint for the same key."""
    approval = _queue(env).json()["id"]
    _grant(env, approval)
    first = env.invite()
    env.publish(first)
    env.join(first)
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        assert HOST_PUB in store.fold(now=int(time.time() * 1000)).members
    assert _result(env, approval)["execution"]["invite_id"] == first
    env.publish(env.invite(), grant="5e" * 16)                 # a stray second mint
    assert _result(env, approval)["execution"]["invite_id"] == first


def test_an_undecided_approval_whose_host_has_joined_reads_joined(env):
    """auto-f7brg: an approval left undecided pops again after its host
    joined through another one. Its operator result says the host has
    joined, so the dialog mints nothing. An undecided one whose host has
    not joined reads nothing."""
    waiting, reopened = _queue(env).json()["id"], _queue(env).json()["id"]
    assert env.desk.operator_result(env.approvals.status(reopened)) is None
    _grant(env, waiting)
    invite_id = env.invite()
    env.publish(invite_id)
    env.join(invite_id)
    assert env.desk.operator_result(env.approvals.status(reopened)) == {"state": "joined"}


def test_a_granted_invitation_the_host_joined_through_leaves_needs_me(env, monkeypatch):
    """auto-i92ax, live 2026-11-20 (Home's records, read 17:45Z): SJC-4's two
    approvals were resolved granted and their invitations published, and
    SJC-4 joined with them. Yet Central's feed kept both under Needs me, and
    the dialog offered Approve, which mints again. The resolution was not
    lost: the desk's read-back took only live invitations, so once the host's
    claim folded the invitation 'claimed' the operator result read 'awaiting'
    again. Through the real attention feed: a granted approval whose
    invitation is not yet published needs attention, and it is resolved once
    published, and stays resolved after the host joins."""
    from starlette.applications import Starlette as App

    from tools.dashboard.approval_service import HumanApprovalActor as Actor

    approval = _queue(env).json()["id"]            # as the session, before the operator stubs
    _grant(env, approval)
    feed_runtime = attention_routes.AttentionRouteRuntime(
        approvals=env.approvals, hub=attention_routes.PrivateAttentionHub(),
        inbox_texts={central.KIND: central.inbox_text},
        operator_result_projectors={central.KIND: env.desk.operator_result})
    previous = attention_routes.configure_runtime(feed_runtime)
    monkeypatch.setattr(api_auth, "principal_from_request", lambda _r: api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.OPERATOR_COOKIE, "cookie-1"))
    monkeypatch.setattr(attention_routes.unlock_routes, "gate_enforced", lambda: True)
    monkeypatch.setattr(attention_routes, "resolve_human_approval_actor",
                        lambda _r: Actor._verified(DECIDER))
    try:
        with TestClient(App(routes=attention_routes.routes), base_url="https://dashboard.test") as feed:
            def state(approval_id):
                items = feed.get("/api/attention/items").json()["items"]
                return next(i["attention_state"] for i in items if i["attention_id"] == approval_id)

            invite_id = env.invite()
            assert state(approval) == "needs_attention"            # granted, not yet published
            env.publish(invite_id)
            assert state(approval) == "resolved"
            env.join(invite_id)                                      # the host joins with it
            assert state(approval) == "resolved"
            assert env.desk.operator_result(env.approvals.status(approval)) == {"state": "published"}
    finally:
        attention_routes.configure_runtime(previous)


def test_a_host_invitation_is_minted_to_last_a_year(env):
    """auto-d5rtw: host invitations were minted for 7 days, and their join
    link (pinned to the invitation's expiry) with them. So after a week a
    host restarting after a membership change could no longer catch up over
    it and needed a new approval. The request freezes a 365-day life and
    the review carries it to the dialog's mint."""
    queued = _queue(env)
    assert queued.status_code == 200, queued.text
    status = env.approvals.status(queued.json()["id"])
    assert status.request.payload["request"]["expiry_days"] == 365
    assert status.request.payload["safe_review"]["expiry_days"] == 365
