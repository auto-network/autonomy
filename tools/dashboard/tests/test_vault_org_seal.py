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


def test_an_organization_secured_replacement_is_filed_as_a_replacement(monkeypatch):
    """A secured org seal over an existing row asks the member to sign a
    REPLACEMENT, found in the organization's own store (not the personal one)."""
    pending = SimpleNamespace(record={"key": "scale.ssh"})
    monkeypatch.setattr(settings_ops, "prepare_persona_write", lambda *a, **k: pending)
    probed = []
    monkeypatch.setattr(settings_ops, "_existing_base_id",
                        lambda set_id, rev, key, org: probed.append((set_id, key, org)) or "row-1")
    filed = []
    monkeypatch.setattr(central, "request_persona_signature",
                        lambda principal, **k: filed.append(k) or "central-x")
    response = vault_routes._raise_persona_signature(
        SimpleNamespace(subject="s"), None, "scale.ssh",
        (ORG_VAULT_SECURED_SET_ID, 1, "scale.ssh", {"value": "v"}), {"org": "anchore"},
        destination={"org": "anchore", "set_id": ORG_VAULT_SECURED_SET_ID, "key": "scale.ssh",
                     "group_id": None})
    assert response.status_code == 202
    assert probed == [(ORG_VAULT_SECURED_SET_ID, "scale.ssh", "anchore")]
    assert filed[0]["replace"] is True


def test_a_pending_write_from_another_organization_is_not_offered_for_signing():
    """The pending row must be exactly the frozen destination: org, set, key
    and group (validator's adversarial case)."""
    vault_routes._PERSONA_WRITES["central-x"] = settings_ops.PendingPersonaWrite(
        org="other", setting_id="s", record={"set_id": ORG_VAULT_SECURED_SET_ID, "key": "scale.ssh"})
    try:
        for destination in (
            {"org": "anchore", "set_id": ORG_VAULT_SECURED_SET_ID, "key": "scale.ssh", "group_id": None},
            {"org": "other", "set_id": ORG_VAULT_SECURED_SET_ID, "key": "scale.ssh", "group_id": GROUP},
        ):
            assert vault_routes._persona_deposit("central-x", destination, None).status_code == 409
    finally:
        vault_routes._PERSONA_WRITES.pop("central-x", None)


from tools.graph.tests.settings_signing_harness import (  # noqa: E402,F401 -- fixture
    ORG as SIGNING_ORG,
    _provider_for,
    founded_org,
)


def test_no_secured_layer_on_the_real_two_stage_path_is_a_409(founded_org, monkeypatch):  # noqa: F811
    """The real write_by_key and prepare_persona_write, in a founded org, with
    the sealer refusing as key_sealer does for an audience with no generation."""
    settings_ops.install_signer_provider(_provider_for(founded_org))
    monkeypatch.setattr(vault_routes.api_auth, "require_authenticated_api_caller", lambda r: None)
    monkeypatch.setattr(vault_routes.api_auth, "principal_from_request",
                        lambda r: SimpleNamespace(kind=None, org=None, subject="s"))
    monkeypatch.setattr(vault_routes, "operator_org_for_request", lambda request, principal: SIGNING_ORG)

    from tools.vault import storage_object

    seals = []

    def sealer(**kw):
        # The first seal (write_by_key) succeeds and the persona is then
        # required; the second (prepare_persona_write) refuses, as key_sealer
        # does when it cannot seal for the audience.
        seals.append(kw["set_id"])
        if len(seals) == 1:
            return storage_object.build_locator(
                genesis_id="g" * 8, domain_id="d" * 8, object_id="o" * 8, revision_id="r" * 8,
                storage_state_id="s" * 8, tier="secured", policy_class_id="c", required_policy="organization")
        raise VaultSealerNotReady("audience has no secured layer yet: deposit this secret once "
                                  "through Central, which mints it in your browser, or ask a member to")
    monkeypatch.setattr(settings_ops, "_vault_sealer", sealer)
    client = TestClient(Starlette(routes=vault_routes.ROUTES))
    response = client.post("/api/vault/org-seal", json={"name": "scale.ssh", "value": "v",
                                                        "tier": "secured"})
    assert response.status_code == 409, response.text
    assert "through Central" in response.text
    assert len(seals) == 2                         # both stages of the real path ran
    assert settings_ops.read_owned_set(ORG_VAULT_SECURED_SET_ID, org=SIGNING_ORG).members == []
