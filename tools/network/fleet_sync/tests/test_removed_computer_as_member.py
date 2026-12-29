"""A computer its person has removed gets nothing more, by whichever way it
asks."""
from __future__ import annotations

import pytest

from tools.network.fleet_roster import enroll
from tools.network.fleet_sync.tests.test_members_without_sessions import _everything, _say
from tools.network.fleet_sync.tests.test_org_channel_routing import _has, _insert
from tools.network.fleet_sync.tests.test_own_entries_from_members import persons_two, pull
from tools.network.idkit import KeyPair


@pytest.mark.parametrize("as_member", [False, True], ids=["as one's own", "as a member"])
def test_a_removed_computer_is_served_nothing(tmp_path, as_member):
    ann = KeyPair.generate()
    home, lost = persons_two(tmp_path, "home", "lost", persona=ann, members=[ann.public_hex])
    _insert(home.alpha, "note-before", "before")
    pull(lost, home, as_member=False)
    assert _has(lost.alpha, "note-before")
    home.entries = (enroll(home.root, machine_pub=home.machine.public_hex),)
    _insert(home.alpha, "note-after", "after")
    _say(home, "auto-after")
    try:
        pull(lost, home, as_member=as_member)
    except Exception:  # noqa: BLE001 - refused, by whichever name
        pass
    assert not _has(lost.alpha, "note-after") and "pelican" not in _everything(lost)


def test_nor_by_a_third_computer_that_hears_of_the_removal_later(tmp_path):
    """The person removes it while their third computer is off."""
    ann = KeyPair.generate()
    home, lost = persons_two(tmp_path, "home", "lost", persona=ann, members=[ann.public_hex])
    third = persons_two(tmp_path, "third", "nobody", persona=ann, members=[ann.public_hex])[0]
    third.root = home.root
    everybody = tuple(enroll(home.root, machine_pub=m.machine.public_hex) for m in (home, lost, third))
    home.entries = lost.entries = third.entries = everybody
    _insert(home.alpha, "note-before", "before")
    pull(third, home, as_member=False)
    home.entries = (everybody[0], everybody[2])
    _insert(home.alpha, "note-after", "after")
    pull(third, home, as_member=False)
    assert _has(third.alpha, "note-after")
    third.entries = home.entries                # the roster arrives with the rest
    for as_member in (False, True):
        try:
            pull(lost, third, as_member=as_member)
        except Exception:  # noqa: BLE001 - refused, by whichever name
            pass
    assert not _has(lost.alpha, "note-after")
