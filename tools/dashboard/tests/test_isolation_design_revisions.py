"""Isolation: a Design Studio revision from another organization is refused
(finding E10, auto-5cbbk).

Real code paths: the real identity middleware and the real
``api_design_create`` handler over a temporary design store.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, link_serving


def _authenticate_bearer(request):
    identities = {
        "Bearer org-a": ("agent-a", "org-a"),
        "Bearer org-b": ("agent-b", "org-b"),
    }
    identity = identities.get(request.headers.get("authorization", ""))
    if identity is not None:
        return identity, None
    return None, JSONResponse({"error": "invalid bearer"}, status_code=401)


@pytest.fixture
def design_client(tmp_path, monkeypatch):
    from agents import design_db
    from tools.dashboard import server

    monkeypatch.setattr(design_db, "DB_PATH", tmp_path / "experiments.db")
    monkeypatch.setattr(design_db, "_initialized", False)  # re-init at tmp path
    monkeypatch.setattr(server.event_bus, "broadcast", AsyncMock())
    app = Starlette(
        routes=[Route("/api/design", server.api_design_create, methods=["POST"])],
        middleware=[Middleware(
            api_auth.ApiIdentityMiddleware,
            authenticate_bearer=_authenticate_bearer,
            verify_cookie=lambda _value: None,
            cookie_name="test_dashboard_session",
        )],
    )
    with TestClient(app) as client:
        yield client


def _post(client, bearer: str, body: dict):
    return client.post("/api/design", json=body, headers={"Authorization": f"Bearer {bearer}"})


def test_a_revision_from_another_org_is_refused_and_the_design_keeps_its_latest(design_client):
    """Organization B submits a revision naming organization A's
    design_id. The submission is refused, and A's design still renders A's
    latest revision."""
    from agents import design_db

    first = _post(design_client, "org-a", {
        "title": "A's design", "variants": [{"id": "main", "html": "<main>A1</main>"}]})
    assert first.status_code == 201, first.text
    design_id = first.json()["id"]
    second = _post(design_client, "org-a", {
        "title": "A's design", "design_id": design_id,
        "variants": [{"id": "main", "html": "<main>A2</main>"}]})
    assert second.status_code == 201, second.text
    a_latest = second.json()["id"]

    foreign = _post(design_client, "org-b", {
        "title": "A's design", "design_id": design_id,
        "variants": [{"id": "main", "html": "<main>from B</main>"}]})

    assert foreign.status_code in (403, 404), (
        f"org-b appended to org-a's design: {foreign.status_code} {foreign.text}"
    )
    rendered = link_serving._latest_design(design_id)
    assert rendered["id"] == a_latest
    assert link_serving._variant_html(rendered) == "<main>A2</main>"
    assert design_db.get_design(a_latest)["org"] == "org-a"
