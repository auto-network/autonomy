"""Organization sync with membership decided from each node's own ledger
(FINAL-DESIGN-and-TASKS §4, tests T1, T2, T5).

Every node here is a real scheduler over a real organization database whose
ledger event rows are the membership source: the organization hello's
authenticator is ``org_member_channel.authenticator`` over that database,
the same membership logic a dashboard and a host service arm. Each node also
carries an adopted checkpoint record, as a node that has adopted one does;
the final behaviour does not consult it.

- T1: a node whose adopted checkpoint names a ledger head it does not hold
  keeps pulling from a peer that holds the head, and receives it.
- T2: a node holding an orphaned ledger event loads its ledger, keeps
  pulling, receives the parent, and then includes the orphan.
- T5: over one admitted organization connection with an unchanged ledger,
  serving and pulling N rows and serving N fountain requests performs no
  ledger-store open and no verification of a stored ledger event's
  signature, for N = 1 and N = 1000 (each received row's own verification
  on apply is not a ledger event and is not counted).
"""

from __future__ import annotations

import asyncio
import dataclasses
import sqlite3
import time
from pathlib import Path

import pytest

from tools.dashboard.tests.membership_sim._harness import Org, RoleSpec, claim_id_of
from tools.graph.db import GraphDB
from tools.graph.models import Source
from tools.network import fleet_sync_scheduler as fss
from tools.network import org_member_channel
from tools.network.fleet_roster import enroll
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.ledger import LedgerStore
from tools.network.ledger import membership_commitment as mc
from tools.network.ledger import settings_bridge

ORG = "genesis-" + "ab" * 28


def _cert(persona: KeyPair, machine: KeyPair):
    now = int(time.time())
    return issue_cert(
        persona, machine.public_hex, scope=("fleet:sync",), org=ORG,
        subject=Subject("persona", persona.public_hex),
        not_before=now - 300, not_after=now + 86_400,
    )


def _insert(path: Path, ids) -> None:
    db = GraphDB(path)
    try:
        for source_id in ids:
            db.insert_source(Source(id=source_id, type="note", title=source_id))
    finally:
        db.close()


def _has(path: Path, source_id: str) -> bool:
    with sqlite3.connect(path) as conn:
        return conn.execute("SELECT 1 FROM sources WHERE id=?", (source_id,)).fetchone() is not None


def _holds_event_row(path: Path, event_id: str) -> bool:
    with sqlite3.connect(path) as conn:
        return conn.execute(
            'SELECT 1 FROM settings WHERE set_id=? AND "key"=?',
            (settings_bridge.SET_ID, event_id)).fetchone() is not None


async def _wait(predicate, *, timeout: float, label: str) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError(f"timed out waiting for {label}")
        await asyncio.sleep(0.05)


class LedgerNode:
    """One member machine: its own personal root and roster, a persona, and
    the organization's database holding *events* as its ledger rows.
    ``record`` is the adopted checkpoint record it carries, by seq."""

    def __init__(self, tmp: Path, name: str, persona: KeyPair, events, record: dict):
        self.key = name
        self.root = KeyPair.generate()
        self.machine = KeyPair.generate()
        self.persona = persona
        self.entries = (enroll(self.root, machine_pub=self.machine.public_hex),)
        self.personal = tmp / name / "personal.db"
        self.orgs_dir = tmp / name / "orgs"
        self.orgs_dir.mkdir(parents=True, exist_ok=True)
        self.alpha = self.orgs_dir / "alpha.db"
        self.ledger_path = str(self.alpha)
        for path in (self.personal, self.alpha):
            db = GraphDB(path)
            try:
                db.activate_fleet_sync_writers(self.machine.public_hex)
            finally:
                db.close()
        # Authored-then-deleted local state keeps the org scope on the delta
        # path, as in test_org_channel_routing.
        _insert(self.alpha, [f"{name}-seed"])
        db = GraphDB(self.alpha)
        try:
            db.conn.execute("DELETE FROM sources WHERE id=?", (f"{name}-seed",))
            db.conn.commit()
        finally:
            db.close()
        for event in sorted(events, key=lambda e: (e.type != "genesis", e.hlc.ts, e.hlc.count)):
            settings_bridge.write_event(self.alpha, event.event_id, event.to_json().decode("utf-8"))
        self._history = {int(record["seq"]): dict(record)}
        self.channel = org_member_channel.authenticator(
            self.machine, _cert(persona, self.machine), self)

    # org_member_channel.MembershipSource
    def history(self) -> dict:
        return dict(self._history)

    def open_ledger(self):
        return LedgerStore(self.ledger_path)

    def scheduler(self, *, org_peers=None, is_host=None) -> fss.FleetSyncScheduler:
        config = fss.FleetSyncRuntimeConfig(
            machine_key=self.machine,
            personal_root_pub=self.root.public_hex,
            roster_entries=lambda: self.entries,
            peer_addresses=lambda: {},
            personal_db_path=self.personal,
            sync_scopes=lambda: {"alpha": self.alpha},
            org_channels=lambda: {"alpha": self.channel},
            org_peer_addresses=org_peers,
            poll_interval=0.2,
            connect_timeout=3.0,
            min_backoff=0.02,
            max_backoff=0.1,
        )
        if is_host is not None:
            config = dataclasses.replace(config, is_host=is_host)
        return fss.FleetSyncScheduler(config)


def _org():
    org = Org.found(org=ORG, roles={"member": RoleSpec(scope_set=("fleet:sync",), requires="self")})
    org.admit("bob", "member")
    return org


def _record(org: Org, seq: int = 1) -> dict:
    heads = org.sim.ledger.heads()
    return {"seq": seq, "members_root": mc.compute_root(org.member_pubs()),
            "ledger_head": heads[0]}


def _admit_elsewhere(org: Org, name: str):
    """Admit *name* in *org*; return the new events in causal order."""
    before = set(org.sim.ledger.all_ids())
    org.admit(name, "member")
    return sorted((org.sim.ledger.get(i) for i in org.sim.ledger.all_ids() - before),
                  key=lambda e: (e.hlc.ts, e.hlc.count))


def test_t1_a_node_adopting_a_head_it_does_not_hold_keeps_pulling_and_receives_it(tmp_path):
    org = _org()
    base = list(org.sim.ledger.events())
    new = _admit_elsewhere(org, "carol")
    claim = claim_id_of(org.sim, org.personas["carol"])
    record = _record(org)                      # names the head carol's claim made
    assert record["ledger_head"] == claim
    a = LedgerNode(tmp_path, "a", org.founder, org.sim.ledger.events(), record)
    b = LedgerNode(tmp_path, "b", org.personas["bob"], base, record)
    assert not _holds_event_row(b.alpha, claim)

    async def run() -> None:
        server = a.scheduler()
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        puller = b.scheduler(org_peers=lambda: {"alpha": {a.machine.public_hex: [addr]}})
        try:
            _insert(a.alpha, ["row-1"])
            await puller.start()
            await _wait(lambda: _has(b.alpha, "row-1") and _holds_event_row(b.alpha, claim),
                        timeout=30.0, label="the row and the missing head")
        finally:
            await puller.stop()
            await server.stop()

    asyncio.run(run())
    store = LedgerStore(b.alpha)
    try:
        assert {e.event_id for e in new} <= set(store.ledger.all_ids())
        assert set(mc.member_pubs(store.fold())) == set(org.member_pubs())
    finally:
        store.close()


def test_t2_a_node_holding_an_orphan_keeps_pulling_receives_the_parent_and_includes_it(tmp_path):
    org = _org()
    base = list(org.sim.ledger.events())
    record = _record(org)                      # at a head both nodes hold
    new = _admit_elsewhere(org, "carol")
    claim = next(e for e in new if e.type == "member.claim")
    assert any(p not in {e.event_id for e in base} for p in claim.parents)
    a = LedgerNode(tmp_path, "a", org.founder, org.sim.ledger.events(), record)
    b = LedgerNode(tmp_path, "b", org.personas["bob"], base + [claim], record)

    store = LedgerStore(b.alpha)               # the load half: B loads, orphan set aside
    try:
        assert claim.event_id in store.ledger.orphans
    finally:
        store.close()

    async def run() -> None:
        server = a.scheduler()
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        puller = b.scheduler(org_peers=lambda: {"alpha": {a.machine.public_hex: [addr]}})
        try:
            _insert(a.alpha, ["row-1"])
            await puller.start()
            await _wait(lambda: _has(b.alpha, "row-1") and all(
                _holds_event_row(b.alpha, e.event_id) for e in new),
                timeout=30.0, label="the row and the orphan's parent")
        finally:
            await puller.stop()
            await server.stop()

    asyncio.run(run())
    store = LedgerStore(b.alpha)
    try:
        assert claim.event_id in store and dict(store.ledger.orphans) == {}
        assert org.personas["carol"].public_hex in mc.member_pubs(store.fold())
    finally:
        store.close()


class _Counts:
    """LedgerStore opens and verifications of a stored ledger event's
    signature (observed at the signature primitive the ledger calls)."""

    def __init__(self, monkeypatch, ledger_sigs):
        from tools.network.ledger import events as events_mod
        from tools.network.ledger import store as store_mod

        self.opens = 0
        self.verifies = 0
        self.counting = False
        real_init = store_mod.LedgerStore.__init__
        real_verify = events_mod.verify_signature

        def init(store, *args, **kwargs):
            if self.counting:
                self.opens += 1
            return real_init(store, *args, **kwargs)

        def verify(public_hex, sig_hex, data):
            if self.counting and sig_hex in ledger_sigs:
                self.verifies += 1
            return real_verify(public_hex, sig_hex, data)

        monkeypatch.setattr(store_mod.LedgerStore, "__init__", init)
        monkeypatch.setattr(events_mod, "verify_signature", verify)


@pytest.mark.parametrize("n", [1, 1000])
def test_t5_an_admitted_connection_does_no_ledger_work_after_the_hello(tmp_path, monkeypatch, n):
    from tools.dashboard import org_authority
    from tools.network import fleet_transfer
    from tools.network.fleet_sync_channel import fleet_direct_connect
    from tools.network.relaykit.direct import new_session_id

    org = _org()
    events = list(org.sim.ledger.events())
    record = _record(org)
    a = LedgerNode(tmp_path, "a", org.founder, events, record)
    b = LedgerNode(tmp_path, "b", org.personas["bob"], events, record)
    counts = _Counts(monkeypatch, {e.sig for e in events})
    # A's host check is the dashboard's (org_authority, over A's database).
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(a.orgs_dir))
    org_authority._fold_cache.clear()

    async def fountain_reply(message, *, peer_pub, admitted_org):
        return b'{"v":1,"ok":true}'

    monkeypatch.setattr(fleet_transfer, "serve", fountain_reply)

    async def run() -> None:
        server = a.scheduler(is_host=lambda genesis, persona: org_authority.is_host("alpha", persona))
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        puller = b.scheduler()
        try:
            # A first pull: both sides' member lists and A's host fold exist
            # from here; the ledger does not change after it.
            _insert(a.alpha, ["warm"])
            await puller._pull_scope(a.machine.public_hex, [addr], "alpha", org_channel=b.channel)
            assert _has(b.alpha, "warm")

            counts.counting = True
            ids = [f"row-{i}" for i in range(n)]
            _insert(a.alpha, ids)
            await puller._pull_scope(a.machine.public_hex, [addr], "alpha", org_channel=b.channel)
            assert _has(b.alpha, ids[0]) and _has(b.alpha, ids[-1])

            # n fountain requests on one admitted connection: the hello
            # checks membership once, and no request after it reads the ledger.
            channel = await fleet_direct_connect(
                addr, authenticator=b.channel,
                expected_machine_pub=a.machine.public_hex, session=new_session_id())
            async with channel:
                for i in range(n):
                    await channel.send_message(
                        b'{"op":"fountain.ask","v":1,"query":{"n":%d}}' % i)
                    reply = await asyncio.wait_for(channel.recv_message(), timeout=10.0)
                    assert reply == b'{"v":1,"ok":true}'
            counts.counting = False
        finally:
            await server.stop()

    asyncio.run(run())
    assert (counts.opens, counts.verifies) == (0, 0)


def test_store_fold_at_loads_the_ledger_once_per_ledger_change(tmp_path, monkeypatch):
    """The organization-secret check's fold_at is cached by ledger depth: N
    checks against an unchanged ledger verify each ledger event once, not N
    times (P0 run 9: store_fold_at was ~70% of a node's verifications)."""
    from tools.network.settingskit import authority

    org = _org()
    events = list(org.sim.ledger.events())
    node = LedgerNode(tmp_path, "a", org.founder, events, _record(org))
    authority.forget()
    heads = list(org.sim.ledger.heads())
    counts = _Counts(monkeypatch, {e.sig for e in events})

    counts.counting = True
    conn = sqlite3.connect(node.alpha)
    try:
        for _ in range(50):
            assert authority.store_fold_at(conn)(heads) is not None
    finally:
        conn.close()
    first = counts.verifies
    assert 0 < first <= 2 * len(events) + 8      # one load and one fold, not fifty

    counts.verifies = 0
    conn = sqlite3.connect(node.alpha)
    try:
        authority.store_fold_at(conn)(heads)
    finally:
        conn.close()
    counts.counting = False
    assert counts.verifies == 0  # unchanged ledger: served from the cache
