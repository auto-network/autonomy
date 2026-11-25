"""FleetSyncRuntimeConfig.scope_writer_key changes nothing for a dashboard.

A dashboard runs with a per-process key (``machine_key``) delegated by its
durable roster key (``roster_machine_pub``, with ``delegation_cert``). Its org
stores are activated under the roster key and their machine write floors are
signed by the process key with that certificate. With no scope writer key
both stay exactly so: an existing org store opens, and is written, under a
new process key (review of auto-grlu2 at 6232146e4)."""

from __future__ import annotations

import sqlite3
import time
import uuid

from tools.graph.db import GraphDB
from tools.network import fleet_roster
from tools.network.fleet_sync.write_floors import machine_write_floor_records
from tools.network.fleet_sync_scheduler import FleetSyncRuntimeConfig, FleetSyncScheduler
from tools.network.idkit import KeyPair, Subject, issue_cert


def test_a_dashboards_existing_org_store_opens_and_is_written_under_a_new_process_key(tmp_path):
    root, machine = KeyPair.generate(), KeyPair.generate()
    machine_id = "50" * 32
    entries = (fleet_roster.enroll(root, machine_id=machine_id, machine_pub=machine.public_hex),)
    store = tmp_path / "orgs" / "acme.db"
    GraphDB.create_org_db("acme", path=store, org_id=str(uuid.uuid4())).close()
    now = int(time.time())

    def dashboard():
        """One dashboard process: a fresh process key, delegated by the
        durable machine key, as fleet_enrollment_routes arms it."""
        process = KeyPair.generate()
        cert = issue_cert(machine, process.public_hex, scope=["fleet:sync"],
                          org=f"personal:{root.public_hex}",
                          subject=Subject(kind="machine", id=machine_id),
                          not_before=now - 30, not_after=now + 300)
        config = FleetSyncRuntimeConfig(
            machine_key=process, personal_root_pub=root.public_hex,
            roster_entries=lambda: entries, peer_addresses=lambda: {},
            personal_db_path=None, roster_machine_pub=machine.public_hex,
            delegation_cert=cert, sync_scopes=lambda: {"acme": store},
            direct_listener=False)
        assert config.scope_writer_key is None
        return process, FleetSyncScheduler(config)

    def records():
        conn = sqlite3.connect(store)
        try:
            origin = conn.execute("SELECT origin_incarnation FROM fleet_sync_state").fetchone()[0]
            return origin, machine_write_floor_records(conn)
        finally:
            conn.close()

    first, scheduler = dashboard()
    scheduler._seal_write_floors({machine.public_hex})        # activates and writes
    origin, floors = records()
    assert origin == machine.public_hex                       # the roster key, not the process key
    assert floors[machine.public_hex]["signer"] == first.public_hex
    sealed = floors[machine.public_hex]["write_floor_ns"]

    second, scheduler = dashboard()                           # a restart: a new process key
    scheduler._store_for("acme")                              # opens: no identity mismatch
    graph = GraphDB(store)                                    # a local write, captured
    try:
        graph.conn.execute(
            "INSERT INTO settings (id, set_id, schema_revision, key, payload, created_at, "
            "updated_at) VALUES (?, 'test.set', 1, 'k', '{}', 'x', 'x')", (str(uuid.uuid4()),))
        graph.conn.commit()
        authors = {r[0] for r in graph.conn.execute(
            "SELECT o.incarnation FROM fleet_sync_transactions t "
            "JOIN fleet_sync_origins o ON o.id = t.origin_id")}
    finally:
        graph.close()
    assert authors == {machine.public_hex}                    # written under the roster key
    scheduler._seal_write_floors({machine.public_hex})        # the write re-seals the floor
    origin, floors = records()
    assert origin == machine.public_hex
    assert floors[machine.public_hex]["signer"] == second.public_hex
    assert floors[machine.public_hex]["write_floor_ns"] > sealed
    assert floors[machine.public_hex]["cert"] is not None
