"""An agent session controls the serve links that target itself, with its own
bearer and no operator dashboard session; links of other sessions stay out of
its reach. The operator keeps full control."""

from __future__ import annotations

import pytest
from starlette.responses import JSONResponse

from tools.dashboard.tests import test_service_targets as targets
from tools.dashboard.tests.test_service_targets import ACTIVE_ID, PAUSED_ID, target_api  # noqa: F401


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


@pytest.fixture
def api(request, monkeypatch):
    monkeypatch.setattr(targets, "_authenticate_bearer", _bearer)
    client = request.getfixturevalue("target_api")[0]
    return client


def _as(name):
    return {"Authorization": f"Bearer {name}", "X-Graph-Org": "acme"}


def _bind(api, reservation_id, session, who):
    return api.put(f"/api/network/service-targets/{reservation_id}",
                   json={"session_id": session, "port": 8000}, headers=_as(who))


def test_a_session_binds_a_link_to_itself_and_then_controls_it(api):
    # The operator hands session-a an existing reservation by binding it.
    assert _bind(api, ACTIVE_ID, "session-a", "local").status_code in (200, 201)
    # session-a may now re-point it (at itself), check it, and unbind it.
    assert _bind(api, ACTIVE_ID, "session-a", "session-a").status_code in (200, 201)
    assert api.post(f"/api/network/service-targets/{ACTIVE_ID}/check", headers=_as("session-a")).status_code != 403
    assert api.delete(f"/api/network/service-targets/{ACTIVE_ID}", headers=_as("session-a")).status_code == 204


def test_a_session_cannot_touch_another_sessions_link(api):
    assert _bind(api, ACTIVE_ID, "session-a", "local").status_code in (200, 201)
    refused = _bind(api, ACTIVE_ID, "session-b", "session-b")
    assert refused.status_code == 403
    assert refused.json()["error"] == "not_this_sessions_link"
    assert api.delete(f"/api/network/service-targets/{ACTIVE_ID}", headers=_as("session-b")).status_code == 403
    assert api.post(f"/api/network/service-targets/{ACTIVE_ID}/check", headers=_as("session-b")).status_code == 403


def test_a_session_cannot_point_its_own_link_at_another_session(api):
    assert _bind(api, ACTIVE_ID, "session-a", "local").status_code in (200, 201)
    refused = _bind(api, ACTIVE_ID, "session-b", "session-a")
    assert refused.status_code == 403
    assert refused.json()["error"] == "not_this_sessions_link"


def test_a_session_cannot_claim_an_unbound_link(api):
    refused = _bind(api, PAUSED_ID, "session-a", "session-a")
    assert refused.status_code == 403


def test_a_session_reads_its_organizations_targets(api):
    assert api.get("/api/network/service-targets", headers=_as("session-a")).status_code == 200


@pytest.fixture
def create_api(request, monkeypatch):
    """The reservation routes over the same stubbed node, as a session sees them."""
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, network_routes

    monkeypatch.setattr(targets, "_authenticate_bearer", _bearer)
    _client, _events, service, _containers, _reachable = request.getfixturevalue("target_api")
    monkeypatch.setattr(service, "_persona_for_org", lambda org: ("00" * 32, "Jeremy"))
    monkeypatch.setattr(network_routes, "_not_registered", lambda org: None)
    monkeypatch.setattr(network_routes, "_reconcile_serving_after_publication",
                        lambda org: _noop())
    app = Starlette(
        routes=[
            Route("/api/network/service-reservations", network_routes.post_service_reservation,
                  methods=["POST"]),
            Route("/api/network/service-reservations", network_routes.get_service_reservations,
                  methods=["GET"]),
            Route("/api/network/service-reservations/{reservation_id}/state",
                  network_routes.put_service_reservation_state, methods=["PUT"]),
            Route("/api/network/service-targets/{reservation_id}",
                  network_routes.put_service_target, methods=["PUT"]),
        ],
        middleware=[Middleware(api_auth.ApiIdentityMiddleware, authenticate_bearer=_bearer,
                               verify_cookie=targets._verify_cookie, cookie_name=targets.COOKIE)],
    )
    with TestClient(app) as client:
        yield client


async def _noop():
    return None


def test_a_session_creating_a_link_waits_for_the_operator(create_api, monkeypatch):
    """Creating a link is the operator's decision (serve_publish_central): the
    route opens the approval and publishes nothing itself."""
    from types import SimpleNamespace
    from tools.dashboard import attention_routes

    opened = []

    def open_approval(principal, body):
        opened.append((principal.subject, body))
        return "central-serve_publish-test"

    monkeypatch.setattr(attention_routes, "approval_runtime", lambda: SimpleNamespace(
        serve_publish_desk=SimpleNamespace(open=open_approval)))
    made = create_api.post("/api/network/service-reservations",
                           json={"app_label": "mine", "port": 8000}, headers=_as("session-a"))
    assert made.status_code == 202, made.text
    assert made.json()["error"] == "approval_required"
    assert made.json()["approval_id"] == "central-serve_publish-test"
    assert opened == [("session-a", {"app_label": "mine", "port": 8000, "org_slug": "acme"})]
    assert not any(r["app_label"] == "mine" for r in
                   create_api.get("/api/network/service-reservations", headers=_as("local")).json()["reservations"])


def test_without_a_registration_nobody_is_asked_for_a_yes(create_api, monkeypatch):
    from tools.dashboard import attention_routes, network_routes

    monkeypatch.setattr(network_routes, "_not_registered", lambda org: f"{org} is not registered yet.")
    monkeypatch.setattr(attention_routes, "approval_runtime", lambda: pytest.fail("no approval is opened"))
    made = create_api.post("/api/network/service-reservations",
                           json={"app_label": "mine", "port": 8000}, headers=_as("session-a"))
    assert (made.status_code, made.json()["error"]) == (409, "not_registered")
    assert "acme is not registered yet." in made.text


@pytest.mark.parametrize("binding,error,registerable,says", [
    ({"org_uuid": "u"}, None, False, None),
    (None, "no binding", True, "not registered with auto.network yet"),
    (None, "the store could not be read", False, None),
])
def test_only_a_missing_registration_is_said(monkeypatch, binding, error, registerable, says):
    from tools.dashboard import link_approvals, network_routes

    monkeypatch.setattr(link_approvals, "_load_binding", lambda org: (binding, error))
    monkeypatch.setattr(link_approvals, "_is_registerable_on_first_publish", lambda org: registerable)
    said = network_routes._not_registered("acme")
    assert said is None if says is None else says in said


def test_a_session_releases_the_link_the_operator_bound_to_it(create_api):
    made = create_api.post("/api/network/service-reservations", json={"app_label": "mine"},
                           headers=_as("local"))
    assert made.status_code == 201, made.text
    rid = made.json()["reservation"]["reservation_id"]
    assert create_api.put(f"/api/network/service-targets/{rid}",
                          json={"session_id": "session-a", "port": 8000},
                          headers=_as("local")).status_code == 201
    assert create_api.put(f"/api/network/service-reservations/{rid}/state",
                          json={"state": "paused"}, headers=_as("session-b")).status_code == 403
    released = create_api.put(f"/api/network/service-reservations/{rid}/state",
                              json={"state": "released"}, headers=_as("session-a"))
    assert released.status_code == 200, released.text


def test_a_session_creating_a_link_must_give_its_port(create_api):
    refused = create_api.post("/api/network/service-reservations",
                              json={"app_label": "mine"}, headers=_as("session-a"))
    assert refused.status_code == 400
