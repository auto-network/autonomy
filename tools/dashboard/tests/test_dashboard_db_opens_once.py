"""Threads that find dashboard.db unopened at the same moment: it is prepared
once, and none of them sees it half done."""
import sqlite3
import threading

import pytest

from tools.dashboard.dao import dashboard_db as db


@pytest.fixture
def old_database(tmp_path, monkeypatch):
    """A database from before most columns, not opened yet."""
    path = tmp_path / "dashboard.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tmux_sessions (tmux_name TEXT PRIMARY KEY, type TEXT NOT NULL, project TEXT NOT NULL, jsonl_path TEXT, "
                 "session_uuid TEXT, graph_source_id TEXT, bead_id TEXT, created_at REAL NOT NULL, is_live INTEGER DEFAULT 1, "
                 "file_offset INTEGER DEFAULT 0, last_activity REAL, last_message TEXT DEFAULT '', entry_count INTEGER DEFAULT 0, "
                 "context_tokens INTEGER DEFAULT 0, seq INTEGER DEFAULT 0)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(db, "_DB_PATH", path)
    for name in ("_conn", "_conn_owner", "_active_path"):
        monkeypatch.setattr(db, name, None)
    monkeypatch.setattr(db, "_ready", False)
    return path


def test_many_threads_at_once(old_database):
    n, wrong = 12, []
    together = threading.Barrier(n)

    def use():
        together.wait()
        try:
            db.get_conn().execute("SELECT startup_state, nag_history, state FROM tmux_sessions").fetchall()
        except Exception as exc:  # noqa: BLE001
            wrong.append(repr(exc))
    threads = [threading.Thread(target=use) for _ in range(n)]
    [t.start() for t in threads]
    [t.join(20) for t in threads]
    assert wrong == [] and not any(t.is_alive() for t in threads)


def test_a_thread_that_comes_while_it_is_prepared_waits(old_database, monkeypatch):
    half, go_on, seen = threading.Event(), threading.Event(), []
    real = db._init_db

    def slow(path):
        real(path)
        half.set()
        go_on.wait(10)
    monkeypatch.setattr(db, "_init_db", slow)
    first = threading.Thread(target=db.init_db)
    first.start()
    assert half.wait(10)
    second = threading.Thread(target=lambda: seen.append(db.get_conn()))
    second.start()
    second.join(0.3)
    assert seen == []
    go_on.set()
    first.join(10), second.join(10)
    assert len(seen) == 1
