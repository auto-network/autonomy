"""The vault credential remove seam derives the namespace like seal/vault_open.

A session's removal is shown on the audited set: removing a secured secret is
the operator's act (E4, test_isolation_secured_secret_delete)."""

from __future__ import annotations

from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import vault_routes
from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind
from tools.vault import storage_object

SECURED = "autonomy.vault.secured"
AUDITED = "autonomy.vault.audited"

# An ordinary (non-dashboard) audited locator: what a real base's payload holds,
# so the removal guard reads it as the session's own to remove. Without a
# payload the guard reads the row as an unreadable vault value and refers it to
# the operator — correct for a broken row, wrong for these namespace tests.
_ORDINARY_LOCATOR = storage_object.build_locator(
    genesis_id="g" * 64, domain_id="d" * 64, object_id="o" * 8, revision_id="r" * 8,
    storage_state_id="s" * 8, tier="audited", access="all")


def _client(monkeypatch, principal, *, rows=None, removed=None):
    monkeypatch.setattr(
        vault_routes.api_auth,
        "require_authenticated_api_caller",
        lambda request: None,
    )
    monkeypatch.setattr(
        vault_routes.api_auth, "principal_from_request", lambda request: principal,
    )
    rows = rows or {}

    def layers_for(set_id, key, *, org):
        row = rows.get((set_id, key))
        return {
            "base": {"id": row, "payload": _ORDINARY_LOCATOR} if row else None,
            "shadowed_bases": rows.get("shadowed") or [],
        }

    monkeypatch.setattr(vault_routes.settings_ops, "layers_for", layers_for)
    monkeypatch.setattr(
        vault_routes.settings_ops,
        "remove_setting",
        lambda sid, *, org: (removed if removed is not None else []).append(
            (sid, org)
        ),
    )
    return TestClient(Starlette(routes=vault_routes.ROUTES))


def _org_session(org="autonomy"):
    return ApiPrincipal(ApiPrincipalKind.ORG_SESSION, subject="sess-1", org=org)


def test_org_session_removes_its_own_derived_key(monkeypatch):
    removed = []
    client = _client(
        monkeypatch,
        _org_session(),
        rows={(AUDITED, "autonomy:pg.test"): "sid-1"},
        removed=removed,
    )
    response = client.delete(f"/api/vault/credential/{AUDITED}/pg.test")
    assert response.status_code == 200, response.text
    assert response.json()["key"] == "autonomy:pg.test"
    assert removed == [("sid-1", None)]


def test_prefixed_name_gets_the_derives_the_namespace_refusal(monkeypatch):
    removed = []
    client = _client(
        monkeypatch,
        _org_session(),
        rows={(AUDITED, "autonomy:pg.test"): "sid-1"},
        removed=removed,
    )
    response = client.delete(f"/api/vault/credential/{AUDITED}/autonomy%3Apg.test")
    assert response.status_code == 400, response.text
    error = response.json()["error"]
    assert "unprefixed credential name" in error
    assert "derives the organization namespace" in error
    assert removed == []


def test_org_session_on_the_audited_set_addresses_its_own_derived_key(monkeypatch):
    """The audited set declares the org-keyed namespace too (auto-rhorp A-1
    landed): an org session's remove derives ``<org>:name`` and, with no such
    row, is a 404 scoped to that namespace — never a 403 and never another
    namespace's row."""
    client = _client(monkeypatch, _org_session())
    response = client.delete(f"/api/vault/credential/{AUDITED}/pg.test")
    assert response.status_code == 404, response.text
    assert "namespace" in response.json()["error"]


def test_the_host_terminal_removes_a_bare_key_and_an_own_space_session_does_not(monkeypatch):
    rows = {(AUDITED, "pg.test"): "sid-2"}
    for principal, status, gone in (
        (_org_session(org="personal"), 403, []),
        (ApiPrincipal(ApiPrincipalKind.LOCAL_SESSION, subject="host-1"), 200, ["sid-2"]),
    ):
        removed = []
        response = _client(monkeypatch, principal, rows=rows, removed=removed).delete(
            f"/api/vault/credential/{AUDITED}/pg.test")
        assert response.status_code == status, response.text
        assert [sid for sid, _ in removed] == gone


def test_unknown_name_is_a_404_scoped_to_the_caller_namespace(monkeypatch):
    client = _client(monkeypatch, _org_session())
    response = client.delete(f"/api/vault/credential/{AUDITED}/absent.key")
    assert response.status_code == 404, response.text
    assert "absent.key" in response.json()["error"]


def test_non_vault_set_is_refused(monkeypatch):
    client = _client(monkeypatch, _org_session())
    response = client.delete("/api/vault/credential/dashboard.feature_flags/x")
    assert response.status_code == 400, response.text
    assert "not a vaulted set" in response.json()["error"]


def test_ambiguous_live_rows_refuse_removal_by_name(monkeypatch):
    client = _client(
        monkeypatch,
        _org_session(),
        rows={
            (AUDITED, "autonomy:pg.test"): "sid-1",
            "shadowed": [{"id": "sid-old"}],
        },
    )
    response = client.delete(f"/api/vault/credential/{AUDITED}/pg.test")
    assert response.status_code == 409, response.text
    assert "more than one live row" in response.json()["error"]
