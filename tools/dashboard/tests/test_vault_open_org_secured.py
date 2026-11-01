"""auto-r2lpw.9: an organization secured secret opens in the requesting
member's browser (graph://52d41773-fb9 §7.2 flow 4).

The dashboard removes the storage-state wrap with its held generation keys
and serves the still class-sealed content key with the audience's frozen
generation; the browser opens root → ORG persona anchor → generation wrap →
class key → content key; only that revision's content key crosses back, and
the dashboard opens the body (row 3). One path for the organization and a
secret group (row 8)."""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.dashboard import vault_open_approvals as voa
from tools.graph.schemas.vault_credential import ORG_VAULT_SECURED_SET_ID as SET_ID
from tools.network.storagekit.keycontrol import KeyControlStore
from tools.vault import org_secured_layer
from tools.vault.key_holder import VaultKeyCache, _scoped_db, build_key_holder
from tools.vault.key_sealer import build_vault_sealer
from tools.vault.policy_class import (
    ORGANIZATION_POLICY,
    Generation,
    PolicyClassRecord,
    _mint_generation,
    open_cek,
)
from tools.vault.recipients import ORGANIZATION_PERSONA_RECIPIENT, PublishedRecipient
from tools.vault.root_anchor import org_persona_class_recipient
from tools.vault.storage_object import open_revision, open_revision_for_member
from tools.vault.unlock import open_generation_keys

ORG = "acme"
GROUP = "9" * 64


def _record(class_id, holders):
    generation = _mint_generation(ORGANIZATION_POLICY, [PublishedRecipient(
        persona, ORGANIZATION_PERSONA_RECIPIENT, org_persona_class_recipient(seed)[1])
        for persona, seed in holders], class_id, "g1", os.urandom(32))
    return PolicyClassRecord(class_id=class_id, policy=ORGANIZATION_POLICY,
                             generations=(generation,), created_at="t")


# ── the frozen class and the browser's ceremony ──────────────────────────


@pytest.mark.parametrize("audience", ["c" * 64, GROUP])          # the organization, a group
def test_an_organization_class_is_the_audiences_and_its_ceremony_names_the_genesis(
        monkeypatch, audience):
    record = _record(audience, [("a" * 64, os.urandom(32))])
    asked = []
    monkeypatch.setattr(org_secured_layer, "current_class",
                        lambda org, class_id: asked.append((org, class_id)) or record)
    from tools.dashboard import vault_seal_central
    monkeypatch.setattr(vault_seal_central, "organization_fold",
                        lambda org: SimpleNamespace(genesis_id="c" * 64))
    snapshot, _ = voa._class_snapshot(audience, ORG, gen_id="g1")
    assert asked == [(ORG, audience)]
    assert snapshot["policy"] == ORGANIZATION_POLICY and snapshot["genesis_id"] == "c" * 64
    assert snapshot["generation"]["gen_id"] == "g1"
    monkeypatch.setattr(voa, "_root_opener", lambda expected: {"root": "inputs"})
    assert voa._ceremony_bootstrap(snapshot, ORG) == {
        "v": 3, "genesis_id": "c" * 64, "root": {"root": "inputs"}}


# ── L2: a production-sealer record, opened by each member's own anchor ────


def _world(tmp_path, monkeypatch):
    sk = Path(__file__).resolve().parents[2] / "network" / "storagekit" / "tests"
    if "sk_org_conftest" not in sys.modules:
        sys.path.insert(0, str(sk))
        spec = importlib.util.spec_from_file_location("sk_org_conftest", sk / "conftest.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules["sk_org_conftest"] = module
        spec.loader.exec_module(module)
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir()
    return sys.modules["sk_org_conftest"].World(member_count=1)


def _storage_reads(locator, kem_private):
    with KeyControlStore(_scoped_db(SET_ID, ORG)) as kc:
        gens = open_generation_keys(kem_private, kc.accepted_grants(), kc.states)
    cache = VaultKeyCache()
    for state_id, key in gens.items():
        cache.add(state_id, key)
    control = build_key_holder(cache)(set_id=SET_ID, org=ORG)
    return control


def test_each_member_opens_with_their_own_anchor_and_membership_alone_does_not(
        tmp_path, monkeypatch):
    """S3 (membership alone cannot open) and S4 (each member opens with their
    own root unlock, no other member's factor involved)."""
    from tools.network.storagekit import distribution

    world = _world(tmp_path, monkeypatch)
    alice = world.member(0)
    bob = world.admit(seed_index=40)
    alice_seed, bob_seed = os.urandom(32), os.urandom(32)
    with KeyControlStore(_scoped_db(SET_ID, ORG)) as kc:
        for m in (alice, bob):
            kc.accept_credential(world.principals[m.public_hex]["credential"])
    record = _record(world.fold().genesis_id,
                     [(alice.public_hex, alice_seed), (bob.public_hex, bob_seed)])
    monkeypatch.setattr(org_secured_layer, "current_class", lambda org, aid, fold_at=None: record)
    cache = VaultKeyCache()
    seal = build_vault_sealer(cache, lambda org: alice, lambda _s, _o: (
        world.fold(), lambda heads: world.fold(heads=list(heads)), world.ancestry))
    locator = seal(set_id=SET_ID, schema_revision=1, key="scale.ssh", setting_id="s-1",
                   payload={"value": "ssh-key"}, tier="secured", org=ORG)
    state = next(iter(cache.secrets))
    with KeyControlStore(_scoped_db(SET_ID, ORG)) as kc:
        descriptor = kc.states[state]
    grant = distribution.grant_current_head(alice, descriptor.domain_id,
                                            world.principals[bob.public_hex]["credential"],
                                            descriptor, cache.secrets[state], world.frontier())
    with KeyControlStore(_scoped_db(SET_ID, ORG)) as kc:
        kc.accept_grant(grant)

    from tools.dashboard import vault_seal_central
    from tools.vault.storage_object import parse_locator
    monkeypatch.setattr(vault_seal_central, "organization_fold", lambda org: world.fold())
    reference = parse_locator(locator)
    for member, seed in ((alice, alice_seed), (bob, bob_seed)):
        control = _storage_reads(locator, world.principals[member.public_hex]["kem_private"])
        sealed = open_revision_for_member(locator, holdings=control.holdings,
                                          content_store=control.content_store)
        # The class the release freezes for this row: the audience's, from the
        # organization store (auto-r2lpw.9), at the generation the row names.
        snapshot, record = voa._class_snapshot(sealed.policy_class_id, ORG,
                                               gen_id=sealed.sealed_cek["gen_id"])
        assert snapshot["policy"] == ORGANIZATION_POLICY
        # Membership (the storage grant) yields only the still-sealed key.
        with pytest.raises(Exception):
            open_cek(record, {}, sealed.sealed_cek, genesis_id=reference["genesis_id"],
                     setting_name=reference["object_id"], required_policy=ORGANIZATION_POLICY)
        cek = open_cek(record, {member.public_hex: seed}, sealed.sealed_cek,
                       genesis_id=reference["genesis_id"], setting_name=reference["object_id"],
                       required_policy=ORGANIZATION_POLICY)
        assert open_revision(locator, holdings=control.holdings, content_store=control.content_store,
                             content_key=cek) == {"value": "ssh-key"}
