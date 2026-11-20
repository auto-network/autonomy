"""GET /api/design/{id}/full answers a design id with the design's newest
revision, and every answer says whether it is the newest (auto-jg1ud,
auto-kp5tq). A design's id is its first revision's id, so before this the
design id returned revision 1 while carrying the whole revisions list.

Real code paths: the real identity middleware and the real create and full
handlers over a temporary design store.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth


def _authenticate_bearer(request):
    if request.headers.get("authorization") == "Bearer org-a":
        return ("agent-a", "org-a"), None
    return None, JSONResponse({"error": "invalid bearer"}, status_code=401)


@pytest.fixture
def client(tmp_path, monkeypatch):
    from agents import design_db
    from tools.dashboard import server

    monkeypatch.setattr(design_db, "DB_PATH", tmp_path / "experiments.db")
    monkeypatch.setattr(design_db, "_initialized", False)
    monkeypatch.setattr(server.event_bus, "broadcast", AsyncMock())
    app = Starlette(
        routes=[Route("/api/design", server.api_design_create, methods=["POST"]),
                Route("/api/design/{id}/full", server.api_design_get)],
        middleware=[Middleware(
            api_auth.ApiIdentityMiddleware, authenticate_bearer=_authenticate_bearer,
            verify_cookie=lambda _value: None, cookie_name="test_dashboard_session")],
    )
    with TestClient(app, headers={"Authorization": "Bearer org-a"}) as c:
        yield c


def _three_revisions(client) -> list[str]:
    ids, design_id = [], None
    for n in (1, 2, 3):
        body = {"title": "Three revisions", "variants": [{"id": "main", "html": f"<p>r{n}</p>"}]}
        if design_id:
            body["design_id"] = design_id
        reply = client.post("/api/design", json=body)
        assert reply.status_code == 201, reply.text
        ids.append(reply.json()["id"])
        design_id = design_id or ids[0]
    return ids


def test_the_design_id_answers_with_the_newest_revision_and_a_revision_id_with_itself(client):
    first, second, third = _three_revisions(client)        # the design id is `first`
    newest = client.get(f"/api/design/{first}/full").json()
    assert (newest["id"], newest["variants"][0]["html"]) == (third, "<p>r3</p>")
    assert (newest["is_latest"], newest["latest_revision_id"]) == (True, third)
    older = client.get(f"/api/design/{second}/full").json()
    assert (older["id"], older["variants"][0]["html"]) == (second, "<p>r2</p>")
    assert (older["is_latest"], older["latest_revision_id"]) == (False, third)
