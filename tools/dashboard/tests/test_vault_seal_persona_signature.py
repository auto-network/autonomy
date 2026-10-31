"""A secured replacement through Central needs the member's persona
signature (auto-r2lpw.15).

The deposit route seals the value and answers with the record to sign
instead of a row; the browser signs it after a root unlock and the route
stores the row with that envelope. ``graph vault seal`` replacing a secured
secret sends the value as before, and the dashboard raises the existing
``vault_seal`` approval carrying only the record to sign. With no persona
signature nothing is stored.
"""

from __future__ import annotations

import json
import os

import pytest

from tools.dashboard import approvals_routes, api_auth, vault_routes
from tools.dashboard import vault_seal_central as central
from tools.dashboard.tests.test_vault_seal_central import (  # noqa: F401 - fixtures
    REQUEST, SECRET, _actor, _deposit_client, _local_principal, _org_principal,
    central_runtime, personal_store,
)
from tools.graph import settings_ops
from tools.graph.schemas.vault_credential import VAULT_CREDENTIAL_REVISION, VAULT_SECURED_SET_ID
from tools.network.idkit import KeyPair, derive_personal_persona
from tools.network.settingskit import authority
from tools.network.settingskit.envelope import sign_record
from tools.network.settingskit.personal import PersonalAuthorityView

KEY = "autonomy:github.token"


@pytest.fixture
def secured(central_runtime, monkeypatch):
    """An existing secured secret, a resolvable class and a bound persona."""
    approvals, bridge, world = central_runtime
    monkeypatch.setattr(vault_routes, "resolve_personal_root_class_id",
                        lambda _selector: world.policy_class.class_id)
    first = settings_ops.write_by_key(
        VAULT_SECURED_SET_ID, VAULT_CREDENTIAL_REVISION, KEY, {"value": "old"},
        org=None, vault_policy_class_id=world.policy_class.class_id,
    )
    seed = os.urandom(32)
    persona = derive_personal_persona(seed)
    state = {"view": PersonalAuthorityView(
        root_pub=KeyPair.from_private_hex(seed.hex()).public_hex, persona_pub=persona.public_hex)}
    monkeypatch.setattr(authority, "personal_store_view", lambda: state["view"])
    vault_routes._PERSONA_WRITES.clear()
    return approvals, bridge, persona, first, state


def _row(key=KEY):
    db = settings_ops._open_read(None, VAULT_SECURED_SET_ID)
    try:
        return [dict(r) for r in db.conn.execute(
            "SELECT * FROM settings WHERE set_id=? AND key=?", (VAULT_SECURED_SET_ID, key))]
    finally:
        db.close()


def test_a_central_replacement_is_stored_only_with_the_persona_signature(secured, monkeypatch):
    approvals, bridge, persona, first, _state = secured
    approval_id = bridge.create(central.KIND, _org_principal(),
                                {**REQUEST, "tier": "secured", "replace": True})
    url = f"/api/vault/deposit/{approval_id}"
    with _deposit_client(monkeypatch) as client:
        asked = client.post(url, json={"value": SECRET})
        assert asked.status_code == 202, asked.text
        record = asked.json()["sign"]
        assert record["signing_key"] == persona.public_hex and record["key"] == KEY
        assert SECRET not in asked.text
        assert [r["id"] for r in _row()] == [first]          # nothing stored yet
        forged = client.post(url, json={"signature": KeyPair.generate().sign_hex(b"x")})
        assert forged.status_code == 409 and forged.json()["reason"] == "signature_invalid"
        assert [r["id"] for r in _row()] == [first]
        assert client.post(url, json={}).json()["sign"] == record   # the same record again
        stored = client.post(url, json={"signature": sign_record(persona, record)})
    assert stored.status_code == 201, stored.text
    [row] = _row()
    assert row["id"] == stored.json()["setting_id"] != first
    assert row["terminal_persona"] == persona.public_hex and row["signature"]
    resolution = approvals.decide(approval_id, _actor(), outcome="granted",
                                  decision={"setting_id": row["id"]}, now=1002.0)
    assert resolution.payload["decision"]["setting_id"] == row["id"]


def test_with_no_bound_persona_the_deposit_asks_for_the_binding(secured, monkeypatch):
    _approvals, bridge, _persona, first, state = secured
    state["view"] = None
    approval_id = bridge.create(central.KIND, _org_principal(),
                                {**REQUEST, "tier": "secured", "replace": True})
    with _deposit_client(monkeypatch) as client:
        refused = client.post(f"/api/vault/deposit/{approval_id}", json={"value": SECRET})
    assert refused.status_code == 409 and refused.json()["reason"] == "signer_unknown"
    assert [r["id"] for r in _row()] == [first]


def test_a_cli_secured_replacement_raises_a_sign_only_vault_seal(secured, monkeypatch):
    approvals, bridge, persona, first, _state = secured
    principal = _org_principal()
    monkeypatch.setattr(api_auth, "require_authenticated_api_caller", lambda _r: None)
    monkeypatch.setattr(api_auth, "principal_from_request", lambda _r: principal)
    monkeypatch.setattr(approvals_routes, "_approval_http_bridge", lambda: bridge)
    with _deposit_client(monkeypatch) as client:
        sealed = client.post("/api/identity/vault-settings", json={
            "key": "github.token", "value": SECRET, "policy_class_id": "personal-root"})
        assert sealed.status_code == 202, sealed.text
        receipt = sealed.json()
        assert receipt["pending"] is True and receipt["key"] == KEY
        assert [r["id"] for r in _row()] == [first]          # the value waits, sealed
        review = approvals.status(receipt["approval_id"]).request.payload["safe_review"]
        assert review["sign_only"] is True and review["replace"] is True
        assert SECRET not in json.dumps(approvals.status(receipt["approval_id"]).request.payload)
        url = f"/api/vault/deposit/{receipt['approval_id']}"
        record = client.post(url, json={}).json()["sign"]
        stored = client.post(url, json={"signature": sign_record(persona, record)})
    assert stored.status_code == 201, stored.text
    [row] = _row()
    assert row["terminal_persona"] == persona.public_hex
