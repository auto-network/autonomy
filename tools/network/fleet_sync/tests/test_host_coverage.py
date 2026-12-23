"""A set made host-readable after a host's watermark passed its rows reaches
the host (host_coverage; SJC-3, 2026-11-29: autonomy.workspace.provision,
made @host_readable by auto-ioidh, never reached the host's stores, so no
workspace golden was rebuilt).

End to end over a real direct listener: a server answering under
Projection.HOST, a puller with real stores. Only what makes a pull a host's
is stood in for: the server's projection choice (the fold's, tested in
test_host_projection) and which sets are host-readable (a schema
declaration, here widened mid-test as a deploy would).
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from pathlib import Path

from tools.graph.db import GraphDB
from tools.network import fleet_sync_scheduler as scheduler_mod
from tools.network.fleet_roster import enroll
from tools.network.fleet_sync import host_coverage, projection
from tools.network.fleet_sync.projection import Projection
from tools.network.fleet_sync_scheduler import FleetSyncRuntimeConfig, FleetSyncScheduler
from tools.network.idkit import KeyPair

ALWAYS = "autonomy.workspace"
WIDENED = "autonomy.workspace.provision"


def _prepare(path: Path, machine: KeyPair) -> None:
    db = GraphDB(path)
    try:
        db.activate_fleet_sync_writers(machine.public_hex)
    finally:
        db.close()


def _setting(path: Path, set_id: str, key: str, payload: dict) -> None:
    db = GraphDB(path)
    try:
        with db.conn:
            db.conn.execute(
                "INSERT INTO settings(id,set_id,schema_revision,key,payload) VALUES(?,?,1,?,?)",
                (str(uuid.uuid4()), set_id, key, json.dumps(payload)))
    finally:
        db.close()


def _keys(path: Path, set_id: str) -> set[str]:
    with sqlite3.connect(path) as conn:
        return {r[0] for r in conn.execute("SELECT key FROM settings WHERE set_id=?", (set_id,))}


def _wait(predicate, timeout=60.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.1)
    return predicate()


def test_a_set_made_host_readable_after_the_hosts_watermark_reaches_the_host(tmp_path, monkeypatch):
    readable = {ALWAYS}
    monkeypatch.setattr(projection, "host_set_ids", lambda: frozenset(readable))
    monkeypatch.setattr(scheduler_mod, "host_set_ids", lambda: frozenset(readable))
    monkeypatch.setattr(FleetSyncScheduler, "_projection_for",
                        lambda self, follow, org, peer: Projection.HOST)
    root, server_key, host_key = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    server_db, host_db = tmp_path / "server.db", tmp_path / "host.db"
    _prepare(server_db, server_key)
    _prepare(host_db, host_key)
    # Written before the host ever pulls: the recipe the host must end with.
    _setting(server_db, WIDENED, "dev", {"dockerfile": "FROM autonomy-session-platform\n"})
    _setting(server_db, ALWAYS, "dev", {"name": "dev"})
    entries = [enroll(root, machine_pub=server_key.public_hex),
               enroll(root, machine_pub=host_key.public_hex)]
    sweeps = []
    real_begin = scheduler_mod.SQLiteFleetSyncStore.record_sweep_begin

    def counting_begin(self, control, scope, peer):
        if Path(self.path) == host_db:
            sweeps.append(sorted(control.get("host_sets") or []))
        return real_begin(self, control, scope, peer)

    monkeypatch.setattr(scheduler_mod.SQLiteFleetSyncStore, "record_sweep_begin", counting_begin)

    async def run():
        server = FleetSyncScheduler(FleetSyncRuntimeConfig(
            machine_key=server_key, personal_root_pub=root.public_hex, roster_entries=lambda: entries,
            peer_addresses=lambda: {}, personal_db_path=server_db, poll_interval=0.05,
            min_backoff=0.01, max_backoff=0.05, listen_host="127.0.0.1", listen_port=0))
        await server.start()
        host = FleetSyncScheduler(FleetSyncRuntimeConfig(
            machine_key=host_key, personal_root_pub=root.public_hex, roster_entries=lambda: entries,
            peer_addresses=lambda: {server_key.public_hex: [f"ws://127.0.0.1:{server.port}"]},
            personal_db_path=host_db, poll_interval=0.05, min_backoff=0.01, max_backoff=0.05))
        await host.start()
        try:
            # The host bootstraps and settles while the recipe set is not
            # host-readable: it holds the always-readable row, not the recipe.
            assert await asyncio.to_thread(_wait, lambda: _keys(host_db, ALWAYS) == {"dev"})
            _setting(server_db, ALWAYS, "later", {"name": "later"})      # its watermark moves on
            assert await asyncio.to_thread(_wait, lambda: "later" in _keys(host_db, ALWAYS))
            assert _keys(host_db, WIDENED) == set() and sweeps == [[ALWAYS]]
            # The server's code makes the recipe set host-readable (a deploy).
            readable.add(WIDENED)
            assert await asyncio.to_thread(_wait, lambda: _keys(host_db, WIDENED) == {"dev"})
            assert sweeps == [[ALWAYS], sorted([ALWAYS, WIDENED])]   # exactly one re-sweep
            # Covered now: later pulls are deltas, not sweeps.
            _setting(server_db, WIDENED, "api", {"dockerfile": "FROM x\n"})
            assert await asyncio.to_thread(_wait, lambda: "api" in _keys(host_db, WIDENED))
            await asyncio.sleep(0.5)
            assert len(sweeps) == 2
        finally:
            await host.stop()
            await server.stop()
        with sqlite3.connect(host_db) as conn:
            assert host_coverage.covered(conn) == {ALWAYS, WIDENED}
            assert not host_coverage.resweep_pending(conn)

    asyncio.run(run())


def test_a_server_that_names_no_sets_never_starts_a_sweep(tmp_path):
    """An older server (or a FULL reply) names nothing: no sweep, no record."""
    db = tmp_path / "s.db"
    _prepare(db, KeyPair.generate())
    store = scheduler_mod.SQLiteFleetSyncStore(db)
    assert host_coverage.parse_host_sets({"kind": "pull.begin"}) is None
    assert host_coverage.parse_host_sets({"host_sets": "x"}) is None
    assert host_coverage.parse_host_sets({"host_sets": [ALWAYS]}) == {ALWAYS}
    assert store.settle_host_coverage(frozenset({ALWAYS}), swept=True) == frozenset()
    assert store.settle_host_coverage(frozenset({ALWAYS}), swept=False) == frozenset()
    assert not store.host_resweep_pending()
    assert store.settle_host_coverage(frozenset({ALWAYS, WIDENED}), swept=False) == {WIDENED}
    assert store.host_resweep_pending()
    store.clear_host_resweep()
    assert not store.host_resweep_pending()


def test_a_new_host_answered_with_a_delta_from_zero_settles(tmp_path, monkeypatch):
    """A newly joined organization's first pull asks from no position; a small
    store is answered with a delta from zero, not a sweep. That delta carries
    every row of the sets it serves, so it covers them: no re-sweep is asked
    and later pulls carry watermarks. Before, counting only sweeps asked for a
    re-sweep on every pull and the rows never settled (a newly joined organization on SJC-3,
    2026-11-29)."""
    readable = {ALWAYS, WIDENED}
    monkeypatch.setattr(projection, "host_set_ids", lambda: frozenset(readable))
    monkeypatch.setattr(scheduler_mod, "host_set_ids", lambda: frozenset(readable))
    monkeypatch.setattr(FleetSyncScheduler, "_projection_for",
                        lambda self, follow, org, peer: Projection.HOST)
    monkeypatch.setattr(scheduler_mod, "serve_bootstrap_decision", lambda position, requested: False)
    root, server_key, host_key = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    server_db, host_db = tmp_path / "server.db", tmp_path / "host.db"
    _prepare(server_db, server_key)
    _prepare(host_db, host_key)
    _setting(server_db, WIDENED, "dev", {"dockerfile": "FROM autonomy-session-platform\n"})
    _setting(server_db, ALWAYS, "dev", {"name": "dev"})
    entries = [enroll(root, machine_pub=server_key.public_hex),
               enroll(root, machine_pub=host_key.public_hex)]
    asked = []
    real_resweep = scheduler_mod.SQLiteFleetSyncStore.host_resweep_pending

    def watching(self):
        pending = real_resweep(self)
        if Path(self.path) == host_db:
            asked.append(pending)
        return pending

    monkeypatch.setattr(scheduler_mod.SQLiteFleetSyncStore, "host_resweep_pending", watching)

    async def run():
        server = FleetSyncScheduler(FleetSyncRuntimeConfig(
            machine_key=server_key, personal_root_pub=root.public_hex, roster_entries=lambda: entries,
            peer_addresses=lambda: {}, personal_db_path=server_db, poll_interval=0.05,
            min_backoff=0.01, max_backoff=0.05, listen_host="127.0.0.1", listen_port=0))
        await server.start()
        host = FleetSyncScheduler(FleetSyncRuntimeConfig(
            machine_key=host_key, personal_root_pub=root.public_hex, roster_entries=lambda: entries,
            peer_addresses=lambda: {server_key.public_hex: [f"ws://127.0.0.1:{server.port}"]},
            personal_db_path=host_db, poll_interval=0.05, min_backoff=0.01, max_backoff=0.05))
        await host.start()
        try:
            assert await asyncio.to_thread(_wait, lambda: _keys(host_db, WIDENED) == {"dev"})
            _setting(server_db, ALWAYS, "later", {"name": "later"})
            assert await asyncio.to_thread(_wait, lambda: "later" in _keys(host_db, ALWAYS))
            # One pull more after all of it has arrived, however long that takes to come.
            until_now = len(asked)
            assert await asyncio.to_thread(_wait, lambda: len(asked) >= max(3, until_now + 1))
        finally:
            await host.stop()
            await server.stop()
        with sqlite3.connect(host_db) as conn:
            assert host_coverage.covered(conn) == {ALWAYS, WIDENED}
            assert not host_coverage.resweep_pending(conn)
        assert len(asked) >= 3 and not any(asked)      # never asked to re-sweep

    asyncio.run(run())
