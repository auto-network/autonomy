"""The files of what a pull brought come over the relay too.

Two computers that can't reach each other: everything here is real, a live
registry, two connectors that only dial out, two schedulers with stores. The
puller has no direct address for anybody, as on a computer behind a router.
"""
from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from tools.graph.db import GraphDB
from tools.network import fleet_sync_scheduler as fss
from tools.network.fleet_relay_carrier import fleet_stream_offer_handler
from tools.network.fleet_roster import enroll
from tools.network.fleet_sync.tests.test_blob_transport import _insert_attachment
from tools.network.idkit import KeyPair
from tools.network.registry.tests.test_directed_stream_e2e import (
    CAP, ORG, PERSONA, Machine, _free_port, _live_registry, _register,
)
from tools.network.registry.tests.test_relay_scope_pull_e2e import _insert, _prepare, _scheduler
from tools.network.relaykit.connector import TunnelConnector


class Pair:
    """``here`` pulls from ``there``, over the relay alone."""

    def __init__(self, tmp: Path):
        self.root, self.tmp = KeyPair.generate(), tmp
        self.here_key, self.there_key = KeyPair.generate(), KeyPair.generate()
        self.here, self.there = tmp / "here" / "here.db", tmp / "there" / "there.db"
        for path, key in ((self.here, self.here_key), (self.there, self.there_key)):
            path.parent.mkdir()
            _prepare(path, key)
        # A computer that has joined holds what the join wrote, so it is served
        # changes and not a whole copy.
        _insert(self.here, "own", "own")
        self.entries = [enroll(self.root, machine_pub=k.public_hex) for k in (self.here_key, self.there_key)]
        self.puller, self.server = (_scheduler(k, self.root, self.entries, p) for k, p in (
            (self.here_key, self.here), (self.there_key, self.there)))
        self.puller._roster_snapshot = self.server._roster_snapshot = tuple(self.entries)
        self.asked: list[list[str]] = []

    def add(self, name: str, content: bytes, *, lost: bool = False) -> str:
        path = self.tmp / "there" / f"{name}.png"       # a store keeps the ending its row names
        path.write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        db = GraphDB(self.there)
        try:
            _insert_attachment(db.conn, name, digest, len(content), path)
            db.conn.commit()
        finally:
            db.close()
        if lost:
            path.unlink()
        return digest

    def arrived(self) -> set[str]:
        with sqlite3.connect(self.here) as conn:
            return {name for name, path, digest in conn.execute("SELECT id, file_path, hash FROM attachments")
                    if path and Path(path).is_file() and hashlib.sha256(Path(path).read_bytes()).hexdigest() == digest}

    @asynccontextmanager
    async def connected(self):
        port = _free_port()
        with _live_registry(port):
            _register(port, self.root)
            here, there = Machine(self.root, port), Machine(self.root, port)
            runtime = type("_R", (), {"scheduler": self.server, "locked_refusals": 0, "first_locked_refusal_at": None})()
            serve = self.server._blob_response

            def counted(message, *args, **kw):
                from tools.network.fleet_sync.blob_transport import decode_blob_request
                self.asked.append(decode_blob_request(message))
                return serve(message, *args, **kw)
            self.server._blob_response = counted
            await here.start()
            there.connector = TunnelConnector(
                f"ws://127.0.0.1:{port}", ORG, there.serve_key, there.cert, machine_key=there.serving_machine, caps=(CAP,),
                fleet_stream_offer=fleet_stream_offer_handler(runtime), min_backoff=0.05, max_backoff=0.2)
            there.task = asyncio.create_task(there.connector.run())
            await asyncio.wait_for(there.connector.connected.wait(), timeout=10)

            async def pull():
                await self.puller._pull_scope(self.there_key.public_hex, (), "personal",
                                              relay_slot=(PERSONA, there.slot), relay_connector=here.connector)
            try:
                yield pull
            finally:
                await here.stop()
                await there.stop()


@pytest.mark.timeout(120)
def test_a_photo_arrives_over_the_relay_after_the_text_that_names_it(tmp_path):
    pair = Pair(tmp_path)
    pair.add("photo", b"a photo" * 1000)

    async def run():
        async with pair.connected() as pull:
            await pull()
    asyncio.run(run())
    assert pair.arrived() == {"photo"}


@pytest.mark.timeout(120)
def test_files_come_in_portions_and_one_that_is_lost_or_too_large_holds_up_nobody(tmp_path, monkeypatch):
    monkeypatch.setattr(fss, "RELAY_FILE_MAX_BYTES", 5_000)
    monkeypatch.setattr(fss, "RELAY_FILES_ROUND_BYTES", 6_000)
    pair = Pair(tmp_path)
    lost = pair.add("lost", b"l" * 100, lost=True)
    small = pair.add("small", b"s" * 1_000)
    middle = pair.add("middle", b"m" * 4_000)
    large = pair.add("large", b"g" * 4_500)
    pair.add("too-large", b"t" * 5_001)
    rounds = []

    async def run():
        async with pair.connected() as pull:
            for _ in range(3):
                await pull()
                rounds.append(pair.arrived())
    asyncio.run(run())
    assert rounds == [{"small", "middle"}, {"small", "middle", "large"}, {"small", "middle", "large"}]
    # The lost one isn't asked for again at once, the one that is too large never.
    assert pair.asked == [[lost, small, middle], [large]]
