"""GET/POST /api/network/guides: the person's answer, and only the person's."""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from tools.dashboard import api_auth, network_routes
from tools.dashboard.tests.test_registration_choice import COOKIE, H, _authenticate_bearer
from tools.graph import platform_guides


@pytest.fixture
def client(monkeypatch):
    from tools.dashboard import unlock_routes

    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    stored = {"on": False, "answered": False, "available": True}
    monkeypatch.setattr(platform_guides, "state", lambda: dict(stored))
    monkeypatch.setattr(platform_guides, "switch", lambda on: stored.update(on=on, answered=True) or dict(stored))
    app = Starlette(
        routes=[r for r in network_routes.ROUTES if r.path == "/api/network/guides"],
        middleware=[Middleware(api_auth.ApiIdentityMiddleware, authenticate_bearer=_authenticate_bearer,
                               verify_cookie=lambda value: None, cookie_name=COOKIE)],
    )
    with TestClient(app, base_url="http://localhost:80") as c:
        yield c


def test_the_answer_is_stored_and_reported(client):
    assert client.get("/api/network/guides", headers=H).json() == {
        "ok": True, "on": False, "answered": False, "available": True}
    assert client.post("/api/network/guides", json={"on": True}, headers=H).json()["on"] is True
    assert client.get("/api/network/guides", headers=H).json()["answered"] is True


@pytest.mark.parametrize("body", [{}, {"on": "yes"}, {"on": True, "x": 1}, []])
def test_anything_else_is_refused(client, body):
    assert client.post("/api/network/guides", json=body, headers=H).status_code == 400
    assert client.get("/api/network/guides", headers=H).json()["answered"] is False


def test_only_the_person_answers(client):
    assert client.get("/api/network/guides").status_code in (401, 403)
    assert client.post("/api/network/guides", json={"on": True}).status_code in (401, 403)


def test_a_computer_that_cannot_follow_says_why(client, monkeypatch):
    def no(_on):
        raise platform_guides.GuidesUnavailable("this computer holds the organization")

    monkeypatch.setattr(platform_guides, "switch", no)
    answer = client.post("/api/network/guides", json={"on": True}, headers=H)
    assert answer.status_code == 409 and answer.json()["error"] == "guides_unavailable"
