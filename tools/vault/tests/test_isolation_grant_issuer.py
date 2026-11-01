"""Isolation: a generation key is only loaded if a member made it and a member granted it.

Finding N10 (bead auto-y6i0q): opening a grant at unlock never checks who
issued the grant or who minted the generation it carries.

The properties tested here:

- A generation minted by someone who is not a member of the organization is
  never loaded into a member's vault key cache, even when it reaches the
  member's key-control store with a well-formed grant addressed to the member.
- A member's next vault write is never sealed under a key that a non-member
  holds.

What is exercised: the production unlock and read path
(``key_holder.build_key_holder`` with an ``organization_kem_provider``, which
calls ``unlock.recover_organization_generations``) and the production sealer
(``key_sealer.build_vault_sealer``), on a real founded organization ledger
(the storagekit ``World`` harness) with real on-disk key-control and content
stores in a tmp dir. The forged descriptor and grant are put into the store
the way fleet sync delivers them: as raw rows in ``keycontrol_state`` and
``keycontrol_grant``. Fleet sync replicates both tables as immutable rows and
does not run ``accept_state`` on them.

What is not exercised: secret subgroups. ``groups.group_head_grants`` mints
group grants, but no production path seals Settings to a group yet, so the
group form of this finding is a code reading only.
"""

from __future__ import annotations

import sqlite3

import pytest

from tools.network.storagekit import capability, state as state_mod
from tools.network.storagekit.acceptance import loss_projection_digest
from tools.network.storagekit.keycontrol import KeyControlStore
from tools.network.idkit import KeyPair
from tools.vault.db_content_store import DbContentStore
from tools.vault.key_holder import VaultKeyCache, _scoped_db, build_key_holder
from tools.vault.key_sealer import build_vault_sealer
from tools.vault.storage_object import Holdings, open_revision
from tools.vault.tests.org_vault_harness import (
    ORG,
    TEST_SET,
    World,
    _ledger_provider,
    _member_reads,
    _publish,
)



@pytest.fixture
def org(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)
    world = World(member_count=1)
    alice = world.member(0)
    _publish(world, alice)
    cache = VaultKeyCache()
    seal = build_vault_sealer(cache, lambda _org: alice, _ledger_provider(world))
    return world, alice, cache, seal


def _write(seal, setting_id, value):
    return seal(
        set_id=TEST_SET, schema_revision=1, key="github.token",
        setting_id=setting_id, payload={"value": value}, tier="audited", org=ORG,
    )


def _alice_kem(world, alice):
    p = world.principals[alice.public_hex]
    return p["credential"].kem_key_id, p["kem_private"]


def _forge_generation(world, alice, outsider, *, below=None):
    """An outsider mints a generation for the organization's content domain
    and grants it to Alice's current credential. With *below*, grind the
    random nonce until the state id sorts below *below*, so the sealer's
    smallest-id selection would choose it."""
    fold = world.fold()
    while True:
        descriptor, secret = state_mod.generate(
            outsider, world.gen, world.dom, [], world.frontier(), [],
            loss_projection_digest(fold),
        )
        if below is None or descriptor.state_id < below:
            break
    grant = capability.issue(
        outsider,
        genesis_id=world.gen, domain_id=world.dom,
        storage_state_id=descriptor.state_id,
        recipient_credential=world.principals[alice.public_hex]["credential"],
        state_secret=secret,
        state_secret_commitment=descriptor.secret_commitment,
        authority_heads=world.frontier(),
    )
    return descriptor, secret, grant


def _deliver_by_sync(descriptor, grant):
    """Write the records as fleet sync materializes them: raw immutable rows."""
    path = _scoped_db(TEST_SET, ORG)
    KeyControlStore(path).close()  # schema exists
    conn = sqlite3.connect(str(path))
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO keycontrol_state(state_id, wire) VALUES (?, ?)",
            (descriptor.state_id, descriptor.to_json()),
        )
        conn.execute(
            "INSERT OR IGNORE INTO keycontrol_grant"
            "(grant_id, storage_state_id, recipient_kem_key_id, wire) VALUES (?, ?, ?, ?)",
            (grant.grant_id, grant.storage_state_id, grant.recipient_kem_key_id,
             grant.to_json()),
        )
    conn.close()


def _unlock_read(world, alice, cache):
    """Alice's dashboard reads an org vault Setting after unlock: the holder
    opens every newly available grant addressed to her KEM key."""
    kem_id, kem_private = _alice_kem(world, alice)
    holder = build_key_holder(
        cache, organization_kem_provider=lambda _genesis: {kem_id: kem_private},
        org_ledger_provider=lambda org: _ledger_provider(world)(TEST_SET, org))
    return holder(set_id=TEST_SET, org=ORG)


def test_unlock_does_not_load_a_generation_minted_and_granted_by_a_non_member(org):
    world, alice, cache, seal = org
    _write(seal, "s-1", "secret-one")
    outsider = KeyPair.generate()
    descriptor, _secret, grant = _forge_generation(world, alice, outsider)
    _deliver_by_sync(descriptor, grant)

    _unlock_read(world, alice, cache)

    assert descriptor.state_id not in cache.secrets, (
        "a member's unlock loaded a generation key minted and granted by a key "
        "that is not a member of the organization"
    )


def test_unlock_does_not_load_a_generation_a_member_minted_but_a_non_member_granted(org):
    """Issuer check on its own: the descriptor's creator is a member (a
    member's own key minted it), but the grant is signed by an outsider who
    was handed the secret. The grantor is not a member, so the grant gives
    nothing."""
    world, alice, cache, seal = org
    _write(seal, "s-1", "secret-one")
    outsider = KeyPair.generate()
    descriptor, secret = state_mod.generate(
        alice, world.gen, world.dom, [], world.frontier(), [],
        loss_projection_digest(world.fold()),
    )
    grant = capability.issue(
        outsider, genesis_id=world.gen, domain_id=world.dom,
        storage_state_id=descriptor.state_id,
        recipient_credential=world.principals[alice.public_hex]["credential"],
        state_secret=secret, state_secret_commitment=descriptor.secret_commitment,
        authority_heads=world.frontier(),
    )
    _deliver_by_sync(descriptor, grant)

    _unlock_read(world, alice, cache)

    assert descriptor.state_id not in cache.secrets, (
        "a member's unlock opened a grant signed by a key that is not a member"
    )


def test_a_members_next_vault_write_is_not_readable_by_a_non_member(org):
    """The consequence: once the forged generation is in Alice's cache, her
    sealer chooses it (smallest safe state id) for the next write, and the
    outsider, who knows its secret, reads the new secret from the replicated
    ciphertext."""
    world, alice, cache, seal = org
    _write(seal, "s-1", "secret-one")
    honest = min(cache.secrets)
    outsider = KeyPair.generate()
    descriptor, forged_secret, grant = _forge_generation(world, alice, outsider, below=honest)
    _deliver_by_sync(descriptor, grant)

    _unlock_read(world, alice, cache)
    loc = _write(seal, "s-2", "secret-two")

    # Alice still reads her own write.
    assert _member_reads(loc, _alice_kem(world, alice)[1]) == {"value": "secret-two"}

    path = _scoped_db(TEST_SET, ORG)
    with KeyControlStore(path) as kc, DbContentStore(path) as content:
        outsider_holdings = Holdings(
            secrets={descriptor.state_id: forged_secret},
            descriptors=kc.states,
            bridges=list(kc.accepted_bridges()),
        )
        try:
            read = open_revision(loc, holdings=outsider_holdings, content_store=content)
        except Exception:
            read = None
    assert read != {"value": "secret-two"}, (
        "a non-member read a member's newly written vault secret: the member's "
        "sealer used a generation key the non-member minted and granted"
    )
