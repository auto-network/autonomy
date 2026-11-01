"""auto-r2lpw.10: ``graph vault seal --org [--to GROUP]`` for both tiers.

POST /api/vault/org-seal seals into the organization's own set of the tier,
for the audience the request names (a secret group by name or id, resolved
with groups.resolve_group) or the organization (graph://52d41773-fb9 §7.2
flows 1, 2). An audited write stores now; a secured one goes to the
member's persona in Central, frozen at its organization destination; an
audience with no secured layer yet is refused with the remedy (ruling A)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import vault_routes
from tools.dashboard import vault_seal_central as central
from tools.graph import settings_ops
from tools.graph.schemas.vault_credential import (
    ORG_VAULT_AUDITED_SET_ID,
    ORG_VAULT_SECURED_SET_ID,
)
from tools.vault.key_sealer import VaultSealerNotReady

GROUP, OTHER = "9" * 64, "8" * 64


@pytest.fixture
def org_seal(monkeypatch):
    monkeypatch.setattr(vault_routes.api_auth, "require_authenticated_api_caller", lambda r: None)
    monkeypatch.setattr(vault_routes.api_auth, "principal_from_request",
                        lambda r: SimpleNamespace(kind=None, org=None, subject="s"))
    monkeypatch.setattr(vault_routes, "operator_org_for_request", lambda request, principal: "anchore")
    fold = SimpleNamespace(genesis_id="c" * 64, groups={
        GROUP: SimpleNamespace(charter=SimpleNamespace(name="ScaleHarness")),
        OTHER: SimpleNamespace(charter=SimpleNamespace(name="ops")),
    })
    monkeypatch.setattr(central, "organization_fold", lambda org: fold)
    calls = SimpleNamespace(written=[], persona=[])
    monkeypatch.setattr(settings_ops, "write_by_key",
                        lambda *a, **k: calls.written.append((a, k)) or "setting-new")
    client = TestClient(Starlette(routes=vault_routes.ROUTES))
    return SimpleNamespace(client=client, calls=calls, monkeypatch=monkeypatch)


def _seal(org_seal, **body):
    return org_seal.client.post("/api/vault/org-seal", json={"name": "scale.ssh", "value": "v", **body})


def test_an_audited_org_seal_stores_for_the_organization(org_seal):
    response = _seal(org_seal, tier="audited")
    assert response.status_code == 201, response.text
    [(args, kwargs)] = org_seal.calls.written
    assert args[0] == ORG_VAULT_AUDITED_SET_ID and kwargs["org"] == "anchore"
    assert kwargs["vault_group_id"] is None


def test_to_names_a_group_by_name_or_id_for_either_tier(org_seal):
    assert _seal(org_seal, tier="secured", to="ScaleHarness").status_code == 201
    assert _seal(org_seal, tier="audited", to=GROUP).status_code == 201
    [(secured, s_kwargs), (audited, a_kwargs)] = org_seal.calls.written
    assert secured[0] == ORG_VAULT_SECURED_SET_ID and s_kwargs["vault_group_id"] == GROUP
    assert audited[0] == ORG_VAULT_AUDITED_SET_ID and a_kwargs["vault_group_id"] == GROUP


def test_an_ambiguous_or_unknown_group_is_refused(org_seal):
    org_seal.monkeypatch.setattr(central, "organization_fold", lambda org: SimpleNamespace(
        genesis_id="c" * 64, groups={GROUP: SimpleNamespace(charter=SimpleNamespace(name="ops")),
                                     OTHER: SimpleNamespace(charter=SimpleNamespace(name="ops"))}))
    ambiguous = _seal(org_seal, tier="secured", to="ops")
    assert ambiguous.status_code == 400 and GROUP in ambiguous.text and OTHER in ambiguous.text
    assert _seal(org_seal, tier="secured", to="nope").status_code == 400
    assert org_seal.calls.written == []


def test_a_secured_org_seal_waits_for_the_persona_at_its_destination(org_seal):
    def refuse(*a, **k):
        raise settings_ops.SettingsSignerRefused("anchore", a[0], a[2], "signer_tier_persona_required")
    org_seal.monkeypatch.setattr(settings_ops, "write_by_key", refuse)
    seen = []
    org_seal.monkeypatch.setattr(vault_routes, "_raise_persona_signature",
                                 lambda *a, **k: seen.append(k["destination"])
                                 or vault_routes.JSONResponse({"pending": True}, status_code=202))
    assert _seal(org_seal, tier="secured", to="ScaleHarness").status_code == 202
    assert seen == [{"org": "anchore", "set_id": ORG_VAULT_SECURED_SET_ID,
                     "key": "scale.ssh", "group_id": GROUP}]


def test_an_audience_with_no_secured_layer_is_refused_with_the_remedy(org_seal):
    def no_layer(*a, **k):
        raise VaultSealerNotReady("audience has no secured layer yet: deposit this secret once "
                                  "through Central, which mints it in your browser, or ask a member to")
    org_seal.monkeypatch.setattr(settings_ops, "write_by_key", no_layer)
    response = _seal(org_seal, tier="secured")
    assert response.status_code == 409 and "through Central" in response.text


def test_the_group_reaches_the_sealer(monkeypatch):
    seen = []

    def sealer(**kw):
        seen.append(kw.get("group_id"))
        from tools.vault import storage_object
        return storage_object.build_locator(genesis_id="g" * 8, domain_id="d" * 8, object_id="o" * 8,
                                            revision_id="r" * 8, storage_state_id="s" * 8,
                                            tier="audited")

    monkeypatch.setattr(settings_ops, "_vault_sealer", sealer)
    settings_ops._seal_vault_payload(set_id=ORG_VAULT_AUDITED_SET_ID, schema_revision=1, key="k",
                                     setting_id="s-1", payload={"value": "v"}, tier="audited",
                                     org="acme", group_id=GROUP)
    assert seen == [GROUP]
