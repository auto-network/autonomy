"""PUT /api/orgs/{slug}/trust is the signed-in person's alone."""
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from agents import organization_trust
from tools.dashboard import attention_routes, org_membership_routes
from tools.graph import org_ops


@pytest.fixture
def client(monkeypatch):
    said = {}
    monkeypatch.setattr(org_ops, "get_org", lambda slug: object() if slug == "library" else None)
    monkeypatch.setattr(organization_trust, "say", said.__setitem__)
    monkeypatch.setattr(organization_trust, "is_full", lambda slug: said.get(slug, False))
    monkeypatch.setattr(org_membership_routes.api_auth, "require_global_api_authority", lambda _request: None)
    app = TestClient(Starlette(routes=org_membership_routes.ROUTES))
    app.said = said
    return app


def test_the_person_changes_it(client, monkeypatch):
    monkeypatch.setattr(attention_routes, "operator_mutation_guard", lambda _request: None)
    assert client.get("/api/orgs/library/trust").json() == {"full": False, "name": "library"}
    assert client.put("/api/orgs/library/trust", json={"full": True}).json() == {"full": True, "name": "library"}
    for body in ({}, {"full": "yes"}, []):
        assert client.put("/api/orgs/library/trust", json=body).status_code == 400
    assert client.put("/api/orgs/personal/trust", json={"full": False}).status_code == 400
    assert client.put("/api/orgs/nobody/trust", json={"full": True}).status_code == 404
    assert client.said == {"library": True}


def test_nobody_else_does(client):
    answer = client.put("/api/orgs/library/trust", json={"full": True}, headers={"Authorization": "Bearer a-sessions"})
    assert answer.status_code in (401, 403) and client.said == {}
