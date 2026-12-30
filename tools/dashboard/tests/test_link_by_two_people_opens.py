"""A link to a note two members wrote in opens at either's computer, long after
it was made and with the other one off.

The stores, their exchange, the link's requirement and the relay's rule are the
real ones; the relay's connections stand in by what the rule reads of them."""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

from tools.dashboard.link_requirements import link_requirements
from tools.graph.db import GraphDB
from tools.graph.models import Thought
from tools.network.fleet_sync_scheduler import SQLiteFleetSyncStore
from tools.network.fleet_sync.tests.test_covers_the_other_person import _exchange, _insert, two  # noqa: F401 -- a fixture
from tools.network.registry.relay import FRESH_LINK_PIN_S, _route_candidates

LINK = SimpleNamespace(org_uuid="shed", serving_machine=None)


def _adds(member, thought: str):
    db = GraphDB(member.alpha)
    try:
        db.insert_thought(Thought(id=thought, source_id="note-1", content=thought, role="user", turn_number=1))
        db.commit()
    finally:
        db.close()


def _tunnel(member):
    return SimpleNamespace(machine=member.machine.public_hex, persona_pub=member.persona.public_hex, channels={}, caps=(),
                           frontiers=SQLiteFleetSyncStore(member.alpha).covered_persona_frontiers())


def _opens_at(requires, *online, after: float) -> set[str]:
    pool = [_tunnel(m) for m in online]
    asked = SimpleNamespace(tunnels_for=lambda _org: pool, get=lambda _org: pool[0],
                            fresh_link_machine=lambda _token, now: online[0].machine.public_hex if now < FRESH_LINK_PIN_S else None)
    link = SimpleNamespace(**vars(LINK), requires=requires)
    return {t.machine for t in _route_candidates(link, asked, "token", after)}


def test_it_opens_at_either_after_the_first_minutes(two):  # noqa: F811
    home, friend = two
    _insert(home.alpha, "note-1", "one")
    _exchange(home, friend)
    _adds(friend, "friends-word")
    _exchange(home, friend)
    with sqlite3.connect(home.alpha) as conn:
        requires = link_requirements(
            conn, source_id="note-1", grant_set_id="autonomy.network.link-grant", grant_key="none",
            own_machines={home.machine.public_hex}, own_persona=home.persona.public_hex)
    assert set(requires) == {home.persona.public_hex, friend.persona.public_hex}
    later, both = FRESH_LINK_PIN_S + 1, {home.machine.public_hex, friend.machine.public_hex}
    assert _opens_at(requires, home, friend, after=later) == both
    assert _opens_at(requires, home, after=later) == {home.machine.public_hex}
    assert _opens_at(requires, friend, after=later) == {friend.machine.public_hex}


def test_a_computer_that_is_behind_does_not_open_it(two):  # noqa: F811
    home, friend = two
    _insert(home.alpha, "note-1", "one")
    _exchange(home, friend)
    _adds(home, "newer")
    home.round()
    with sqlite3.connect(home.alpha) as conn:
        requires = link_requirements(
            conn, source_id="note-1", grant_set_id="autonomy.network.link-grant", grant_key="none",
            own_machines={home.machine.public_hex}, own_persona=home.persona.public_hex)
    assert _opens_at(requires, friend, after=FRESH_LINK_PIN_S + 1) == set()
