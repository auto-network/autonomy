"""A client ceremony error reaches the personal log and reads back.

Every report was dropped (2026-10-03, SJC-2 log): the route keyed the
append-only row with ``secrets.token_hex(16)``, and ClientCeremonyErrorV1's
append-only log accepts only generated uuids, so each save raised
"keys are generated uuids" and only the WARNING line survived.
"""

from __future__ import annotations

import importlib

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.graph.db import GraphDB


@pytest.fixture
def client(tmp_path, monkeypatch):
    GraphDB.close_all_pooled()
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    GraphDB.create_org_db("personal", type_="personal", path=orgs / "personal.db").close()
    GraphDB.close_all_pooled()
    importlib.import_module("tools.graph.schemas.client_error")
    identity = importlib.import_module("tools.dashboard.identity_routes")
    monkeypatch.setattr(identity, "_mock_mode", lambda: False)
    app = Starlette(routes=[
        Route("/api/identity/ceremony-error", identity.post_ceremony_error, methods=["POST"]),
        Route("/api/identity/ceremony-error", identity.get_ceremony_errors, methods=["GET"]),
    ])
    yield TestClient(app)
    GraphDB.close_all_pooled()


def test_a_reported_ceremony_error_is_stored_and_read_back(client):
    posted = client.post("/api/identity/ceremony-error", json={
        "ceremony": "factor-commit", "action": "commit", "name": "Error",
        "message": "root policy repeats one cryptographic recipient under multiple factor ids",
        "stack": "_commitOps@factor-management.js:842", "context": {},
    })
    assert posted.json() == {"ok": True}
    errors = client.get("/api/identity/ceremony-error").json()["errors"]
    assert [e["message"] for e in errors] == [
        "root policy repeats one cryptographic recipient under multiple factor ids"]
    assert errors[0]["ceremony"] == "factor-commit"


def test_the_log_rejects_the_old_hex_key_and_accepts_a_uuid():
    import secrets
    import uuid

    from tools.graph.schemas import client_error
    from tools.graph.schemas.registry import SchemaValidationError, validate_key

    with pytest.raises(SchemaValidationError):
        validate_key(client_error.CLIENT_ERROR_SET_ID, client_error.CLIENT_ERROR_REVISION,
                     secrets.token_hex(16))
    validate_key(client_error.CLIENT_ERROR_SET_ID, client_error.CLIENT_ERROR_REVISION,
                 str(uuid.uuid4()))
