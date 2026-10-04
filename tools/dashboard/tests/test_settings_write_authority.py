"""A set declared ``@operator_writes`` is written through the dashboard's
settings routes only by the operator in person (the cookie or a host
terminal). An agent session's write is refused on every route with 403, and
nothing is stored."""

from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from tools.dashboard import api_auth, unlock_routes
from tools.dashboard.tests.test_remote_api_authority import OPERATOR, Principal, _org
from tools.graph.schemas.machine_primer import SET_ID as MACHINE_PRIMER

OPEN_SET = "autonomy.workspace.primer"
ROW_SET = {"m1": MACHINE_PRIMER, "w1": OPEN_SET}
HOST = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="host-1")
AGENT = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="auto-1")

ROW_ROUTES = [
    ("POST", "/api/graph/setting/{id}/override", {"payload": {"markdown": "x"}}),
    ("POST", "/api/graph/setting/{id}/exclude", {}),
    ("POST", "/api/graph/setting/{id}/promote", {"to_state": "curated"}),
    ("POST", "/api/graph/setting/{id}/deprecate", {}),
    ("POST", "/api/graph/setting/{id}/undeprecate", None),
    ("DELETE", "/api/graph/setting/{id}", None),
]


def _create(set_id):
    return {"set_id": set_id, "schema_revision": 1, "key": "autonomy:merges",
            "payload": {"markdown": "### Merges\n\nhere"}}


@pytest.fixture
def client(monkeypatch):
    from tools.dashboard import server
    from tools.dashboard.dao import dashboard_db
    from tools.graph import ops as graph_ops

    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: {
        "host-1": {"type": "host"}, "auto-1": {"type": "container"}}.get(name))
    writes = []

    def record(op):
        def fn(*a, **k):
            writes.append((op, a[0] if a else None))
            return "new-id"
        return fn

    for op in ("write_by_key", "override_setting", "exclude_setting", "promote_setting",
               "deprecate_setting", "undeprecate_setting", "remove_setting"):
        monkeypatch.setattr(graph_ops, op, record(op))
    monkeypatch.setattr(graph_ops, "take_shadowed_write", lambda *a, **k: None)
    monkeypatch.setattr(graph_ops, "setting_set_id", lambda sid, **_k: ROW_SET.get(sid))
    paths = {"/api/graph/setting", "/api/graph/setting/{id}",
             "/api/graph/settings/{set_id}/migrate"} | {p for _m, p, _b in ROW_ROUTES}
    app = Starlette(routes=[r for r in server.routes if getattr(r, "path", None) in paths],
                    middleware=[Middleware(Principal)])
    with TestClient(app) as c:
        c.writes = writes
        yield c
    Principal.principal = None


@pytest.mark.parametrize("principal", [_org("autonomy"), _org("other-org"), AGENT],
                         ids=["org-session", "other-org-session", "local-agent-session"])
def test_an_agent_session_cannot_create_a_machine_primer_row(client, principal):
    Principal.principal = principal
    response = client.post("/api/graph/setting", json=_create(MACHINE_PRIMER))
    assert response.status_code == 403
    assert "operator in person" in response.json()["error"]
    assert client.writes == []


@pytest.mark.parametrize("method, path, body", ROW_ROUTES)
def test_an_agent_session_cannot_change_a_machine_primer_row(client, method, path, body):
    Principal.principal = _org("autonomy")
    response = client.request(method, path.format(id="m1"), json=body)
    assert response.status_code == 403
    assert client.writes == []


def test_an_agent_session_cannot_migrate_the_set(client):
    Principal.principal = _org("autonomy")
    response = client.post(f"/api/graph/settings/{MACHINE_PRIMER}/migrate", json={})
    assert response.status_code == 403


@pytest.mark.parametrize("principal", [HOST, OPERATOR], ids=["host-terminal", "operator-cookie"])
def test_the_operator_in_person_writes_it(client, principal):
    Principal.principal = principal
    response = client.post("/api/graph/setting", json=_create(MACHINE_PRIMER))
    assert response.status_code == 201
    assert client.writes == [("write_by_key", MACHINE_PRIMER)]
    assert client.request("DELETE", "/api/graph/setting/m1").status_code == 200


def test_sets_without_the_declaration_stay_open_to_sessions(client):
    Principal.principal = _org("autonomy")
    assert client.post("/api/graph/setting", json=_create(OPEN_SET)).status_code == 201
    assert client.request("DELETE", "/api/graph/setting/w1").status_code == 200
    assert client.writes == [("write_by_key", OPEN_SET), ("remove_setting", "w1")]
