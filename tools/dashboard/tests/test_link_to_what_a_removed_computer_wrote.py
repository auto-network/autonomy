"""A note written on a computer that was removed since can still be shared: by
its own person and by the other members. What that computer wrote stays its
person's, and the link still asks for everybody who wrote in the note.

The stores, their exchange, the ledger, the person's signature and the relay's
rule are the real ones."""
from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

from tools.dashboard import ended_in_organizations, link_approvals
from tools.dashboard.link_requirements import LinkRequirementError, link_requirements
from tools.dashboard.tests.test_link_by_two_people_opens import _adds, _opens_at
from tools.graph import org_ops, settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.org_ended_computer import ENDED_COMPUTER_SET_ID as ENDED, OrgEndedComputerV1
from tools.graph.schemas.registry import SchemaValidationError
from tools.network import fleet_roster, fleet_tunnel_server, org_member_channel
from tools.network.fleet_sync.tests.test_ended_computer import ORG, WHEN, Shed
from tools.network.fleet_sync.tests.test_org_channel_routing import _insert
from tools.network.fleet_sync.tests.test_own_entries_from_members import pull
from tools.network.idkit import KeyPair
from tools.network.registry.relay import FRESH_LINK_PIN_S
from tools.network.settingskit import authority
from tools.network.settingskit.envelope import sign_record

LATER = FRESH_LINK_PIN_S + 1


def _round(*members):
    """Every one seals what it holds, and takes from every other."""
    async def seal(member):
        scheduler = member.scheduler()
        await scheduler.refresh_roster()
        await asyncio.to_thread(scheduler._seal_write_floors, fleet_roster.active_machines(
            member.entries, anchor_root_pub=member.root.public_hex))
    for _ in range(3):
        for member in members:
            asyncio.run(seal(member))
        for one in members:
            for other in members:
                if one is not other:
                    pull(one, other, as_member=one.root is not other.root)


class Removed(Shed):
    """Ann writes on her lost computer, Bob adds a word, and she removes it.
    In the organization it showed another key than the one it wrote under."""

    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        _insert(self.lost.alpha, "note-1", "written on the lost one")
        _insert(self.home.alpha, "at-home", "x")
        _round(self.home, self.lost, self.friend)
        _adds(self.friend, "bobs-word")
        _round(self.home, self.lost, self.friend)
        kick = fleet_roster.kick(self.home.root, machine_pub=self.lost.machine.public_hex)
        self.home.entries = self.lost.entries = (*self.home.entries, kick)
        _insert(self.home.alpha, "after-it", "x")

    def says(self, by, at, writer):
        """*by* signs on *at*'s computer that the one writing as *writer* was theirs."""
        self.at(at, by)
        pending = settings_ops.prepare_persona_write(
            ENDED, 1, KeyPair.generate().public_hex, {**WHEN, "writer": writer}, org=ORG)
        settings_ops.commit_persona_write(pending, sign_record(by, pending.record))

    def needs(self, member) -> dict:
        own = {e.machine_pub for e in member.entries if e.kind == fleet_roster.EntryKind.ENROLL}
        with sqlite3.connect(member.alpha) as conn:
            return link_requirements(conn, source_id="note-1", grant_set_id="autonomy.network.link-grant",
                                     grant_key="none", own_machines=own, own_persona=member.persona.public_hex)


@pytest.fixture
def shed(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    yield Removed(tmp_path, monkeypatch)
    authority.forget(); GraphDB.close_all_pooled()


def test_its_person_and_another_member_share_it_as_before(shed):
    lost = shed.lost.machine.public_hex
    _round(shed.home, shed.friend)                      # the removed one is in nobody's list now
    everybody = {shed.ann.public_hex, shed.bob.public_hex}
    assert set(shed.needs(shed.home)) == everybody
    with pytest.raises(LinkRequirementError, match=lost[:12]):
        shed.needs(shed.friend)                         # nobody has told Bob whose it was
    shed.says(shed.ann, shed.home, lost)
    _round(shed.home, shed.friend)
    assert shed.needs(shed.friend) == shed.needs(shed.home) and set(shed.needs(shed.friend)) == everybody
    kept = {m.machine.public_hex for m in (shed.home, shed.friend)}
    assert _opens_at(shed.needs(shed.friend), shed.home, shed.friend, after=LATER) == kept
    # One that hasn't got the newest word yet still doesn't open it.
    _adds(shed.friend, "bobs-second-word")
    assert _opens_at(shed.needs(shed.friend), shed.home, after=LATER) == set()


def test_who_claims_it_too_takes_nobody_out_of_the_requirement(shed):
    lost = shed.lost.machine.public_hex
    shed.says(shed.ann, shed.home, lost)
    shed.says(shed.bob, shed.friend, lost)
    _round(shed.home, shed.friend)
    assert set(shed.needs(shed.friend)) == {shed.ann.public_hex, shed.bob.public_hex}


def test_only_a_persons_own_signature_says_whose_it_was():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE settings(set_id, key, payload, signing_key, signature, terminal_persona)")
    rows = [("own", "ann", "sig", "ann"), ("unsigned", "ann", None, "ann"), ("a computer's", "delegate", "sig", "ann")]
    conn.executemany("INSERT INTO settings VALUES(?,?,?,?,?,?)", [
        (ENDED, f"key-{n}", json.dumps({"writer": writer}), key, sig, who)
        for n, (writer, key, sig, who) in enumerate(rows)] + [(ENDED, "a host's", "{}", "bob", "sig", "bob")])
    assert org_member_channel.ended_writers(conn) == {"own": {"ann"}, "a host's": {"bob"}}


def test_publishing_asks_every_computer_the_person_ever_had(shed, monkeypatch):
    seen = {}
    monkeypatch.setattr(fleet_roster, "load_entries", lambda org=None: list(shed.home.entries))
    monkeypatch.setattr(fleet_tunnel_server, "_personal_root_pub", lambda: shed.home.root.public_hex)
    root = shed.home.root.public_hex
    assert fleet_roster.ever_enrolled(root) == {m.machine.public_hex for m in (shed.home, shed.lost)}
    assert set(fleet_roster.current_roster(root)) == {shed.home.machine.public_hex}
    assert fleet_roster.ever_enrolled("00" * 32) == set()

    monkeypatch.setattr("tools.network.ledger.org_ledger_db_path", lambda _org: shed.home.alpha)
    monkeypatch.setattr("tools.network.ledger.LedgerStore", lambda _p: _Ledger(shed.sim.genesis_id))
    monkeypatch.setattr("tools.graph.db._org_db_path", lambda _org: shed.home.alpha)
    monkeypatch.setattr(org_ops, "persona_pub_for_org", lambda _g: shed.ann.public_hex)
    monkeypatch.setattr("tools.dashboard.link_requirements.link_requirements",
                        lambda _conn, **asked: seen.update(asked) or {})
    link_approvals._link_requirements(ORG, "note-1", "grant")
    assert seen["own_machines"] == {m.machine.public_hex for m in (shed.home, shed.lost)}


class _Ledger:
    def __init__(self, genesis):
        self.ledger = SimpleNamespace(genesis_id=genesis)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def test_the_removal_names_the_key_it_wrote_under(shed, monkeypatch):
    from tools.dashboard import org_sync_channels
    from tools.network import machine_boot

    gone = next(e for e in shed.home.entries if e.machine_pub == shed.lost.machine.public_hex)
    monkeypatch.setattr(fleet_roster, "load_entries", lambda org=None: list(shed.home.entries))
    monkeypatch.setattr(fleet_tunnel_server, "_personal_root_pub", lambda: shed.home.root.public_hex)
    monkeypatch.setattr(machine_boot, "machine_id", lambda org=None: "ef" * 32)
    monkeypatch.setattr(org_sync_channels, "sync_org_targets", lambda: [
        {"scope": ORG, "genesis_id": shed.sim.genesis_id, "persona_pub": shed.ann.public_hex, "org_uuid": "u"}])
    monkeypatch.setattr(org_sync_channels, "provider", lambda *a: lambda: {ORG: shed.home.channel})
    shed.at(shed.home, shed.ann)
    showed = KeyPair.generate().public_hex
    asked = ended_in_organizations.records(gone.machine_id, {ORG: showed})
    assert asked["failed"] == {}
    record = asked["sign"][0]["record"]
    payload = record["payload"] if isinstance(record["payload"], dict) else json.loads(record["payload"])
    assert record["key"] == showed and payload["writer"] == shed.lost.machine.public_hex
    ended_in_organizations.store([{"setting_id": asked["sign"][0]["setting_id"], "signature": sign_record(shed.ann, record)}])
    _round(shed.home, shed.friend)
    assert set(shed.needs(shed.friend)) == {shed.ann.public_hex, shed.bob.public_hex}


def test_the_writer_is_a_key_or_missing():
    OrgEndedComputerV1.validate_keyed("ab" * 32, WHEN)
    OrgEndedComputerV1.validate_keyed("ab" * 32, {**WHEN, "writer": "cd" * 32})
    with pytest.raises(SchemaValidationError):
        OrgEndedComputerV1.validate_keyed("ab" * 32, {**WHEN, "writer": "a name"})
