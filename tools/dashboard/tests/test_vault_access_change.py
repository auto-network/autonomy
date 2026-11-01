"""``POST /api/vault/access/{name}`` changes who an audited secret is
released to (auto-7xl03): the dashboard opens and re-seals it with the new
access, and the row is stored only with the member's persona signature."""

from __future__ import annotations

import os

import pytest

from tools.dashboard import approvals_routes, api_auth, vault_routes
from tools.dashboard.tests.test_vault_seal_central import (  # noqa: F401 - fixtures
    _deposit_client, _org_principal, central_runtime, personal_store,
)
from tools.dashboard.tests._serving_vault_kit import warm
from tools.graph import settings_ops
from tools.graph.schemas.vault_credential import (
    VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION, VAULT_SECURED_SET_ID,
)
from tools.network.idkit import KeyPair, derive_personal_persona
from tools.network.settingskit import authority
from tools.network.settingskit.envelope import sign_record
from tools.network.settingskit.personal import PersonalAuthorityView
from tools.vault.personal_object import derive_delegate_audited_recipient

KEY = "autonomy:github.token"
VALUE = "ghp_" + "v" * 36


@pytest.fixture
def audited(central_runtime, monkeypatch):
    """An existing audited secret, a warm delegate, a bound persona, and the
    route called by an organization session."""
    approvals, bridge, _world = central_runtime
    warm(derive_delegate_audited_recipient(bytes(range(32)))[0])
    first = settings_ops.write_by_key(
        VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION, KEY, {"value": VALUE}, org=None,
    )
    seed = os.urandom(32)
    persona = derive_personal_persona(seed)
    view = PersonalAuthorityView(
        root_pub=KeyPair.from_private_hex(seed.hex()).public_hex, persona_pub=persona.public_hex)
    monkeypatch.setattr(authority, "personal_store_view", lambda: view)
    principal = _org_principal()
    monkeypatch.setattr(api_auth, "require_authenticated_api_caller", lambda _r: None)
    monkeypatch.setattr(api_auth, "principal_from_request", lambda _r: principal)
    monkeypatch.setattr(approvals_routes, "_approval_http_bridge", lambda: bridge)
    vault_routes._PERSONA_WRITES.clear()
    return approvals, persona, first


def _member(set_id=VAULT_AUDITED_SET_ID):
    members = settings_ops.read_set(set_id, org=None, peers=[], key_equals=KEY).members
    return next((m for m in members if m.key == KEY), None)


def test_a_new_access_is_stored_only_when_the_member_signs(audited, monkeypatch):
    approvals, persona, first = audited
    with _deposit_client(monkeypatch) as client:
        asked = client.post("/api/vault/access/github.token", json={"access": "dashboard"})
        assert asked.status_code == 202, asked.text
        assert VALUE not in asked.text
        approval_id = asked.json()["approval_id"]
        review = approvals.status(approval_id).request.payload["safe_review"]
        assert review["sign_only"] is True
        # the prompt reads as an access change, old and new (operator, 2026-11-01)
        assert review["access_change"] == {"from": "all", "to": "dashboard"}
        assert _member().id == first and _member().vault_access == "all"   # nothing stored yet
        url = f"/api/vault/deposit/{approval_id}"
        record = client.post(url, json={}).json()["sign"]
        assert VALUE not in str(record)
        stored = client.post(url, json={"signature": sign_record(persona, record)})
    assert stored.status_code == 201, stored.text
    member = _member()
    assert member.id == stored.json()["setting_id"] != first
    assert member.vault_access == "dashboard"
    assert member.payload == {"value": VALUE}


def test_the_same_access_needs_no_signature(audited, monkeypatch):
    approvals, _persona, first = audited
    with _deposit_client(monkeypatch) as client:
        same = client.post("/api/vault/access/github.token", json={"access": "all"})
    assert same.status_code == 200, same.text
    assert same.json() == {"key": KEY, "access": "all"}
    assert vault_routes._PERSONA_WRITES == {} and _member().id == first


def test_a_missing_name_is_404(audited, monkeypatch):
    with _deposit_client(monkeypatch) as client:
        missing = client.post("/api/vault/access/no.such", json={"access": "session"})
    assert missing.status_code == 404
    assert "no audited secret named 'no.such'" in missing.json()["error"]


def test_a_secured_only_name_is_404_and_untouched(audited, central_runtime, monkeypatch):
    """Only the audited set is looked up: a name that exists only as a secured
    secret is not found, and nothing is prepared for signature."""
    settings_ops.write_by_key(
        VAULT_SECURED_SET_ID, VAULT_CREDENTIAL_REVISION, "autonomy:db.password",
        {"value": VALUE}, org=None, vault_policy_class_id=central_runtime[2].policy_class.class_id,
    )
    with _deposit_client(monkeypatch) as client:
        missing = client.post("/api/vault/access/db.password", json={"access": "session"})
    assert missing.status_code == 404
    assert vault_routes._PERSONA_WRITES == {}


def test_an_unregistered_persona_is_registered_in_the_browser_then_signs(audited, monkeypatch):
    """The operator's personal persona is not registered yet: the access change
    is still raised in Central, and the write is prepared only when the
    browser asks for the record, so the browser can register the persona and
    ask again, as a deposit does (depositWithSignature)."""
    approvals, persona, first = audited
    view = authority.personal_store_view()
    registered = {"view": None}
    monkeypatch.setattr(authority, "personal_store_view", lambda: registered["view"])
    with _deposit_client(monkeypatch) as client:
        asked = client.post("/api/vault/access/github.token", json={"access": "dashboard"})
        assert asked.status_code == 202, asked.text
        url = f"/api/vault/deposit/{asked.json()['approval_id']}"
        unknown = client.post(url, json={})
        assert unknown.status_code == 409 and unknown.json()["reason"] == "signer_unknown"
        assert _member().id == first
        registered["view"] = view       # the browser registers the persona
        record = client.post(url, json={}).json()["sign"]
        stored = client.post(url, json={"signature": sign_record(persona, record)})
    assert stored.status_code == 201, stored.text
    assert _member().vault_access == "dashboard"
    assert _member().payload == {"value": VALUE}


def test_a_waiting_change_survives_a_dashboard_restart(audited, monkeypatch):
    """The pending change is rebuilt from the frozen request, not from process
    memory: a restart between raising and signing loses nothing (the operator
    could not sign any of seven raised changes after merges reloaded the
    dashboard, 2026-11-01)."""
    approvals, persona, first = audited
    with _deposit_client(monkeypatch) as client:
        approval_id = client.post(
            "/api/vault/access/github.token", json={"access": "dashboard"}).json()["approval_id"]
        for held in ("_PERSONA_WRITES", "_ACCESS_CHANGES"):   # a restart empties process memory
            getattr(vault_routes, held, {}).clear()
        url = f"/api/vault/deposit/{approval_id}"
        asked = client.post(url, json={})
        assert asked.status_code == 202, asked.text
        stored = client.post(url, json={"signature": sign_record(persona, asked.json()["sign"])})
    assert stored.status_code == 201, stored.text
    assert _member().vault_access == "dashboard"
