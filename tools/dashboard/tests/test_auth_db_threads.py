"""auth_db serves concurrent threads (found by auto-czoc0's node acceptance)."""

import hashlib
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from tools.dashboard.dao import auth_db, dashboard_db
from tools.network import sqlite_defaults


def test_token_resolution_is_correct_under_concurrent_threads(tmp_path):
    auth_db.init_db(tmp_path / "auth.db")
    tokens = {f"tok-{i}": f"auto-{i}" for i in range(8)}
    for token, session in tokens.items():
        auth_db.insert_token(hashlib.sha256(token.encode()).hexdigest(), session, "org")
    errors, wrong = [], []
    start = threading.Barrier(16)

    def worker(n):
        start.wait()
        for i in range(300):
            token = f"tok-{(n + i) % 8}"
            try:
                got = auth_db.resolve_token(hashlib.sha256(token.encode()).hexdigest())
            except Exception as exc:  # noqa: BLE001 - the defect under test
                errors.append(repr(exc))
                continue
            if got != (tokens[token], "org"):
                wrong.append((token, got))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == [] and wrong == [], (errors[:3], wrong[:3], len(errors), len(wrong))


def test_short_lived_threads_leave_no_open_handles(tmp_path):
    # anyio worker threads exit when idle and are replaced under load; each
    # thread's handle must close with it (auto-bkv3p's failure mode).
    import os

    auth_db.init_db(tmp_path / "auth.db")
    auth_db.insert_token(hashlib.sha256(b"t").hexdigest(), "auto-t", "org")

    def open_fds():
        fd_dir = "/proc/self/fd"
        count = 0
        for fd in os.listdir(fd_dir):
            try:
                if os.readlink(os.path.join(fd_dir, fd)).startswith(str(tmp_path / "auth.db")):
                    count += 1
            except OSError:
                pass
        return count

    def one_thread():
        t = threading.Thread(target=auth_db.resolve_token, args=(hashlib.sha256(b"t").hexdigest(),))
        t.start()
        t.join()

    one_thread()  # steady state: the store's own handles are open
    before = open_fds()
    for _ in range(40):
        one_thread()
    # No gc.collect(): thread exit and reference counting alone must close the
    # handle, as under load. These are real descriptors, not Python objects.
    # auth_db's path is module-global, so a background thread another test
    # left running (auto-yzbqq) may open this store too: one connection, two
    # descriptors. The leak guarded here is one connection per exited thread,
    # about 80 descriptors after 40 threads.
    assert open_fds() - before <= 4  # no growth per exited thread


# ── a write that is refused ──────────────────────────────────────────────


@pytest.fixture
def refused(tmp_path, monkeypatch):
    """The store, and somebody else who writes into it. Nobody waits long."""
    whole = auth_db._open

    def soon(path):
        conn = whole(path)
        conn.execute("PRAGMA busy_timeout=50")
        return conn
    monkeypatch.setattr(auth_db, "_open", soon)
    auth_db.init_db(tmp_path / "auth.db")
    other = sqlite3.connect(tmp_path / "auth.db", isolation_level=None, check_same_thread=False)
    yield other
    other.close()


def _message(text):
    return auth_db.insert_message("auto-a", "A", "auto-b", None, None, text, 1.0)


def _in_a_thread(work):
    with ThreadPoolExecutor(1) as one:
        return one.submit(work).result(30)


def test_after_a_refused_write_the_thread_writes_and_reads_the_file_as_it_is(refused):
    def work():
        auth_db.insert_token("ended-later", "auto-a", "org")
        refused.execute("BEGIN IMMEDIATE")
        with pytest.raises(sqlite3.OperationalError):
            _message("while somebody else writes")
        refused.execute("ROLLBACK")
        assert auth_db.resolve_token("ended-later") == ("auto-a", "org")
        refused.execute("UPDATE session_tokens SET revoked_at = 1")
        refused.execute("INSERT INTO session_tokens (token_hash, tmux_name, created_at, org)"
                        " VALUES ('made-later', 'auto-b', 1, 'org')")
        assert auth_db.resolve_token("ended-later") is None
        assert auth_db.resolve_token("made-later") == ("auto-b", "org")
        _message("afterwards")
    _in_a_thread(work)
    assert [m["message"] for m in auth_db.get_messages()] == ["afterwards"]


def test_a_transaction_somebody_left_open_ends_when_the_connection_is_handed_out(refused):
    def work():
        auth_db.insert_token("t", "auto-a", "org")
        left = auth_db.get_conn()
        left.execute("BEGIN")
        left.execute("SELECT * FROM session_tokens").fetchall()
        refused.execute("UPDATE session_tokens SET revoked_at = 1")
        assert auth_db.resolve_token("t") is None
        _message("written")
    _in_a_thread(work)


def test_a_write_beside_an_unfinished_read_goes_on_a_connection_of_its_own(refused, caplog):
    def work():
        auth_db.insert_token("t1", "auto-a", "org")
        auth_db.insert_token("t2", "auto-a", "org")
        unfinished = auth_db.get_conn().execute("SELECT * FROM session_tokens")
        unfinished.fetchone()
        refused.execute("UPDATE session_tokens SET revoked_at = 1")
        assert _message("written") == 1
        assert auth_db.resolve_token("t1") is None      # the thread has a new connection
    _in_a_thread(work)
    assert "SQLITE_BUSY_SNAPSHOT" in caplog.text


def test_a_token_that_is_there_already_leaves_the_store_free_for_others(refused):
    def work():
        auth_db.insert_token("t", "auto-a", "org")
        with pytest.raises(sqlite3.IntegrityError):
            auth_db.insert_token("t", "auto-b", "org")
        refused.execute("PRAGMA busy_timeout=0")
        refused.execute("DELETE FROM session_tokens")   # waits for nobody
    _in_a_thread(work)


@pytest.mark.parametrize("first_refused", [True, False])
def test_the_dashboards_store_is_as_free_after_a_refused_write(tmp_path, monkeypatch, first_refused):
    monkeypatch.setattr(dashboard_db, "_DB_PATH", tmp_path / "dashboard.db")
    dashboard_db.init_db(tmp_path / "dashboard.db")
    other = sqlite3.connect(tmp_path / "dashboard.db", isolation_level=None, check_same_thread=False)

    def work():
        dashboard_db.insert_session("auto-a", "container", "p")
        conn = dashboard_db.get_conn()
        conn.execute("PRAGMA busy_timeout=50")
        if first_refused:
            other.execute("BEGIN IMMEDIATE")
            with pytest.raises(sqlite3.OperationalError):
                dashboard_db.set_tmux_socket("auto-a", "/x")
            other.execute("ROLLBACK")
        else:
            with pytest.raises(sqlite3.IntegrityError):
                dashboard_db.insert_session("auto-a", "container", "p")
        assert not conn.in_transaction
        dashboard_db.get_session("auto-a")
        other.execute("UPDATE tmux_sessions SET label = 'new'")
        assert dashboard_db.get_session("auto-a")["label"] == "new"
        dashboard_db.set_tmux_socket("auto-a", "/y")
    _in_a_thread(work)
    other.close()


def test_what_somebody_began_before_the_failure_stays_theirs_to_end(tmp_path):
    conn = sqlite3.connect(tmp_path / "x.db", factory=sqlite_defaults.NothingLeftOpen)
    conn.execute("CREATE TABLE t (a PRIMARY KEY)")
    conn.execute("INSERT INTO t VALUES (1)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO t VALUES (1)")
    conn.execute("INSERT INTO t VALUES (2)")
    conn.commit()
    assert conn.execute("SELECT count(*) FROM t").fetchone() == (2,)
    conn.close()
