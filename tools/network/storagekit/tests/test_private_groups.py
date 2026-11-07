"""Private secret groups: the unchanged fold over a member's augmented ledger.

Design of record graph://912cc9da-fb3 §2a and bead B1 (auto-cci5y): a
private group's charter and membership events never enter the replicated
organization ledger. A member folds the public organization events plus the
decrypted private events (``private_log.augmented_ledger``), and the fold's
group rules — ⊆ and cascade, concurrent revoke outranks, admin-set, the
group's loss heads — apply as written. Acceptance runs over that fold and
its union ancestry. These tests also exercise the private-mode cascade that
graph://fe4499fa-0e9 leaves "Open / to verify": an organization removal
drops the person from the private group for a member who holds the
removal, and a member working from a stale public ledger heals on the next
fold.

Private events are signed directly with the World's member keys and kept
out of the World's (public) ledger; their parents are the organization heads
plus the group's own heads. Sealing them into the envelope pool is B2's.
"""

from __future__ import annotations

import os

import pytest

from tools.network.ledger import Ledger, fold
from tools.network.ledger.errors import UnknownParentError
from tools.network.ledger.events import make_event
from tools.network.ledger.hlc import HLC
from tools.network.storagekit import acceptance, capability, distribution, objects, state
from tools.network.storagekit.acceptance import AuthorityError, LossCoverageError
from tools.network.storagekit.errors import MalformedRecordError
from tools.network.storagekit.groups import (
    audience_for_domain,
    create_charter,
    group_audience,
    group_content_domain_id,
    ledger_payload,
    make_group_event,
)
from tools.network.storagekit.private_log import augmented_ledger, ledger_seams
from tools.network.storagekit.tests.conftest import World

HLC0 = (1_800_000_000_000, 0)
HLC1 = (1_800_000_000_001, 0)


class PrivateLog:
    """One private group's decrypted events, held apart from the public ledger."""

    def __init__(self, world: World):
        self.world = world
        self.events: list = []

    def heads(self) -> set:
        cited = {p for e in self.events for p in e.parents}
        return {e.event_id for e in self.events if e.event_id not in cited}

    def emit(self, author, record, parents=None) -> str:
        if parents is None:
            parents = set(self.world.sim.ledger.heads()) | self.heads()
        event = make_event(
            author, ledger_payload(record), parents, HLC(self.world.sim.next_ts())
        )
        self.events.append(event)
        return event.event_id

    def charter(self, author, admins, members, **kw):
        charter = create_charter(author, kw.pop("name", "release"), admins, members, HLC0, **kw)
        return charter, self.emit(author, charter)

    def change(self, author, charter, op, subject, hlc=HLC1, parents=None) -> str:
        return self.emit(author, make_group_event(author, charter, op, subject, hlc), parents)

    def ledger(self, public: "Ledger | None" = None) -> Ledger:
        return augmented_ledger(public or self.world.sim.ledger, self.events)

    def fold(self, heads=None):
        return fold(self.ledger(), heads=list(heads) if heads is not None else None)


def _pub(world: World, index: int) -> str:
    return world.member(index).public_hex


def _snapshot(world: World) -> Ledger:
    """A copy of the public ledger as an offline member last saw it."""
    copy = Ledger()
    copy.ingest(world.sim.ledger.events())
    return copy


# -- the charter and the two ledgers ------------------------------------------------------


def test_a_private_group_exists_only_in_the_augmented_fold():
    world = World(member_count=3)
    alice, bob = _pub(world, 0), _pub(world, 1)
    outsider = os.urandom(32).hex()
    log = PrivateLog(world)
    charter, _ = log.charter(world.member(0), [alice], [alice, bob, outsider])
    assert charter.visibility == "private"

    assert charter.group_id not in world.fold().groups, (
        "the replicated ledger never sees a private group"
    )
    augmented = log.fold()
    assert augmented.group_members(charter.group_id) == {alice, bob}, (
        "⊆: an initial member outside the organization is dropped"
    )
    domain = group_content_domain_id(world.gen, charter.group_id)
    assert audience_for_domain(augmented, domain) is not None
    assert audience_for_domain(world.fold(), domain) is None


def test_the_augmented_ledger_admits_only_group_records():
    world = World(member_count=2)
    log = PrivateLog(world)
    log.charter(world.member(0), [_pub(world, 0)], [_pub(world, 0)])
    smuggled = make_event(
        world.sim.root,
        {"type": "revoke", "target_event": world.claims[_pub(world, 1)]},
        world.sim.ledger.heads(), HLC(world.sim.next_ts()),
    )
    with pytest.raises(MalformedRecordError):
        augmented_ledger(world.sim.ledger, [*log.events, smuggled])


# -- cascade and the fold's rules -----------------------------------------------------------


def test_org_removal_cascades_into_the_private_group_and_an_offline_member_heals():
    world = World(member_count=3)
    alice, bob = _pub(world, 0), _pub(world, 1)
    log = PrivateLog(world)
    charter, _ = log.charter(world.member(0), [alice], [alice, bob])
    before = _snapshot(world)

    world.remove(world.member(1))  # a public organization event; no group event
    assert bob not in log.fold().group_members(charter.group_id), (
        "a member holding the removal drops Bob with no group event"
    )
    stale = fold(log.ledger(before))
    assert bob in stale.group_members(charter.group_id), (
        "an offline member still works from the roster it last saw"
    )
    healed = fold(log.ledger(_snapshot(world)))
    assert bob not in healed.group_members(charter.group_id), (
        "and heals on its next fold once the removal arrives"
    )


def test_a_private_add_concurrent_with_its_admins_org_revoke_has_no_effect():
    world = World(member_count=3)
    alice, bob, carol = (_pub(world, i) for i in range(3))
    log = PrivateLog(world)
    charter, _ = log.charter(world.member(0), [alice, bob], [alice, bob])
    before = set(world.frontier()) | log.heads()
    revoke = world.remove(world.member(1), parents=world.frontier())
    racing = log.change(world.member(1), charter, "add", carol, parents=before)

    ledger = log.ledger()
    assert revoke not in ledger.ancestry([racing]) and racing not in ledger.ancestry([revoke])
    augmented = fold(ledger)
    assert augmented.valid[racing], "valid at issuance: Bob was a member when he signed"
    assert carol not in augmented.group_members(charter.group_id), (
        "the concurrent revoke outranks the add"
    )
    assert carol in fold(ledger, heads=[racing]).group_members(charter.group_id)


def test_a_non_admins_private_event_is_invalid():
    world = World(member_count=3)
    alice, carol = _pub(world, 0), _pub(world, 2)
    log = PrivateLog(world)
    charter, _ = log.charter(world.member(0), [alice], [alice])
    forged = log.change(world.member(1), charter, "add", carol)
    augmented = log.fold()
    assert augmented.valid[forged] is False
    assert augmented.reasons[forged] == "group-unauthorized"
    assert carol not in augmented.group_members(charter.group_id)


def test_a_private_removal_is_a_loss_head_of_the_group_domain_only():
    world = World(member_count=2)
    alice, bob = _pub(world, 0), _pub(world, 1)
    log = PrivateLog(world)
    charter, _ = log.charter(world.member(0), [alice], [alice, bob])
    removal = log.change(world.member(0), charter, "remove", bob)
    augmented = log.fold()
    assert augmented.groups[charter.group_id].loss_heads == (removal,)
    assert augmented.loss_heads == (), "the organization domain does not contract"


# -- the roster: managers ∪ members -----------------------------------------------------------


def test_the_roster_is_managers_and_members_and_cascades():
    world = World(member_count=3)
    alice, bob, carol = (_pub(world, i) for i in range(3))
    log = PrivateLog(world)
    # Carol manages without being a member (fe4499fa ratification 52e5d3c2).
    charter, _ = log.charter(world.member(0), [alice, carol], [alice, bob])
    augmented = log.fold()
    assert augmented.group_members(charter.group_id) == {alice, bob}
    assert augmented.group_roster(charter.group_id) == {alice, bob, carol}

    world.remove(world.member(2))
    assert log.fold().group_roster(charter.group_id) == {alice, bob}, (
        "managers must be current organization members (ratification a9ba1aa9)"
    )


# -- acceptance over the augmented fold --------------------------------------------------------


def _private_state(fold_state, creator, charter, gen):
    audience = group_audience(fold_state, charter.group_id)
    return state.generate(
        creator, gen, audience.domain_id, (), sorted(fold_state.heads),
        sorted(audience.loss_heads),
        acceptance.loss_projection_digest(fold_state, audience.domain_id),
    )


def test_key_control_accepts_a_private_domain_over_the_augmented_fold():
    world = World(member_count=3)
    alice, bob, carol = (_pub(world, i) for i in range(3))
    log = PrivateLog(world)
    charter, _ = log.charter(world.member(0), [alice], [alice, bob])
    creds = {p: world.principals[p]["credential"] for p in world.principals}
    frontier, fold_at, ancestry = ledger_seams(log.ledger())

    descriptor, secret = _private_state(frontier, world.member(0), charter, world.gen)
    acceptance.accept_state(descriptor, fold_at, ancestry)

    grant = distribution.grant_current_head(
        world.member(0), descriptor.domain_id, creds[bob], descriptor, secret,
        sorted(frontier.heads),
    )
    acceptance.accept_grant(grant, fold_at, ancestry, creds[bob], descriptor)
    assert capability.accept(grant, world.principals[bob]["kem_private"], descriptor) == secret
    to_carol = distribution.grant_current_head(
        world.member(0), descriptor.domain_id, creds[carol], descriptor, secret,
        sorted(frontier.heads),
    )
    with pytest.raises(AuthorityError):
        acceptance.accept_grant(to_carol, fold_at, ancestry, creds[carol], descriptor)

    header, _body = objects.create_object(
        world.member(0), descriptor.domain_id, b"ghcr", frontier,
        {descriptor.state_id: secret}, {descriptor.state_id: descriptor},
        ancestry=ancestry, object_id=os.urandom(32).hex(),
        revision_id=os.urandom(32).hex(), body_suite_id="aes-256-gcm-siv",
    )
    accepted = acceptance.accept_object(header, fold_at, ancestry, descriptor)
    assert accepted.author_member == alice

    # A non-member holding only the public ledger cannot judge these records:
    # they cite private heads it has never seen.
    with pytest.raises(UnknownParentError):
        acceptance.accept_state(
            descriptor, lambda heads: world.fold(heads), world.ancestry
        )


def test_a_private_state_must_cover_the_private_removal():
    world = World(member_count=2)
    alice, bob = _pub(world, 0), _pub(world, 1)
    log = PrivateLog(world)
    charter, _ = log.charter(world.member(0), [alice], [alice, bob])
    stale, _ = _private_state(log.fold(), world.member(0), charter, world.gen)
    log.change(world.member(0), charter, "remove", bob)
    frontier, fold_at, ancestry = ledger_seams(log.ledger())
    fresh, _ = _private_state(frontier, world.member(0), charter, world.gen)
    acceptance.accept_state(fresh, fold_at, ancestry)
    with pytest.raises(LossCoverageError):
        acceptance._require_loss_coverage(
            group_audience(frontier, charter.group_id), stale.covered_loss_heads, ancestry
        )


# -- a content entry and its author's removal (fold._content_alive) ---------------------


def _entry(log, author, group_id, parents):
    """A group.content entry by *author*, citing *parents*: what any software
    holding the author's key can write, whatever its dashboard would refuse."""
    from tools.network.storagekit.private_log import content_entry_payload

    event = make_event(author, content_entry_payload(group_id, os.urandom(32).hex(),
                                                     author.public_hex, os.urandom(32).hex()),
                       parents, HLC(log.world.sim.next_ts()))
    log.events.append(event)
    return event.event_id


def test_an_entry_before_its_authors_removal_stays_in_effect():
    world = World(member_count=2)
    alice, bob = _pub(world, 0), _pub(world, 1)
    log = PrivateLog(world)
    charter, _ = log.charter(world.member(0), [alice], [alice, bob])
    entry = _entry(log, world.member(1), charter.group_id, set(world.frontier()) | log.heads())
    log.change(world.member(0), charter, "remove", bob)      # cites the entry
    assert entry in log.fold().group_contents


def test_an_entry_beside_its_authors_group_removal_is_dead():
    world = World(member_count=2)
    alice, bob = _pub(world, 0), _pub(world, 1)
    log = PrivateLog(world)
    charter, _ = log.charter(world.member(0), [alice], [alice, bob])
    before = set(world.frontier()) | log.heads()
    log.change(world.member(0), charter, "remove", bob, parents=before)
    entry = _entry(log, world.member(1), charter.group_id, before)   # beside the removal
    assert entry not in log.fold().group_contents


def test_an_entry_beside_its_authors_organization_revoke_is_dead():
    world = World(member_count=2)
    alice, bob = _pub(world, 0), _pub(world, 1)
    log = PrivateLog(world)
    charter, _ = log.charter(world.member(0), [alice], [alice, bob])
    before = set(world.frontier()) | log.heads()
    world.remove(world.member(1), parents=world.frontier())          # no group event at all
    entry = _entry(log, world.member(1), charter.group_id, before)   # beside the revoke
    assert entry not in log.fold().group_contents
