"""The first use of a new store of designs."""
import threading

import pytest

from agents import design_db


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(design_db, "DB_PATH", tmp_path / "designs.db")
    monkeypatch.setattr(design_db, "_initialized", False)


def test_two_threads_at_the_first_design_both_find_the_tables(store, monkeypatch):
    making, go_on, make, found = threading.Event(), threading.Event(), design_db.init_db, []

    def slow():
        making.set()
        assert go_on.wait(10)
        make()

    def ask():
        conn = design_db._get_conn()
        found.append(conn.execute("SELECT count(*) FROM designs").fetchone()[0])
        conn.close()

    monkeypatch.setattr(design_db, "init_db", slow)
    threads = [threading.Thread(target=ask) for _ in range(2)]
    threads[0].start()
    assert making.wait(10)
    threads[1].start()                  # while the first one is making the tables
    threads[1].join(.3)
    go_on.set()
    for thread in threads:
        thread.join(10)
    assert found == [0, 0]


def test_tables_that_could_not_be_made_are_made_at_the_next_use(store, monkeypatch):
    make = design_db.init_db

    def refused():
        raise OSError("disk full")

    monkeypatch.setattr(design_db, "init_db", refused)
    with pytest.raises(OSError):
        design_db._get_conn()
    monkeypatch.setattr(design_db, "init_db", make)
    conn = design_db._get_conn()
    assert conn.execute("SELECT count(*) FROM designs").fetchone()[0] == 0
    conn.close()
