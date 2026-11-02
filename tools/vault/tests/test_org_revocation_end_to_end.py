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

import shutil

import pytest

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
    invite_id = world.sim.invite(world.sim.root, "member", invite_key=bob)
    world.claims[bob.public_hex] = world.sim.claim(invite_id, bob, bob)
    assert provision() == 1

    assert _member_reads(loc1, bob_kem) == {"value": "before-removal"}
    assert _member_reads(loc2, bob_kem) == {"value": "while-removed"}
    loc3 = _write(seal, "s-3", "after-readmission")
    assert _member_reads(loc3, bob_kem) == {"value": "after-readmission"}


# ── the organization lifecycle, at L2 (auto-r2lpw.13) ────────────────────────
#
# Appendix A coverage (graph://52d41773-fb9; bead auto-r2lpw.13). Each row is
# exercised by run_lifecycle here (L2 below; L3 in
# tools/dashboard/tests/membership_sim/test_org_vault_lifecycle.py), or names
# the test or run that covers it. O founds the organization through production
# founding; the secured layer is minted, extended and cycled by the browser's
# own secured-layer.js through node, against the real vault routes.
#
#   M1  here: each member opens what its audiences hold after the first writes
#   M2  here: C reads the audited secret written before C joined
#   M3  here: org.later, written after C's admission; also test_m3_... above
#   M4  here: resealed revisions after B's removal; test_a_kicked_out_... above
#   M5  here: new secrets after B's removal (org.by-a, org.by-c)
#   M6  here: B's storage keys still open the audited revision sealed before
#       the removal, and the generations B held still wrap B (removal is
#       future-only, §5.6: they are not rewritten)
#   M7  test_a_remint_grants_two_surviving_members_in_one_mint (above)
#   M8  here: re-admitted B opens everything, including what was sealed while away
#   M9  moved to auto-biqme (credential rotation; coordinator ruling, 2026-11-01)
#   M10 here: A's second machine writes with its own delegate; every member reads
#   M11 a secret group lives inside the group (graph://912cc9da-fb3 §2b);
#       removal from the organization cascades out of it:
#       tools/network/storagekit/tests/test_private_groups.py::test_org_removal_cascades_into_the_private_group_and_an_offline_member_heals
#   M12 here: two dashboards, unlocked at the same point, write after B's
#       removal; every current member reads both values, B neither
#   M13 here: C's dashboard, cold, releases nothing through the production read
#       path and fails closed; after the unlock fills the same cache it releases
#   M14 tools/vault/tests/test_private_storage_domain.py::test_m14_and_s9_for_a_private_group_at_l2
#       (org_vault_harness.run_private_group; L3 in
#       tools/dashboard/tests/membership_sim/test_org_vault_private_group.py)
#   S1  here: each audience's first generation, minted by the browser's
#       ensureGeneration, wraps exactly its members, O the founder included
#       (founded with a version-2 credential, auto-j7zm6), and O opens the
#       organization's secured secret before and after B's removal
#   S2  here (persona-signed deposits); root locked:
#       tools/graph/tests/test_persona_signed_writes.py::test_root_locked_write_is_refused_with_a_delegate_held
#   S3  tools/dashboard/tests/test_vault_open_org_secured.py::test_each_member_opens_with_their_own_anchor_and_membership_alone_does_not
#   S4  here: each member opens with its own anchor
#   S5  here: C opens the secured organization secret written before C joined
#   S6  here: a new generation per audience after B's removal, and B's factor
#       opens no secured revision sealed after it, even with storage access
#   S7  here: A's root under one password, then two, then the first revoked;
#       each opens A's anchor and the secured secret; the revoked one opens nothing
#   S8  tools/dashboard/tests/test_secured_body_open_crossimpl.py::test_organization_header_body_opens
#   S9  tools/vault/tests/test_private_storage_domain.py::test_m14_and_s9_for_a_private_group_at_l2:
#       B opens the group's secrets, C neither opens nor writes them, the
#       non-admin event, the add with full history, the removal and reseal
#   S10 here, dashboard side: no request the vault routes received during the
#       browser ceremonies carried a root seed, anchor seed, recipient or KEM
#       private key, or class key, and generation rows carry only their schema's
#       fields; browser side: tools/dashboard/tests/secured_layer_ceremony.test.mjs
#   S11 generations: tools/graph/tests/test_organization_secret_authority.py;
#       a forged or outsider row in a group:
#       tools/vault/tests/test_private_group_content.py::test_a_forged_or_outsider_row_is_ignored;
#       admins who left:
#       tools/network/storagekit/tests/test_groups.py::test_an_admin_who_left_the_organization_cannot_change_the_group;
#       the last-member warning: tools/dashboard/tests/org_membership_remove.test.mjs,
#       "the fixed orphan warning shows exactly when orphans_if_removed is true"
#       (auto-r2lpw.18, master ccbd4359b)
#   A1  tools/dashboard/tests/test_vault_org_seal.py::test_an_audited_org_seal_stores_for_the_organization
#   A2  tools/dashboard/tests/test_vault_seal_central.py::test_an_organization_scope_deposit_lands_in_the_organization_store
#   A3  tools/vault/tests/test_private_group_content.py::test_a_member_writes_on_the_augmented_fold_and_a_non_member_cannot;
#       the rest:
#       tools/graph/tests/test_organization_secret_authority.py,
#       tools/network/fleet_sync/tests/test_organization_secret_ingest.py
#   A4  the row lands on the other machine:
#       tools/network/fleet_sync/tests/test_organization_secret_ingest.py; opened
#       there: no test yet, the two-machine live run auto-r2lpw.14 (§8: "one L5
#       run of ... A4 on two machines")
#   A5  agents/tests/test_session_launcher.py::test_a_vault_link_rides_the_signin_carrier_and_runs_before_the_images_entrypoint
#   A6  tools/dashboard/tests/test_vaulted_reads.py::test_no_caller_reads_a_vaulted_payload_on_any_settings_route
#   A7  tools/graph/tests/test_vault_cmd.py::test_unscoped_read_prefers_the_org_vault
#   A8  covered by auto-gjr3i's operational run (the migration is operational
#       work; no code path to test here)
#   A9  tools/dashboard/tests/test_vault_access.py::test_in_session_delivery_refuses_a_dashboard_secret,
#       tools/dashboard/tests/test_vault_seal_central.py::test_a_defined_name_renders_its_definition_and_freezes_its_destination


def test_the_organization_lifecycle_at_l2(tmp_path, monkeypatch):
    """Every kind of secret through one membership ledger, in process with
    the production sealer and the browser's secured-layer module through
    node (graph://52d41773-fb9 §8; the steps and their Appendix A rows are
    in org_vault_harness.run_lifecycle)."""
    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    from tools.graph import settings_ops
    from tools.vault.tests.org_vault_harness import LifecycleOrg, run_lifecycle

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    org = LifecycleOrg(tmp_path, monkeypatch)
    try:
        run_lifecycle(org)
    finally:
        org.close()
        settings_ops.set_personal_delegate_audited_key(None)
        from tools.graph.db import GraphDB
        GraphDB.close_all_pooled()


def test_one_person_in_two_organizations_publishes_unlinkable_recipients():
    """Row 18 (graph://52d41773-fb9 §4): the same root, a member of two
    organizations, publishes a different ORG persona class recipient in each,
    so the two memberships cannot be linked by it."""
    from tools.network.idkit import KeyPair
    from tools.vault.root_anchor import create_org_persona_anchor, org_persona_class_recipient

    root = KeyPair.generate()
    seeds = [create_org_persona_anchor(root, genesis_id=g * 64, created_at="2026-11-01T00:00:00Z")[1]
             for g in ("a", "b")]
    first, second = (org_persona_class_recipient(seed)[1] for seed in seeds)
    assert first != second
