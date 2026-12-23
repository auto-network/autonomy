"""auto-coea3 step 2 (design graph://c2baad48-0a3 §1, §3): an org scope's
pull and serve route through the ORG hello when the peer is a co-member's
machine outside the personal roster; the personal path is untouched; an
org-admitted connection is confined to its organization's scope; within a
round the machine's own fleet is pulled before co-members."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from pathlib import Path

import pytest

from tools.graph.db import GraphDB
from tools.graph.models import Source
from tools.network import fleet_sync_scheduler as fss
from tools.network.fleet_org_channel import (
    OrgFleetAuthenticator, org_epoch, org_state_key,
)
from tools.network.fleet_roster import enroll
from tools.network.fleet_sync_channel import FleetAuthenticator, fleet_direct_connect
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.relaykit.direct import new_session_id

ORG = "genesis-" + "ab" * 28
OTHER_ORG = "genesis-" + "cd" * 28


def _cert(persona: KeyPair, machine: KeyPair, org: str = ORG):
    now = int(time.time())
    return issue_cert(
        persona, machine.public_hex, scope=("fleet:sync",), org=org,
        subject=Subject("persona", persona.public_hex),
        not_before=now - 300, not_after=now + 86_400,
    )


def _prepare(path: Path, machine: KeyPair) -> None:
    db = GraphDB(path)
    try:
        db.activate_fleet_sync_writers(machine.public_hex)
    finally:
        db.close()


def _insert(path: Path, source_id: str, title: str) -> None:
    db = GraphDB(path)
    try:
        db.insert_source(Source(id=source_id, type="note", title=title))
    finally:
        db.close()


def _delete(path: Path, source_id: str) -> None:
    db = GraphDB(path)
    try:
        db.conn.execute("DELETE FROM sources WHERE id=?", (source_id,))
        db.conn.commit()
    finally:
        db.close()


def _has(path: Path, source_id: str) -> bool:
    with sqlite3.connect(path) as conn:
        return conn.execute(
            "SELECT 1 FROM sources WHERE id=?", (source_id,)
        ).fetchone() is not None


class Member:
    """One operator: own personal root and roster (one machine), a persona
    in the organization, a personal database and the org's database."""

    def __init__(self, tmp: Path, name: str, persona: KeyPair, members: list[str],
                 *, org: str = ORG, scope: str = "alpha", seeded: bool = True) -> None:
        """``scope``: this machine's own short name for the organization.
        ``seeded`` False: a store with nothing yet, whose first pull is a sweep."""
        self.name = name
        self.scope = scope
        self.root = KeyPair.generate()
        self.machine = KeyPair.generate()
        self.persona = persona
        self.org = org
        self.members = list(members)
        self.entries = (enroll(self.root, machine_pub=self.machine.public_hex),)
        # Layout mirrors a machine's data root: the org database lives in
        # an orgs/ directory, so AUTONOMY_ORGS_DIR can name it for the
        # settings write path (reachability rows) when a test needs to.
        self.personal = tmp / name / "personal.db"
        self.orgs_dir = tmp / name / "orgs"
        self.orgs_dir.mkdir(parents=True, exist_ok=True)
        self.alpha = self.orgs_dir / f"{scope}.db"
        _prepare(self.personal, self.machine)
        _prepare(self.alpha, self.machine)
        # Authored-then-deleted local state keeps the org scope on the delta
        # path (sweep bootstrap has its own harness coverage).
        if seeded:
            _insert(self.alpha, f"{name}-seed", "delta path")
            _delete(self.alpha, f"{name}-seed")
        #: This machine's fold of the organization ledger: the member
        #: personas its org hello decides membership from. Mutable: a test
        #: removes a persona here to model a removal folded into the ledger.
        self.ledger: set[str] = set(self.members)
        self.persona_cert = _cert(persona, self.machine, org)
        #: Addresses this machine introduces in its org hello and publishes
        #: to the reachability set (filled by scheduler(advertised=...)).
        self.advertised: list[str] = []
        self.channel = self._channel()

    def _channel(self) -> OrgFleetAuthenticator:
        return OrgFleetAuthenticator(
            self.machine, org=self.org, persona_cert=self.persona_cert,
            ledger_members=lambda: self.ledger,
            advertised_addresses=lambda: list(self.advertised),
        )

    def remove(self, persona_pub: str) -> None:
        """A removal of *persona_pub* is folded into this machine's ledger."""
        self.ledger.discard(persona_pub)
        self.members = sorted(self.ledger)

    def rekey(self, persona: KeyPair) -> None:
        """The member's persona is rekeyed: this machine gets a certificate
        from the new persona from now on."""
        self.persona = persona
        self.persona_cert = _cert(persona, self.machine, self.org)
        self.channel = self._channel()

    def personal_authenticator(self) -> FleetAuthenticator:
        return FleetAuthenticator(
            self.machine, root_pub=self.root.public_hex,
            roster_entries=lambda: self.entries,
        )

    def scheduler(self, *, peer_addresses=None, org_peers=None,
                  with_channel: bool = True, poll: float = 0.2,
                  advertised=None, recorder=None) -> fss.FleetSyncScheduler:
        """``advertised``: a callable returning this machine's dialable
        addresses; it feeds both the scheduler (reachability rows) and the
        org hello (introduction)."""
        peers = dict(peer_addresses or {})
        if advertised is not None:
            provider = advertised

            def advertised():  # noqa: F811 - wraps the caller's
                self.advertised = list(provider())
                return list(self.advertised)
        config = fss.FleetSyncRuntimeConfig(
            machine_key=self.machine,
            personal_root_pub=self.root.public_hex,
            roster_entries=lambda: self.entries,
            peer_addresses=lambda: peers,
            personal_db_path=self.personal,
            sync_scopes=lambda: {self.scope: self.alpha},
            org_channels=(lambda: {self.scope: self.channel}) if with_channel else None,
            org_peer_addresses=org_peers,
            advertised_addresses=advertised,
            telemetry_recorder=recorder,
            poll_interval=poll,
            connect_timeout=3.0,
            min_backoff=0.02,
            max_backoff=0.1,
        )
        return fss.FleetSyncScheduler(config)


async def _wait(predicate, *, timeout: float, label: str) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out waiting for {label}")
        await asyncio.sleep(0.05)


def test_org_admitted_connection_is_confined_and_wrong_hellos_are_refused(tmp_path: Path) -> None:
    pa, pb, pc = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    members = [pa.public_hex, pb.public_hex]
    a = Member(tmp_path, "a", pa, members)
    b = Member(tmp_path, "b", pb, members)
    # C's persona is a member of ANOTHER organization; A has no channel for it.
    c = Member(tmp_path, "c", pc, [pc.public_hex], org=OTHER_ORG)

    async def refused(coro) -> None:
        with pytest.raises(Exception):
            await coro

    async def run() -> None:
        server = a.scheduler()
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        try:
            # Admitted by the org hello; a personal-scope request on that
            # connection is refused (the channel ends without a frame).
            channel = await fleet_direct_connect(
                addr, authenticator=b.channel,
                expected_machine_pub=a.machine.public_hex, session=new_session_id(),
            )
            async with channel:
                epoch = fss.roster_epoch(b.entries, b.root.public_hex)
                store = server._store_for("personal")
                await channel.send_message(fss.encode_pull_request(
                    epoch, compat=store.compatibility_digest(), scope="personal",
                    watermarks={},
                ))
                try:
                    got = await asyncio.wait_for(channel.recv_message(), timeout=5.0)
                except Exception:
                    got = None
                assert got is None, got
            # Blob answers for an org-admitted peer come only from that
            # organization's scope; a personal peer sees every scope.
            assert server._blob_paths(None) == [a.personal, a.alpha]
            assert server._blob_paths(ORG) == [a.alpha]
            assert server._blob_paths(OTHER_ORG) == []
            # An org hello for an organization this machine has no channel
            # for is refused at the hello.
            await refused(fleet_direct_connect(
                addr, authenticator=c.channel,
                expected_machine_pub=a.machine.public_hex, session=new_session_id(),
            ))
            # A co-member's PERSONAL hello is refused as before: its
            # machine is not in A's personal roster.
            await refused(fleet_direct_connect(
                addr, authenticator=b.personal_authenticator(),
                expected_machine_pub=a.machine.public_hex, session=new_session_id(),
            ))
        finally:
            await server.stop()

    asyncio.run(run())


def test_a_round_pulls_the_own_fleet_before_co_members(tmp_path: Path) -> None:
    pa, pb = KeyPair.generate(), KeyPair.generate()
    members = [pa.public_hex, pb.public_hex]
    a = Member(tmp_path, "a", pa, members)
    fleet_mate = KeyPair.generate()
    a.entries = a.entries + (enroll(a.root, machine_pub=fleet_mate.public_hex),)
    co_member_machine = KeyPair.generate().public_hex
    org_peers = {"alpha": {
        co_member_machine: ["ws://127.0.0.1:1"],
        # A machine that is ALSO in the personal roster is pulled on the
        # personal path and never again through the org hello.
        fleet_mate.public_hex: ["ws://127.0.0.1:1"],
    }}
    scheduler = a.scheduler(
        peer_addresses={fleet_mate.public_hex: ["ws://127.0.0.1:1"]},
        org_peers=lambda: org_peers,
    )
    scheduler._roster_snapshot = a.entries
    calls: list[tuple[str, str, bool]] = []

    async def fake_pull(machine_pub, addresses, scope, *, org_channel=None):
        calls.append((scope, machine_pub, org_channel is not None))
        if org_channel is not None:
            scheduler._stopping.set()

    scheduler._pull_scope = fake_pull  # type: ignore[method-assign]
    asyncio.run(scheduler._run())

    assert calls == [
        ("personal", fleet_mate.public_hex, False),
        ("alpha", fleet_mate.public_hex, False),
        ("alpha", co_member_machine, True),
    ]


def test_without_an_org_channel_the_scheduler_is_the_personal_one(tmp_path: Path) -> None:
    pa = KeyPair.generate()
    a = Member(tmp_path, "a", pa, [pa.public_hex])
    scheduler = a.scheduler(with_channel=False, org_peers=lambda: {"alpha": {"ff" * 32: ["ws://x"]}})
    assert scheduler._org_channels() == {}
    assert scheduler._org_channel_for_genesis(ORG) is None
    scheduler._confine_scope("personal", None)
    with pytest.raises(fss.FleetSyncProtocolError):
        scheduler._confine_scope("alpha", ORG)
    calls: list = []

    async def fake_pull(*args, **kwargs):
        calls.append(args)

    scheduler._pull_scope = fake_pull  # type: ignore[method-assign]
    asyncio.run(scheduler._sync_org_peers(set(), 0.0))
    assert calls == []


def test_scope_epochs_are_the_org_epoch_only_with_an_org_channel(tmp_path: Path) -> None:
    pa = KeyPair.generate()
    a = Member(tmp_path, "a", pa, [pa.public_hex])
    with_channel = a.scheduler()
    with_channel._roster_snapshot = a.entries
    personal = fss.roster_epoch(a.entries, a.root.public_hex)
    assert with_channel._scope_epochs("personal") == (personal, personal)
    assert with_channel._scope_epochs("alpha") == (org_epoch(ORG), org_state_key(ORG))
    without = a.scheduler(with_channel=False)
    without._roster_snapshot = a.entries
    assert without._scope_epochs("alpha") == (personal, personal)
    # Shape: every roster_epoch field and validator accepts 64 lowercase hex.
    for value in (org_epoch(ORG), org_state_key(ORG)):
        assert len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)
    assert org_epoch(ORG) != org_epoch(OTHER_ORG)
    assert org_state_key(ORG) != org_state_key(OTHER_ORG)
    assert org_state_key(ORG) != org_epoch(ORG)


def test_a_removal_in_the_ledger_refuses_the_removed_member_at_its_next_hello(tmp_path: Path) -> None:
    """Membership is checked once per connection, at the hello (operator
    decision 2, 2026-11-23): a member removed while connected keeps that
    connection until it closes, and is refused at its next hello."""
    pa, pb = KeyPair.generate(), KeyPair.generate()
    members = [pa.public_hex, pb.public_hex]
    a = Member(tmp_path, "a", pa, members)
    b = Member(tmp_path, "b", pb, members)

    async def run() -> None:
        server = a.scheduler()
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        b_peers = {"alpha": {a.machine.public_hex: [addr]}}
        puller = b.scheduler(org_peers=lambda: b_peers)
        try:
            _insert(a.alpha, "row-1", "before removal")
            await puller.start()
            await _wait(lambda: _has(b.alpha, "row-1"), timeout=30.0, label="row before removal")
            # A connection B holds open, admitted while a member.
            held = await fleet_direct_connect(
                addr, authenticator=b.channel,
                expected_machine_pub=a.machine.public_hex, session=new_session_id(),
            )
            # B's removal folds into A's ledger: the held connection is
            # still served (it is not checked again after its hello).
            a.remove(pb.public_hex)
            async with held:
                epoch = org_epoch(ORG)
                store = server._store_for("alpha")
                await held.send_message(fss.encode_pull_request(
                    epoch, compat=store.compatibility_digest(), scope="alpha",
                    watermarks={},
                ))
                first = await asyncio.wait_for(held.recv_message(), timeout=5.0)
                assert first is not None
                assert held._ws.close_code is None
            # A fresh hello from B: B is not a member in A's ledger,
            # refused at the hello.
            with pytest.raises(Exception):
                await fleet_direct_connect(
                    addr, authenticator=b.channel,
                    expected_machine_pub=a.machine.public_hex, session=new_session_id(),
                )
            # And once B's own ledger folds the removal too, nothing
            # written on A after the removal reaches B.
            b.remove(pb.public_hex)
            _insert(a.alpha, "row-2", "after removal")
            await asyncio.sleep(2.0)
            assert not _has(b.alpha, "row-2")
        finally:
            await puller.stop()
            await server.stop()

    asyncio.run(run())


def test_org_prune_holders_follow_the_membership_ruling(tmp_path: Path) -> None:
    """Who an org store waits for before retiring rows: machines with a
    completed pull under the org key, minus removed personas and the long
    absent; own fleet not special-cased; no completed pull holds nothing."""
    import time as _time

    from tools.network import fleet_org_reachability as reach

    pa, pb, pc = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    members = [pa.public_hex, pb.public_hex, pc.public_hex]
    a = Member(tmp_path, "a", pa, members)
    b = Member(tmp_path, "b", pb, members)   # a current member, active
    c = Member(tmp_path, "c", pc, members)   # will be removed
    scheduler = a.scheduler()
    store = scheduler._store_for("alpha")
    key = org_state_key(ORG)
    now_ns = _time.time_ns()
    # Personas are known from verified reachability rows in A's org store.
    import json, sqlite3 as _sqlite3, uuid
    # Through GraphDB: the store's capture triggers need its registered
    # SQL functions, as any real writer has.
    db = GraphDB(a.alpha)
    try:
        for member in (b, c):
            row = reach.build_row(member.machine, member.persona_cert, ["ws://10.0.0.9:1"])
            db.conn.execute(
                "INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state)"
                " VALUES(?,?,?,?,?,'published')",
                (str(uuid.uuid4()), reach.SET_ID, reach.REVISION, member.machine.public_hex, json.dumps(row)),
            )
        db.conn.commit()
    finally:
        db.close()
    absent = KeyPair.generate().public_hex      # persona unknown, long absent
    fresh_unknown = KeyPair.generate().public_hex  # persona unknown, recent
    never_pulled = KeyPair.generate().public_hex
    for machine in (b.machine.public_hex, c.machine.public_hex, absent, fresh_unknown):
        store.record_served_ack(machine, key, 5)
    store.record_peer(never_pulled, key, online=True)  # a row, but no ack
    with _sqlite3.connect(a.alpha) as conn:
        conn.execute(
            "UPDATE fleet_sync_peer_state SET updated_at_ns=? WHERE machine_public_key=?",
            (now_ns - int(fss.ORG_PRUNE_ABSENCE_S * 1e9) - 1, absent),
        )
    holders = scheduler._org_ack_holders(store, a.channel, a.alpha, key, now_ns=now_ns)
    assert holders == sorted([b.machine.public_hex, c.machine.public_hex, fresh_unknown])
    # C's removal folds into A's ledger: C stops holding at once, and its
    # row is still there.
    a.remove(pc.public_hex)
    holders = scheduler._org_ack_holders(store, a.channel, a.alpha, key, now_ns=now_ns)
    assert holders == sorted([b.machine.public_hex, fresh_unknown])
    assert c.machine.public_hex in store.peer_machines(key)


def test_a_peer_that_keeps_failing_goes_to_the_back_of_the_line(tmp_path: Path) -> None:
    """auto-o7dh8 (SJC-4 2026-11-22): three co-members that could not serve
    took every one-pull round, because peers ranked on last SUCCESS and a
    failing peer never records one. Ranked on last contact (the newer of the
    last success and the last sync attempt), every healthy co-member is
    pulled within a bounded number of rounds. Drives the real org round:
    _sync_org_peers ranks, _sync_scope records the attempt and pulls."""
    pa = KeyPair.generate()
    a = Member(tmp_path, "a", pa, [pa.public_hex])
    failing = [KeyPair.generate().public_hex for _ in range(3)]
    healthy = [KeyPair.generate().public_hex for _ in range(8)]
    peers = {pub: ["ws://127.0.0.1:1"] for pub in failing + healthy}
    scheduler = a.scheduler(org_peers=lambda: {"alpha": peers})
    scheduler._roster_snapshot = a.entries
    assert scheduler.config.max_concurrent_pulls == 1

    # The store's durable last success: healthy peers synced once, long ago;
    # the failing ones never. A healthy pull records a success now.
    success = {pub: 1 for pub in healthy}

    class Store:
        def peer_last_success(self):
            return dict(success)

    scheduler._store_for = lambda scope: Store()  # type: ignore[method-assign]
    pulled: list[str] = []

    async def fake_pull(machine_pub, addresses, scope, *, org_channel=None):
        pulled.append(machine_pub)
        if machine_pub in failing:
            raise fss.FleetSyncPeerUnreachable("cannot serve")
        success[machine_pub] = time.time_ns()

    scheduler._pull_scope = fake_pull  # type: ignore[method-assign]
    rounds = 4 * len(peers)
    for r in range(rounds):
        # Past every backoff: eligibility is not what is under test.
        asyncio.run(scheduler._sync_org_peers(set(), time.monotonic() + 1e6 * (r + 1)))
    assert len(pulled) == rounds
    assert set(healthy) <= set(pulled), sorted(set(healthy) - set(pulled))
    # A failing peer is tried, but no longer on most rounds.
    assert sum(p in failing for p in pulled) < rounds // 2, pulled


def test_a_discovery_round_with_no_member_list_continues(tmp_path: Path) -> None:
    """Discovery reads the member list; when there is none (no ledger) or it
    cannot be read, the round neither raises nor drops the hook's peers: the
    org hello decides on connect."""
    pa, pb = KeyPair.generate(), KeyPair.generate()
    a = Member(tmp_path, "a", pa, [pa.public_hex, pb.public_hex])
    peer = KeyPair.generate().public_hex
    scheduler = a.scheduler(org_peers=lambda: {"alpha": {peer: ["ws://127.0.0.1:1"]}})

    def unreadable():
        raise RuntimeError("the ledger cannot be loaded")

    for members in (lambda: None, unreadable):
        a.channel._ledger_members = members
        assert a.channel.is_member(pb.public_hex) is None
        found = scheduler._org_peer_candidates({"alpha": a.channel})
        assert found == {"alpha": {peer: ("ws://127.0.0.1:1",)}}


def _failing_host_checks(tmp_path: Path, monkeypatch):
    """Two real host checks (org_authority.is_host) that cannot answer: over
    an organization with no ledger, and over one holding a tampered event
    row."""

    from tools.dashboard import org_authority
    from tools.network.ledger import settings_bridge
    from tools.network.ledger.tests.conftest import Sim

    orgs = tmp_path / "host-check-orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    org_authority._fold_cache.clear()
    genesis = Sim().ledger.events()[0]
    settings_bridge.write_event(orgs / "tampered.db", "f" * 64, genesis.to_json().decode("utf-8"))
    return {
        "absent": lambda g, persona: org_authority.is_host("absent", persona),
        "tampered": lambda g, persona: org_authority.is_host("tampered", persona),
    }


def test_discovery_with_a_failing_host_check_still_dials_the_co_members(tmp_path: Path, monkeypatch) -> None:
    import dataclasses
    import json, uuid

    from tools.network import fleet_org_reachability as reach

    pa, pb = KeyPair.generate(), KeyPair.generate()
    a = Member(tmp_path, "a", pa, [pa.public_hex, pb.public_hex])
    b = Member(tmp_path, "b", pb, [pa.public_hex, pb.public_hex])
    db = GraphDB(a.alpha)
    try:
        row = reach.build_row(b.machine, b.persona_cert, ["ws://10.0.0.9:1"])
        db.conn.execute(
            "INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state)"
            " VALUES(?,?,?,?,?,'published')",
            (str(uuid.uuid4()), reach.SET_ID, reach.REVISION, b.machine.public_hex, json.dumps(row)),
        )
        db.conn.commit()
    finally:
        db.close()
    for name, check in _failing_host_checks(tmp_path, monkeypatch).items():
        with pytest.raises(Exception):
            check(ORG, pb.public_hex)            # the check itself cannot answer
        base = a.scheduler()
        scheduler = fss.FleetSyncScheduler(dataclasses.replace(base.config, is_host=check))
        found = scheduler._org_peer_candidates({"alpha": a.channel})
        assert found.get("alpha") == {b.machine.public_hex: ("ws://10.0.0.9:1",)}, name


def test_a_served_request_with_a_failing_host_check_is_refused_not_served_the_full_surface(tmp_path: Path, monkeypatch) -> None:
    import dataclasses

    pa, pb = KeyPair.generate(), KeyPair.generate()
    members = [pa.public_hex, pb.public_hex]
    a = Member(tmp_path, "a", pa, members)
    b = Member(tmp_path, "b", pb, members)
    checks = _failing_host_checks(tmp_path, monkeypatch)

    async def run() -> None:
        # Control: the same pull under a check that answers "not a host" is
        # served the full surface, so the absence below is the refusal.
        server = fss.FleetSyncScheduler(
            dataclasses.replace(a.scheduler().config, is_host=lambda g, persona: False))
        await server.start()
        try:
            _insert(a.alpha, "row-ok", "ok")
            await b.scheduler()._pull_scope(
                a.machine.public_hex, [f"ws://127.0.0.1:{server.port}"], "alpha",
                org_channel=b.channel)
            assert _has(b.alpha, "row-ok")
        finally:
            await server.stop()
        for n, (name, check) in enumerate(checks.items()):
            server = fss.FleetSyncScheduler(dataclasses.replace(a.scheduler().config, is_host=check))
            await server.start()
            addr = f"ws://127.0.0.1:{server.port}"
            try:
                _insert(a.alpha, f"row-{n}", name)
                try:
                    await b.scheduler()._pull_scope(
                        a.machine.public_hex, [addr], "alpha", org_channel=b.channel)
                except Exception:
                    pass                          # the refusal may surface as a failed pull
                # Fails closed: no graph row was served, though the full
                # surface would carry one.
                assert not _has(b.alpha, f"row-{n}"), name
            finally:
                await server.stop()

    asyncio.run(run())


def test_an_org_admitted_pull_may_name_the_organization_by_its_identity(tmp_path: Path) -> None:
    """A scope slug is a machine-local name: two members can hold one
    organization under different slugs and a host holds none (auto-j1n2k).
    An org-admitted connection that names the admitted organization's genesis
    id is served this machine's scope for it, and the reply carries the name
    the peer used."""
    from tools.network.fleet_sync.sweep_receive import SWEEP_BEGIN_KIND

    pa, pb = KeyPair.generate(), KeyPair.generate()
    members = [pa.public_hex, pb.public_hex]
    a = Member(tmp_path, "a", pa, members)
    b = Member(tmp_path, "b", pb, members)

    server = a.scheduler()
    # The unit of the rule: identity resolves to the local scope; the local
    # slug still works; anything else is still refused.
    assert server._confine_scope(ORG, ORG) == "alpha"
    assert server._confine_scope("alpha", ORG) == "alpha"
    assert server._confine_scope("personal", None) == "personal"
    for wrong in ("personal", OTHER_ORG, "beta"):
        with pytest.raises(fss.FleetSyncProtocolError):
            server._confine_scope(wrong, ORG)
    with pytest.raises(fss.FleetSyncProtocolError):
        server._confine_scope(OTHER_ORG, OTHER_ORG)      # no channel for that organization

    # The machine's personal key and the key its organization channel
    # authenticates with can differ. The sweep must name the one this
    # connection authenticated (SJC-3's host, 2026-11-25: "sweep.begin source
    # is not the authenticated peer"). Here the organization channel reports
    # another key than the personal authenticator's.
    real_channel_for = server._org_channel_for_genesis

    class ChannelWithItsOwnKey:
        def __init__(self, channel):
            self._channel = channel

        machine_pub = "dd" * 32

        def __getattr__(self, name):
            return getattr(self._channel, name)

    def channel_for(genesis):
        channel = real_channel_for(genesis)
        return ChannelWithItsOwnKey(channel) if channel is not None else None

    server._org_channel_for_genesis = channel_for

    async def run() -> dict:
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        try:
            channel = await fleet_direct_connect(
                addr, authenticator=b.channel,
                expected_machine_pub=a.machine.public_hex, session=new_session_id(),
            )
            async with channel:
                epoch, _state = server._scope_epochs("alpha")
                store = server._store_for("alpha")
                # A bootstrap pull, so the reply opens with the sweep's
                # begin record, which names the scope.
                await channel.send_message(fss.encode_pull_request(
                    epoch, compat=store.compatibility_digest(), scope=ORG,
                    bootstrap=True, watermarks={},
                ))
                first = await asyncio.wait_for(channel.recv_message(), timeout=5.0)
                return json.loads(first)
        finally:
            await server.stop()

    begin = asyncio.run(run())
    assert begin["kind"] == SWEEP_BEGIN_KIND
    assert begin["scope"] == ORG, "the reply names the scope as the peer asked for it"
    assert begin["source_machine_pub"] == "dd" * 32 != server.authenticator.machine_pub, \
        "the sweep's source is the organization channel's key, not the personal one"
