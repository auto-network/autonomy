"""Deleting a secured vault secret is the operator's act (finding E4,
auto-j0h92).

A secured secret is opened only by the operator's root unlock. A session
that could delete one could re-create it under the same name: with no live
row left, the new write needs no persona signature, and the next approved
release delivers the session's value. Sessions keep depositing new secrets;
they cannot remove a secured one.
"""

from __future__ import annotations

import pytest

from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind
from tools.dashboard.tests.test_vault_credential_remove import SECURED, _client


@pytest.fixture(autouse=True)
def _gate_enforced(monkeypatch):
    from tools.dashboard import unlock_routes
    monkeypatch.delenv("DASHBOARD_AUTH", raising=False)
    monkeypatch.setattr(unlock_routes, "human_auth_enrolled", lambda: True)


@pytest.mark.parametrize("principal", [
    ApiPrincipal(ApiPrincipalKind.ORG_SESSION, subject="sess-1", org="autonomy"),
    ApiPrincipal(ApiPrincipalKind.ORG_SESSION, subject="sess-2", org="personal"),
    ApiPrincipal(ApiPrincipalKind.LOCAL_SESSION, subject="host-1"),
], ids=["org-session", "personal-org-session", "local-session"])
def test_a_session_cannot_delete_a_secured_secret(monkeypatch, principal):
    removed = []
    client = _client(monkeypatch, principal, rows={
        (SECURED, "autonomy:pg.test"): "sid-1", (SECURED, "pg.test"): "sid-2"}, removed=removed)
    response = client.delete(f"/api/vault/credential/{SECURED}/pg.test")
    assert response.status_code in (401, 403), response.text
    assert removed == []
