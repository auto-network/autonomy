"""org_role_define as a Central approval (tools/dashboard/org_role_define_central.py,
auto-1gcbp): a session asks the operator to define a role, or a new version
of one; the operator's dialog signs it with the organization root
(ceremony/org-role.js defineRole); the session's held GET answers with the
role read back from the ledger.

Against the real ApprovalService (in-memory store), the real bridge and the
real approvals HTTP routes, over a real founded organization ledger. The
dialog's one write -- the root-signed role.define event -- is made here as
the browser makes it.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from tools.dashboard import api_auth, approvals_routes, attention_routes
from tools.dashboard import org_role_define_central as central
from tools.dashboard.approval_http_bridge import ApprovalHttpBridge, ApprovalHttpRegistry
from tools.dashboard.approval_kind_registry import build_production_registry
from tools.dashboard.approval_service import (
    ApprovalService,
    HumanApprovalActor,
    InMemoryApprovalStore,
)
from tools.graph.db import GraphDB
from tools.network.idkit import KeyPair
from tools.network.ledger import HLC, LedgerStore, make_event, org_ledger_db_path
from tools.network.ledger.found import found_org_ledger

DECIDER = "a" * 64
ORG = "ember"
ORG_UUID = "019c0000-0000-7000-8000-000000000b10"
OTHER = "anchore"
OTHER_UUID = "019c0000-0000-7000-8000-000000000b11"
SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="auto-1")
ORG_SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-2", org=ORG)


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
    GraphDB.create_org_db(OTHER, root=orgs, org_id=OTHER_UUID).close()
    root_key = KeyPair.generate()
    clock = SimpleNamespace(ts=int(time.time() * 1000) - 120_000)

    def define(name, scopes, version, requires="admin-ack", threshold=None):
        """The root-signed role.define the dialog's defineRole posts."""
        payload = {"type": "role.define", "name": name, "scope_set": sorted(scopes),
                   "claim_requires": requires, "version": version}
        if threshold is not None:
            payload["approver_threshold"] = {"kind": "static", "count": threshold}
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            clock.ts = max(clock.ts, int(time.time() * 1000)) + 1
            return store.append(make_event(root_key, payload, sorted(store.heads()), HLC(clock.ts)))

    with LedgerStore(org_ledger_db_path(ORG)) as store:
        found_org_ledger(store, org_id=ORG_UUID, org_root=root_key,
                         personal_root_seed=bytes(range(32)), now=clock.ts)
        genesis_id = store.ledger.genesis_id
    with LedgerStore(org_ledger_db_path(OTHER)) as store:
        found_org_ledger(store, org_id=OTHER_UUID, org_root=KeyPair.generate(),
                         personal_root_seed=bytes(range(32, 64)), now=clock.ts)
    define("reviewer", ["link:publish", "link:revoke"], 1)

    registry = build_production_registry(runtimes={central.KIND: central.build_approval_runtime()})
    approvals = ApprovalService(
        registry=registry, store=InMemoryApprovalStore(),
        personal_root_resolver=lambda: DECIDER,
        session_label_resolver=lambda s: f"{s} · Role repair")
    desk = central.OrgRoleDefineDesk(approvals=approvals)
    bridge = ApprovalHttpBridge(approvals=approvals, registry=ApprovalHttpRegistry(
        approvals=registry, adapters={central.KIND: central.build_http_adapter(desk)}))
    principal = SimpleNamespace(value=SESSION)

    async def stamp(request, call_next):
        request.state.api_principal = principal.value
        return await call_next(request)

    app = Starlette(routes=approvals_routes.ROUTES)
    app.add_middleware(BaseHTTPMiddleware, dispatch=stamp)
    monkeypatch.setattr(approvals_routes, "_approval_http_bridge", lambda: bridge)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, approvals=approvals, desk=desk, define=define,
                              principal=principal, genesis_id=genesis_id)
    GraphDB.close_all_pooled()


def _queue(env, **request):
    body = {"org_slug": ORG, "name": "auditor", "scope_set": ["link:read"], **request}
    body = {k: v for k, v in body.items() if v is not None}
    return env.client.post("/api/approvals", json={"kind": "org_role_define", "request": body})


def _result(env, approval_id):
    response = env.client.get(f"/api/approvals/{approval_id}?wait=0")
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _decide(env, approval_id, outcome="granted"):
    env.approvals.decide(approval_id, HumanApprovalActor._verified(DECIDER),
                         outcome=outcome, decision={})


def _status(env, approval_id):
    return env.approvals.status(approval_id)


def test_the_grant_answers_with_the_role_once_it_is_on_the_ledger(env):
    """Nothing on the Grant alone; once the dialog's root-signed definition
    folds, the wait answers with the role. A scope set larger than asked
    (the member baseline defineRole adds) still matches."""
    queued = _queue(env)
    assert queued.status_code == 200, queued.text
    approval = queued.json()["id"]
    frozen = _status(env, approval).request.payload["request"]
    assert (frozen["version"], frozen["claim_requires"], frozen["approver_threshold"]) == (
        1, "admin-ack", 1)
    _decide(env, approval)
    assert _result(env, approval) is None
    baseline = central.member_baseline(env.genesis_id)
    event_id = env.define("auditor", ["link:read", *baseline], 1, threshold=1)
    result = _result(env, approval)
    assert result["approved"] is True and result["execution"]["ok"] is True
    execution = result["execution"]
    assert (execution["org"], execution["name"], execution["version"], execution["event_id"]) == (
        ORG, "auditor", 1, event_id)
    assert set(execution["scope_set"]) == {"link:read", *baseline}


def test_a_decline_defines_nothing_and_says_so(env):
    approval = _queue(env).json()["id"]
    _decide(env, approval, "declined")
    assert _result(env, approval) == {"approved": False, "outcome": "declined"}
    assert env.desk.operator_result(_status(env, approval)) is None


def test_a_new_version_freezes_the_next_version_and_what_it_removes(env):
    """A new version is signed at current + 1; the review names what holders
    lose, in the catalog's words, and never the member baseline."""
    queued = _queue(env, name="reviewer", scope_set=["link:publish"], new_version=True)
    assert queued.status_code == 200, queued.text
    payload = _status(env, queued.json()["id"]).request.payload
    assert (payload["request"]["version"], payload["request"]["base_version"]) == (2, 1)
    removes = payload["safe_review"]["removes"]
    assert [r["scope"] for r in removes] == ["link:revoke"]
    assert removes[0]["label"] == "Revoke share links"


def test_the_member_baseline_is_shown_and_never_listed_as_removed(env):
    """Coordinator, 2026-11-24: the baseline is the two storage scopes of the
    organization's content domain (storage_delegate_scopes over
    organization_content_domain_id). The review's 'can' list carries them;
    a current version holding them is not told they are removed."""
    baseline = central.member_baseline(env.genesis_id)
    assert len(baseline) == 2
    env.define("reviewer", ["link:publish", *baseline], 2)
    queued = _queue(env, name="reviewer", scope_set=["link:read"], new_version=True)
    assert queued.status_code == 200, queued.text
    review = _status(env, queued.json()["id"]).request.payload["safe_review"]
    assert [r["scope"] for r in review["removes"]] == ["link:publish"]
    assert {s["scope"] for s in review["scopes"]} == {"link:read", *baseline}
    assert review["scope_set"] == ["link:read"]          # what the dialog signs


@pytest.mark.parametrize("change, reason", [
    ({"org_slug": "nowhere"}, "no founded authority ledger"),
    ({"name": ""}, "name must be a role name"),
    ({"name": "Auditor"}, "name must be a role name"),
    ({"name": "a" * 65}, "name must be a role name"),
    ({"scope_set": ["org:read"]}, "the scope catalog does not know org:read"),
    ({"scope_set": ["host:serve"]}, "the scope catalog does not know host:serve"),
    ({"scope_set": "link:read"}, "scope_set must be a list"),
    ({"claim_requires": "anyone"}, "claim_requires must be one of"),
    ({"claim_requires": "self", "approver_threshold": 2}, "applies only to admin-ack"),
    ({"approver_threshold": 0}, "from 1 to 16"),
    ({"approver_threshold": 17}, "from 1 to 16"),
    ({"approver_threshold": True}, "from 1 to 16"),
    ({"new_version": True}, "defines no role 'auditor'"),
    ({"name": "reviewer"}, "already defines 'reviewer'"),
    ({"surprise": 1}, "org_role_define carries"),
])
def test_a_request_the_role_editor_would_not_accept_never_reaches_central(env, change, reason):
    """Refused at the planner, with a reason the command prints; nothing is
    queued. The valid request is queued."""
    before = len(env.approvals.list_statuses())
    refused = _queue(env, **change)
    assert refused.status_code != 200 and reason in refused.text, refused.text
    assert len(env.approvals.list_statuses()) == before
    assert _queue(env).status_code == 200
    assert len(env.approvals.list_statuses()) == before + 1


def test_storage_scopes_are_never_the_requesters_to_name(env):
    """Merge review of e506dbd3e: the catalog describes every
    storage:state:advance:<domain> / storage:capability:grant:<domain> as
    known, so a request could carry another domain's storage scopes and the
    card would show them as organization writes. A request naming a foreign
    domain's storage scope is refused, and so is one naming the
    organization's own baseline: defineRole adds that itself."""
    from tools.network.storagekit.delegate import storage_delegate_scopes

    before = len(env.approvals.list_statuses())
    for scopes in (storage_delegate_scopes("f" * 64)[:1],
                   storage_delegate_scopes("f" * 64)[1:],
                   central.member_baseline(env.genesis_id),
                   ["link:read", central.member_baseline(env.genesis_id)[0]]):
        refused = _queue(env, scope_set=scopes)
        assert refused.status_code != 200 and "does not name storage scopes" in refused.text, (
            scopes, refused.text)
    assert len(env.approvals.list_statuses()) == before


def test_an_organization_session_defines_only_in_its_own_organization(env):
    env.principal.value = ORG_SESSION
    refused = _queue(env, org_slug=OTHER)
    assert refused.status_code != 200 and "its own organization" in refused.text, refused.text
    assert _queue(env).status_code == 200
    assert _queue(env, org_slug=None).status_code == 200


def test_an_undecided_request_whose_version_was_signed_reads_defined(env):
    """Its ceremony ran but the Grant was not recorded: the dialog must not
    sign again, and Approve only records it."""
    approval = _queue(env).json()["id"]
    assert env.desk.operator_result(_status(env, approval)) is None
    env.define("auditor", ["link:read"], 1, threshold=1)
    assert env.desk.operator_result(_status(env, approval)) == {"state": "defined"}


def test_a_version_signed_elsewhere_with_another_definition_supersedes_the_request(env):
    approval = _queue(env).json()["id"]
    env.define("auditor", ["link:publish"], 1, threshold=1)
    assert env.desk.operator_result(_status(env, approval)) == {"state": "superseded"}
    _decide(env, approval)
    result = _result(env, approval)
    assert result["approved"] is True and result["execution"]["ok"] is False
    assert "different definition" in result["execution"]["error"]


def test_a_granted_request_needs_attention_until_its_role_is_defined(env, monkeypatch):
    """Through the real attention feed: granted with nothing on the ledger
    is still in front of the operator; resolved once the role folds."""
    from tools.dashboard.approval_service import HumanApprovalActor as Actor

    approval = _queue(env).json()["id"]
    _decide(env, approval)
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
        with TestClient(Starlette(routes=attention_routes.routes),
                        base_url="https://dashboard.test") as feed:
            def item():
                items = feed.get("/api/attention/items").json()["items"]
                return next(i for i in items if i["attention_id"] == approval)

            first = item()
            assert first["attention_state"] == "needs_attention"
            assert first["title"] == "Define a role"
            assert first["open"]["renderer_id"] == central.RENDERER_ID
            env.define("auditor", ["link:read"], 1, threshold=1)
            assert item()["attention_state"] == "resolved"
    finally:
        attention_routes.configure_runtime(previous)


def test_lost_scopes_follows_pattern_coverage():
    assert central.lost_scopes(["invite:member", "link:read"], ["invite:*"]) == ["link:read"]
    assert central.lost_scopes(["link:read"], ["*"]) == []
    assert central.lost_scopes(["a:b", "c:d"], [], baseline=["c:d"]) == ["a:b"]


def test_production_composition_claims_the_kind():
    runtime = attention_routes.approval_runtime()
    assert runtime.approval_http.migrated_kind(central.KIND)
    assert central.KIND in runtime.inbox_texts
    assert central.KIND in runtime.operator_result_projectors
    assert central.KIND in attention_routes._AWAITING_UNTIL_DONE
