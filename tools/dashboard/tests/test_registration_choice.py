"""The person's auto.network registration choice (auto-m2op1).

Registry-offer records opted_in on Register and declined on Not now in the
personal store; every sign-in's preparation carries it, and the personal relay
work (fleet reachability discovery, the relay fallback) follows it. No choice
with a personal binding counts as opted in; an explicit choice wins.
"""

from __future__ import annotations

import asyncio
import importlib

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, network_routes
from tools.graph.db import GraphDB
from tools.graph.schemas.registry import SchemaValidationError

COOKIE = "dashboard_session"


def _authenticate_bearer(request):
    from starlette.responses import JSONResponse

    if request.headers.get("authorization", "") == "Bearer local":
        return ("host-local", None), None
    return None, JSONResponse({"error": "invalid bearer"}, status_code=401)


@pytest.fixture
def store(tmp_path, monkeypatch):
    GraphDB.close_all_pooled()
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.create_org_db("personal", type_="personal", path=orgs / "personal.db").close()
    GraphDB.close_all_pooled()
    module = importlib.import_module("tools.dashboard.registration_choice")
    bound = {"value": False}
    monkeypatch.setattr(module, "_personal_binding", lambda: bound["value"])
    yield module, bound
    GraphDB.close_all_pooled()


@pytest.fixture
def client(store, monkeypatch):
    from tools.dashboard import unlock_routes

    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    app = Starlette(
        routes=[Route("/api/network/registration-choice", network_routes.get_registration_choice, methods=["GET"]),
                Route("/api/network/registration-choice", network_routes.post_registration_choice, methods=["POST"])],
        middleware=[Middleware(api_auth.ApiIdentityMiddleware, authenticate_bearer=_authenticate_bearer,
                               verify_cookie=lambda value: None, cookie_name=COOKIE)],
    )
    with TestClient(app, base_url="http://localhost:80") as c:
        yield c


H = {"Authorization": "Bearer local"}


def test_schema_registered_and_strict():
    from tools.graph.schemas import network_registration_choice as s
    from tools.graph.schemas.registry import get_schema

    assert get_schema(s.REGISTRATION_CHOICE_SET_ID, s.REGISTRATION_CHOICE_REVISION) is s.NetworkRegistrationChoiceV1
    s.NetworkRegistrationChoiceV1.validate({"choice": "declined", "decided_at": "2026-12-03T10:00:00.000Z"})
    for bad in ({"choice": "maybe", "decided_at": "2026-12-03T10:00:00.000Z"},
                {"choice": "opted_in", "decided_at": "yesterday"},
                {"choice": "opted_in", "decided_at": "2026-12-03T10:00:00.000Z", "reason": "whim"}):
        with pytest.raises(SchemaValidationError):
            s.NetworkRegistrationChoiceV1.validate(bad)


def test_no_choice_follows_the_binding(store):
    module, bound = store
    assert module.state()["registry"] is False
    bound["value"] = True
    assert module.state() == {"registry": True, "choice": None, "bound": True, "decided_at": None}


def test_an_explicit_choice_wins_and_survives_a_restart(store):
    module, bound = store
    bound["value"] = True
    module.record("declined", "reach")
    GraphDB.close_all_pooled()          # a dashboard restart: read back from disk
    state = module.state()
    assert state["registry"] is False and state["choice"] == "declined" and state["decided_at"]
    module.record("opted_in")
    bound["value"] = False
    assert module.state()["registry"] is True


def test_route_records_and_reports(client, store):
    module, _ = store
    r = client.post("/api/network/registration-choice", json={"choice": "declined", "reason": "reach"}, headers=H)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["registry"] is False and body["registration_choice"]["choice"] == "declined"
    assert module.recorded()["reason"] == "reach"
    assert client.get("/api/network/registration-choice", headers=H).json()["choice"] == "declined"
    r = client.post("/api/network/registration-choice", json={"choice": "opted_in"}, headers=H)
    assert r.json()["registry"] is True


def test_route_refuses_bad_input_and_no_authority(client):
    assert client.post("/api/network/registration-choice", json={"choice": "perhaps"}, headers=H).status_code == 400
    assert client.post("/api/network/registration-choice", json={"choice": "declined", "x": 1},
                       headers=H).status_code == 400
    assert client.post("/api/network/registration-choice", json={"choice": "declined"}).status_code in (401, 403)


def test_preparation_carries_the_choice(store, monkeypatch):
    from types import SimpleNamespace
    from starlette.responses import JSONResponse
    from tools.dashboard import (fleet_enrollment_routes as fleet, identity_routes,
                                 link_serving_supervisor, signon_preparation, vault_routes)

    module, _ = store
    monkeypatch.setattr(identity_routes, "_personal_member",
                        lambda: SimpleNamespace(payload={"root_pub": "cd" * 32}))
    monkeypatch.setattr(vault_routes, "root_anchor_inventory", lambda: {"anchors": []})
    monkeypatch.setattr(fleet, "runtime_preparation", lambda: JSONResponse({"enabled": False}))
    monkeypatch.setattr(fleet, "_local_completion_state", lambda: (None, None, None))
    monkeypatch.setattr(link_serving_supervisor, "serve_cert_state", lambda org: {})
    monkeypatch.setattr(signon_preparation, "organization_plans", lambda: iter([]))
    module.record("declined")
    assert signon_preparation.collect()["registration"] == {"registry": False, "choice": "declined"}
    module.record("opted_in")
    assert signon_preparation.collect()["registration"] == {"registry": True, "choice": "opted_in"}


def test_personal_relay_work_follows_the_choice(store, monkeypatch):
    from tools.dashboard import fleet_enrollment_routes as fer
    from tools.dashboard import link_approvals, link_serving_supervisor as sup

    module, _ = store
    binding = {"registry_url": "https://auto.network", "org_uuid": "u"}
    monkeypatch.setattr(link_approvals, "_load_binding", lambda org: (binding, None))
    calls = []

    def control(org, op, args, timeout=30.0):
        calls.append((org, op))
        if op == "fleet-relay-pull":
            return {"ok": True, "operation_id": args["operation_id"], "state": "running"}
        return {"ok": True, "state": "done", "scope": args.get("org_scope"), "result": {}}

    monkeypatch.setattr(sup, "control", control)
    delegate = fer._relay_pull_delegate(poll_interval=0.01)

    module.record("declined")
    assert fer._reachability_binding() is None, "no reachability announce for a person who declined"
    assert asyncio.run(delegate(peer_machine_pub="ab" * 32, scope="personal", operation_id="op")) is None
    assert calls == [], "no personal relay fallback"
    asyncio.run(delegate(peer_machine_pub="ab" * 32, scope="acme", operation_id="op2", org="acme"))
    assert calls and calls[0] == ("acme", "fleet-relay-pull"), "an organization's relay is its own"

    module.record("opted_in")
    calls.clear()
    assert fer._reachability_binding() == binding
    asyncio.run(delegate(peer_machine_pub="ab" * 32, scope="personal", operation_id="op3"))
    assert calls and calls[0][0] == "personal"


# A computer added by an invitation (auto-zind4).

@pytest.fixture
def fleet_store(store, monkeypatch):
    from tools.dashboard import fleet_enrollment_routes as fleet
    from tools.graph.db import GraphDB
    from tools.network import fleet_roster, machine_boot
    from tools.network.idkit import KeyPair

    GraphDB.create_org_db("machine", type_="personal").close()
    root, waiting = KeyPair.generate(), {"value": (None, None, None)}
    monkeypatch.setattr(fleet.fleet_tunnel_server, "_personal_root_pub", lambda: root.public_hex)
    monkeypatch.setattr(fleet, "_local_completion_state", lambda: waiting["value"])

    def computer(name, *, here=False):
        entry = fleet_roster.enroll(root, machine_id=name * 32, machine_pub=KeyPair.generate().public_hex)
        fleet_roster.store_entry(entry, org=None)
        if here:
            machine_boot._write_row({"machine_id": entry.machine_id}, org="machine")
        return entry

    return store[0], store[1], root, computer, waiting


def test_a_computer_that_joined_nothing_and_was_not_asked_stays_unregistered(fleet_store):
    module, _bound, _root, computer, _waiting = fleet_store
    assert module.state()["registry"] is False
    computer("11", here=True)           # the first computer's own roster entry
    assert module.state() == {"registry": False, "choice": None, "bound": False, "decided_at": None}


def test_an_approved_computer_registers_from_its_first_sign_in(fleet_store):
    module, _bound, _root, _computer, waiting = fleet_store
    waiting["value"] = (object(), object(), None)
    assert module.state()["registry"] is False, "asked, not yet approved"
    waiting["value"] = (object(), object(), object())
    assert module.state()["registry"] is True


def test_a_joined_computer_registers_until_the_synced_choice_decides(fleet_store):
    module, bound, _root, computer, _waiting = fleet_store
    computer("11", here=True)
    computer("22")
    assert module.state()["registry"] is True and module.state()["choice"] is None, "nothing is recorded for the person"
    module.record("declined")           # as it arrives with the synchronization
    assert module.state()["registry"] is False
    module.record("opted_in")
    assert module.state()["registry"] is True


def test_a_computer_that_joined_before_the_choice_was_recorded_follows_its_binding(fleet_store):
    module, bound, _root, computer, _waiting = fleet_store
    computer("11", here=True)
    computer("22")
    bound["value"] = True
    assert module.state()["registry"] is True
    module.record("declined")
    assert module.state()["registry"] is False


def test_a_choice_that_cannot_be_read_is_not_taken_for_never_asked(fleet_store, monkeypatch, caplog):
    """It may be a no: the binding decides, nothing is inferred, and the log says so."""
    module, bound, _root, computer, _waiting = fleet_store
    computer("11", here=True)
    computer("22")

    def busy():
        raise OSError("database is locked")

    monkeypatch.setattr(module, "recorded", busy)
    assert module.state()["registry"] is False
    assert "registration choice unreadable" in caplog.text
    bound["value"] = True
    assert module.state()["registry"] is True
