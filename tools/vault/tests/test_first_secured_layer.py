"""A session's first secured secret for an audience mints its layer (L2).

Bead auto-8xaro. ``graph vault seal --tier secured`` from a session, for an
audience (the organization or a private group) with no secured layer yet,
raises one Central signature request instead of a 409. The value waits in
the dashboard's memory only; the member's browser mints the audience's first
generation in the signature's unlock, and only then is the value sealed and
the record handed back to sign. A second secured seal needs no minting.

Driven through the real ``/api/vault/org-seal`` route and the deposit
route's signature step (``_persona_deposit``), with the browser's own
secured-layer module through node; only the Central request filing is
stubbed (its approval id is what the deposit step is keyed by).
"""

from __future__ import annotations

import shutil
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import vault_routes
from tools.dashboard import vault_seal_central as central
from tools.dashboard.dashboard_access_central import _CENTRAL_ID_PREFIX
from tools.graph import settings_ops
from tools.graph.schemas.vault_credential import ORG_VAULT_SECURED_SET_ID
from tools.network.settingskit.envelope import sign_record
from tools.vault import org_secured_layer
from tools.vault.tests.org_vault_harness import ORG, LifecycleOrg

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


@pytest.fixture
def org(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    world = LifecycleOrg(tmp_path, monkeypatch)
    try:
        yield world
    finally:
        world.close()
        GraphDB.close_all_pooled()


@pytest.fixture
def session(org, monkeypatch):
    """A session's ``graph vault seal --org acme``: the real org-seal route,
    with Central's request filing recorded rather than raised."""
    monkeypatch.setattr(vault_routes.api_auth, "require_authenticated_api_caller", lambda r: None)
    monkeypatch.setattr(vault_routes.api_auth, "principal_from_request",
                        lambda r: SimpleNamespace(kind=None, org=None, subject="auto-session"))
    monkeypatch.setattr(vault_routes, "operator_org_for_request", lambda request, principal: ORG)
    filed = []

    def file_request(principal, **kwargs):
        filed.append(kwargs)
        return f"{_CENTRAL_ID_PREFIX}vault-seal-{len(filed)}"

    monkeypatch.setattr(central, "request_persona_signature", file_request)
    import time

    from tools.dashboard import attention_routes

    # Each request's deadline, as the approval service derives expiry from it.
    deadline = {"at": time.time() + 3600}
    monkeypatch.setattr(attention_routes, "approval_runtime", lambda: SimpleNamespace(
        approvals=SimpleNamespace(status=lambda i: SimpleNamespace(
            request=SimpleNamespace(payload={"expires_at": deadline["at"]})))))
    monkeypatch.setattr(vault_routes, "_PERSONA_WRITES", {})
    client = TestClient(Starlette(routes=vault_routes.ROUTES))

    def seal(name, value, to=None):
        body = {"name": name, "value": value, "tier": "secured"}
        if to is not None:
            body["to"] = to
        return client.post("/api/vault/org-seal", json=body)

    yield SimpleNamespace(seal=seal, filed=filed, deadline=deadline)
    for approval_id in list(vault_routes._PERSONA_WRITES):
        vault_routes.drop_persona_write(approval_id)


def _sign_step(org, approval_id, destination):
    """The member's browser after its unlock: ``{}`` for the record, then the
    persona's signature over it."""
    asked = vault_routes._persona_deposit(approval_id, destination, None)
    assert asked.status_code == 202, asked.body
    import json

    record = json.loads(asked.body)["sign"]
    stored = vault_routes._persona_deposit(approval_id, destination,
                                           sign_record(org.actor, record))
    assert stored.status_code == 201, stored.body
    return json.loads(stored.body)


def _generations(org, audience):
    return len(org_secured_layer._valid_generations(ORG, org.view.seams()[1], org.view)
               .get(audience, []))


def test_a_sessions_first_secured_secret_for_the_organization_mints_its_layer(org, session):
    a = org.admit()
    org.act_as(a)
    genesis = org.view.seams()[0].genesis_id
    assert _generations(org, genesis) == 0

    response = session.seal("cosign-release-key", "cosign-value")
    assert response.status_code == 202, response.text
    approval_id = response.json()["approval_id"]
    held = vault_routes._PERSONA_WRITES[approval_id]
    assert isinstance(held, vault_routes.DeferredPersonaWrite)
    assert held.timer is not None and held.timer.is_alive(), "dropped at the request's expiry"
    assert org.locator(ORG_VAULT_SECURED_SET_ID, "cosign-release-key") is None
    destination = {"org": ORG, "set_id": ORG_VAULT_SECURED_SET_ID,
                   "key": "cosign-release-key", "group_id": None, "access_change": None,
                   "tier": "secured", "name": "cosign-release-key"}

    # Before the browser mints, the record cannot be made: the same remedy.
    early = vault_routes._persona_deposit(approval_id, destination, None)
    assert early.status_code == 409
    assert vault_routes._PERSONA_WRITES[approval_id] is held

    org.ensure_generation(genesis)                      # the sign_only branch, same unlock
    _sign_step(org, approval_id, destination)
    assert set(held.value) == {0}, "the held value is zeroed once sealed"
    assert approval_id not in vault_routes._PERSONA_WRITES
    assert org.opens_secured(a, org.locator(ORG_VAULT_SECURED_SET_ID, "cosign-release-key")) \
        == "cosign-value"

    # A second secured seal needs no minting: it is sealed at once.
    again = session.seal("ghcr-token", "ghcr-value")
    assert again.status_code == 202
    assert not isinstance(vault_routes._PERSONA_WRITES[again.json()["approval_id"]],
                          vault_routes.DeferredPersonaWrite)
    assert _generations(org, genesis) == 1


def test_a_sessions_first_secured_secret_for_a_private_group_mints_its_layer(org, session):
    a, b = org.admit(), org.admit()
    org.act_as(a)
    charter = org.charter_private(a, "release", [a, b])
    group = charter.group_id
    rows = org.org_vault_rows()

    response = session.seal("cosign-release-key", "cosign-value", to="release")
    assert response.status_code == 202, response.text
    approval_id = response.json()["approval_id"]
    assert isinstance(vault_routes._PERSONA_WRITES[approval_id], vault_routes.DeferredPersonaWrite)
    assert session.filed[-1]["destination"]["group_id"] == group

    org.ensure_generation(group)
    _sign_step(org, approval_id, {"org": ORG, "set_id": ORG_VAULT_SECURED_SET_ID,
                                  "key": "cosign-release-key", "group_id": group,
                                  "access_change": None, "tier": "secured",
                                  "name": "cosign-release-key"})
    assert org.org_vault_rows() == rows, "the row lives in the group, not the organization"
    for persona in (a, b):
        assert org.reads_group(persona, "cosign-release-key", secured=True) == "cosign-value"
    assert _generations(org, group) == 1


def test_a_held_value_is_zeroed_when_the_request_is_decided_or_expires(org, session):
    a = org.admit()
    org.act_as(a)
    first = session.seal("k1", "v1").json()["approval_id"]
    second = session.seal("k2", "v2").json()["approval_id"]
    decided = vault_routes._PERSONA_WRITES[first]
    expiring = vault_routes._PERSONA_WRITES[second]

    # A decision (granted, declined or expired) reaches the coordinator.
    status = SimpleNamespace(request=SimpleNamespace(approval_id=first, payload={
        "kind": central.KIND, "request": {"name": "k1"}, "staged": {}}),
        resolution=SimpleNamespace(payload={"outcome": "declined"}))
    coordinator = central.VaultSealCoordinator(approvals=SimpleNamespace(status=lambda i: status),
                                               notify=lambda session_name, spec: None)
    coordinator.reconcile_exact(first)
    assert first not in vault_routes._PERSONA_WRITES and set(decided.value) == {0}

    # An expiry is derived, never written: the held value's own timer drops it.
    import time

    session.deadline["at"] = time.time() - 1
    expiring.timer.cancel()
    expiring.expire_at(second)
    expiring.timer.join(5)
    assert second not in vault_routes._PERSONA_WRITES and set(expiring.value) == {0}
