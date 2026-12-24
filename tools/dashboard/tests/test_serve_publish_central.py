"""serve_publish as a Central approval: a session initiates a serve-link
publication, the operator approves it (tools/dashboard/serve_publish_central.py).

Against the real network routes and service_publication engine over the
stubbed node of test_service_targets, the real ApprovalService (in-memory
store) composed into the attention runtime, and the real approvals HTTP route
the session polls:

- creating a link, re-pointing one, and widening its access answer 202 with
  an approval id and publish nothing; the review carries the exact hostname,
  port, access mode and the link's current target;
- a Grant publishes exactly the frozen request once, on the accepting machine,
  and a replay converges; a decline publishes nothing;
- a link that moved after review is not re-pointed by the Grant;
- a session's own link is still refreshed, checked, paused, released, unbound
  and narrowed immediately; the operator's path is unchanged.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, approvals_routes, attention_routes, network_routes
from tools.dashboard import serve_publish_central as central
from tools.dashboard.approval_http_bridge import ApprovalHttpBridge, ApprovalHttpRegistry
from tools.dashboard.approval_kind_registry import build_production_registry
from tools.dashboard.approval_service import (
    ApprovalService,
    HumanApprovalActor,
    InMemoryApprovalStore,
)
from tools.dashboard.tests import test_service_targets as targets
from tools.dashboard.tests.test_service_targets import ACTIVE_ID, target_api  # noqa: F401
from tools.graph.schemas.central_attention import ApprovalRequestV1
from tools.network.idkit.keys import KeyPair

ROOT = KeyPair.generate()
HERE = "h" * 43
ELSEWHERE = "e" * 43


def _bearer(request):
    identities = {
        "Bearer session-a": ("session-a", "acme"),
        "Bearer session-b": ("session-b", "acme"),
        "Bearer local": ("host-local", None),
    }
    identity = identities.get(request.headers.get("authorization", ""))
    if identity is not None:
        return identity, None
    return None, JSONResponse({"error": "invalid bearer"}, status_code=401)


def _as(name):
    return {"Authorization": f"Bearer {name}", "X-Graph-Org": "acme"}


class Machine:
    def __init__(self):
        self.destination = HERE

    def __call__(self):
        return self.destination


@pytest.fixture
def env(request, monkeypatch):
    monkeypatch.setattr(targets, "_authenticate_bearer", _bearer)
    _client, events, service, _containers, reachable = request.getfixturevalue("target_api")
    monkeypatch.setattr(service, "_persona_for_org", lambda org: ("00" * 32, "Jeremy"))
    monkeypatch.setattr(network_routes, "_not_registered", lambda org: None)   # it is
    monkeypatch.setattr(network_routes, "_reconcile_serving_after_publication",
                        lambda org: _noop())
    machine = Machine()
    clock = SimpleNamespace(t=1000.0)
    registry = build_production_registry(runtimes={central.KIND: central.build_approval_runtime(
        destination_resolver=machine, machine_label=lambda: "Home")})
    approvals = ApprovalService(
        registry=registry, store=InMemoryApprovalStore(),
        personal_root_resolver=lambda: ROOT.public_hex,
        session_label_resolver=lambda s: f"{s} · Demo app", clock=lambda: clock.t)
    journal: dict = {}
    reconciled: list = []
    desk = central.ServePublishDesk(
        approvals=approvals, destination_resolver=machine, journal=journal.get,
        record=journal.__setitem__, after_publish=reconciled.append, clock=lambda: clock.t)
    coordinator = central.ServePublishCoordinator(desk=desk, approvals=approvals)
    bridge = ApprovalHttpBridge(approvals=approvals, registry=ApprovalHttpRegistry(
        approvals=registry, adapters={central.KIND: central.build_http_adapter(
            desk, reconcile=coordinator.reconcile_exact)}))
    runtime = attention_routes.AttentionRouteRuntime(
        approvals=approvals, hub=attention_routes.PrivateAttentionHub(),
        inbox_texts={central.KIND: central.inbox_text}, approval_http=bridge,
        approval_reconciler=coordinator,
        operator_result_projectors={central.KIND: desk.operator_result},
        serve_publish_desk=desk)
    previous = attention_routes.configure_runtime(runtime)
    app = Starlette(
        routes=[
            Route("/api/network/service-reservations", network_routes.post_service_reservation,
                  methods=["POST"]),
            Route("/api/network/service-reservations", network_routes.get_service_reservations,
                  methods=["GET"]),
            Route("/api/network/service-reservations/{reservation_id}/state",
                  network_routes.put_service_reservation_state, methods=["PUT"]),
            Route("/api/network/service-targets", network_routes.get_service_targets,
                  methods=["GET"]),
            Route("/api/network/service-targets/{reservation_id}",
                  network_routes.put_service_target, methods=["PUT"]),
            Route("/api/network/service-targets/{reservation_id}",
                  network_routes.delete_service_target, methods=["DELETE"]),
            Route("/api/network/service-targets/{reservation_id}/check",
                  network_routes.check_service_target, methods=["POST"]),
            *approvals_routes.ROUTES,
        ],
        middleware=[Middleware(api_auth.ApiIdentityMiddleware, authenticate_bearer=_bearer,
                               verify_cookie=targets._verify_cookie, cookie_name=targets.COOKIE)],
    )
    try:
        with TestClient(app) as client:
            yield SimpleNamespace(client=client, approvals=approvals, desk=desk, journal=journal,
                                  coordinator=coordinator, machine=machine, clock=clock,
                                  service=service, events=events, reconciled=reconciled,
                                  reachable=reachable)
    finally:
        attention_routes.configure_runtime(previous)


async def _noop():
    return None


def _publish(env, who="session-a", **body):
    return env.client.post("/api/network/service-reservations",
                           json={"app_label": "mine", "port": 8000, **body}, headers=_as(who))


def _bind(env, reservation_id, session, who, **extra):
    return env.client.put(f"/api/network/service-targets/{reservation_id}",
                          json={"session_id": session, "port": 8000, **extra}, headers=_as(who))


def _operator_link(env, label, session, **extra):
    """The operator publishes *label* and binds it to *session*; the id."""
    made = env.client.post("/api/network/service-reservations", json={"app_label": label},
                           headers=_as("local"))
    assert made.status_code == 201, made.text
    rid = made.json()["reservation"]["reservation_id"]
    assert _bind(env, rid, session, "local", **extra).status_code == 201
    env.events.clear()
    return rid


def _decide(env, approval_id, outcome="granted"):
    env.approvals.decide(approval_id, HumanApprovalActor._verified(ROOT.public_hex),
                         outcome=outcome, decision={})


def _arrives(env, approval_id):
    """The decision reaches this machine: the coordinator's event path."""
    env.coordinator.reconcile_exact(approval_id)


def _poll(env, approval_id, who="session-a"):
    return env.client.get(f"/api/approvals/{approval_id}?wait=0", headers=_as(who)).json()


def _reservations(env):
    return env.client.get("/api/network/service-reservations", headers=_as("local")).json()["reservations"]


def _targets(env):
    return {t["reservation_id"]: t for t in
            env.client.get("/api/network/service-targets", headers=_as("local")).json()["targets"]}


# ── creating a link ──────────────────────────────────────────────────


def test_a_session_creating_a_link_opens_an_approval_and_publishes_nothing(env):
    made = _publish(env)
    assert made.status_code == 202, made.text
    body = made.json()
    assert body["error"] == "approval_required" and body["change"] == "create"
    assert body["origin"] == "https://mine.persona-66687aadf862bd776c8f.serve.auto.network"
    approval_id = body["approval_id"]
    assert not any(r["app_label"] == "mine" for r in _reservations(env))
    assert env.events == []
    payload = env.approvals.status(approval_id).request.payload
    ApprovalRequestV1.validate(payload)
    review = payload["safe_review"]
    assert review["port"] == 8000 and review["access_mode"] == "public"
    assert review["session"] == "session-a" and review["change"] == "create"
    assert review["origin"] == body["origin"] and "current_target" not in review
    assert review["requester_label"] == "session-a · Demo app"
    assert payload["request"]["org"] == "acme"
    _title, summary = central.inbox_text(env.approvals.status(approval_id))
    assert summary.startswith("session-a · Demo app → https://mine.")
    assert env.desk.operator_result(env.approvals.status(approval_id))["state"] == central.PENDING
    # The session sees it pending through the bridge.
    envelope = _poll(env, approval_id)
    assert envelope["result"] is None and envelope["request"]["change"] == "create"


def test_asking_again_while_pending_converges_on_the_one_approval(env):
    first = _publish(env).json()["approval_id"]
    assert _publish(env).json()["approval_id"] == first
    assert len(env.approvals.store._requests) == 1
    # A different request is a different approval.
    other = _publish(env, access_mode="personal").json()["approval_id"]
    assert other != first and len(env.approvals.store._requests) == 2


def test_an_unreachable_port_is_refused_before_any_approval_opens(env):
    refused = _publish(env, port=9999)
    assert refused.status_code == 409 and refused.json()["error"] == "target_port_unreachable"
    assert env.approvals.store._requests == {}


def test_a_grant_publishes_exactly_the_frozen_request_once(env):
    approval_id = _publish(env).json()["approval_id"]
    _decide(env, approval_id)
    assert env.desk.operator_result(env.approvals.status(approval_id))["state"] == central.AWAITING
    _arrives(env, approval_id)
    reservation = next(r for r in _reservations(env) if r["app_label"] == "mine")
    assert reservation["state"] == "active"
    target = _targets(env)[reservation["reservation_id"]]
    assert (target["session_id"], target["port"], target["access_mode"]) == ("session-a", 8000, "public")
    writes = len(env.events)
    assert writes == 1 and env.reconciled == ["acme"]
    # Replay: the event again, the requester polling, a direct re-apply.
    for _ in range(3):
        _arrives(env, approval_id)
        env.desk.materialize(env.approvals.status(approval_id))
    envelope = _poll(env, approval_id)
    assert envelope["result"]["approved"] is True
    assert envelope["result"]["execution"]["ok"] is True
    assert envelope["result"]["execution"]["reservation"]["origin"] == reservation["origin"]
    assert envelope["result"]["execution"]["target"]["session_id"] == "session-a"
    assert len(env.events) == writes and env.reconciled == ["acme"]
    result = env.desk.operator_result(env.approvals.status(approval_id))
    assert result["state"] == central.APPLIED and result["origin"] == reservation["origin"]
    # Asking for the same link again now needs no approval: it is already so.
    again = _publish(env)
    assert again.status_code == 200 and again.json()["target"]["session_id"] == "session-a"
    assert len(env.approvals.store._requests) == 1


def test_a_decline_publishes_nothing_and_the_session_may_ask_again(env):
    approval_id = _publish(env).json()["approval_id"]
    _decide(env, approval_id, outcome="declined")
    _arrives(env, approval_id)
    assert not any(r["app_label"] == "mine" for r in _reservations(env))
    assert env.events == [] and env.journal == {}
    assert _poll(env, approval_id)["result"] == {"approved": False, "outcome": "declined"}
    assert env.desk.operator_result(env.approvals.status(approval_id))["state"] == "declined"
    retry = _publish(env)
    assert retry.status_code == 202 and retry.json()["approval_id"] != approval_id


def test_a_grant_that_arrives_late_still_publishes_and_the_poll_converges(env):
    approval_id = _publish(env).json()["approval_id"]
    _decide(env, approval_id)
    env.clock.t += 86400
    # No event reached the coordinator; the session's poll reconciles.
    envelope = _poll(env, approval_id)
    assert envelope["result"]["execution"]["ok"] is True
    assert _targets(env)


def test_another_machine_publishes_nothing(env):
    approval_id = _publish(env).json()["approval_id"]
    _decide(env, approval_id)
    env.machine.destination = ELSEWHERE
    _arrives(env, approval_id)
    assert env.events == [] and env.journal == {}
    assert env.desk.operator_result(env.approvals.status(approval_id))["state"] == central.ELSEWHERE
    assert _poll(env, approval_id)["result"] is None


def test_an_interrupted_publication_is_unknown_and_not_retried(env):
    approval_id = _publish(env).json()["approval_id"]
    _decide(env, approval_id)
    env.journal[approval_id] = {"state": "claimed", "claimed_at": 1.0}
    _arrives(env, approval_id)
    assert env.journal[approval_id]["state"] == central.UNKNOWN and env.events == []
    execution = _poll(env, approval_id)["result"]["execution"]
    assert execution["ok"] is False and "interrupted" in execution["error"]


# ── re-pointing and widening ─────────────────────────────────────────


def test_repointing_another_sessions_link_shows_its_current_target(env):
    rid = _operator_link(env, "shared", "session-b")
    asked = _publish(env, app_label="shared")
    assert asked.status_code == 202 and asked.json()["change"] == "repoint"
    approval_id = asked.json()["approval_id"]
    review = env.approvals.status(approval_id).request.payload["safe_review"]
    assert review["current_target"]["session_id"] == "session-b"
    assert review["current_target"]["port"] == 8000
    assert "currently points at session-b" in review["detail"]
    assert _targets(env)[rid]["session_id"] == "session-b"
    _decide(env, approval_id)
    _arrives(env, approval_id)
    assert _targets(env)[rid]["session_id"] == "session-a"
    assert len(env.events) == 1


def test_a_link_that_moved_after_review_is_not_repointed_by_the_grant(env):
    rid = _operator_link(env, "shared", "session-b")
    approval_id = _publish(env, app_label="shared").json()["approval_id"]
    # Meanwhile the operator unbinds it (or points it elsewhere).
    assert env.client.delete(f"/api/network/service-targets/{rid}",
                             headers=_as("local")).status_code == 204
    env.events.clear()
    _decide(env, approval_id)
    _arrives(env, approval_id)
    assert rid not in _targets(env) and env.events == []
    result = env.desk.operator_result(env.approvals.status(approval_id))
    assert result["state"] == central.FAILED and "no longer points" in result["reason"]
    assert _poll(env, approval_id)["result"]["execution"]["ok"] is False


def test_widening_a_links_access_needs_approval_and_narrowing_does_not(env):
    rid = _operator_link(env, "shared", "session-a", access_mode="personal")
    # Widen, by name or by id: the operator decides.
    widen = _publish(env, app_label="shared", access_mode="public")
    assert widen.status_code == 202 and widen.json()["change"] == "widen"
    by_id = _bind(env, rid, "session-a", "session-a", access_mode="oidc")
    assert by_id.status_code == 202 and by_id.json()["change"] == "widen"
    assert by_id.json()["approval_id"] != widen.json()["approval_id"]
    assert _targets(env)[rid]["access_mode"] == "personal"
    # The Grant widens exactly as reviewed.
    _decide(env, widen.json()["approval_id"])
    _arrives(env, widen.json()["approval_id"])
    assert _targets(env)[rid]["access_mode"] == "public"
    # Narrowing is the session's own call.
    narrowed = _publish(env, app_label="shared", access_mode="personal")
    assert narrowed.status_code == 200 and narrowed.json()["target"]["access_mode"] == "personal"
    assert _bind(env, rid, "session-a", "session-a", access_mode="personal").status_code == 200


def test_changing_the_port_of_its_own_link_needs_approval(env):
    rid = _operator_link(env, "shared", "session-a")
    unreachable = _bind(env, rid, "session-a", "session-a", port=8001)
    # 8001 is not listening yet: refused before any approval opens.
    assert unreachable.status_code == 409 and unreachable.json()["error"] == "target_port_unreachable"
    assert env.approvals.store._requests == {}
    env.reachable.add(("172.30.0.11", 8001))
    moved = _bind(env, rid, "session-a", "session-a", port=8001)
    assert moved.status_code == 202 and moved.json()["change"] == "repoint"
    review = env.approvals.status(moved.json()["approval_id"]).request.payload["safe_review"]
    assert review["port"] == 8001 and review["current_target"]["port"] == 8000
    assert _targets(env)[rid]["port"] == 8000


def test_a_link_addressed_by_id_is_planned_and_applied_under_its_own_key(env, monkeypatch):
    """ACTIVE_ID's stored key is not the one derived from persona + label: the
    by-id path must read the addressed row, need no persona ledger, and the
    Grant must act on that row, never on a freshly derived name."""
    assert _bind(env, ACTIVE_ID, "session-a", "local", access_mode="personal").status_code == 201
    env.events.clear()
    monkeypatch.setattr(env.service, "_persona_for_org",
                        lambda org: (_ for _ in ()).throw(AssertionError("ledger consulted")))
    assert _bind(env, ACTIVE_ID, "session-a", "session-a", access_mode="personal").status_code == 200
    widen = _bind(env, ACTIVE_ID, "session-a", "session-a", access_mode="public")
    assert widen.status_code == 202 and widen.json()["change"] == "widen"
    approval_id = widen.json()["approval_id"]
    frozen = env.approvals.status(approval_id).request.payload["request"]
    assert frozen["reservation_id"] == ACTIVE_ID and frozen["app_label"] == "port-8000"
    assert frozen["current_target"]["access_mode"] == "personal"
    _decide(env, approval_id)
    _arrives(env, approval_id)
    assert _targets(env)[ACTIVE_ID]["access_mode"] == "public"
    assert {r["reservation_id"] for r in _reservations(env) if r["app_label"] == "port-8000"} == {ACTIVE_ID}
    assert _poll(env, approval_id)["result"]["execution"]["reservation"]["reservation_id"] == ACTIVE_ID
    assert _bind(env, ACTIVE_ID, "session-a", "session-a").status_code == 200


def test_a_reserved_but_unbound_name_reviews_as_reserved_and_binds_under_its_key(env):
    made = env.client.post("/api/network/service-reservations", json={"app_label": "mine"},
                           headers=_as("local"))
    rid = made.json()["reservation"]["reservation_id"]
    env.events.clear()
    # An unbound link is nobody's by id; the session asks by name.
    assert _bind(env, rid, "session-a", "session-a").status_code == 403
    asked = _publish(env)
    assert asked.status_code == 202 and asked.json()["change"] == "create"
    review = env.approvals.status(asked.json()["approval_id"]).request.payload["safe_review"]
    assert review["reserved"] is True and "reserved but bound to nothing" in review["detail"]
    _decide(env, asked.json()["approval_id"])
    _arrives(env, asked.json()["approval_id"])
    assert _targets(env)[rid]["session_id"] == "session-a"
    assert len([r for r in _reservations(env) if r["app_label"] == "mine"]) == 1


# ── what stays immediate ─────────────────────────────────────────────


def test_a_sessions_own_link_is_still_controlled_without_approval(env):
    rid = _operator_link(env, "shared", "session-a")
    same = _bind(env, rid, "session-a", "session-a")
    assert same.status_code == 200
    assert _publish(env, app_label="shared").status_code == 200
    assert env.client.post(f"/api/network/service-targets/{rid}/check",
                           headers=_as("session-a")).status_code == 200
    paused = env.client.put(f"/api/network/service-reservations/{rid}/state",
                            json={"state": "paused"}, headers=_as("session-a"))
    assert paused.status_code == 200 and paused.json()["reservation"]["state"] == "paused"
    active = env.client.put(f"/api/network/service-reservations/{rid}/state",
                            json={"state": "active"}, headers=_as("session-a"))
    assert active.status_code == 200
    assert env.client.delete(f"/api/network/service-targets/{rid}",
                             headers=_as("session-a")).status_code == 204
    assert env.approvals.store._requests == {}


def test_another_sessions_link_stays_out_of_reach_by_id(env):
    rid = _operator_link(env, "shared", "session-b")
    refused = _bind(env, rid, "session-a", "session-a")
    assert refused.status_code == 403 and refused.json()["error"] == "not_this_sessions_link"
    assert env.approvals.store._requests == {}


def test_the_operators_path_is_unchanged(env):
    made = env.client.post("/api/network/service-reservations", json={"app_label": "mine"},
                           headers=_as("local"))
    assert made.status_code == 201, made.text
    rid = made.json()["reservation"]["reservation_id"]
    assert _bind(env, rid, "session-b", "local").status_code == 201
    assert _bind(env, rid, "session-a", "local").status_code == 200
    assert env.approvals.store._requests == {}


# ── the kind itself ──────────────────────────────────────────────────


def test_a_direct_request_for_a_change_needing_no_approval_is_refused(env):
    _operator_link(env, "shared", "session-a")
    principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION,
                                      subject="session-a", org="acme")
    from tools.dashboard.approval_service import ApprovalServiceError
    with pytest.raises(ApprovalServiceError) as refused:
        env.approvals.create_from_principal(central.KIND, principal,
                                            {"app_label": "shared", "port": 8000})
    assert "needs no approval" in refused.value.public_detail
    with pytest.raises(ApprovalServiceError):
        env.approvals.create_from_principal(central.KIND, principal,
                                            {"app_label": "mine", "port": 8000, "org_slug": "other"})
    with pytest.raises(ApprovalServiceError):
        env.approvals.decide(_publish(env).json()["approval_id"],
                             HumanApprovalActor._verified(ROOT.public_hex),
                             outcome="granted", decision={"ttl_seconds": 1})


def test_production_composition_claims_the_kind():
    runtime = attention_routes.build_production_runtime()
    assert runtime.approval_http.claims_kind(central.KIND)
    assert runtime.approval_http.migrated_kind(central.KIND)
    assert isinstance(runtime.serve_publish_desk, central.ServePublishDesk)
    assert central.KIND in runtime.operator_result_projectors
    assert central.KIND in runtime.inbox_texts
    for table in ("PREPARE_CREATE", "ENRICH", "EXECUTORS", "AUTHORIZE_DECISION"):
        assert central.KIND not in getattr(approvals_routes, table), table
    from pathlib import Path
    js = Path(__file__).resolve().parents[1] / "static/js/components/central-attention.js"
    assert "approval.serve_publish.review" in js.read_text()
