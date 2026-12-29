"""Entries one's own computers wrote, taken from another member's computer
(auto-y6v2v). That computer may not have been given all of them, and a gap
leaves no mark. So they are taken in, and nothing is claimed by it: one's own
computer is still asked for the whole stretch. And they come once, not again
in every round while one's own computer is off."""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from tools.network.fleet_roster import enroll
from tools.network.fleet_sync.tests.test_org_channel_routing import Member, _has, _insert
from tools.network.idkit import KeyPair


def persons_two(tmp_path, *names, persona, members, second_seeded=True):
    """Two computers of one person: one root, one roster, one persona."""
    first = Member(tmp_path, names[0], persona, members)
    second = Member(tmp_path, names[1], persona, members, seeded=second_seeded)
    second.root = first.root
    first.entries = second.entries = tuple(enroll(first.root, machine_pub=m.machine.public_hex) for m in (first, second))
    return first, second


def pull(puller, server, *, as_member=True) -> dict:
    """One pull; what it was, as the telemetry says it."""
    told = []

    async def run():
        serving = server.scheduler()
        await serving.start()
        try:
            scheduler = puller.scheduler(recorder=lambda _peer, **values: told.append(values))
            await scheduler.refresh_roster()
            await scheduler._pull_scope(server.machine.public_hex, [f"ws://127.0.0.1:{serving.port}"], "alpha",
                                        org_channel=puller.channel if as_member else None)
        finally:
            await serving.stop()
    asyncio.run(run())
    return told[-1]


def position(member, writer) -> int:
    with sqlite3.connect(member.alpha) as conn:
        row = conn.execute("SELECT c.timestamp_ns FROM fleet_sync_origin_cursor c JOIN fleet_sync_origins o ON o.id=c.origin_id "
                           "WHERE o.incarnation=?", (writer.machine.public_hex,)).fetchone()
    return int(row[0]) if row else 0


@pytest.fixture
def three(tmp_path, request):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=members, second_seeded=request.param)
    return home, second, Member(tmp_path, "friend", bob, members)


both = pytest.mark.parametrize("three", [True, False], indirect=True, ids=["changes", "the first, whole copy"])


@both
def test_they_are_taken_in_and_the_position_stays(three):
    home, second, friend = three
    _insert(home.alpha, "home-1", "x")
    _insert(friend.alpha, "friend-1", "x")
    pull(friend, home)
    pull(second, friend)
    assert _has(second.alpha, "home-1") and _has(second.alpha, "friend-1")
    assert position(second, home) == 0 and position(second, friend) > 0
    pull(second, home, as_member=False)
    assert position(second, home) == position(home, home) > 0


@both
def test_they_come_once_while_ones_own_computer_is_off(three):
    home, second, friend = three
    for n in range(20):
        _insert(home.alpha, f"home-{n}", "x")
    pull(friend, home)
    assert pull(second, friend)["mutation_frames"] >= 20
    assert pull(second, friend)["mutation_frames"] == 0
    _insert(home.alpha, "home-new", "x")
    pull(friend, home)
    assert pull(second, friend)["mutation_frames"] == 1 and _has(second.alpha, "home-new")


@both
def test_a_new_computer_gets_the_notes_of_a_lost_one_back(three):
    home, second, friend = three
    _insert(home.alpha, "written-at-home", "x")
    pull(friend, home)
    del home                                                  # nobody has seen it since
    pull(second, friend)
    assert _has(second.alpha, "written-at-home")


def test_what_one_member_lacks_another_still_gives(tmp_path):
    """A lost computer, two members: the first has only the newer of its
    entries. Having them says nothing about the older ones, which the other has."""
    ann, bob, carl = (KeyPair.generate() for _ in range(3))
    members = [k.public_hex for k in (ann, bob, carl)]
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=members)
    one, other = Member(tmp_path, "one", bob, members), Member(tmp_path, "other", carl, members)
    _insert(home.alpha, "older", "x")
    pull(one, home)
    pull(other, home)
    with sqlite3.connect(one.alpha) as conn:                    # it lost that one, and doesn't know
        conn.execute("DELETE FROM fleet_sync_catalog WHERE transaction_ref IN (SELECT t.id FROM fleet_sync_transactions t "
                     "JOIN fleet_sync_origins o ON o.id=t.origin_id WHERE o.incarnation=?)", (home.machine.public_hex,))
    _insert(home.alpha, "newer", "x")
    pull(one, home)
    pull(second, one)
    assert _has(second.alpha, "newer") and not _has(second.alpha, "older")
    pull(second, other)
    assert _has(second.alpha, "older")


def test_between_two_people_nothing_changes(tmp_path):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    one, other = Member(tmp_path, "one", ann, members), Member(tmp_path, "other", bob, members)
    _insert(one.alpha, "from-one", "x")
    pull(other, one)
    assert _has(other.alpha, "from-one") and position(other, one) == position(one, one) > 0


@pytest.mark.parametrize("own", [True, False], ids=["one's own new computer", "a new member's"])
def test_a_computer_that_took_ones_own_notes_from_a_member_gives_a_first_copy(tmp_path, own):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    home, second = persons_two(tmp_path, "home", "second", persona=ann, members=members)
    friend = Member(tmp_path, "friend", bob, members)
    _insert(home.alpha, "a-note", "a note")
    pull(friend, home)
    pull(second, friend)
    pull(second, home, as_member=False)
    new = Member(tmp_path, "new", ann if own else bob, members, seeded=False)
    if own:
        new.root = home.root
        new.entries = second.entries = (*second.entries, enroll(home.root, machine_pub=new.machine.public_hex))
    pull(new, second, as_member=not own)
    assert _has(new.alpha, "a-note")
