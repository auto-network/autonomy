"""A computer its member has removed is refused by the other members' computers
and by hosts, once the row that member's persona signed is there; and nobody
else can write, change or take back such a row."""
from __future__ import annotations

import asyncio
import dataclasses
import sqlite3
import time
from types import SimpleNamespace

import pytest

from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.org_ended_computer import ENDED_COMPUTER_SET_ID as ENDED
from tools.network import org_member_channel
from tools.network.fleet_org_channel import AdmittedPeer
from tools.network.fleet_sync import projection
from tools.network.fleet_sync.tests.test_org_channel_routing import Member, _has, _insert
from tools.network.fleet_sync.tests.test_own_entries_from_members import persons_two, pull
from tools.network.fleet_sync.tests.test_signed_settings_boundary import _event_rows, _signed_row
from tools.network.idkit import KeyPair
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.ledger.tests.conftest import Sim
from tools.network.relaykit.channel import HandshakeError
from tools.network.settingskit import authority
from tools.network.settingskit.envelope import sign_record
from tools.network.storagekit import storage_delegate_scopes

ORG, WHEN = "alpha", {"ended_at": "2026-12-29T07:00:00+00:00"}


class Shed:
    """Ann with two computers and Bob with one, in one organization."""

    def __init__(self, tmp_path, monkeypatch, person=lambda genesis: KeyPair.generate()):
        self.patch, self.sim = monkeypatch, Sim()
        self.ann, self.bob = person(self.sim.genesis_id), KeyPair.generate()
        scopes = storage_delegate_scopes(organization_content_domain_id(self.sim.genesis_id))
        self.sim.role_define(self.sim.root, "member", scope_set=scopes, requires="self")
        self.delegates = {}
        for who in (self.ann, self.bob):
            self.sim.claim(self.sim.invite(self.sim.root, "member", invite_key=who), who, who)
            self.delegates[who.public_hex] = KeyPair.generate()
            self.sim.delegate(who, self.delegates[who.public_hex], scopes, ttl=60_000)
        members = [self.ann.public_hex, self.bob.public_hex]
        self.home, self.lost = persons_two(tmp_path, "home", "lost", persona=self.ann, members=members)
        self.friend = Member(tmp_path, "friend", self.bob, members)
        for one in (self.home, self.lost, self.friend):
            self.add(one, list(_event_rows(self.sim, None)))
            one.channel._ended = lambda machine, persona, path=one.alpha: org_member_channel.ended_computer(path, machine, persona)

    def add(self, member, rows):
        db = GraphDB(member.alpha)
        try:
            db.conn.executemany("INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state) VALUES(?,?,?,?,?,?)", rows)
            db.conn.commit()
        finally:
            db.close()

    def at(self, member, person):
        """What runs next runs on *member*'s computer, as *person*."""
        self.patch.setenv("AUTONOMY_ORGS_DIR", str(member.orgs_dir))
        GraphDB.close_all_pooled(); authority.forget()
        context = settings_ops.SigningContext(key=self.delegates[person.public_hex], terminal_persona=person.public_hex,
                                              genesis_id=self.sim.genesis_id)
        settings_ops.install_signer_provider(lambda org: context if org == ORG else None)

    def end(self, computer, *, at=None, by=None, signed_with=None):
        at, by = at or self.home, by or self.ann
        self.at(at, by)
        pending = settings_ops.prepare_persona_write(ENDED, 1, computer.machine.public_hex, WHEN, org=ORG)
        if signed_with is not None:
            pending = dataclasses.replace(pending, record={**pending.record, "signing_key": signed_with.public_hex})
        settings_ops.commit_persona_write(pending, sign_record(signed_with or by, pending.record))


@pytest.fixture
def shed(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    yield Shed(tmp_path, monkeypatch)
    authority.forget(); GraphDB.close_all_pooled()


def _asks(who, of) -> bool:
    try:
        pull(who, of)
        return True
    except Exception:  # noqa: BLE001 - refused, by whichever name
        return False


def _by_hand(member, row):
    db = GraphDB(member.alpha)
    try:
        db.conn.execute("INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state,deprecated,successor_id,"
                        "signed_at,signing_key,signature,witness,terminal_persona) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
        db.conn.commit()
    finally:
        db.close()


def test_the_members_computers_refuse_it_once_they_know(shed):
    assert _asks(shed.lost, shed.friend) and _asks(shed.friend, shed.lost)
    shed.end(shed.lost)
    _insert(shed.lost.alpha, "from-the-lost-one", "x")
    pull(shed.friend, shed.home)                        # the row travels like any other
    _insert(shed.friend.alpha, "note-after", "after")
    assert not _asks(shed.lost, shed.friend) and not _has(shed.lost.alpha, "note-after")
    assert not _asks(shed.friend, shed.lost) and not _has(shed.friend.alpha, "from-the-lost-one")
    pull(shed.home, shed.friend)                        # the kept one goes on
    assert _has(shed.home.alpha, "note-after")


def test_only_the_member_themselves_can_end_a_computer_of_theirs(shed):
    with pytest.raises(settings_ops.SettingsSignerRefused):         # a computer's delegate, which the lost one has too
        shed.end(shed.home, at=shed.lost, signed_with=shed.delegates[shed.ann.public_hex])
    shed.at(shed.lost, shed.ann)
    with pytest.raises(settings_ops.SettingsSignerRefused):
        settings_ops.add_setting(
            ENDED, 1, shed.home.machine.public_hex, WHEN, org=ORG)
    # Written into the lost one's store by hand, it goes no further.
    _by_hand(shed.lost, _signed_row(shed.sim.genesis_id, shed.delegates[shed.ann.public_hex], shed.ann.public_hex, WHEN,
                                    1_000, set_id=ENDED, key=shed.home.machine.public_hex))
    pull(shed.friend, shed.lost)
    assert _asks(shed.home, shed.friend)
    shed.end(shed.home, at=shed.friend, by=shed.bob)                # another member says so of Ann's
    pull(shed.home, shed.friend)
    assert _asks(shed.home, shed.friend)


def test_the_lost_one_takes_nothing_back(shed):
    shed.end(shed.lost)
    pull(shed.friend, shed.home)
    # The lost one holds the row and deletes it in its own store by hand; the
    # friend, who for once asks it without looking, keeps the row.
    with sqlite3.connect(shed.friend.alpha) as conn:
        row = conn.execute("SELECT * FROM settings WHERE set_id=?", (ENDED,)).fetchone()
        columns = [c[1] for c in conn.execute("PRAGMA table_info(settings)")]
    db = GraphDB(shed.lost.alpha)
    try:
        db.conn.execute(f"INSERT INTO settings({','.join(columns)}) VALUES({','.join('?' * len(columns))})", row)
        db.conn.commit()
        db.conn.execute("DELETE FROM settings WHERE set_id=?", (ENDED,))
        db.conn.commit()
    finally:
        db.close()
    shed.friend.channel._ended = None
    assert _asks(shed.friend, shed.lost)
    assert org_member_channel.ended_computer(shed.friend.alpha, shed.lost.machine.public_hex, shed.ann.public_hex)


def test_a_store_that_cannot_be_read_admits_nobody(shed):
    shed.friend.channel._ended = lambda machine, persona: org_member_channel.ended_computer("/nowhere/x.db", machine, persona)
    assert not _asks(shed.home, shed.friend)


def test_hosts_receive_the_rows():
    assert ENDED in projection.host_set_ids() and ENDED in projection.member_set_ids()


def test_a_connection_that_stands_ends_within_seconds(shed, monkeypatch):
    """The row arrives while the removed computer is connected."""
    from tools.network import session_control
    from tools.network.member_message import ORG_SERVING

    clock, channel = [1_000.0], shed.friend.channel
    monkeypatch.setattr(channel, "_now", lambda: clock[0])
    for one in (shed.lost, shed.home):              # as their hellos left it
        channel._admitted[one.machine.public_hex] = AdmittedPeer(one.machine.public_hex, shed.ann.public_hex)
    runtime = SimpleNamespace(scheduler=SimpleNamespace(_org_channel_for_genesis=lambda _g: channel))

    class Connection:
        closed = False

        async def close(self):
            self.closed = True
    gone, stays = Connection(), Connection()
    monkeypatch.setattr(session_control, "_served", {
        gone: (shed.lost.machine.public_hex, ORG_SERVING, {"admitted_org": "g"}),
        stays: (shed.home.machine.public_hex, ORG_SERVING, {"admitted_org": "g"})})
    assert asyncio.run(session_control._close_revoked(runtime)) == 0
    shed.end(shed.lost)
    with monkeypatch.context() as real:
        real.setattr(channel, "_now", time.time)
        pull(shed.friend, shed.home)
    channel.authorize(shed.lost.machine.public_hex)             # asked a moment ago
    clock[0] += 5
    assert asyncio.run(session_control._close_revoked(runtime)) == 1 and gone.closed and not stays.closed
    with pytest.raises(HandshakeError):                         # and a fetch under way
        channel.authorize(shed.lost.machine.public_hex)
    channel.authorize(shed.home.machine.public_hex)
    clock[0] += 5                                               # what can't be read admits nobody
    monkeypatch.setattr(channel, "_ended", lambda *_a: 1 / 0)
    assert asyncio.run(session_control._close_revoked(runtime)) == 1 and stays.closed
