"""The one explicit legacy read of a retired public group's row (bead B9,
auto-cyi5p; B10 auto-ty0e5 deletes it with the route).

Design of record graph://912cc9da-fb3 §2g steps 3-4; coordinator ruling
Q2 (a): organization reads ignore a public group's row, so only the
operator's ``POST /api/vault/legacy-reseal`` opens it, seals the value into
a private group and deletes the public row. Each test drives the real route
as the member's own dashboard (``LifecycleOrg.act_as``).
"""

from __future__ import annotations

import pytest

from tools.graph import settings_ops
from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID
from tools.vault.tests.org_vault_harness import ORG, LifecycleOrg


@pytest.fixture
def org(tmp_path, monkeypatch):
    from tools.dashboard import vault_routes
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("DASHBOARD_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    monkeypatch.setattr(settings_ops, "_vault_key_holder", settings_ops._vault_key_holder)
    # The harness's organization is founded in its ledger, not the machine's org registry.
    monkeypatch.setattr(vault_routes, "operator_named_org_refusal", lambda slug: None)
    world = LifecycleOrg(tmp_path, monkeypatch)
    try:
        yield world
    finally:
        world.close()
        GraphDB.close_all_pooled()


def _client(kind, *, named_org=ORG):
    """The vault routes behind a stand-in for ApiIdentityMiddleware stamping
    one principal of *kind* that names *named_org*."""
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, vault_routes

    principal = api_auth.ApiPrincipal(
        kind, subject="operator",
        org=ORG if kind is api_auth.ApiPrincipalKind.ORG_SESSION else None)

    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {}).update(
                    api_principal=principal, api_organization=named_org)
            await self.app(scope, receive, send)

    return TestClient(Stamp(Starlette(routes=vault_routes.ROUTES)))


def _operator(**kw):
    from tools.dashboard.api_auth import ApiPrincipalKind

    return _client(ApiPrincipalKind.OPERATOR_COOKIE, **kw)


def _reseal(client, name, to):
    return client.post("/api/vault/legacy-reseal", json={"name": name, "to": to})


def _migration(org):
    """The live shape on Home: A (the operator) is the sole member of the
    PUBLIC group 'release', whose row holds ghcr-token; A then charters the
    PRIVATE 'release'. Returns ``(a, public_id, private_charter)``."""
    a = org.admit()
    public = org.charter(a, "release", [a])
    org.act_as(a)
    org.write_audited("ghcr-token", "ghcr-value", group=public)
    private = org.charter_private(a, "release", [a])
    org.act_as(a)
    _unlocked(org)
    return a, public, private


def _unlocked(org):
    """The acting dashboard's reads open with its own key cache, as after sign-in."""
    from tools.vault.key_holder import register_key_holder

    register_key_holder(org.cache)


def test_the_operator_moves_a_public_groups_row_into_the_private_group(org):
    """§2g steps 3-4: the value now reads from the private group, the public
    row is gone from the organization's store, and the organization read
    still has no row of that name."""
    a, _public, private = _migration(org)
    assert org.locator(ORG_VAULT_AUDITED_SET_ID, "ghcr-token") is not None
    response = _reseal(_operator(), "ghcr-token", private.group_id)
    assert response.status_code == 201, response.text
    assert response.json()["group_id"] == private.group_id
    assert "ghcr-value" not in response.text
    assert org.reads_group(a, "ghcr-token") == "ghcr-value"
    assert org.locator(ORG_VAULT_AUDITED_SET_ID, "ghcr-token") is None
    assert settings_ops.read_set(ORG_VAULT_AUDITED_SET_ID, org=ORG, peers=[],
                                 key_equals="ghcr-token").members == []


def test_the_shared_name_is_ambiguous_so_the_private_group_is_named_by_id(org):
    """Runbook finding: once the private 'release' is chartered the member's
    fold holds both groups of that name, so the name is refused and nothing
    moves."""
    _a, _public, private = _migration(org)
    response = _reseal(_operator(), "ghcr-token", "release")
    assert response.status_code == 400
    assert private.group_id in response.json()["error"]
    assert org.locator(ORG_VAULT_AUDITED_SET_ID, "ghcr-token") is not None


def test_the_destination_must_be_a_private_group(org):
    """Naming the public group itself is refused; its row stays."""
    _a, public, _private = _migration(org)
    response = _reseal(_operator(), "ghcr-token", public)
    assert response.status_code == 400
    assert "not a private group" in response.json()["error"]
    assert org.locator(ORG_VAULT_AUDITED_SET_ID, "ghcr-token") is not None


def test_only_the_operator_naming_the_organization_may_reseal(org):
    """An organization session, and the operator naming no organization, are
    refused before anything is read."""
    from tools.dashboard.api_auth import ApiPrincipalKind

    _a, _public, private = _migration(org)
    for client in (_client(ApiPrincipalKind.ORG_SESSION), _operator(named_org=None)):
        response = _reseal(client, "ghcr-token", private.group_id)
        assert response.status_code == 403, response.text
    assert org.locator(ORG_VAULT_AUDITED_SET_ID, "ghcr-token") is not None


def test_an_organization_audience_row_is_not_residue(org):
    """The legacy read sees only rows sealed to another audience: the
    organization's own row of a name is not found, and is not deleted."""
    _a, _public, private = _migration(org)
    org.write_audited("org-token", "org-value")
    response = _reseal(_operator(), "org-token", private.group_id)
    assert response.status_code == 404
    assert org.locator(ORG_VAULT_AUDITED_SET_ID, "org-token") is not None


def test_a_retry_after_a_failed_delete_only_deletes(org, monkeypatch):
    """Idempotent: the write landed and the delete failed, so the public row
    stays; the retry finds the same value in the group and deletes it."""
    a, _public, private = _migration(org)
    real_remove = settings_ops.remove_setting

    def fail_once(*args, **kwargs):
        monkeypatch.setattr(settings_ops, "remove_setting", real_remove)
        raise ValueError("delete interrupted")

    monkeypatch.setattr(settings_ops, "remove_setting", fail_once)
    first = _reseal(_operator(), "ghcr-token", private.group_id)
    assert first.status_code == 400
    assert org.reads_group(a, "ghcr-token") == "ghcr-value"
    assert org.locator(ORG_VAULT_AUDITED_SET_ID, "ghcr-token") is not None
    org.view.refresh()
    revision = org.view.get(org.cache, ORG_VAULT_AUDITED_SET_ID, "ghcr-token").revision_id
    second = _reseal(_operator(), "ghcr-token", private.group_id)
    assert second.status_code == 201, second.text
    assert org.locator(ORG_VAULT_AUDITED_SET_ID, "ghcr-token") is None
    org.view.refresh()
    assert org.view.get(org.cache, ORG_VAULT_AUDITED_SET_ID, "ghcr-token").revision_id == revision


def test_a_different_value_already_in_the_group_is_a_conflict(org):
    """The group already holds another value of the name: nothing is
    overwritten and the public row stays."""
    a, _public, private = _migration(org)
    org.write_audited("ghcr-token", "newer-value", group=private.group_id)
    response = _reseal(_operator(), "ghcr-token", private.group_id)
    assert response.status_code == 409
    assert org.reads_group(a, "ghcr-token") == "newer-value"
    assert org.locator(ORG_VAULT_AUDITED_SET_ID, "ghcr-token") is not None


def test_the_residue_read_names_one_key_of_an_organization_vaulted_set():
    """The selector is for one named key of an organization's vaulted set."""
    with pytest.raises(ValueError):
        settings_ops.read_set(ORG_VAULT_AUDITED_SET_ID, org=ORG, peers=[],
                              public_group_residue=True)
    with pytest.raises(ValueError):
        settings_ops.read_set("autonomy.vault.definition", org=ORG, peers=[],
                              key_equals="ghcr-token", public_group_residue=True)


def test_the_moved_secret_keeps_its_access(org):
    """Moving never widens who may receive the secret: the private revision
    carries the public row's stored access."""
    a = org.admit()
    public = org.charter(a, "release", [a])
    org.act_as(a)
    settings_ops.write_by_key(ORG_VAULT_AUDITED_SET_ID, 1, "ghcr-token", {"value": "v"},
                              org=ORG, vault_group_id=public, vault_access="dashboard")
    private = org.charter_private(a, "release", [a])
    org.act_as(a)
    _unlocked(org)
    assert _reseal(_operator(), "ghcr-token", private.group_id).status_code == 201
    org.view.refresh()
    assert org.view.get(org.cache, ORG_VAULT_AUDITED_SET_ID,
                        "ghcr-token").payload["access"] == "dashboard"
