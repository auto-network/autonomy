"""POST /api/identity/personal-persona stores the root's binding of
persona_personal on the personal identity row (auto-r2lpw.15 writes the
auto-r2lpw.16 fields): a binding the root signed is stored and makes the
personal store's authority view; one it did not sign is refused."""

from __future__ import annotations

import os
import sqlite3

from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import identity_routes
from tools.network.idkit import KeyPair, derive_personal_persona, sign_personal_persona_binding
from tools.network.settingskit import authority
from tools.network.settingskit.tests.test_personal_authority import (  # noqa: F401 - fixture
    ROOT, SEED, _identity, _write_identity, stores,
)


def _client():
    return TestClient(Starlette(routes=identity_routes.ROUTES), base_url="https://localhost:8080")


def _view(stores):
    conn = sqlite3.connect(stores / "personal.db")
    try:
        return authority.store_fold(conn)
    finally:
        conn.close()


def test_the_roots_binding_is_stored_once_and_makes_the_view(stores):
    _write_identity(_identity(bind=False))
    assert _view(stores) is None
    persona = derive_personal_persona(SEED).public_hex
    body = {"persona_pub": persona, "persona_binding_sig": sign_personal_persona_binding(ROOT, persona)}
    with _client() as client:
        first = client.post("/api/identity/personal-persona", json=body)
        again = client.post("/api/identity/personal-persona", json=body)
    assert first.status_code == 200 and first.json() == {"ok": True, "changed": True}
    assert again.json() == {"ok": True, "changed": False}
    assert _view(stores).persona == persona


def test_a_binding_the_root_did_not_sign_is_refused(stores):
    _write_identity(_identity(bind=False))
    other = KeyPair.from_private_hex(os.urandom(32).hex())
    persona = derive_personal_persona(SEED).public_hex
    with _client() as client:
        refused = client.post("/api/identity/personal-persona", json={
            "persona_pub": persona, "persona_binding_sig": sign_personal_persona_binding(other, persona)})
        extra = client.post("/api/identity/personal-persona", json={"persona_pub": persona})
    assert refused.status_code == 400
    assert extra.status_code == 400
    assert _view(stores) is None
