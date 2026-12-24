"""After every Settings write the store is asked which rows override it. That
must not read the whole table (0.3 s for each write with some hundred thousand rows)."""
import inspect
import re

import pytest

from tools.graph import settings_ops
from tools.graph.db import GraphDB, install_override_index

ORG = "widgets"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    GraphDB.close_all_pooled()
    GraphDB.create_org_db(ORG, root=tmp_path / "orgs").close()
    yield lambda: GraphDB.open_org_db(ORG, mode="rw")
    GraphDB.close_all_pooled()


def plan(db):
    """How the store finds the overrides of one row, in the words the code uses."""
    asked = re.search(r'"(SELECT id, payload, publication_state FROM settings )"\s+"(WHERE supersedes = \? AND deprecated = 0 )"\s+"(ORDER BY [^"]+)"',
                      inspect.getsource(settings_ops._masked_by_override))
    return " | ".join(r[3] for r in db.conn.execute("EXPLAIN QUERY PLAN " + "".join(asked.groups()), ("x",)))


def test_a_new_store_finds_overrides_by_the_index(store):
    db = store()
    assert "USING INDEX idx_settings_supersedes" in plan(db) and not install_override_index(db)
    db.close()


def test_a_store_from_before_gets_it_when_the_dashboard_starts(store):
    from tools.dashboard import server
    db = store()
    of_new = db.conn.execute("SELECT sql FROM sqlite_master WHERE name='idx_settings_supersedes'").fetchone()[0]
    db.conn.execute("DROP INDEX idx_settings_supersedes")
    db.conn.commit()
    assert "SCAN settings" in plan(db)
    db.close()
    server._install_override_index_all_stores()
    db = store()
    assert "USING INDEX idx_settings_supersedes" in plan(db)
    assert " ".join(db.conn.execute("SELECT sql FROM sqlite_master WHERE name='idx_settings_supersedes'").fetchone()[0].split()) == " ".join(of_new.split())
    assert not install_override_index(db)                   # the next start has nothing to do
    db.close()
