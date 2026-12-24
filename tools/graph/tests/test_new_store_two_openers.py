"""Two processes that open one new store in the same moment both get it: the
dashboard and the dispatcher on a new installation, or two of the stores that
share an organization's file."""

from __future__ import annotations

import collections
import json
import multiprocessing
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
TIMES = 200
PAIRS = [("ledger", "ledger"), ("keys", "keys"), ("vault", "vault"), ("ledger", "keys"), ("graph", "keys"),
         ("dispatch", "dispatch"), ("approvals", "approvals"), ("auth", "auth")]


def _openers() -> dict:
    from agents import dispatch_db
    from tools.dashboard.dao import approval_requests, auth_db
    from tools.graph.db import GraphDB
    from tools.network.ledger.store import LedgerStore
    from tools.network.storagekit.keycontrol import KeyControlStore
    from tools.vault.store import VaultStore

    return {"ledger": LedgerStore, "keys": KeyControlStore, "vault": VaultStore, "graph": GraphDB,
            "dispatch": lambda path: dispatch_db.init_db(Path(path)), "auth": lambda path: auth_db.init_db(Path(path)),
            "approvals": lambda path: approval_requests.init_db(Path(path))}


def _open_all(me: int, root: str, together, results) -> None:
    openers = _openers()
    for pair in PAIRS:
        failed: collections.Counter = collections.Counter()
        for i in range(TIMES):
            together.wait(timeout=60)
            try:
                store = openers[pair[me]](f"{root}/{'-'.join(pair)}-{i}.db")
            except Exception as exc:  # noqa: BLE001 - counted, whatever it is
                failed[f"{type(exc).__name__}: {exc}"] += 1
            else:
                if store is not None:
                    store.close()
        results.put(("+".join(pair), dict(failed)))


def main(root: str) -> None:
    context = multiprocessing.get_context("spawn")
    together, results = context.Barrier(2), context.Queue()
    openers = [context.Process(target=_open_all, args=(me, root, together, results)) for me in (0, 1)]
    for process in openers:
        process.start()
    failed: dict = collections.defaultdict(list)
    for _ in range(2 * len(PAIRS)):
        pair, one = results.get(timeout=90)
        failed[pair].append(one)
    for process in openers:
        process.join()
    print(json.dumps(failed))


def test_two_processes_open_one_new_store_together(tmp_path):
    env = {**os.environ, "PYTHONPATH": str(ROOT), "AUTONOMY_ORGS_DIR": str(tmp_path / "orgs")}
    env.pop("GRAPH_DB", None)
    done = subprocess.run([sys.executable, __file__, str(tmp_path)], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-3000:]
    assert json.loads(done.stdout.splitlines()[-1]) == {"+".join(pair): [{}, {}] for pair in PAIRS}


def test_the_switch_waits_for_the_other_opener_and_gives_up_in_the_end(tmp_path, monkeypatch):
    import threading

    from tools.network import sqlite_defaults

    path = tmp_path / "new.db"
    other = sqlite3.connect(path, check_same_thread=False)
    other.execute("BEGIN EXCLUSIVE")
    mine = sqlite3.connect(path, timeout=0)
    monkeypatch.setattr(sqlite_defaults, "WAL_SWITCH_S", 0.05)
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        sqlite_defaults.use_wal(mine)

    monkeypatch.setattr(sqlite_defaults, "WAL_SWITCH_S", 10)
    timer = threading.Timer(0.1, other.rollback)
    timer.start()
    sqlite_defaults.use_wal(mine)
    timer.join()
    assert mine.execute("PRAGMA journal_mode").fetchone() == ("wal",)
    mine.close()
    other.close()


def test_a_column_that_is_there_already_is_fine_and_any_other_error_is_said(tmp_path):
    from tools.network import sqlite_defaults

    conn = sqlite3.connect(tmp_path / "a.db")
    conn.execute("CREATE TABLE t (a TEXT)")
    for _ in range(2):
        sqlite_defaults.add_column(conn, "t", "b", "TEXT")
    assert [row[1] for row in conn.execute("PRAGMA table_info(t)")] == ["a", "b"]
    with pytest.raises(sqlite3.OperationalError, match="no such table"):
        sqlite_defaults.add_column(conn, "u", "b", "TEXT")
    conn.close()


if __name__ == "__main__":
    main(sys.argv[1])
