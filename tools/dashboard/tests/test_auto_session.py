"""Which session is the person's Auto: the one the set-up started, wherever it is met."""
import pytest

from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugins.getting_started import first


@pytest.fixture
def rows(monkeypatch):
    import sqlite3
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE tmux_sessions (tmux_name TEXT, project TEXT, type TEXT, state TEXT, created_at REAL)")
    monkeypatch.setattr(dashboard_db, "get_conn", lambda: db)
    return lambda *r: db.executemany("INSERT INTO tmux_sessions VALUES (?, ?, ?, ?, ?)", r)


def test_it_is_the_first_that_came_to_run(rows):
    assert first.auto_here() == ""
    rows(("term", "getting-started", "host", "ACTIVE", 0), ("desk", "lending", "container", "ACTIVE", 1),
         ("broken", "getting-started", "container", "FAILED", 2), ("auto", "getting-started", "container", "ACTIVE", 3), ("later", "getting-started", "container", "ACTIVE", 4))
    assert first.auto_here() == "auto"


def test_unreadable_it_has_no_name_of_its_own(monkeypatch):
    monkeypatch.setattr(dashboard_db, "get_conn", lambda: 1 / 0)
    assert first.auto_here() == ""
