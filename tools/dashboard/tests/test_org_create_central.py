"""org_create as a Central approval (tools/dashboard/org_create_central.py).

`graph org create` queues it; the operator's dialog records the Grant and runs
the one creation path (founding.js createOrganization); the requester's held
GET reports the organization once it is on the requester's machine under the
id the request froze. Against the real ApprovalService (in-memory store), the
real bridge and the real approvals HTTP routes, over real per-org stores:

- queueing creates nothing and freezes slug, type, identity and a new org id;
- the planner refuses what creation would refuse, with the reason;
- decline and cancel create nothing; a Grant alone reports nothing;
- an organization founded under the frozen id is reported in the CLI's shape;
  another organization under the same name never is.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from tools.dashboard import api_auth, approvals_routes, attention_routes
from tools.dashboard import org_create_central as central
from tools.dashboard.approval_http_bridge import ApprovalHttpBridge, ApprovalHttpRegistry
from tools.dashboard.approval_kind_registry import build_production_registry
from tools.dashboard.approval_service import (
    ApprovalService,
    ApprovalServiceError,
    HumanApprovalActor,
    InMemoryApprovalStore,
)
from tools.graph import org_ops
from tools.network.idkit import KeyPair
from tools.network.ledger.tests.conftest import NO_RECIPIENT

DECIDER = "a" * 64
HERE = "h" * 43
OTHER = "o" * 43
SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="auto-1")
ANOTHER_SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="auto-2")


@pytest.fixture
def env(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    root = SimpleNamespace(enrolled=True)

    def root_resolver():
        if not root.enrolled:
            raise ApprovalServiceError("not_configured")
        return DECIDER

    registry = build_production_registry(runtimes={
        central.KIND: central.build_approval_runtime(root_resolver=root_resolver,
                                                     destination_resolver=lambda: HERE)})
    approvals = ApprovalService(
        registry=registry, store=InMemoryApprovalStore(),
        personal_root_resolver=lambda: DECIDER,
        session_label_resolver=lambda s: f"{s} · Ember setup")
    desk = central.OrgCreateDesk(approvals=approvals, destination_resolver=lambda: HERE)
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
        yield SimpleNamespace(client=client, approvals=approvals, desk=desk, root=root,
                              principal=principal, orgs=tmp_path / "orgs")
    GraphDB.close_all_pooled()


def _queue(env, **request):
    response = env.client.post("/api/approvals", json={"kind": "org_create",
                                                       "request": {"slug": "ember", **request}})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def _result(env, approval_id):
    response = env.client.get(f"/api/approvals/{approval_id}?wait=0")
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _decide(env, approval_id, outcome):
    return env.approvals.decide(approval_id, HumanApprovalActor._verified(DECIDER),
                                outcome=outcome, decision={})


def _found(slug, org_id):
    """An organization founded the way the one creation path leaves it on a
    machine: its store under *org_id* and the four founding events (signed
    here as the browser signs them; equivalence: test_ceremony_founding)."""
    from tools.network.ledger import LedgerStore, org_ledger_db_path
    from tools.network.ledger.found import found_org_ledger
    from tools.network.storagekit.credentials import derive_kem_seed

    ref = org_ops.create_org_shell(slug, org_id=org_id)
    personal = bytes.fromhex(KeyPair.generate().private_hex)
    org_root = KeyPair.generate()
    with LedgerStore(org_ledger_db_path(slug)) as store:
        founded = found_org_ledger(store, org_id=ref.id, org_root=org_root,
                                   personal_root_seed=personal, now=int(time.time() * 1000),
                                   org_persona_recipient=NO_RECIPIENT, kem_seed=derive_kem_seed(personal))
    return org_root.public_hex, founded


def test_queue_creates_nothing_and_freezes_the_request(env):
    identity = {"name": "Ember", "color": "#2D7DD2"}
    approval_id = _queue(env, identity=identity)
    assert org_ops.get_org("ember") is None
    assert not (env.orgs / "ember.db").exists()
    status = env.approvals.status(approval_id)
    request = status.request.payload["request"]
    assert set(request) == {"slug", "type", "org_id", "identity"}
    assert request["slug"] == "ember" and request["type"] == "shared"
    assert request["identity"] == identity
    review = status.request.payload["safe_review"]
    assert review["name"] == "Ember" and review["org_id"] == request["org_id"]
    assert review["identity"] == identity  # the dialog hands it to createOrganization
    assert status.request.payload["subject_ref"] == f"org-create:{request['org_id']}"
    assert _result(env, approval_id) is None
    title, summary = central.inbox_text(status)
    assert title == "Create an organization" and "Ember (ember)" in summary


def test_each_request_freezes_its_own_org_id(env):
    first = env.approvals.status(_queue(env)).request.payload["request"]["org_id"]
    second = env.approvals.status(_queue(env)).request.payload["request"]["org_id"]
    assert first != second


@pytest.mark.parametrize("request_body, reason", [
    ({"slug": "personal"}, "reserved"),
    ({"slug": "Bad/Slug"}, ""),
    ({"slug": "ember", "type": "followed"}, "type must be shared"),
    ({"slug": "ember", "type": "personal"}, "type must be shared"),
    ({"slug": "ember", "identity": "Ember"}, "identity"),
    ({"slug": "ember", "identity": {"name": "K", "favicon": "x" * 7000}}, "exceeds"),
    ({"slug": "ember", "password": "hunter2"}, "carries slug"),
    ({}, ""),  # the bridge refuses an empty request before any planner runs
])
def test_planner_refuses_with_the_reason(env, request_body, reason):
    response = env.client.post("/api/approvals", json={"kind": "org_create",
                                                       "request": request_body})
    assert response.status_code == 400, response.text
    assert reason.lower() in json.dumps(response.json()).lower()
    assert env.approvals.list_statuses() == []


def test_existing_organization_is_refused_never_overwritten(env):
    org_ops.create_org("ember")
    before = org_ops.get_org("ember").id
    response = env.client.post("/api/approvals", json={"kind": "org_create",
                                                       "request": {"slug": "ember"}})
    assert response.status_code == 400
    assert "already exists" in response.json().get("detail", "")
    assert org_ops.get_org("ember").id == before


def test_no_personal_identity_is_refused(env):
    env.root.enrolled = False
    response = env.client.post("/api/approvals", json={"kind": "org_create",
                                                       "request": {"slug": "ember"}})
    assert response.status_code == 400
    assert "personal identity" in response.json().get("detail", "")


def test_decline_creates_nothing(env):
    approval_id = _queue(env)
    _decide(env, approval_id, "declined")
    assert _result(env, approval_id) == {"approved": False, "outcome": "declined"}
    assert org_ops.get_org("ember") is None


def test_requester_cancel_creates_nothing(env):
    approval_id = _queue(env)
    response = env.client.post(f"/api/approvals/{approval_id}/cancel", json={})
    assert response.status_code == 200, response.text
    assert _result(env, approval_id) == {"approved": False, "outcome": "canceled"}
    assert org_ops.get_org("ember") is None


def test_another_session_cannot_read_or_cancel(env):
    approval_id = _queue(env)
    env.principal.value = ANOTHER_SESSION
    assert env.client.get(f"/api/approvals/{approval_id}?wait=0").status_code == 404
    assert env.client.post(f"/api/approvals/{approval_id}/cancel", json={}).status_code == 404


def test_grant_reports_only_once_the_organization_is_founded_here(env):
    approval_id = _queue(env)
    org_id = env.approvals.status(approval_id).request.payload["request"]["org_id"]
    _decide(env, approval_id, "granted")
    # Granted, not founded yet: the held GET keeps waiting; the dialog says so.
    assert _result(env, approval_id) is None
    assert env.desk.operator_result(env.approvals.status(approval_id)) == {"state": "awaiting"}
    # A store under the frozen id with no ledger yet is still not founded.
    org_ops.create_org_shell("ember", org_id=org_id)
    assert _result(env, approval_id) is None
    from tools.graph.db import GraphDB
    GraphDB.close_all_pooled()
    org_ops.remove_org("ember", force=True)

    root_pub, founded = _found("ember", org_id)
    result = _result(env, approval_id)
    assert result["approved"] is True
    execution = result["execution"]
    assert execution["ok"] is True
    assert execution["org"]["id"] == org_id and execution["org"]["slug"] == "ember"
    assert execution["identity"] == {
        "root_pub": root_pub,
        "genesis_id": founded.genesis_id,
        "founder_persona_pub": founded.founder_persona_pub,
        "event_ids": [founded.genesis_id, founded.role_define_id,
                      founded.founding_invite_id, founded.founder_claim_id],
    }
    assert env.desk.operator_result(env.approvals.status(approval_id)) == {"state": "founded"}


def test_another_organization_under_the_name_is_never_reported(env):
    approval_id = _queue(env)
    _decide(env, approval_id, "granted")
    # Same slug, different id: someone else's founding, not this approval's.
    _found("ember", "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b")
    assert _result(env, approval_id) is None


def test_the_grant_names_the_machine_that_recorded_it(env):
    approval_id = _queue(env)
    resolution = _decide(env, approval_id, "granted")
    assert resolution.payload["decision"] == {"founding_machine": HERE}
    declined = _decide(env, _queue(env), "declined")
    assert declined.payload["decision"] == {}


def test_one_grant_founds_one_organization_fleet_wide(env):
    """The operator approves on Home, then opens the same granted item on
    another machine before the organization has arrived there: that machine
    offers nothing to authorize, and its server refuses a founding under the
    frozen id. Only the deciding machine founds (and may retry there)."""
    approval_id = _queue(env, identity={"name": "Ember"})
    request = env.approvals.status(approval_id).request.payload["request"]
    _decide(env, approval_id, "granted")  # recorded on HERE
    elsewhere = central.OrgCreateDesk(approvals=env.approvals,
                                      destination_resolver=lambda: OTHER)
    status = env.approvals.status(approval_id)
    assert elsewhere.operator_result(status) == {"state": "elsewhere"}
    assert env.desk.operator_result(status) == {"state": "awaiting"}
    args = (approval_id, "ember", request["org_id"], "shared", {"name": "Ember"})
    with pytest.raises(central.OrgCreateRefused, match="another machine"):
        elsewhere.authorize_founding(*args)
    env.desk.authorize_founding(*args)  # the deciding machine may found
    # Nothing but exactly the approved organization, and only once granted.
    for bad in [(approval_id, "ember2", request["org_id"], "shared", {"name": "Ember"}),
                (approval_id, "ember", request["org_id"], "shared", {"name": "Other"}),
                (approval_id, "ember", "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b", "shared",
                 {"name": "Ember"})]:
        with pytest.raises(central.OrgCreateRefused, match="differs"):
            env.desk.authorize_founding(*bad)
    pending = _queue(env)
    pending_request = env.approvals.status(pending).request.payload["request"]
    with pytest.raises(central.OrgCreateRefused, match="not granted"):
        env.desk.authorize_founding(pending, "ember", pending_request["org_id"], "shared", None)
    with pytest.raises(central.OrgCreateRefused, match="no such"):
        env.desk.authorize_founding("central-missing", "ember", request["org_id"],
                                    "shared", None)


def test_decisions_carry_nothing(env):
    approval_id = _queue(env)
    with pytest.raises(ApprovalServiceError, match="invalid_decision"):
        env.approvals.decide(approval_id, HumanApprovalActor._verified(DECIDER),
                             outcome="granted", decision={"events": []})


def test_compatibility_decision_route_only_declines(env):
    adapter = central.build_http_adapter(env.desk)
    assert adapter.legacy_decision_mapper({"approved": False}).outcome == "declined"
    with pytest.raises(Exception):
        adapter.legacy_decision_mapper({"approved": True})


def test_production_composition_claims_the_kind():
    runtime = attention_routes.approval_runtime()
    assert runtime.approval_http.migrated_kind(central.KIND)
    assert central.KIND in runtime.inbox_texts
    assert central.KIND in runtime.operator_result_projectors
