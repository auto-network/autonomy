"""auto-hv2u5 (gate run at-1121-214034-9827, test_weighted_discovery): a
joiner whose bootstrap was pinned to the frontier F of a peer the test then
killed asked the remaining peer every round, and every round the store refused
it ("a bootstrap is already in progress and the offered frontier does not
dominate it"; sweep_receive.begin_bootstrap, by design), so the log repeated
and the live pair never converged. The refusal stays (ruled). The scheduler
stops pulling that source before a retry and says so once per scope and
source; other sources are still pulled. And the harness's convergence means
every bootstrap COMPLETE, not merely equal data."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from pathlib import Path
from types import SimpleNamespace

from tools.network import fleet_sync_scheduler as fss
from tools.network.fleet_sync.harness.fleet import HarnessFleet
from tools.network.fleet_sync.sweep_receive import (
    BootstrapPhaseError,
    Phase,
    begin_bootstrap,
)
from tools.network.idkit import KeyPair

A, B = "aa" * 32, "bb" * 32


def _scheduler(tmp_path: Path) -> fss.FleetSyncScheduler:
    return fss.FleetSyncScheduler(fss.FleetSyncRuntimeConfig(
        machine_key=KeyPair.generate(), personal_root_pub=KeyPair.generate().public_hex,
        roster_entries=lambda: (), peer_addresses=lambda: {},
        personal_db_path=tmp_path / "personal.db", poll_interval=60.0,
    ))


def test_a_source_that_cannot_cover_the_bootstrap_is_not_pulled_every_round(tmp_path, caplog):
    scheduler = _scheduler(tmp_path)
    pulled = []

    async def pull(machine_pub, addresses, scope, *, org_channel=None):
        pulled.append(machine_pub)
        if machine_pub == A:
            raise BootstrapPhaseError("a bootstrap is already in progress and the offered "
                                      "frontier does not dominate it")

    scheduler._pull_scope = pull
    pinned = {"personal": True}
    scheduler._bootstrap_pinned = lambda scope: pinned[scope]
    with caplog.at_level(logging.WARNING):
        for _round in range(3):
            assert asyncio.run(scheduler._sync_scope(A, (), "personal")) == "ok"
            assert asyncio.run(scheduler._sync_scope(B, (), "personal")) == "ok"
    assert pulled == [A, B, B, B]                      # A once, B every round
    waits = [r.getMessage() for r in caplog.records if "bootstrap waits for a source" in r.getMessage()]
    assert len(waits) == 1 and A[:12] in waits[0]

    # The bootstrap completes from another source: nothing is pinned, so A
    # is pulled at once, without waiting out its retry (the harness's
    # pairwise-contact wait needs every pair to pull directly).
    pinned["personal"] = False
    asyncio.run(scheduler._sync_scope(A, (), "personal"))
    assert pulled[-1] == A and ("personal", A) in scheduler._bootstrap_waits   # refused again, still

    scheduler._bootstrap_waits[("personal", A)] = 0.0  # the retry is due
    scheduler._pull_scope = lambda *a, **k: asyncio.sleep(0)
    assert asyncio.run(scheduler._sync_scope(A, (), "personal")) == "ok"
    assert ("personal", A) not in scheduler._bootstrap_waits   # a success clears the wait


def test_convergence_means_every_bootstrap_complete_not_equal_data(tmp_path):
    db = tmp_path / "m0.db"
    sqlite3.connect(str(db)).close()
    fleet = HarnessFleet.__new__(HarnessFleet)
    fleet.machines = [SimpleNamespace(db_path=db)]
    assert fleet.bootstraps_complete() is True          # never bootstrapped
    conn = sqlite3.connect(str(db))
    try:
        begin_bootstrap(conn, {"origin": 5})
    finally:
        conn.close()
    assert fleet.bootstraps_complete() is False         # SWEEPING: data may be equal already
    conn = sqlite3.connect(str(db))
    try:
        conn.execute("UPDATE fleet_sync_bootstrap SET phase=?", (Phase.COMPLETE.value,))
        conn.commit()
    finally:
        conn.close()
    assert fleet.bootstraps_complete() is True
