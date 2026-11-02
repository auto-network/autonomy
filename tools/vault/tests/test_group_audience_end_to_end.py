"""Secret groups as audiences, end to end through the production sealer (L2).

Decision note ``graph://52d41773-fb9`` Appendix A rows S9 (audited half),
M14 and the group half of S11: a chartered group is an audience exactly like
the organization. The REAL ``build_vault_sealer`` seals into the group's
storage domain, the REAL ``provision_organization_members`` grants its
members, and members open through the login-recovery path. Group events are
ledger events signed with the World's member keys (the browser signing path
is auto-bwfsh). Charters here are PUBLIC (``public_charter``), the placement
retired by B10; private groups are test_private_group_audience.py. The secured half and replacement/deletion authority belong to
auto-189ri and auto-r2lpw.11.
"""

from __future__ import annotations

import pytest

from tools.network.ledger import LedgerStore
from tools.network.ledger.events import make_event
from tools.network.ledger.hlc import HLC
from tools.network.storagekit import credentials
from tools.network.storagekit.errors import StorageError
from tools.network.storagekit.groups import (
    group_content_domain_id,
    ledger_payload,
    make_group_event,
)
from tools.dashboard.tests._member_removal_kit import public_charter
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

HLC0 = (1_800_000_000_000, 0)


@pytest.fixture
def org(tmp_path, monkeypatch):
    """Alice, Bob and Carol in one organization; Alice charters {Alice, Bob}."""
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)
    world = World(member_count=3)
    alice, bob, carol = (world.member(i) for i in range(3))
    for persona in (alice, bob, carol):
        _publish(world, persona)
    charter = public_charter(
        alice, "ScaleHarness", [alice.public_hex],
        [alice.public_hex, bob.public_hex], HLC0, description="the scale team",
    )
    world.sim.emit(alice, ledger_payload(charter))
    cache = VaultKeyCache()
    seal = build_vault_sealer(cache, lambda _org: alice, _ledger_provider(world))
    provision = _admission_dashboard(monkeypatch, world, alice, cache)
    return world, alice, bob, carol, charter, seal, provision


def _kem(world, persona):
    return world.principals[persona.public_hex]["kem_private"]


def _write(seal, setting_id, value, *, group_id, key="scale.key"):
    return seal(
        set_id=TEST_SET, schema_revision=1, key=key, setting_id=setting_id,
        payload={"value": value}, tier="audited", org=ORG, group_id=group_id,
    )


def _change(world, author, charter, op, subject, hlc):
    record = make_group_event(author, charter, op, subject.public_hex, hlc)
    return world.sim.emit(author, ledger_payload(record))


def _group_grant_recipients(world, charter):
    domain = group_content_domain_id(world.gen, charter.group_id)
    with KeyControlStore(_scoped_db(TEST_SET, ORG)) as kc:
        states = kc.states
        return {
            grant.recipient_kem_key_id
            for grant in kc.accepted_grants()
            if states[grant.storage_state_id].domain_id == domain
        }


def _kem_id(world, persona):
    return world.principals[persona.public_hex]["credential"].kem_key_id


def test_s9_a_group_secret_reaches_its_members_and_only_its_members(org):
    world, alice, bob, carol, charter, seal, provision = org
    loc1 = _write(seal, "g-1", "harness-v1", group_id=charter.group_id)
    assert provision() == 0, "the mint itself granted Bob, the other group member"

    assert _member_reads(loc1, _kem(world, alice)) == {"value": "harness-v1"}
    assert _member_reads(loc1, _kem(world, bob)) == {"value": "harness-v1"}
    assert _member_reads(loc1, _kem(world, carol)) is None
    assert _kem_id(world, carol) not in _group_grant_recipients(world, charter), (
        "an organization member outside the group receives no grant for its domain"
    )

    # Decision 7: only a group's members write into its domain.
    carol_seal = build_vault_sealer(
        VaultKeyCache(), lambda _org: carol, _ledger_provider(world)
    )
    with pytest.raises(StorageError):
        _write(carol_seal, "g-c", "carols", group_id=charter.group_id, key="carol.key")


def test_s9_a_group_add_opens_the_full_history(org):
    world, alice, bob, carol, charter, seal, provision = org
    loc1 = _write(seal, "g-1", "harness-v1", group_id=charter.group_id)
    provision()
    assert _member_reads(loc1, _kem(world, carol)) is None

    _change(world, alice, charter, "add", carol, (HLC0[0] + 1, 0))
    assert provision() == 1, "the same provisioning call grants the newcomer"
    assert _member_reads(loc1, _kem(world, carol)) == {"value": "harness-v1"}
    loc2 = _write(seal, "g-2", "harness-v2", group_id=charter.group_id)
    assert _member_reads(loc2, _kem(world, carol)) == {"value": "harness-v2"}


def test_m14_s9_a_group_removal_remints_on_the_next_write(org):
    """M14: after a group remove of Bob (who stays in the organization) the
    next write mints a new storage generation not granted to him — with no
    hand re-mint. Future-only: Bob keeps what was sealed before."""
    world, alice, bob, carol, charter, seal, provision = org
    loc1 = _write(seal, "g-1", "harness-v1", group_id=charter.group_id)
    provision()

    _change(world, alice, charter, "remove", bob, (HLC0[0] + 1, 0))
    assert bob.public_hex in {m.persona for m in world.fold().members.values()}
    loc2 = _write(seal, "g-2", "harness-v2", group_id=charter.group_id)  # reseal
    loc3 = _write(seal, "g-3", "fresh", group_id=charter.group_id, key="new.key")

    from tools.vault.storage_object import parse_locator

    assert parse_locator(loc2)["storage_state_id"] != parse_locator(loc1)["storage_state_id"]
    assert _member_reads(loc1, _kem(world, bob)) == {"value": "harness-v1"}
    assert _member_reads(loc2, _kem(world, bob)) is None
    assert _member_reads(loc3, _kem(world, bob)) is None
    assert _member_reads(loc2, _kem(world, alice)) == {"value": "harness-v2"}
    assert _member_reads(loc3, _kem(world, alice)) == {"value": "fresh"}
    assert provision() == 0, "a removed group member is not re-provisioned"


def test_a_group_write_leaves_the_organization_audience_alone(org):
    world, alice, bob, carol, charter, seal, provision = org
    org_loc = seal(
        set_id=TEST_SET, schema_revision=1, key="org.key", setting_id="o-1",
        payload={"value": "everyone"}, tier="audited", org=ORG,
    )
    group_loc = _write(seal, "g-1", "harness-v1", group_id=charter.group_id)
    provision()
    from tools.vault.storage_object import parse_locator

    assert parse_locator(group_loc)["domain_id"] != parse_locator(org_loc)["domain_id"]
    assert _member_reads(org_loc, _kem(world, carol)) == {"value": "everyone"}
    assert _member_reads(group_loc, _kem(world, carol)) is None


def test_rotation_reprovisions_every_audience_of_the_member(org):
    """Flow 7: a superseding credential is unprovisioned in every audience the
    member belongs to, and the one provisioning call grants it in each."""
    world, alice, bob, carol, charter, seal, provision = org
    org_loc = seal(
        set_id=TEST_SET, schema_revision=1, key="org.key", setting_id="o-1",
        payload={"value": "everyone"}, tier="audited", org=ORG,
    )
    group_loc = _write(seal, "g-1", "harness-v1", group_id=charter.group_id)
    provision()

    world.sim.emit(bob, {"type": "key.epoch", "persona": bob.public_hex})
    rotated, rotated_kem = credentials.build(
        bob, world.gen, bytes(range(200, 232)), sorted(world.sim.ledger.heads()), HLC0
    )
    with KeyControlStore(_scoped_db(TEST_SET, ORG)) as kc:
        kc.accept_credential(rotated)
    assert provision() == 2, "one grant per audience Bob belongs to"
    assert _member_reads(org_loc, rotated_kem) == {"value": "everyone"}
    assert _member_reads(group_loc, rotated_kem) == {"value": "harness-v1"}


def test_s11_a_forged_group_event_replicates_invalid_and_changes_nothing(org):
    """A group add by a non-admin, written directly into one replica's ledger:
    it replicates, both replicas mark it invalid with a named reason, no
    group's membership changes, and provisioning grants it nothing."""
    world, alice, bob, carol, charter, seal, provision = org
    loc1 = _write(seal, "g-1", "harness-v1", group_id=charter.group_id)
    provision()

    replica_a, replica_b = LedgerStore(), LedgerStore()
    history = [world.sim.ledger.get(i) for i in world.sim.ledger.all_ids()]
    replica_a.append_bundle(history)
    replica_b.append_bundle(history)

    forged = make_group_event(carol, charter, "add", carol.public_hex, (HLC0[0] + 5, 0))
    event = make_event(
        carol, ledger_payload(forged), sorted(replica_a.heads()), HLC(HLC0[0] + 5_000_000)
    )
    replica_a.append(event)  # straight into one replica's store
    from tools.network.ledger import sync_pair

    sync_pair(replica_a, replica_b)
    world.sim.ledger.add(event)  # the sealer's replica receives it too

    for replica in (replica_a, replica_b):
        fold = replica.fold()
        assert event.event_id in replica.ledger
        assert fold.valid[event.event_id] is False
        assert fold.reasons[event.event_id] == "group-unauthorized"
        assert fold.group_members(charter.group_id) == {alice.public_hex, bob.public_hex}
    assert provision() == 0
    assert _member_reads(loc1, _kem(world, carol)) is None


def test_s11_a_recharter_by_a_non_member_is_another_empty_group(org):
    """The hijack reproduction (operator 2026-10-28: a class must not be
    hijacked by a non-member). Bob, an organization member outside the group
    {Alice, Carol}, publishes a copy of its charter naming himself — with a
    carrier event id that sorts below the original's, which is what took the
    group over when the group id was chosen rather than derived. The copy is
    a different group; the original keeps its members, its key and its
    secret."""
    world, alice, bob, carol, _, seal, provision = org
    original = public_charter(
        alice, "Finance", [alice.public_hex],
        [alice.public_hex, carol.public_hex], HLC0, description="approvers",
    )
    original_event = world.sim.emit(alice, ledger_payload(original))
    loc = _write(seal, "f-1", "payroll", group_id=original.group_id, key="fin.key")
    provision()

    for attempt in range(64):
        copy = public_charter(
            bob, "Finance", [bob.public_hex], [bob.public_hex],
            (HLC0[0], attempt), description="approvers",
        )
        copy_event = world.sim.emit(bob, ledger_payload(copy))
        if copy_event < original_event:
            break
    assert copy_event < original_event

    fold = world.fold()
    assert copy.group_id != original.group_id
    assert fold.group_members(original.group_id) == {alice.public_hex, carol.public_hex}
    assert fold.group_members(copy.group_id) == {bob.public_hex}
    assert provision() == 0, "nothing in the original group is provisioned to Bob"
    assert _kem_id(world, bob) not in _group_grant_recipients(world, original)
    assert _member_reads(loc, _kem(world, bob)) is None
    assert _member_reads(loc, _kem(world, carol)) == {"value": "payroll"}
