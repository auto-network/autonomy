"""Write floors (auto-mmwgu): an origin's watermark advances without writes.

Acceptance from the bead: a racing writer never commits at or below a
sealed write floor; a backward clock pauses write floors and writes are refused until the
clock passes the floor; a write floor sealed on A reaches C through B without A
serving C; a persona write floor is the minimum machine position and is sealed only
once every roster machine has a position.
"""
from __future__ import annotations

import asyncio
import sqlite3
import time
from pathlib import Path

import pytest

from tools.graph.db import GraphDB
from tools.graph.models import Source
from tools.network.fleet_roster import enroll
from tools.network.fleet_sync import write_floors
from tools.network.fleet_sync.catalog import MutationCatalog, WatermarkError
from tools.network.fleet_sync.tests.test_protocol_v4 import (
    _eventually, _insert, _prepare, _scheduler, _title,
)
from tools.network.fleet_sync_scheduler import (
    FLEET_SYNC_PROTOCOL_VERSION, SQLiteFleetSyncStore, _TRANSACTION_MAGIC,
    encode_pull_request, roster_epoch,
)
from tools.network.idkit import KeyPair, Subject, issue_cert

ORG = "genesis-" + "ab" * 28


def _insert_source(conn, identity: str) -> None:
    conn.execute(
        "INSERT INTO sources(id,type,title,metadata,created_at,ingested_at) "
        "VALUES(?,?,?,?,?,?)",
        (identity, "note", identity, "{}", "2026-09-19T00:00:00Z", "2026-09-19T00:00:00Z"),
    )


# ── machine write floor ─────────────────────────────────────────────────────────────

def test_a_racing_writer_never_commits_at_or_below_a_sealed_write_floor(tmp_path: Path) -> None:
    """10,000 interleavings of a write floor and a write on two connections. The
    write's stamp is drawn around the floor the write floor just raised, so about
    half the attempts land at or below it. The gate's answer is checked
    exactly every time: refused if and only if the stamp is at or below
    the floor, and what the store recorded afterwards is exactly the set
    of accepted stamps. Deterministic, so a failure reproduces."""
    import random

    machine = KeyPair.generate()
    path = tmp_path / "race.db"
    db = GraphDB(path)
    catalog = MutationCatalog(db.conn, machine.public_hex)
    catalog.install()
    db.conn.execute("PRAGMA synchronous=OFF")
    sealer = sqlite3.connect(path, timeout=30)
    sealer.execute("PRAGMA synchronous=OFF")
    rng = random.Random(10_000)
    clock = 1_000_000
    sealed: list[int] = []
    accepted: list[int] = []
    refused = 0
    for i in range(10_000):
        if rng.random() < 0.5:
            clock += rng.randint(1, 5)
            sealed_ns = write_floors.seal_machine_write_floor(sealer, machine, machine.public_hex, clock)
            assert sealed_ns is not None and (not sealed or sealed_ns >= sealed[-1])
            sealed.append(sealed_ns)
        floor = db.conn.execute(
            "SELECT write_floor FROM fleet_sync_state WHERE singleton=1"
        ).fetchone()[0]
        last = accepted[-1] if accepted else 0
        # The writer shares the machine clock: a stamp is never ahead of it.
        clock += rng.randint(1, 5)
        stamp = clock - rng.randint(0, 6)
        try:
            with catalog.transaction(stamp, f"w{i}"):
                pass
        except WatermarkError:
            refused += 1
            assert stamp <= max(floor, last), (i, stamp, floor, last)
            continue
        assert stamp > max(floor, last), (i, stamp, floor, last)
        accepted.append(stamp)
    assert sealed and accepted and refused, (len(sealed), len(accepted), refused)
    recorded = [int(r[0]) for r in db.conn.execute(
        "SELECT timestamp_ns FROM fleet_sync_transactions ORDER BY id"
    )]
    assert recorded == accepted
    assert all(later > earlier for earlier, later in zip(recorded, recorded[1:]))
    final_floor = db.conn.execute(
        "SELECT write_floor FROM fleet_sync_state WHERE singleton=1"
    ).fetchone()[0]
    assert final_floor == sealed[-1]
    db.close(); sealer.close()


def test_a_backward_clock_pauses_write_floors_and_writes_until_it_passes_the_floor(tmp_path: Path) -> None:
    machine = KeyPair.generate()
    db = GraphDB(tmp_path / "clock.db")
    catalog = MutationCatalog(db.conn, machine.public_hex)
    catalog.install()
    with catalog.transaction(10, "t0"):
        _insert_source(db.conn, "s0")
    conn = db.conn
    assert write_floors.seal_machine_write_floor(conn, machine, machine.public_hex, 1_000) == 1_000
    # The clock steps back: no write floor, and the gate refuses a write below the floor.
    assert write_floors.seal_machine_write_floor(conn, machine, machine.public_hex, 500) is None
    with pytest.raises(WatermarkError):
        with catalog.transaction(600, "t1"):
            _insert_source(db.conn, "s1")
    assert catalog.origin_watermarks()[machine.public_hex] == 1_000
    # The clock passes the floor, but nothing was written or applied: the
    # held floor stands (a floor acknowledges rows, it is not a clock).
    assert write_floors.seal_machine_write_floor(conn, machine, machine.public_hex, 1_100) == 1_000
    # A write: the next seal is max(last write, now), never below the last write.
    with catalog.transaction(1_200, "t2"):
        _insert_source(db.conn, "s2")
    assert write_floors.seal_machine_write_floor(conn, machine, machine.public_hex, 1_150) == 1_200, (
        "a write floor is max(last write, now), never below the last write"
    )
    db.close()


def test_a_machine_write_floor_is_verified_against_the_origin_key(tmp_path: Path) -> None:
    origin, other = KeyPair.generate(), KeyPair.generate()
    db = GraphDB(tmp_path / "adopt.db")
    MutationCatalog(db.conn, other.public_hex).install()
    good = {"origin": origin.public_hex, "write_floor_ns": 5_000,
            "sig": origin.sign_hex(write_floors.machine_write_floor_body(origin.public_hex, 5_000, origin.public_hex))}
    assert write_floors.adopt_machine_write_floor(db.conn, good) is True
    assert write_floors.adopt_machine_write_floor(db.conn, good) is False          # not newer
    assert write_floors.machine_write_floors(db.conn)[origin.public_hex][0] == 5_000
    forged = dict(good, write_floor_ns=9_000)                              # signature is for 5_000
    with pytest.raises(write_floors.WriteFloorError):
        write_floors.adopt_machine_write_floor(db.conn, forged)
    signed_by_other = {"origin": origin.public_hex, "write_floor_ns": 9_000,
                       "sig": other.sign_hex(write_floors.machine_write_floor_body(origin.public_hex, 9_000, origin.public_hex))}
    with pytest.raises(write_floors.WriteFloorError):
        write_floors.adopt_machine_write_floor(db.conn, signed_by_other)
    assert write_floors.machine_write_floors(db.conn)[origin.public_hex][0] == 5_000
    # A stored floor is not a position: the watermark is the cursor alone.
    catalog = MutationCatalog(db.conn, other.public_hex)
    assert catalog.origin_watermarks().get(origin.public_hex, 0) == 0
    # With no row of the origin held, the claim moves the cursor to the floor.
    assert catalog.claim_write_floor(origin.public_hex, 5_000) is True
    assert catalog.origin_watermarks()[origin.public_hex] == 5_000
    assert catalog.claim_write_floor(origin.public_hex, 5_000) is False           # not above
    db.close()


def test_a_write_floor_signed_by_the_delegated_process_key_verifies_through_its_chain(tmp_path: Path) -> None:
    """Production signs with a process key the machine key delegated to
    (fleet:sync, machine-direct), never with the machine key itself: the
    origin IS the machine key, and the write floor carries the delegation so a
    receiver walks origin -> signer. Live-fleet failure 2026-09-19."""
    machine, process, stranger = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(
        machine, process.public_hex, scope=["fleet:sync"], org="personal:" + "ab" * 32,
        subject=Subject("machine", "m-1"), not_before=now - 60, not_after=now + 3600,
    )
    db = GraphDB(tmp_path / "delegated.db")
    catalog = MutationCatalog(db.conn, machine.public_hex)
    catalog.install()
    with catalog.transaction(10, "t0"):
        _insert_source(db.conn, "s0")
    # A delegate without its delegation cannot seal.
    with pytest.raises(write_floors.WriteFloorError):
        write_floors.seal_machine_write_floor(db.conn, process, machine.public_hex, 1_000)
    assert write_floors.seal_machine_write_floor(db.conn, process, machine.public_hex, 1_000, cert=cert) == 1_000
    record = write_floors.machine_write_floor_records(db.conn)[machine.public_hex]
    assert record["signer"] == process.public_hex and record["cert"] is not None
    frame = {"origin": machine.public_hex, **record}
    assert write_floors.verify_machine_write_floor(frame, now=now)["write_floor_ns"] == 1_000
    # A receiver adopts it through the same verification.
    peer = GraphDB(tmp_path / "peer.db")
    MutationCatalog(peer.conn, stranger.public_hex).install()
    assert write_floors.adopt_machine_write_floor(peer.conn, frame) is True
    peer_catalog = MutationCatalog(peer.conn, stranger.public_hex)
    assert peer_catalog.claim_write_floor(machine.public_hex, 1_000) is True
    assert peer_catalog.origin_watermarks()[machine.public_hex] == 1_000
    # A chain anchored elsewhere, a wrong scope, or a leaf that is not the
    # signer is refused.
    other_cert = issue_cert(
        stranger, process.public_hex, scope=["fleet:sync"], org="personal:" + "ab" * 32,
        subject=Subject("machine", "m-1"), not_before=now - 60, not_after=now + 3600,
    )
    with pytest.raises(write_floors.WriteFloorError):
        write_floors.verify_machine_write_floor({**frame, "cert": other_cert.to_dict()}, now=now)
    wide = issue_cert(
        machine, process.public_hex, scope=["fleet:sync", "link:*"], org="personal:" + "ab" * 32,
        subject=Subject("machine", "m-1"), not_before=now - 60, not_after=now + 3600,
    )
    with pytest.raises(write_floors.WriteFloorError, match="excess"):
        write_floors.verify_machine_write_floor({**frame, "cert": wide.to_dict()}, now=now)
    # The one process delegation also carries session:control
    # (fleet_process_scope); a write floor under it verifies unchanged.
    both = issue_cert(
        machine, process.public_hex, scope=["fleet:sync", "session:control"],
        org="personal:" + "ab" * 32,
        subject=Subject("machine", "m-1"), not_before=now - 60, not_after=now + 3600,
    )
    assert write_floors.verify_machine_write_floor(
        {**frame, "cert": both.to_dict()}, now=now)["write_floor_ns"] == 1_000
    with pytest.raises(write_floors.WriteFloorError):
        write_floors.verify_machine_write_floor({**frame, "signer": stranger.public_hex}, now=now)
    db.close(); peer.close()


# ── propagation through the real pull ──────────────────────────────────────

def test_a_write_floor_sealed_on_a_reaches_c_through_b_without_a_serving_c(tmp_path: Path) -> None:
    async def run() -> None:
        root = KeyPair.generate()
        keys = [KeyPair.generate() for _ in range(3)]
        paths = [tmp_path / f"m{i}.db" for i in range(3)]
        for key, path in zip(keys, paths):
            _prepare(path, key)
        entries = [enroll(root, machine_pub=k.public_hex, seq=i) for i, k in enumerate(keys)]
        a = _scheduler(keys[0], root, entries, paths[0])
        await a.start()
        b = _scheduler(keys[1], root, entries, paths[1],
                       peers={keys[0].public_hex: [f"ws://127.0.0.1:{a.port}"]})
        await b.start()
        # C dials ONLY B. It never has an address for A.
        c = _scheduler(keys[2], root, entries, paths[2],
                       peers={keys[1].public_hex: [f"ws://127.0.0.1:{b.port}"]})
        _insert(paths[0], "from-a", "a wrote once")
        await c.start()
        try:
            await _eventually(lambda: _title(paths[2], "from-a") == "a wrote once", timeout=10)
            written_at = SQLiteFleetSyncStore(paths[0]).origin_watermarks()[keys[0].public_hex]
            # A wrote once and is idle from here on: it sealed one floor at or
            # above that write, acknowledging it, and C learns it via B.
            def c_has_a_floor_covering_the_write() -> bool:
                held = SQLiteFleetSyncStore(paths[2]).machine_write_floors().get(keys[0].public_hex)
                return held is not None and held[0] >= written_at
            await _eventually(c_has_a_floor_covering_the_write, timeout=10)
            write_floor_on_a = SQLiteFleetSyncStore(paths[0]).machine_write_floors()[keys[0].public_hex][0]
            floor_on_c = SQLiteFleetSyncStore(paths[2]).machine_write_floors()[keys[0].public_hex][0]
            assert floor_on_c <= write_floor_on_a
            # Held, then claimed as the cursor once every row below it is here
            # (zero rows here): two store writes, so wait for the second.
            def c_claimed_what_it_holds() -> bool:
                store = SQLiteFleetSyncStore(paths[2])
                held = store.machine_write_floors()[keys[0].public_hex][0]
                return store.origin_watermarks()[keys[0].public_hex] == held
            await _eventually(c_claimed_what_it_holds, timeout=10)
            # Settled: A learned nothing since, so its floor does not move, and
            # B holds exactly the floor A sealed after its write.
            await asyncio.sleep(0.5)
            assert SQLiteFleetSyncStore(paths[0]).machine_write_floors()[keys[0].public_hex][0] == write_floor_on_a
            assert SQLiteFleetSyncStore(paths[1]).machine_write_floors()[keys[0].public_hex][0] == write_floor_on_a
        finally:
            await c.stop(); await b.stop(); await a.stop()

    asyncio.run(run())


def test_a_puller_passes_a_transaction_it_is_sent_nothing_of_by_the_write_floor(tmp_path: Path) -> None:
    """A's first write is overwritten by its second, so nothing of the first
    survives. B is sent the second and not a word about the first (no
    transaction.empty: SJC-3 received 107,094 of them for 15 rows on
    2026-11-25). B's position for A still passes both: A's write floor ends
    the reply, once."""
    async def run() -> None:
        root = KeyPair.generate()
        keys = [KeyPair.generate() for _ in range(2)]
        paths = [tmp_path / f"m{i}.db" for i in range(2)]
        for key, path in zip(keys, paths):
            _prepare(path, key)
        entries = [enroll(root, machine_pub=k.public_hex, seq=i) for i, k in enumerate(keys)]
        _insert(paths[0], "row", "first")
        db = GraphDB(paths[0])
        try:
            db.conn.execute("UPDATE sources SET title='second' WHERE id='row'")
            db.conn.commit()
        finally:
            db.close()
        a_pub = keys[0].public_hex
        conn = sqlite3.connect(paths[0])
        try:
            on_a = conn.execute(
                "SELECT t.id, t.timestamp_ns, EXISTS(SELECT 1 FROM fleet_sync_catalog c "
                "WHERE c.transaction_ref=t.id) FROM fleet_sync_transactions t "
                "JOIN fleet_sync_origins o ON o.id=t.origin_id WHERE o.incarnation=? "
                "ORDER BY t.timestamp_ns", (a_pub,)).fetchall()
        finally:
            conn.close()
        assert [bool(cited) for _id, _ts, cited in on_a] == [False, True], on_a
        newest = on_a[-1][1]
        a = _scheduler(keys[0], root, entries, paths[0])
        await a.start()
        b = _scheduler(keys[1], root, entries, paths[1],
                       peers={a_pub: [f"ws://127.0.0.1:{a.port}"]})
        await b.start()
        try:
            await _eventually(lambda: _title(paths[1], "row") == "second", timeout=10)
            def b_passed_everything_a_wrote() -> bool:
                return SQLiteFleetSyncStore(paths[1]).origin_watermarks().get(a_pub, 0) >= newest
            await _eventually(b_passed_everything_a_wrote, timeout=10)
            conn = sqlite3.connect(paths[1])
            try:
                held = conn.execute(
                    "SELECT COUNT(*) FROM fleet_sync_transactions t JOIN fleet_sync_origins o "
                    "ON o.id=t.origin_id WHERE o.incarnation=?", (a_pub,)).fetchone()[0]
            finally:
                conn.close()
            assert held == 1, "B records the transaction it was sent rows of, and no other"
        finally:
            await b.stop(); await a.stop()

    asyncio.run(run())


def test_a_transaction_held_in_part_whose_rest_was_overwritten_is_whole_at_the_floor(tmp_path: Path) -> None:
    """A pull dropped after the first group of a transaction, so the puller
    holds it incomplete and its cursor waits before it. Before the next pull
    every row of it is overwritten on the server, which now sends nothing
    about it. The floor that ends that reply completes it here: the cursor
    reaches the floor instead of waiting for ever (review of 7f51adf6e)."""
    import json as _json

    root, machine, peer = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    server_path, client_path = tmp_path / "server.db", tmp_path / "client.db"
    _prepare(server_path, machine)
    _prepare(client_path, peer)
    origin = machine.public_hex
    for i in range(3):
        _insert(server_path, f"row-{i}", "one")
    server_db, client_db = GraphDB(server_path), GraphDB(client_path)
    try:
        server_catalog = server_db.conn._fleet_sync_functions_owner
        client_catalog = client_db.conn._fleet_sync_functions_owner
        served = server_catalog.next_transactions_for_origin(origin, 0, None, limit=10)
        assert len(served) == 3
        client_catalog.apply_remote_batch(served[0][3], complete=True)
        client_catalog.apply_remote_batch(served[1][3], complete=False)   # the pull drops here
        held_at = client_catalog.origin_watermarks()[origin]
        assert held_at == served[0][1]
        middle = served[1][2]
        server_db.conn.execute("UPDATE sources SET title='two' WHERE id='row-1'")
        server_db.conn.commit()
    finally:
        server_db.close(); client_db.close()
    store = SQLiteFleetSyncStore(server_path)
    assert store.seal_machine_write_floor(machine, time.time_ns()) is not None
    entries = [enroll(root, machine_pub=machine.public_hex),
               enroll(root, machine_pub=peer.public_hex, seq=1)]
    server = _scheduler(machine, root, entries, server_path)
    server._roster_snapshot = tuple(entries)
    request = encode_pull_request(
        roster_epoch(server._roster_snapshot, root.public_hex),
        compat=store.compatibility_digest(), watermarks={origin: held_at},
    )

    async def frames() -> list[bytes]:
        stream = await server._handle("t" * 32, request, peer.public_hex)
        return [f async for f in stream]

    out = asyncio.run(frames())
    assert not any(middle.encode() in f for f in out), "nothing is sent about the overwritten transaction"
    assert not any(b'"transaction.empty"' in f for f in out)
    floors = [_json.loads(f) for f in out if f.startswith(b"{") and b'"machine.write_floor"' in f]
    assert [f["origin"] for f in floors] == [origin]
    client = SQLiteFleetSyncStore(client_path)
    # The reply's rows are applied before its floor is adopted, as a pull does.
    client_db = GraphDB(client_path)
    server_db = GraphDB(server_path)
    try:
        rest = [row for row in server_db.conn._fleet_sync_functions_owner
                .next_transactions_for_origin(origin, held_at, None, limit=10) if row[3]]
        assert rest and middle not in [row[2] for row in rest]
        for row in rest:
            client_db.conn._fleet_sync_functions_owner.apply_remote_batch(row[3], complete=True)
    finally:
        server_db.close(); client_db.close()
    def unresolved() -> dict:
        db = GraphDB(client_path)
        try:
            return db.conn._fleet_sync_functions_owner.unresolved_transactions()
        finally:
            db.close()

    assert unresolved() == {origin: len(rest) + 1}
    # A transaction the reply itself left open is not completed by its floor.
    client.adopt_machine_write_floor(floors[0], (middle,))
    assert unresolved() == {origin: len(rest) + 1}
    client.adopt_machine_write_floor(floors[0])
    assert unresolved() == {}
    assert client.origin_watermarks()[origin] == int(floors[0]["write_floor_ns"])


def test_a_host_is_told_a_large_transaction_is_whole_when_its_later_rows_are_hidden(tmp_path: Path, monkeypatch) -> None:
    """A transaction of more rows than one group, of which a host may read
    only the first: the later slices yield nothing for it. The one group it
    is sent says last=true, so the host does not hold the transaction open
    (review of 6862e5cc7)."""
    import json as _json
    import uuid as _uuid
    from tools.network import fleet_sync_scheduler as scheduler_mod
    from tools.network.fleet_sync.projection import Projection
    from tools.network.fleet_sync_scheduler import decode_transaction_header

    monkeypatch.setattr(scheduler_mod, "SERVE_GROUP_OPERATIONS", 5)
    root, machine, peer = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    path = tmp_path / "server.db"
    _prepare(path, machine)
    db = GraphDB(path)
    try:
        catalog = db.conn._fleet_sync_functions_owner
        with catalog.transaction(time.time_ns(), "local:large"):
            for i, set_id in enumerate(["autonomy.org.shared-folder-head"]
                                       + ["autonomy.org.shared-folder-lease"] * 12):
                db.conn.execute(
                    "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
                    " VALUES (?,?,1,?,?,'raw')",
                    (str(_uuid.uuid4()), set_id, f"k{i}", _json.dumps({"v": i})),
                )
        db.conn.commit()
    finally:
        db.close()
    store = SQLiteFleetSyncStore(path)
    assert store.seal_machine_write_floor(machine, time.time_ns()) is not None
    entries = [enroll(root, machine_pub=machine.public_hex),
               enroll(root, machine_pub=peer.public_hex, seq=1)]
    server = _scheduler(machine, root, entries, path)
    server._roster_snapshot = tuple(entries)
    server._projection_for = lambda *_a, **_k: Projection.HOST
    request = encode_pull_request(
        roster_epoch(server._roster_snapshot, root.public_hex),
        compat=store.compatibility_digest(), watermarks={},
    )

    async def frames() -> list[bytes]:
        stream = await server._handle("t" * 32, request, peer.public_hex)
        return [f async for f in stream]

    out = asyncio.run(frames())
    headers = [decode_transaction_header(f) for f in out if f.startswith(_TRANSACTION_MAGIC)]
    large = [h for h in headers if h[1] == "local:large"]
    assert len(large) == 1, headers
    assert large[0][2] == 1 and large[0][-1] is True, large    # one row, and it is the last group


def test_write_floor_frames_follow_every_transaction_in_a_served_stream(tmp_path: Path) -> None:
    """The adoption invariant on the wire: no machine.write_floor frame precedes any
    transaction header in one pull reply."""
    root, machine, peer = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    path = tmp_path / "server.db"
    _prepare(path, machine)
    for i in range(3):
        _insert(path, f"row-{i}", "served before the write floor")
    store = SQLiteFleetSyncStore(path)
    assert store.seal_machine_write_floor(machine, time.time_ns()) is not None
    entries = [enroll(root, machine_pub=machine.public_hex),
               enroll(root, machine_pub=peer.public_hex, seq=1)]
    server = _scheduler(machine, root, entries, path)
    server._roster_snapshot = tuple(entries)
    request = encode_pull_request(
        roster_epoch(server._roster_snapshot, root.public_hex),
        compat=store.compatibility_digest(),
    )

    async def frames() -> list[bytes]:
        stream = await server._handle("t" * 32, request, peer.public_hex)
        return [f async for f in stream]

    out = asyncio.run(frames())
    kinds = [
        "header" if f.startswith(_TRANSACTION_MAGIC)
        else ("write floor" if f.startswith(b"{") and b'"machine.write_floor"' in f else "other")
        for f in out
    ]
    assert "header" in kinds and "write floor" in kinds
    assert kinds.index("write floor") > max(i for i, k in enumerate(kinds) if k == "header")


def _floor_record(ns: int, signer: str, *, cert):
    """A held machine.write_floor record, with or without a delegation cert."""
    return {"write_floor_ns": ns, "sig": "ab" * 64, "signer": signer, "cert": cert}


def test_a_member_is_sent_only_machine_floors_certified_for_its_own_org():
    """A member (or a host) of one organization receives a machine write floor
    only when the floor's certificate names that organization, or carries no
    certificate. A floor certified for a different organization is withheld.
    Real certificates here, so the org field is exactly the form admitted_org
    takes: an organization's ledger genesis id. The rows are unaffected (floors
    ride after the transaction stream and only complete origins at or below
    them, never a precondition for a row). A FULL / own-computer serve
    (member_org=None) sends every held floor."""
    import json

    machine, process, root = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    genesis = "a1" * 32                       # the org's ledger genesis id: admitted_org's form
    now = int(time.time())

    def cert(org):
        return issue_cert(
            machine, process.public_hex, org=org,
            subject=Subject("machine", machine.public_hex), scope=["fleet:sync"],
            not_before=now - 60, not_after=now + 3600).to_dict()

    own = cert(genesis)
    foreign = cert(f"personal:{root.public_hex}")
    assert own["org"] == genesis and foreign["org"] != genesis

    records = {
        "origin-own": _floor_record(100, machine.public_hex, cert=own),
        "origin-foreign": _floor_record(100, machine.public_hex, cert=foreign),
        "origin-direct": _floor_record(100, machine.public_hex, cert=None),
    }
    bounds = {origin: 1_000 for origin in records}
    version = FLEET_SYNC_PROTOCOL_VERSION

    def origins(frames):
        return {json.loads(f)["origin"] for f in frames}

    # A member admitted to the organization's genesis: the foreign-org floor is
    # withheld; its own-org and the certless machine-direct floor go.
    assert origins(write_floors.machine_write_floor_frames(
        records, version, {}, bounds, member_org=genesis)) == {"origin-own", "origin-direct"}
    # An own-computer / FULL serve: every held floor.
    assert origins(write_floors.machine_write_floor_frames(
        records, version, {}, bounds)) == {"origin-own", "origin-foreign", "origin-direct"}


def test_a_floor_with_a_certificate_is_resealed_once_without_one(tmp_path: Path) -> None:
    """A quiet organization scope: a floor that carries a certificate is sealed
    once more without a certificate, and then stands. Its write_floor_ns moves,
    so a member takes the newer floor."""
    machine, process = KeyPair.generate(), KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(
        machine, process.public_hex, scope=["fleet:sync"], org="personal:" + "ab" * 32,
        subject=Subject("machine", "m-1"), not_before=now - 60, not_after=now + 3600,
    )
    db = GraphDB(tmp_path / "quiet.db")
    catalog = MutationCatalog(db.conn, machine.public_hex)
    catalog.install()
    with catalog.transaction(10, "t0"):
        _insert_source(db.conn, "s0")
    # Sealed by the process key, carrying the certificate.
    assert write_floors.seal_machine_write_floor(db.conn, process, machine.public_hex, 1_000, cert=cert) == 1_000
    assert write_floors.machine_write_floor_records(db.conn)[machine.public_hex]["cert"] is not None
    # Nothing written since (a quiet scope). The machine signs its own floor
    # directly, no certificate: the held floor is resealed once without it.
    assert write_floors.seal_machine_write_floor(db.conn, machine, machine.public_hex, 2_000, cert=None) == 2_000
    rec = write_floors.machine_write_floor_records(db.conn)[machine.public_hex]
    assert rec["cert"] is None and rec["signer"] == machine.public_hex
    # A further quiet seal stands: nothing to drop, nothing written.
    assert write_floors.seal_machine_write_floor(db.conn, machine, machine.public_hex, 3_000, cert=None) == 2_000
    assert write_floors.machine_write_floor_records(db.conn)[machine.public_hex]["cert"] is None
    db.close()


def test_a_member_replaces_a_held_certificate_floor_with_a_certificateless_one(tmp_path: Path) -> None:
    """A member takes the newer floor in place of one with a certificate:
    having a floor that carries a certificate, it adopts the machine's later
    certificate-less floor in its place."""
    machine, process, peer = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(
        machine, process.public_hex, scope=["fleet:sync"], org="personal:" + "ab" * 32,
        subject=Subject("machine", "m-1"), not_before=now - 60, not_after=now + 3600,
    )
    old = {"origin": machine.public_hex, "write_floor_ns": 1_000, "signer": process.public_hex,
           "cert": cert.to_dict(),
           "sig": process.sign_hex(write_floors.machine_write_floor_body(machine.public_hex, 1_000, process.public_hex))}
    db = GraphDB(tmp_path / "member.db")
    MutationCatalog(db.conn, peer.public_hex).install()
    assert write_floors.adopt_machine_write_floor(db.conn, old) is True
    assert write_floors.machine_write_floor_records(db.conn)[machine.public_hex]["cert"] is not None
    new = {"origin": machine.public_hex, "write_floor_ns": 2_000, "signer": machine.public_hex, "cert": None,
           "sig": machine.sign_hex(write_floors.machine_write_floor_body(machine.public_hex, 2_000, machine.public_hex))}
    assert write_floors.adopt_machine_write_floor(db.conn, new) is True
    rec = write_floors.machine_write_floor_records(db.conn)[machine.public_hex]
    assert rec["cert"] is None and rec["signer"] == machine.public_hex
    db.close()


# ── persona write floor ─────────────────────────────────────────────────────────────

def _persona_cert(persona: KeyPair, machine: KeyPair, org: str = ORG):
    now = int(time.time())
    return issue_cert(
        persona, machine.public_hex, scope=["fleet:sync"], org=org,
        subject=Subject("persona", persona.public_hex),
        not_before=now - 60, not_after=now + 3600,
    )


def test_a_persona_write_floor_is_the_minimum_cursor_over_the_whole_roster(tmp_path: Path) -> None:
    persona, sealer = KeyPair.generate(), KeyPair.generate()
    machines = [sealer] + [KeyPair.generate() for _ in range(2)]
    db = GraphDB(tmp_path / "org.db")
    MutationCatalog(db.conn, sealer.public_hex).install()
    cert = _persona_cert(persona, sealer)
    roster = {m.public_hex for m in machines}
    positions = {machines[0].public_hex: 300, machines[1].public_hex: 100, machines[2].public_hex: 200}
    record = write_floors.seal_persona_write_floor(
        db.conn, signer=sealer, persona_cert=cert, org=ORG,
        roster_machines=roster, positions=positions,
    )
    assert record is not None and record["write_floor_ns"] == 100
    assert record["machines"] == positions
    # A fourth machine enrolled but never heard from blocks the next seal.
    fourth = KeyPair.generate()
    assert write_floors.seal_persona_write_floor(
        db.conn, signer=sealer, persona_cert=cert, org=ORG,
        roster_machines=roster | {fourth.public_hex},
        positions={**positions, machines[1].public_hex: 400},
    ) is None
    assert write_floors.persona_frontiers(db.conn) == {persona.public_hex: 100}
    # Once it has a position the seal moves to the new minimum.
    moved = write_floors.seal_persona_write_floor(
        db.conn, signer=sealer, persona_cert=cert, org=ORG,
        roster_machines=roster | {fourth.public_hex},
        positions={**positions, machines[1].public_hex: 400, fourth.public_hex: 250},
    )
    assert moved is not None and moved["write_floor_ns"] == 200
    # A receiver verifies the chain and the signature; a record for another
    # organization, or signed by a machine the cert does not name, is refused.
    assert write_floors.verify_persona_write_floor(moved, org=ORG, now=int(time.time())) == (persona.public_hex, 200)
    with pytest.raises(write_floors.WriteFloorError):
        write_floors.verify_persona_write_floor(moved, org="genesis-other", now=int(time.time()))
    impostor = KeyPair.generate()
    body = write_floors.persona_write_floor_body(persona.public_hex, ORG, 999, moved["machines"], impostor.public_hex)
    forged = dict(moved, write_floor_ns=999, signer=impostor.public_hex, sig=impostor.sign_hex(body))
    with pytest.raises(write_floors.WriteFloorError):
        write_floors.verify_persona_write_floor(forged, org=ORG, now=int(time.time()))
    db.close()


def test_the_wire_carries_the_known_persona_write_floors(tmp_path: Path) -> None:
    from tools.network.fleet_sync_scheduler import decode_pull_request
    request = encode_pull_request("ab" * 32, compat="cd" * 32, scope="alpha",
                                  personas={"ef" * 32: 77})
    assert decode_pull_request(request)[7] == {"ef" * 32: 77}
    assert decode_pull_request(encode_pull_request("ab" * 32, compat="cd" * 32))[7] is None
    assert FLEET_SYNC_PROTOCOL_VERSION == 6, "no version bump inside the sprint"


def test_the_seal_names_why_it_declined(tmp_path: Path) -> None:
    persona, sealer, m1, m2 = KeyPair.generate(), KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    db = GraphDB(tmp_path / "why.db")
    MutationCatalog(db.conn, sealer.public_hex).install()
    cert = _persona_cert(persona, sealer)
    P = persona.public_hex
    assert write_floors.persona_seal_blocker(db.conn, persona=P, roster_machines=set(), positions={}) \
        == "the persona's roster lists no machines"
    reason = write_floors.persona_seal_blocker(
        db.conn, persona=P, roster_machines={m1.public_hex, m2.public_hex},
        positions={m1.public_hex: 100},
    )
    assert reason == "no position held for roster machine(s) " + m2.public_hex[:12]
    assert write_floors.seal_persona_write_floor(db.conn, signer=sealer, persona_cert=cert, org=ORG,
                                 roster_machines={m1.public_hex}, positions={m1.public_hex: 100})
    assert write_floors.persona_seal_blocker(
        db.conn, persona=P, roster_machines={m1.public_hex}, positions={m1.public_hex: 100},
    ) == (f"minimum position 100 (held by roster machine(s) {m1.public_hex[:12]}, 0s behind the newest "
          "position held here) is not above the held persona write floor 100")
    assert write_floors.persona_seal_blocker(
        db.conn, persona=P, roster_machines={m1.public_hex}, positions={m1.public_hex: 150},
    ) is None
    db.close()


def test_a_round_without_an_org_channel_says_so_at_warning(tmp_path: Path, caplog) -> None:
    import logging
    root, key = KeyPair.generate(), KeyPair.generate()
    personal, alpha = tmp_path / "personal.db", tmp_path / "alpha.db"
    _prepare(personal, key); _prepare(alpha, key)
    entries = [enroll(root, machine_pub=key.public_hex)]
    scheduler = _scheduler(key, root, entries, personal,
                           sync_scopes=lambda: {"alpha": alpha}, org_channels=lambda: {})
    with caplog.at_level(logging.WARNING, logger="tools.network.fleet_sync_scheduler"):
        scheduler._seal_write_floors({key.public_hex})
    assert any("scope 'alpha': persona write floor NOT sealed: this process holds no org sync channel" in r.getMessage()
               for r in caplog.records), [r.getMessage() for r in caplog.records]


def _decline_line(tmp_path: Path, caplog, report) -> str:
    """Run one seal round on a scope with no org channel and return the
    persona-cut decline line the scheduler logged for it."""
    import logging
    root, key = KeyPair.generate(), KeyPair.generate()
    personal, alpha = tmp_path / "personal.db", tmp_path / "alpha.db"
    _prepare(personal, key); _prepare(alpha, key)
    entries = [enroll(root, machine_pub=key.public_hex)]
    scheduler = _scheduler(key, root, entries, personal,
                           sync_scopes=lambda: {"alpha": alpha}, org_channels=lambda: {},
                           org_channel_report=report)
    with caplog.at_level(logging.WARNING, logger="tools.network.fleet_sync_scheduler"):
        scheduler._seal_write_floors({key.public_hex})
    lines = [r.getMessage() for r in caplog.records
             if "scope 'alpha': persona write floor NOT sealed" in r.getMessage()]
    assert len(lines) == 1, [r.getMessage() for r in caplog.records]
    return lines[0]


def test_decline_names_the_missing_serving_key_when_the_certificate_is_held(tmp_path: Path, caplog) -> None:
    """2026-09-20 on Home: the certificate was installed and the serving key
    was not, and the line blamed the certificate. The line must name the
    part that is actually missing, read from the installed state."""
    line = _decline_line(tmp_path, caplog, lambda: {
        "alpha": {"certificate": {"child_pub": "aa" * 32}, "key_held": False, "channel": False},
    })
    assert "the fleet:sync certificate is installed but the org serving key is not held" in line
    assert "no fleet:sync certificate" not in line


def test_decline_names_the_missing_certificate_when_the_key_is_held(tmp_path: Path, caplog) -> None:
    line = _decline_line(tmp_path, caplog, lambda: {
        "alpha": {"certificate": None, "key_held": True, "channel": False},
    })
    assert "the org serving key is held but no fleet:sync certificate is installed" in line


def test_decline_names_both_absent_when_the_scope_is_not_reported(tmp_path: Path, caplog) -> None:
    line = _decline_line(tmp_path, caplog, lambda: {})
    assert "neither a fleet:sync certificate nor an org serving key is installed" in line


def test_decline_names_an_unbuilt_channel_when_both_parts_are_held(tmp_path: Path, caplog) -> None:
    line = _decline_line(tmp_path, caplog, lambda: {
        "alpha": {"certificate": {"child_pub": "aa" * 32}, "key_held": True, "channel": False},
    })
    assert "certificate and serving key are both held but the channel was not built" in line


# ── a decline is a signal, not a heartbeat (auto-mmwgu, reopened 2026-09-28) ──

def test_the_settled_decline_names_the_pinning_machine_and_how_far_behind_it_is(tmp_path: Path) -> None:
    """The gap is a difference of positions: the roster minimum against the
    newest position the store holds for any origin (compare_frontiers'
    measurement), never the floor's age."""
    persona, sealer, m1, m2 = KeyPair.generate(), KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    db = GraphDB(tmp_path / "pin.db")
    MutationCatalog(db.conn, sealer.public_hex).install()
    cert = _persona_cert(persona, sealer)
    P = persona.public_hex
    roster = {m1.public_hex, m2.public_hex}
    day = 86400 * 1_000_000_000
    assert write_floors.seal_persona_write_floor(db.conn, signer=sealer, persona_cert=cert, org=ORG,
                                                 roster_machines=roster,
                                                 positions={m1.public_hex: 5 * day, m2.public_hex: 9 * day})
    # m2 kept writing (its position moved to day 10); m1's position stayed at day 5.
    positions = {m1.public_hex: 5 * day, m2.public_hex: 10 * day}
    reason = write_floors.persona_seal_blocker(db.conn, persona=P, roster_machines=roster, positions=positions)
    assert write_floors.persona_seal_settled(reason)
    assert reason == (f"minimum position {5 * day} (held by roster machine(s) {m1.public_hex[:12]}, 5d behind the "
                      f"newest position held here) is not above the held persona write floor {5 * day}")
    assert write_floors.persona_seal_gap_ns(roster, positions) == 5 * day
    # A quiet scope: nothing newer than the floor exists here, whatever the clock says.
    assert write_floors.persona_seal_gap_ns(roster, {m1.public_hex: 5 * day, m2.public_hex: 5 * day}) == 0
    # A third origin's newer position counts: it is a position this store holds.
    assert write_floors.persona_seal_gap_ns(roster, {**positions, "cc" * 32: 12 * day}) == 7 * day
    assert write_floors.persona_seal_gap_ns(roster, {m1.public_hex: 5 * day}) is None
    assert not write_floors.persona_seal_settled("no position held for roster machine(s) abc")
    db.close()


def _decline_scheduler(monkeypatch):
    from tools.network import fleet_sync_scheduler as fss
    scheduler = object.__new__(fss.FleetSyncScheduler)
    clock = {"mono": 1000.0}
    monkeypatch.setattr(fss.time, "monotonic", lambda: clock["mono"])
    return scheduler, clock


def test_a_settled_fleet_declines_at_debug_until_the_floor_falls_behind_the_writes_held(monkeypatch, caplog) -> None:
    import logging
    from tools.network import fleet_sync_scheduler as fss
    scheduler, clock = _decline_scheduler(monkeypatch)
    reason = "minimum position 5 (held by roster machine(s) abc, 0s behind the newest position held here) is not above the held persona write floor 5"
    with caplog.at_level(logging.DEBUG, logger="tools.network.fleet_sync_scheduler"):
        for _ in range(3):
            scheduler._log_seal_decline("alpha", reason, gap_ns=0)            # quiet scope
        scheduler._log_seal_decline("alpha", reason, gap_ns=30 * 1_000_000_000)   # a round or two behind
        scheduler._log_seal_decline("alpha", reason, gap_ns=None)             # nothing to compare
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert sum("settled" in r.getMessage() for r in caplog.records) == 5
    caplog.clear()
    reason = "minimum position 1 (held by roster machine(s) sjc2, 5d behind the newest position held here) is not above the held persona write floor 1"
    gap = (fss.PERSONA_FLOOR_BEHIND_S + 60) * 1_000_000_000
    with caplog.at_level(logging.DEBUG, logger="tools.network.fleet_sync_scheduler"):
        for _ in range(3):
            scheduler._log_seal_decline("alpha", reason, gap_ns=gap)
        clock["mono"] += fss.SEAL_DECLINE_REPEAT_S + 1
        scheduler._log_seal_decline("alpha", reason, gap_ns=gap)
    warned = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warned) == 2 and all("(held floor is behind the newest position here)" in w and "sjc2" in w for w in warned)


def test_other_decline_reasons_warn_when_they_appear_or_change_then_repeat_slowly(monkeypatch, caplog) -> None:
    import logging
    from tools.network import fleet_sync_scheduler as fss
    scheduler, clock = _decline_scheduler(monkeypatch)
    with caplog.at_level(logging.DEBUG, logger="tools.network.fleet_sync_scheduler"):
        for _ in range(5):
            scheduler._log_seal_decline("beta", "no position held for roster machine(s) 5a1c7e90b3d2")
        scheduler._log_seal_decline("beta", "this process holds no org sync channel: neither installed")
        scheduler._log_seal_decline("beta", "this process holds no org sync channel: neither installed")
        clock["mono"] += fss.SEAL_DECLINE_REPEAT_S + 1
        scheduler._log_seal_decline("beta", "this process holds no org sync channel: neither installed")
        # Another scope is its own signal.
        scheduler._log_seal_decline("gamma", "no position held for roster machine(s) 5a1c7e90b3d2")
    warned = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert [w.split(": ", 1)[0] for w in warned] == [
        "fleet sync scope 'beta'", "fleet sync scope 'beta'", "fleet sync scope 'beta'", "fleet sync scope 'gamma'"]
    assert warned[0].endswith("no position held for roster machine(s) 5a1c7e90b3d2")
    assert warned[1].endswith("no org sync channel: neither installed")


# ── a roster-created stub verifies a persona floor against the genesis it holds ──
# (2026-09-30 01:21Z: SJC-2's boatlore stub, created from the fleet org roster,
# failed every pull with "persona.write_floor on a scope with no organization":
# it had no org channel, and the genesis that names its organization was
# arriving in the very pull being refused.)

def _ledger_rows(db, catalog, ts: int, sim) -> None:
    import json as _json
    import uuid as _uuid
    from tools.network.fleet_sync.materialize import LEDGER_EVENT_SET_ID
    with catalog.transaction(ts, f"ledger-{ts}"):
        for event in sim.ledger.events():
            db.conn.execute(
                "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
                " VALUES (?,?,?,?,?,?)",
                (str(_uuid.uuid4()), LEDGER_EVENT_SET_ID, 1, event.event_id,
                 _json.dumps({"wire": event.to_json().decode("utf-8")}), "published"),
            )


def test_a_stores_organization_is_the_genesis_it_holds_and_its_roster_label(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from tools.graph import org_ops
    from tools.network.ledger.tests.conftest import Sim

    key = KeyPair.generate()
    path = tmp_path / "acme.db"
    _prepare(path, key)
    store = SQLiteFleetSyncStore(path)
    assert store.organization_genesis() == (None, None)
    sim = Sim(org="44444444-4444-4444-8444-444444444444")
    db = GraphDB(path)
    try:
        catalog = db.conn._fleet_sync_functions_owner
        _ledger_rows(db, catalog, 100, sim)
    finally:
        db.close()
    assert store.organization_genesis() == (sim.genesis_id, "44444444-4444-4444-8444-444444444444")
    root = KeyPair.generate()
    scheduler = _scheduler(key, root, [enroll(root, machine_pub=key.public_hex)], tmp_path / "personal.db")
    # No bootstrap row names the slug: nothing to check against, held back.
    monkeypatch.setattr(org_ops, "list_orgs", lambda **kw: [])
    assert scheduler._scope_org_from_store("acme", store) is None
    # The stores cannot be listed: held back, never accepted unchecked.
    def boom(**kw):
        raise RuntimeError("orgs dir unreadable")
    monkeypatch.setattr(org_ops, "list_orgs", boom)
    assert scheduler._scope_org_from_store("acme", store) is None
    # The roster names the same organization: accepted.
    monkeypatch.setattr(org_ops, "list_orgs", lambda **kw: [SimpleNamespace(slug="acme", id="44444444-4444-4444-8444-444444444444")])
    assert scheduler._scope_org_from_store("acme", store) == sim.genesis_id
    # The roster names another organization for this slug: refused.
    monkeypatch.setattr(org_ops, "list_orgs", lambda **kw: [SimpleNamespace(slug="acme", id="55555555-5555-4555-8555-555555555555")])
    with pytest.raises(write_floors.WriteFloorError, match="the roster names"):
        scheduler._scope_org_from_store("acme", store)
    # A genesis whose wire carries no readable org label: held back.
    monkeypatch.setattr(org_ops, "list_orgs", lambda **kw: [SimpleNamespace(slug="acme", id="44444444-4444-4444-8444-444444444444")])
    monkeypatch.setattr(SQLiteFleetSyncStore, "organization_genesis", lambda self: (sim.genesis_id, None))
    assert scheduler._scope_org_from_store("acme", store) is None


def test_a_roster_created_stub_takes_its_first_pull_and_adopts_the_persona_floor_once_the_genesis_landed(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace
    from tools.graph import org_ops
    from tools.network.ledger.tests.conftest import Sim

    label = "66666666-6666-4666-8666-666666666666"
    sim = Sim(org=label)
    genesis = sim.genesis_id

    async def run() -> None:
        root = KeyPair.generate()
        a_key, c_key = KeyPair.generate(), KeyPair.generate()
        a_personal, c_personal = tmp_path / "a.db", tmp_path / "c.db"
        a_acme, c_acme = tmp_path / "a-acme.db", tmp_path / "c-acme.db"
        for path, key in ((a_personal, a_key), (c_personal, c_key), (a_acme, a_key)):
            _prepare(path, key)
        # A: the organization's ledger as settings rows, and a persona floor
        # for that organization sealed by A.
        db = GraphDB(a_acme)
        try:
            catalog = db.conn._fleet_sync_functions_owner
            _ledger_rows(db, catalog, 100, sim)
            persona = KeyPair.generate()
            record = write_floors.seal_persona_write_floor(
                db.conn, signer=a_key, persona_cert=_persona_cert(persona, a_key, org=genesis),
                org=genesis, roster_machines={a_key.public_hex},
                positions={a_key.public_hex: 100},
            )
            assert record is not None
            db.conn.commit()
        finally:
            db.close()
        # C: a stub for the slug, created from the roster with the org's label,
        # no genesis, no org channel.
        GraphDB.create_org_db("acme", org_id=label, path=c_acme).close()
        monkeypatch.setattr(org_ops, "list_orgs", lambda **kw: [SimpleNamespace(slug="acme", id=label)])
        entries = [enroll(root, machine_pub=a_key.public_hex, seq=0), enroll(root, machine_pub=c_key.public_hex, seq=1)]
        a = _scheduler(a_key, root, entries, a_personal, sync_scopes=lambda: {"acme": a_acme})
        await a.start()
        c = _scheduler(c_key, root, entries, c_personal,
                       peers={a_key.public_hex: [f"ws://127.0.0.1:{a.port}"]},
                       sync_scopes=lambda: {"acme": c_acme})
        await c.start()
        try:
            def genesis_landed() -> bool:
                from tools.network.fleet_sync.materialize import store_genesis_id
                conn = sqlite3.connect(c_acme)
                try:
                    return store_genesis_id(conn) == genesis
                finally:
                    conn.close()
            await _eventually(genesis_landed, timeout=10)
            def floor_adopted() -> bool:
                conn = sqlite3.connect(c_acme)
                try:
                    return persona.public_hex in write_floors.persona_write_floors(conn)
                finally:
                    conn.close()
            await _eventually(floor_adopted, timeout=15)
        finally:
            await c.stop(); await a.stop()

    asyncio.run(run())
