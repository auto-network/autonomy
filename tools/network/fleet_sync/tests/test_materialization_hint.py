"""The post-materialization wake hint fires for every way a row lands.

SJC-3, 2026-11-25: a host's first pull delivered its shared-folder rows by
bootstrap sweep and by the parked-signature drain. Neither emitted the hint
(only a delta apply did), so the folder service learned of them from its own
600 s sweep. A consumer is woken when rows land, however they landed.
"""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

from tools.graph.db import GraphDB
from tools.network import fleet_sync_scheduler as fss
from tools.network.fleet_roster import enroll
from tools.network.fleet_sync.tests.test_write_floors import _eventually, _prepare, _scheduler
from tools.network.idkit import KeyPair


def _write_setting(path: Path, key: str) -> None:
    db = GraphDB(path)
    try:
        db.conn.execute(
            "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
            " VALUES (?,?,1,?,?,'raw')", (str(uuid.uuid4()), "dashboard.example", key, "{}"))
        db.conn.commit()
    finally:
        db.close()


def _has(path: Path, key: str) -> bool:
    db = GraphDB(path)
    try:
        return db.conn.execute("SELECT 1 FROM settings WHERE key=?", (key,)).fetchone() is not None
    finally:
        db.close()


def _pair(tmp_path: Path):
    root, a_key, b_key = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    a_path, b_path = tmp_path / "a.db", tmp_path / "b.db"
    _prepare(a_path, a_key)
    _prepare(b_path, b_key)
    entries = [enroll(root, machine_pub=a_key.public_hex),
               enroll(root, machine_pub=b_key.public_hex, seq=1)]
    return root, a_key, b_key, a_path, b_path, entries


def test_rows_landed_by_a_bootstrap_sweep_wake_consumers(tmp_path: Path) -> None:
    root, a_key, b_key, a_path, b_path, entries = _pair(tmp_path)
    _write_setting(a_path, "before-bootstrap")
    calls: list[dict] = []
    fss.set_settings_materialization_hook(lambda **kw: calls.append(kw))

    async def run() -> None:
        a = _scheduler(a_key, root, entries, a_path)
        await a.start()
        b = _scheduler(b_key, root, entries, b_path,
                       peers={a_key.public_hex: [f"ws://127.0.0.1:{a.port}"]})
        await b.start()
        try:
            await _eventually(lambda: _has(b_path, "before-bootstrap"), timeout=15)
            await _eventually(lambda: any(c.get("gap") for c in calls), timeout=5)
            # A later row arrives as a delta and is named, as before.
            seen = len(calls)
            _write_setting(a_path, "after-bootstrap")
            await _eventually(lambda: _has(b_path, "after-bootstrap"), timeout=15)
            await _eventually(lambda: any(
                any(address.key == "after-bootstrap" for address in c.get("addresses", ()))
                for c in calls[seen:]), timeout=5)
        finally:
            await b.stop(); await a.stop()

    try:
        asyncio.run(run())
    finally:
        fss.set_settings_materialization_hook(None)


def test_rows_landed_by_the_parked_signature_drain_wake_consumers(tmp_path: Path, monkeypatch) -> None:
    """Wiring: when the drain after a pull reports rows landed, a gap hint
    follows. (What the drain lands is covered by the catalog's own tests.)"""
    root, a_key, b_key, a_path, b_path, entries = _pair(tmp_path)
    _write_setting(a_path, "seed")
    calls: list[dict] = []
    drained: list[int] = []

    async def run() -> None:
        a = _scheduler(a_key, root, entries, a_path)
        await a.start()
        b = _scheduler(b_key, root, entries, b_path,
                       peers={a_key.public_hex: [f"ws://127.0.0.1:{a.port}"]})
        await b.start()
        try:
            await _eventually(lambda: _has(b_path, "seed"), timeout=15)
            await asyncio.sleep(0.5)                # the bootstrap's own hint has passed
            calls.clear()

            def one_row_lands(self) -> int:
                drained.append(1)
                return 1 if len(drained) == 1 else 0

            monkeypatch.setattr(fss.SQLiteFleetSyncStore, "drain_pending_signatures", one_row_lands)
            await _eventually(lambda: bool(drained), timeout=10)
            await _eventually(lambda: any(c.get("gap") for c in calls), timeout=5)
        finally:
            await b.stop(); await a.stop()

    fss.set_settings_materialization_hook(lambda **kw: calls.append(kw))
    try:
        asyncio.run(run())
    finally:
        fss.set_settings_materialization_hook(None)


def test_settings_that_land_early_in_a_long_sweep_are_known_before_it_ends(tmp_path: Path, monkeypatch) -> None:
    """What was said in sessions comes after the settings and can take hours:
    a workspace is known by then. The total the source says arrives too."""
    from tools.network.fleet_sync.sweep_receive import first_copy_counts

    root, a_key, b_key, a_path, b_path, entries = _pair(tmp_path)
    _write_setting(a_path, "workspace")
    db = GraphDB(a_path)
    try:
        db.conn.execute("INSERT INTO sources(id,type,title,metadata,created_at,ingested_at)"
                        " VALUES('s1','session','t','{}','2026-08-19T00:00:00Z','2026-08-19T00:00:00Z')")
        db.conn.execute("INSERT INTO thoughts(id,source_id,content,turn_number) VALUES('t1','s1','said',1)")
        db.conn.commit()
    finally:
        db.close()
    calls: list[dict] = []
    heard: list[tuple[int, dict | None]] = []
    apply = fss.SQLiteFleetSyncStore.apply_swept_page

    def watched(self, items) -> None:
        if any(item.mutation.table == "thoughts" for item in items):
            conn = GraphDB(b_path).conn
            heard.append((sum(1 for c in calls if c.get("gap")), first_copy_counts(conn)))
            conn.close()
        apply(self, items)

    monkeypatch.setattr(fss.SQLiteFleetSyncStore, "apply_swept_page", watched)

    async def run() -> None:
        a = _scheduler(a_key, root, entries, a_path)
        await a.start()
        b = _scheduler(b_key, root, entries, b_path,
                       peers={a_key.public_hex: [f"ws://127.0.0.1:{a.port}"]})
        await b.start()
        try:
            await _eventually(lambda: bool(heard), timeout=15)
        finally:
            await b.stop(); await a.stop()

    fss.set_settings_materialization_hook(lambda **kw: calls.append(kw))
    try:
        asyncio.run(run())
    finally:
        fss.set_settings_materialization_hook(None)
    hints, counts = heard[0]
    assert counts["total"] - counts["here"] == 1, counts                # all but what was said
    assert hints == 1


def test_a_first_copy_that_goes_as_a_delta_says_its_total_too(tmp_path: Path) -> None:
    """A second computer has often written a row of its own by then, and the
    other one has it: it is served changes in their order, no sweep."""
    from tools.network.fleet_sync.sweep_receive import first_copy_counts, read_bootstrap

    root, a_key, b_key, a_path, b_path, entries = _pair(tmp_path)
    for n in range(5):
        _write_setting(a_path, f"a{n}")
    real = fss.serve_bootstrap_decision
    fss.serve_bootstrap_decision = lambda position, requested: False
    seen: list = []

    def look():
        conn = GraphDB(b_path).conn
        try:
            seen.append((first_copy_counts(conn), read_bootstrap(conn)))
        finally:
            conn.close()
        return seen[-1][0] is not None and seen[-1][0]["here"] >= 5

    async def run() -> None:
        a = _scheduler(a_key, root, entries, a_path)
        await a.start()
        b = _scheduler(b_key, root, entries, b_path,
                       peers={a_key.public_hex: [f"ws://127.0.0.1:{a.port}"]})
        await b.start()
        try:
            await _eventually(look, timeout=15)
        finally:
            await b.stop(); await a.stop()

    try:
        asyncio.run(run())
    finally:
        fss.serve_bootstrap_decision = real
    counts, bootstrap = seen[-1]
    assert bootstrap is None and counts["total"] == 5
