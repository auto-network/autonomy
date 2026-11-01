"""auto-r2lpw.7: an organization's audited secrets are rows of its own store
(``autonomy.org.vault.audited``, graph://52d41773-fb9 §7.1). The production
sealer seals them to the organization's key generations, so every current
member opens one, and any current member may replace one (§5.7, operator
decision 2 of 2026-10-31).

The member harness mirrors test_org_harness_accounts_vault.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

from tools.graph.schemas import registry
from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID as SET_ID
from tools.network.storagekit.keycontrol import KeyControlStore
from tools.vault.key_holder import VaultKeyCache, _scoped_db, build_key_holder
from tools.vault.key_sealer import build_vault_sealer
from tools.vault.storage_object import open_revision
from tools.vault.unlock import open_generation_keys

_SK = Path(__file__).resolve().parents[2] / "network" / "storagekit" / "tests"
if "sk_org_conftest" not in sys.modules:
    sys.path.insert(0, str(_SK))
    _spec = importlib.util.spec_from_file_location("sk_org_conftest", _SK / "conftest.py")
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules["sk_org_conftest"] = _mod
    _spec.loader.exec_module(_mod)
World = sys.modules["sk_org_conftest"].World

ORG = "acme"
KEY = "jira.token"


def _ledger_provider(world):
    def provider(_set_id, _org):
        return world.fold(), lambda heads: world.fold(heads=list(heads)), world.ancestry
    return provider


def _member_reads(locator, kem_private):
    with KeyControlStore(_scoped_db(SET_ID, ORG)) as kc:
        gens = open_generation_keys(kem_private, kc.accepted_grants(), kc.states)
    cache = VaultKeyCache()
    for state_id, generation_key in gens.items():
        cache.add(state_id, generation_key)
    control = build_key_holder(cache)(set_id=SET_ID, org=ORG)
    try:
        return open_revision(locator, holdings=control.holdings,
                             content_store=control.content_store)
    except Exception:
        return None


def _grant_head(world, grantor, credential, cache, state):
    from tools.network.storagekit import distribution

    with KeyControlStore(_scoped_db(SET_ID, ORG)) as kc:
        descriptor = kc.states[state]
    grant = distribution.grant_current_head(
        grantor, descriptor.domain_id, credential, descriptor,
        cache.secrets[state], world.frontier())
    with KeyControlStore(_scoped_db(SET_ID, ORG)) as kc:
        kc.accept_grant(grant)


def test_the_set_is_an_organization_audited_vault_signed_by_the_delegate():
    assert registry.declared_home(SET_ID) == "organization"
    assert registry.declared_vault_tier(SET_ID) == "audited"
    assert registry.signer_declaration(SET_ID, 1) == {"tier": "delegate", "explicit": True}
    # The store is the organization's: the key is the bare credential name.
    assert registry.declared_org_writeback_key_strategy(SET_ID) is None


def test_a_second_member_opens_the_secret_and_may_replace_it(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)

    world = World(member_count=1)
    alice = world.member(0)
    alice_kem = world.principals[alice.public_hex]["kem_private"]
    with KeyControlStore(_scoped_db(SET_ID, ORG)) as kc:
        kc.accept_credential(world.principals[alice.public_hex]["credential"])
    alice_cache = VaultKeyCache()
    alice_seal = build_vault_sealer(alice_cache, lambda org: alice, _ledger_provider(world))

    loc1 = alice_seal(set_id=SET_ID, schema_revision=1, key=KEY, setting_id="s-1",
                      payload={"value": "v1"}, tier="audited", org=ORG)
    head = next(iter(alice_cache.secrets))

    bob = world.admit(seed_index=40)
    bob_kem = world.principals[bob.public_hex]["kem_private"]
    with KeyControlStore(_scoped_db(SET_ID, ORG)) as kc:
        kc.accept_credential(world.principals[bob.public_hex]["credential"])
    _grant_head(world, alice, world.principals[bob.public_hex]["credential"], alice_cache, head)

    # Every current member reads the secret the founder wrote (row 1).
    assert _member_reads(loc1, alice_kem) == {"value": "v1"}
    assert _member_reads(loc1, bob_kem) == {"value": "v1"}

    # Bob, a current member, replaces it with his own sealer; both read the new
    # value (row 13: "any current member" may replace an audited secret).
    with KeyControlStore(_scoped_db(SET_ID, ORG)) as kc:
        bob_gens = open_generation_keys(bob_kem, kc.accepted_grants(), kc.states)
    bob_cache = VaultKeyCache()
    for state_id, generation_key in bob_gens.items():
        bob_cache.add(state_id, generation_key)
    bob_seal = build_vault_sealer(bob_cache, lambda org: bob, _ledger_provider(world))
    loc2 = bob_seal(set_id=SET_ID, schema_revision=1, key=KEY, setting_id="s-2",
                    payload={"value": "v2"}, tier="audited", org=ORG)
    assert _member_reads(loc2, alice_kem) == {"value": "v2"}
    assert _member_reads(loc2, bob_kem) == {"value": "v2"}
