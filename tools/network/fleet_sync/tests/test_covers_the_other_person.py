"""Two members' computers know of each other how far they are (auto-xs9hz).

The relay opens a shared link only at a computer that covers everybody who
wrote something in it: its position reaches the persona write floor of each.
Only a machine write floor moves the position there. And nothing a member
receives names the person's own area: the floors a computer seals in an
organization's store carry no certificate of the personal root.

The computers here hold what a registered person's do: a process key, the
certificate the machine key gave it for the personal area, and the machine key
itself."""
from __future__ import annotations

import asyncio
import dataclasses
import sqlite3
import time

import pytest

from tools.network import fleet_sync_scheduler as fss
from tools.network.fleet_sync.tests.test_org_channel_routing import Member, _insert
from tools.network.fleet_sync.tests.test_own_entries_from_members import pull
from tools.network.idkit import KeyPair, Subject, issue_cert

#: The config's field for the machine key, beside the process key.
OWN_KEY = "own_machine_key"


class Registered(Member):
    """A Member whose sync runs as on a dashboard."""

    def scheduler(self, **kwargs):
        if not hasattr(self, "process"):
            self.process, now = KeyPair.generate(), int(time.time())
            self.delegation = issue_cert(
                self.machine, self.process.public_hex, org=f"personal:{self.root.public_hex}",
                subject=Subject("machine", self.machine.public_hex), scope=["fleet:sync"],
                not_before=now - 60, not_after=now + 3600)
        config = super().scheduler(**kwargs).config
        own = {OWN_KEY: self.machine} if OWN_KEY in {f.name for f in dataclasses.fields(config)} else {}
        return fss.FleetSyncScheduler(dataclasses.replace(
            config, machine_key=self.process, roster_machine_pub=self.machine.public_hex,
            delegation_cert=self.delegation, require_delegation=True, **own))

    def round(self):
        """The end of a sync round: what is held here is sealed."""
        async def run():
            scheduler = self.scheduler()
            await scheduler.refresh_roster()
            await asyncio.to_thread(scheduler._seal_write_floors, {self.machine.public_hex})
        asyncio.run(run())

    def covers(self, other) -> bool:
        return other.persona.public_hex in fss.SQLiteFleetSyncStore(self.alpha).covered_persona_frontiers()

    def holds(self, value: str) -> list[str]:
        """The tables of the organization's store in which *value* stands."""
        with sqlite3.connect(self.alpha) as conn:
            tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
            found = []
            for table in tables:
                try:
                    rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
                except sqlite3.OperationalError:        # a search index
                    continue
                if any(value in (cell.decode("utf-8", "replace") if isinstance(cell, bytes) else str(cell))
                       for row in rows for cell in row):
                    found.append(table)
            return found


@pytest.fixture(params=[True, False], ids=["changes", "the first, whole one"])
def two(tmp_path, request):
    ann, bob = KeyPair.generate(), KeyPair.generate()
    members = [ann.public_hex, bob.public_hex]
    return (Registered(tmp_path, "home", ann, members),
            Registered(tmp_path, "friend", bob, members, seeded=request.param))


def _exchange(one, other):
    """A round on each side, and what each seals of it reaches the other."""
    for _ in range(2):
        one.round(); other.round()
        pull(one, other); pull(other, one)


def test_each_covers_the_other_after_every_change(two):
    home, friend = two
    _insert(home.alpha, "note-1", "one")
    _exchange(home, friend)
    assert friend.covers(home), "a link to the founder's note opens at the member's computer"
    _insert(friend.alpha, "note-2", "two")
    _exchange(home, friend)
    assert home.covers(friend) and friend.covers(home), "a link to a note by both opens at either"
    _insert(home.alpha, "note-3", "three")
    _exchange(home, friend)
    assert friend.covers(home)


def test_neither_holds_the_others_personal_root(two):
    home, friend = two
    _insert(home.alpha, "note-1", "one")
    _insert(friend.alpha, "note-2", "two")
    _exchange(home, friend)
    for here, other in ((home, friend), (friend, home)):
        assert here.holds(other.root.public_hex) == []
        assert here.holds(other.process.public_hex) == []
