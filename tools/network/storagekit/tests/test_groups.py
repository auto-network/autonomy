"""Secret groups on the organization ledger: replay(group events) ∩ roster.

Pins the operator-ratified subgroup properties (design
``graph://fe4499fa-0e9``) through the production path — ``group.charter``,
``group.add`` and ``group.remove`` ledger events folded by the real fold
(decision note ``graph://52d41773-fb9`` §5.2, §5.7, §7.1): temporal
independence, cascade on parent removal, the member-outside-the-org
unrepresentability, the admin-set admission predicate, a removed admin's
events, safety-biased ties, orphaned groups, the group domain's loss heads,
and key control accepting a group domain only for its members (§7.4).

Group events are signed directly with the World's member keys; the
browser signing path is auto-bwfsh.
"""

from __future__ import annotations

import dataclasses
import os

import pytest

from tools.network.idkit import KeyPair
from tools.network.ledger.errors import SchemaError
from tools.network.ledger.events import Event
from tools.network.ledger.projections import (
    build_loss_heads,
    organization_content_domain_id,
)
from tools.network.storagekit import acceptance, capability, distribution, state
from tools.network.storagekit.acceptance import (
    AuthorityError,
    DomainError,
    ScopeError,
    loss_projection_digest,
)
from tools.network.storagekit.groups import (
    audience_for_domain,
    create_charter,
    group_audience,
    group_content_domain_id,
    ledger_payload,
    make_group_event,
    replay_group,
    verify_charter,
)
from tools.network.ledger.fold import R_GROUP_PUBLIC_RETIRED
from tools.network.storagekit.errors import MalformedRecordError
from tools.network.storagekit.tests.conftest import World

HLC0 = (1_800_000_000_000, 0)
HLC1 = (1_800_000_000_001, 0)
HLC2 = (1_800_000_000_002, 0)


def _pub(world: World, index: int) -> str:
    return world.member(index).public_hex


def _charter(world: World, author: KeyPair, admins, members, *, parents=None, **kw):
    charter = create_charter(
        author, kw.pop("name", "infra"), admins, members, HLC0, **kw
    )
    event_id = world.sim.emit(author, ledger_payload(charter), parents=parents)
    return charter, event_id


def _change(world: World, author: KeyPair, charter, op, subject, hlc=HLC1, parents=None):
    record = make_group_event(author, charter, op, subject, hlc)
    return world.sim.emit(author, ledger_payload(record), parents=parents)


# -- membership ------------------------------------------------------------------------


def test_initial_members_intersect_the_parent_roster():
    world = World(member_count=3)
    alice, bob = _pub(world, 0), _pub(world, 1)
    outsider = KeyPair.generate().public_hex
    charter, _ = _charter(world, world.member(0), [alice], [alice, bob, outsider])
    assert world.fold().group_members(charter.group_id) == {alice, bob}


def test_temporal_independence_admits_a_later_org_joiner():
    world = World(member_count=2)
    alice = _pub(world, 0)
    charter, _ = _charter(world, world.member(0), [alice], [alice])
    # Carol joins the ORGANIZATION only after the charter exists.
    carol = world.admit(seed_index=70)
    _change(world, world.member(0), charter, "add", carol.public_hex)
    assert carol.public_hex in world.fold().group_members(charter.group_id), (
        "the genesis never needed to know a later joiner — the fold joins the "
        "two logs by reference at fold time"
    )


def test_org_removal_cascades_with_no_group_event():
    world = World(member_count=3)
    alice, bob = _pub(world, 0), _pub(world, 1)
    charter, _ = _charter(world, world.member(0), [alice], [alice, bob])
    assert bob in world.fold().group_members(charter.group_id)
    world.remove(world.member(1))
    fold = world.fold()
    assert bob not in fold.group_members(charter.group_id), (
        "membership is an intersection with the live parent, not a copy"
    )
    # The group's own log still references him; only the intersection dropped.
    view = fold.groups[charter.group_id]
    assert bob in replay_group(view.charter, view.events)


def test_a_non_org_member_is_unrepresentable():
    world = World(member_count=2)
    alice = _pub(world, 0)
    outsider = KeyPair.generate().public_hex
    charter, _ = _charter(world, world.member(0), [alice], [alice])
    event_id = _change(world, world.member(0), charter, "add", outsider)
    fold = world.fold()
    assert fold.valid[event_id]
    assert outsider not in fold.group_members(charter.group_id)


def test_remove_outranks_add_at_an_identical_hlc():
    world = World(member_count=3)
    alice, carol = _pub(world, 0), _pub(world, 2)
    charter, _ = _charter(world, world.member(0), [alice], [alice])
    add = make_group_event(world.member(0), charter, "add", carol, HLC1)
    remove = make_group_event(world.member(0), charter, "remove", carol, HLC1)
    for order in ([add, remove], [remove, add]):
        assert carol not in replay_group(charter, order)


def test_last_operation_per_subject_wins_across_hlcs():
    world = World(member_count=3)
    alice, carol = _pub(world, 0), _pub(world, 2)
    charter, _ = _charter(world, world.member(0), [alice], [alice])
    # The remove is appended to the ledger AFTER the add but carries the
    # earlier record HLC: replay order is the records', not arrival order.
    _change(world, world.member(0), charter, "add", carol, hlc=HLC1)
    _change(world, world.member(0), charter, "remove", carol, hlc=HLC0)
    assert carol in world.fold().group_members(charter.group_id)


def test_an_orphaned_group_stays_listed_with_no_members():
    """Flow 9: there is no group-delete event; the last member's removal
    leaves the group chartered with an empty membership."""
    world = World(member_count=2)
    alice, bob = _pub(world, 0), _pub(world, 1)
    charter, _ = _charter(world, world.member(0), [alice], [alice, bob])
    _change(world, world.member(0), charter, "remove", bob, hlc=HLC1)
    _change(world, world.member(0), charter, "remove", alice, hlc=HLC2)
    fold = world.fold()
    assert charter.group_id in fold.groups
    assert fold.group_members(charter.group_id) == frozenset()


# -- authority (S9, S11) ---------------------------------------------------------------


def test_an_edited_charter_copy_is_another_group():
    """An edited copy, signed by anyone, is another record and so another group."""
    world = World(member_count=3)
    alice, bob = _pub(world, 0), _pub(world, 1)
    charter, _ = _charter(world, world.member(0), [alice], [alice])
    copy, _ = _charter(world, world.member(1), [bob], [bob])
    fold = world.fold()
    assert copy.group_id != charter.group_id
    assert fold.group_members(charter.group_id) == {alice}
    assert fold.group_members(copy.group_id) == {bob}


def test_an_identical_charter_carried_by_another_event_changes_nothing():
    """A group is live if any event carrying its charter record is valid: a
    byte-identical copy re-carried by another member is the same group, with
    the same admins and members."""
    world = World(member_count=3)
    alice, bob = _pub(world, 0), _pub(world, 1)
    charter, _ = _charter(world, world.member(0), [alice], [alice, bob])
    again = world.sim.emit(world.member(1), ledger_payload(charter))
    fold = world.fold()
    assert fold.valid[again]
    assert list(fold.groups) == [charter.group_id]
    assert fold.group_members(charter.group_id) == {alice, bob}
    assert fold.groups[charter.group_id].charter.admins == (alice,)


def test_a_non_admins_event_is_invalid_and_changes_nothing():
    world = World(member_count=3)
    alice, carol = _pub(world, 0), _pub(world, 2)
    charter, _ = _charter(world, world.member(0), [alice], [alice])
    # Bob is a full organization member but not a charter admin.
    forged = _change(world, world.member(1), charter, "add", carol)
    fold = world.fold()
    assert fold.valid[forged] is False
    assert fold.reasons[forged] == "group-unauthorized"
    assert carol not in fold.group_members(charter.group_id)


def test_a_tampered_record_is_invalid():
    world = World(member_count=3)
    alice, bob, carol = _pub(world, 0), _pub(world, 1), _pub(world, 2)
    charter, _ = _charter(world, world.member(0), [alice], [alice])
    record = make_group_event(world.member(0), charter, "add", carol, HLC1)
    swapped = dataclasses.replace(record, subject=bob)
    # The ledger event itself is honestly signed; only the record lies.
    event_id = world.sim.emit(world.member(0), ledger_payload(swapped))
    fold = world.fold()
    assert fold.reasons[event_id] == "group-unauthorized"
    assert fold.group_members(charter.group_id) == {alice}


def test_an_event_naming_no_chartered_group_is_invalid():
    world = World(member_count=2)
    alice = _pub(world, 0)
    unpublished = create_charter(
        world.member(0), "never", [alice], [alice], HLC0
    )
    event_id = _change(world, world.member(0), unpublished, "add", _pub(world, 1))
    fold = world.fold()
    assert fold.reasons[event_id] == "group-unknown-charter"
    assert unpublished.group_id not in fold.groups


def _signed_public(author: KeyPair, charter):
    """*charter* as the retired public placement signed it (graph://912cc9da-fb3 §2g)."""
    unsigned = dataclasses.replace(charter, visibility="public", signature="")
    return dataclasses.replace(unsigned, signature=author.sign(unsigned.signing_input()).hex())


def test_a_public_charter_is_inert_and_its_events_name_no_group():
    """Public placement is retired (D1): a member's correctly signed public
    charter on the ledger is residue the fold marks invalid with its named
    reason, so it is no group and an add naming it names no chartered group.
    A private charter beside it in the same ledger is a group."""
    world = World(member_count=2)
    alice, bob = _pub(world, 0), _pub(world, 1)
    author = world.member(0)
    public = _signed_public(author, create_charter(author, "release", [alice], [alice], HLC0))
    public_id = world.sim.emit(author, ledger_payload(public))
    add_id = _change(world, author, public, "add", bob)
    private, _ = _charter(world, author, [alice], [alice, bob], name="release")

    fold = world.fold()
    assert fold.reasons[public_id] == R_GROUP_PUBLIC_RETIRED
    assert fold.reasons[add_id] == "group-unknown-charter"
    assert set(fold.groups) == {private.group_id}
    assert fold.group_members(private.group_id) == {alice, bob}


def test_verify_charter_refuses_a_signed_public_charter():
    author = KeyPair.generate()
    public = _signed_public(author, create_charter(
        author, "release", [author.public_hex], [author.public_hex], HLC0))
    with pytest.raises(MalformedRecordError):
        verify_charter(public)
    verify_charter(create_charter(author, "release", [author.public_hex],
                                  [author.public_hex], HLC0))


def test_an_outsiders_charter_is_invalid():
    world = World(member_count=2)
    outsider = KeyPair.generate()
    charter, event_id = _charter(
        world, outsider, [outsider.public_hex], [_pub(world, 0)]
    )
    fold = world.fold()
    assert fold.reasons[event_id] == "group-author-not-member"
    assert charter.group_id not in fold.groups


def _withheld_member(world: World) -> KeyPair:
    world.sim.role_define(world.sim.root, "host", scope_set=["host:serve"],
                          content_granting=False)
    host = KeyPair.generate()
    world.sim.claim(world.sim.invite(world.sim.root, "host", invite_key=host), host, host)
    return host


def test_a_member_whose_role_withholds_content_cannot_charter_a_group():
    # Defect (auto-yhsbs.8): the fold's own reader set still counts a host, so
    # the ledger accepts group records that storage's roster refuses.
    # Red: with the fold's rule "any role", the charter is valid.
    world = World(member_count=1)
    host = _withheld_member(world)
    charter, event_id = _charter(world, host, [host.public_hex], [_pub(world, 0)])
    fold = world.fold()
    assert fold.reasons[event_id] == "group-author-not-member"
    assert charter.group_id not in fold.groups


def test_a_member_who_also_holds_a_granting_role_can_charter_a_group():
    # Defect: the fold excludes anyone holding a withholding role, even with
    # an ordinary role beside it. Red: with that rule the charter is refused.
    world = World(member_count=1)
    host = _withheld_member(world)
    world.sim.role_grant(world.sim.root, host, "member")
    charter, _ = _charter(world, host, [host.public_hex], [_pub(world, 0)])
    assert charter.group_id in world.fold().groups


def test_a_charter_naming_a_non_member_admin_is_invalid():
    world = World(member_count=2)
    alice = _pub(world, 0)
    outsider = KeyPair.generate().public_hex
    charter, event_id = _charter(world, world.member(0), [alice, outsider], [alice])
    fold = world.fold()
    assert fold.reasons[event_id] == "group-admin-not-member"
    assert charter.group_id not in fold.groups


def test_an_admin_who_left_the_organization_cannot_change_the_group():
    world = World(member_count=3)
    alice, bob, carol = (_pub(world, i) for i in range(3))
    charter, _ = _charter(world, world.member(0), [alice, bob], [alice, bob])
    world.remove(world.member(1))
    late = _change(world, world.member(1), charter, "add", carol)
    fold = world.fold()
    assert fold.reasons[late] == "group-author-not-member"
    assert carol not in fold.group_members(charter.group_id)


def test_an_admins_event_concurrent_with_their_removal_has_no_effect():
    """auto-r2lpw.5 review F4: signed by an admin before the admin's removal
    and delivered after it. The event is valid at its own ancestry but loses
    the race with the concurrent revoke, so it changes nothing."""
    world = World(member_count=3)
    alice, bob, carol = (_pub(world, i) for i in range(3))
    charter, _ = _charter(world, world.member(0), [alice, bob], [alice, bob])
    before = world.frontier()
    revoke = world.remove(world.member(1), parents=before)  # the remover never saw it
    racing = _change(world, world.member(1), charter, "add", carol, parents=before)
    assert revoke not in world.ancestry([racing]) and racing not in world.ancestry([revoke])
    fold = world.fold()
    assert fold.valid[racing], "valid at issuance: Bob was a member when he signed"
    assert carol not in fold.group_members(charter.group_id)
    # The same event in a history where Bob was never removed takes effect.
    assert carol in world.fold(heads=[racing]).group_members(charter.group_id)


def test_the_ledger_parses_and_refuses_malformed_group_payloads():
    world = World(member_count=1)
    alice = world.member(0)
    charter, event_id = _charter(
        world, alice, [alice.public_hex], [alice.public_hex], description="the infra team"
    )
    wire = world.sim.ledger.get(event_id).to_json()
    assert Event.from_json(wire).payload["record"]["description"] == "the infra team"

    record = make_group_event(alice, charter, "add", alice.public_hex, HLC1)
    payload = ledger_payload(record)
    payload["type"] = "group.remove"  # op and type disagree
    with pytest.raises(SchemaError):
        world.sim.emit(alice, payload)


# -- the group's storage domain (§7.4) -------------------------------------------------


def test_a_group_removal_is_a_contraction_of_the_group_domain_only():
    world = World(member_count=3)
    alice, bob = _pub(world, 0), _pub(world, 1)
    charter, _ = _charter(world, world.member(0), [alice], [alice, bob])
    other, _ = _charter(world, world.member(0), [alice], [alice, bob], name="other")
    removal = _change(world, world.member(0), charter, "remove", bob)
    fold = world.fold()
    assert fold.loss_heads == ()
    assert fold.groups[charter.group_id].loss_heads == (removal,)
    assert fold.groups[other.group_id].loss_heads == ()

    # An organization contraction is every group's too, and maximality holds:
    # a later org revoke dominates the group removal it descends from.
    revoke = world.remove(world.member(2))
    fold = world.fold()
    assert fold.loss_heads == (revoke,)
    assert fold.groups[charter.group_id].loss_heads == (revoke,)
    assert fold.groups[other.group_id].loss_heads == (revoke,)


def test_loss_projection_names_the_domain():
    world = World(member_count=2)
    alice, bob = _pub(world, 0), _pub(world, 1)
    charter, _ = _charter(world, world.member(0), [alice], [alice, bob])
    removal = _change(world, world.member(0), charter, "remove", bob)
    fold = world.fold()
    group_domain = group_content_domain_id(world.gen, charter.group_id)
    projection = build_loss_heads(fold, group_domain)
    assert projection["body"] == {"domain_id": group_domain, "loss_heads": [removal]}
    assert build_loss_heads(fold)["body"]["domain_id"] == organization_content_domain_id(
        world.gen
    )
    assert loss_projection_digest(fold, group_domain) != loss_projection_digest(fold)


def _group_state(world, creator, charter):
    fold = world.fold()
    audience = group_audience(fold, charter.group_id)
    descriptor, secret = state.generate(
        creator, world.gen, audience.domain_id, (), sorted(fold.heads),
        sorted(audience.loss_heads), loss_projection_digest(fold, audience.domain_id),
    )
    return descriptor, secret


def test_key_control_accepts_a_group_domain_for_its_members_only():
    world = World(member_count=3)
    alice, bob, carol = (_pub(world, i) for i in range(3))
    charter, _ = _charter(world, world.member(0), [alice], [alice, bob])
    fold_at = lambda heads: world.fold(heads)  # noqa: E731
    creds = {p: world.principals[p]["credential"] for p in world.principals}

    descriptor, secret = _group_state(world, world.member(0), charter)
    acceptance.accept_state(descriptor, fold_at, world.ancestry)

    grant = distribution.grant_current_head(
        world.member(0), descriptor.domain_id, creds[bob], descriptor, secret,
        world.frontier(),
    )
    acceptance.accept_grant(grant, fold_at, world.ancestry, creds[bob], descriptor)
    assert capability.accept(grant, world.principals[bob]["kem_private"], descriptor) == secret

    to_carol = distribution.grant_current_head(
        world.member(0), descriptor.domain_id, creds[carol], descriptor, secret,
        world.frontier(),
    )
    with pytest.raises(AuthorityError):
        acceptance.accept_grant(to_carol, fold_at, world.ancestry, creds[carol], descriptor)

    # Carol, an organization member outside the group, cannot mint into it.
    carols, _ = _group_state(world, world.member(2), charter)
    with pytest.raises(ScopeError):
        acceptance.accept_state(carols, fold_at, world.ancestry)


def test_a_domain_no_group_charters_is_refused():
    world = World(member_count=1)
    stray = group_content_domain_id(world.gen, os.urandom(32).hex())
    fold = world.fold()
    assert audience_for_domain(fold, stray) is None
    descriptor, _ = state.generate(
        world.member(0), world.gen, stray, (), sorted(fold.heads), (),
        loss_projection_digest(fold),
    )
    with pytest.raises(DomainError):
        acceptance.accept_state(descriptor, lambda h: world.fold(h), world.ancestry)


def test_a_group_state_minted_before_a_group_removal_no_longer_covers_it():
    world = World(member_count=2)
    alice, bob = _pub(world, 0), _pub(world, 1)
    charter, _ = _charter(world, world.member(0), [alice], [alice, bob])
    stale, _ = _group_state(world, world.member(0), charter)
    _change(world, world.member(0), charter, "remove", bob)
    fresh, _ = _group_state(world, world.member(0), charter)
    fold_at = lambda heads: world.fold(heads)  # noqa: E731
    acceptance.accept_state(fresh, fold_at, world.ancestry)
    with pytest.raises(acceptance.LossCoverageError):
        acceptance._require_loss_coverage(
            group_audience(world.fold(), charter.group_id),
            stale.covered_loss_heads,
            world.ancestry,
        )
