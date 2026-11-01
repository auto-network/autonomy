"""End-to-end R6 proof: a kicked-out member cannot read a rewritten org secret.

Founds an organization, invites a second member, vaults a secret through the
REAL production sealer, proves both members can read it, removes one member,
rewrites the secret, and proves only the remaining member can read the new
value.

This is the crib's R6 (``1e005d5c-c11`` §revocation, line 167): a generation's
grant goes to the *current domain principals'* current credentials, so a
removed member gets no grant for the generation minted after their removal and
cannot open the rewritten secret. If the sealer instead grants to every
credential ever stored (``accepted_credentials()``), the removed member is
still granted the new generation and reads the rewrite — this test fails, which
is the bug.
"""

from __future__ import annotations

from tools.network.storagekit.keycontrol import KeyControlStore
from tools.vault.key_holder import VaultKeyCache, _scoped_db
from tools.vault.key_sealer import build_vault_sealer
from tools.vault.tests.org_vault_harness import (
    ORG,
    TEST_SET,
    World,
    _admission_dashboard,
    _ledger_provider,
    _member_reads,
    _publish,
)


def test_a_remint_grants_two_surviving_members_in_one_mint(tmp_path, monkeypatch):
    """The n=2 recipient-set proof: one mint seals to TWO simultaneous members.

    ``member_credentials`` has only ever produced a single-recipient
    set in every prior end-to-end run (the R6 test seals before the second
    member joins and again after he is removed). This test forces the mint to
    run while two members are simultaneously current: found with Alice, admit
    Bob and Carol with head-grant expansion, remove Carol, then rewrite. The
    generation minted by that rewrite must be granted by the SEALER to both
    survivors — Bob's read must succeed with no expansion call for the new
    generation — and Carol must be excluded.
    """
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)

    world = World(member_count=1)
    alice = world.member(0)
    alice_kem = world.principals[alice.public_hex]["kem_private"]
    with KeyControlStore(_scoped_db(TEST_SET, ORG)) as kc:
        kc.accept_credential(world.principals[alice.public_hex]["credential"])

    cache = VaultKeyCache()
    seal = build_vault_sealer(cache, lambda org: alice, _ledger_provider(world))

    loc1 = seal(
        set_id=TEST_SET, schema_revision=1, key="github.token",
        setting_id="s-1", payload={"value": "secret-one"}, tier="audited", org=ORG,
    )
    assert _member_reads(loc1, alice_kem) == {"value": "secret-one"}
    provision = _admission_dashboard(monkeypatch, world, alice, cache)

    # Admit Bob and Carol; both receive the current head by expansion only.
    bob = world.admit(seed_index=40)
    bob_kem = world.principals[bob.public_hex]["kem_private"]
    carol = world.admit(seed_index=41)
    carol_kem = world.principals[carol.public_hex]["kem_private"]
    _publish(world, bob)
    _publish(world, carol)
    assert provision() == 2
    assert _member_reads(loc1, bob_kem) == {"value": "secret-one"}
    assert _member_reads(loc1, carol_kem) == {"value": "secret-one"}

    # Remove Carol; the rewrite's mint must cover BOTH survivors at once.
    world.remove(carol)
    loc2 = seal(
        set_id=TEST_SET, schema_revision=1, key="github.token",
        setting_id="s-2", payload={"value": "secret-two"}, tier="audited", org=ORG,
    )

    assert _member_reads(loc2, alice_kem) == {"value": "secret-two"}, (
        "the sealing member must read the rewrite"
    )
    assert _member_reads(loc2, bob_kem) == {"value": "secret-two"}, (
        "BUG (n=2 mint unproven): the second current member did not receive a "
        "grant from the mint itself — the recipient set was not computed over "
        "both simultaneous members"
    )
    assert _member_reads(loc2, carol_kem) != {"value": "secret-two"}, (
        "the removed member must not read a rewrite minted after her removal"
    )


def test_a_kicked_out_member_cannot_read_a_rewritten_org_secret(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)

    # 1. Found the org with ONE member, Alice.
    world = World(member_count=1)
    alice = world.member(0)
    alice_kem = world.principals[alice.public_hex]["kem_private"]
    with KeyControlStore(_scoped_db(TEST_SET, ORG)) as kc:
        kc.accept_credential(world.principals[alice.public_hex]["credential"])

    cache = VaultKeyCache()
    seal = build_vault_sealer(cache, lambda org: alice, _ledger_provider(world))

    # 2. Vault a secret BEFORE the second member exists; 3. Alice reads it.
    loc1 = seal(
        set_id=TEST_SET, schema_revision=1, key="github.token",
        setting_id="s-1", payload={"value": "secret-one"}, tier="audited", org=ORG,
    )
    assert _member_reads(loc1, alice_kem) == {"value": "secret-one"}
    provision = _admission_dashboard(monkeypatch, world, alice, cache)

    # 4. NOW invite Bob, after the secret already exists. Enroll + provision him
    #    the current head (expansion) through the admission helper.
    bob = world.admit(seed_index=40)
    bob_kem = world.principals[bob.public_hex]["kem_private"]
    _publish(world, bob)
    assert _member_reads(loc1, bob_kem) is None, "admitted but not yet provisioned"
    assert provision() == 1

    # 5. Bob — who joined AFTER it was vaulted — can read the existing secret.
    assert _member_reads(loc1, bob_kem) == {"value": "secret-one"}, (
        "a member invited after the secret was vaulted should read it"
    )

    # 6. Kick Bob out (a frontier-advancing org contraction).
    world.remove(bob)

    # 7. Rewrite the secret — mints a NEW generation covering the removal.
    loc2 = seal(
        set_id=TEST_SET, schema_revision=1, key="github.token",
        setting_id="s-2", payload={"value": "secret-two"}, tier="audited", org=ORG,
    )

    # 8. Only Alice reads the rewrite. Bob was removed before it was written.
    assert _member_reads(loc2, alice_kem) == {"value": "secret-two"}, (
        "the remaining member must still read the rewrite"
    )
    assert _member_reads(loc2, bob_kem) != {"value": "secret-two"}, (
        "BUG (R6 violated): the kicked-out member read the rewritten secret — "
        "the new generation was granted to their stored credential instead of "
        "only to current members"
    )


def _founded(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)
    world = World(member_count=1)
    alice = world.member(0)
    _publish(world, alice)
    cache = VaultKeyCache()
    seal = build_vault_sealer(cache, lambda org: alice, _ledger_provider(world))
    return world, alice, cache, seal


def _write(seal, setting_id, value):
    return seal(
        set_id=TEST_SET, schema_revision=1, key="github.token",
        setting_id=setting_id, payload={"value": value}, tier="audited", org=ORG,
    )


def test_m3_a_member_admitted_before_a_write_reads_it(tmp_path, monkeypatch):
    """M3: admitted (and provisioned) first, then a secret is written."""
    world, alice, cache, seal = _founded(tmp_path, monkeypatch)
    _write(seal, "s-0", "founding")  # the organization's first generation
    provision = _admission_dashboard(monkeypatch, world, alice, cache)

    bob = world.admit(seed_index=40)
    bob_kem = world.principals[bob.public_hex]["kem_private"]
    _publish(world, bob)
    assert provision() == 1
    assert provision() == 0, "a provisioned member is not granted twice"

    loc = _write(seal, "s-1", "after-admission")
    assert _member_reads(loc, bob_kem) == {"value": "after-admission"}


def test_m8_a_readmitted_member_reads_generations_minted_while_removed(tmp_path, monkeypatch):
    """M8, FULL history: re-admission grants the current head, whose bridges
    reach every ancestor, including the generation minted while removed."""
    world, alice, cache, seal = _founded(tmp_path, monkeypatch)
    loc1 = _write(seal, "s-1", "before-removal")
    provision = _admission_dashboard(monkeypatch, world, alice, cache)

    bob = world.admit(seed_index=40)
    bob_kem = world.principals[bob.public_hex]["kem_private"]
    _publish(world, bob)
    assert provision() == 1

    world.remove(bob)
    loc2 = _write(seal, "s-2", "while-removed")  # mints a generation Bob is not granted
    assert _member_reads(loc2, bob_kem) is None
    assert provision() == 0, "a removed member is not provisioned"

    # Re-admit the SAME persona with a fresh invite and claim.
    invite_key = type(bob).generate()
    invite_id = world.sim.invite(world.sim.root, "member", invite_key=invite_key)
    world.claims[bob.public_hex] = world.sim.claim(invite_id, invite_key, bob)
    assert provision() == 1

    assert _member_reads(loc1, bob_kem) == {"value": "before-removal"}
    assert _member_reads(loc2, bob_kem) == {"value": "while-removed"}
    loc3 = _write(seal, "s-3", "after-readmission")
    assert _member_reads(loc3, bob_kem) == {"value": "after-readmission"}
