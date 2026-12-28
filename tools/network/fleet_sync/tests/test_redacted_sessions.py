"""What is redacted here is redacted on a computer that already had it, in its
search as well, and no older version of the row is left on either."""
from __future__ import annotations

import pytest

from tools.graph import ops
from tools.graph.tests.test_ops_writes import orgs_root  # noqa: F401 -- the fixture
from tools.network.fleet_sync.tests.test_quarantine_drain import _insert_source, _insert_thought, _pair, _served

VALUE = "lantern" + "violet1987"


def _rows(conn) -> str:
    skip = ("_fts", "sqlite_")
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'") if not any(x in r[0] for x in skip)]
    return "\n".join(str(tuple(r)) for t in tables for r in conn.execute(f'SELECT * FROM "{t}"'))


def _found(conn, table: str) -> list[str]:
    return [r[0] for r in conn.execute(f"SELECT id FROM {table}_fts WHERE {table}_fts MATCH ?", (VALUE,))]


@pytest.mark.parametrize("table", ["thoughts", "derivations"])
def test_a_computer_that_had_the_original_gets_the_replacement(tmp_path, monkeypatch, table):
    source, target, server, client = _pair(tmp_path)
    try:
        with server.transaction(1_000, "log"):
            _insert_source(source.conn, "s1")
            source.conn.execute("UPDATE sources SET type = 'session'")
            _insert_thought(source.conn, "t1", "s1")
            source.conn.execute("INSERT INTO derivations(id, source_id, content, created_at) VALUES('d1', 's1', 'x', '2026-09-19T00:00:00Z')")
            source.conn.execute(f"UPDATE {table} SET content = ?", (f"try {VALUE} there, and {VALUE} again",))
        client.apply_remote_batch({t: i for _at, t, i in _served(server)}["log"])
        assert _found(target.conn, table) and VALUE in _rows(target.conn)       # it has the original
        monkeypatch.setattr(ops, "_open", lambda org: source)
        monkeypatch.setattr(source, "close", lambda: None)
        with server.transaction(2_000, "redact"):
            rows = ops.session_rows_with(VALUE)
            assert ops.replace_session_rows([(t, i, old, old.replace(VALUE, "[redacted]")) for t, i, old in rows]) == 1
        for _at, name, items in _served(server):
            if name == "redact":
                client.apply_remote_batch(items)
        for conn in (source.conn, target.conn):
            assert conn.execute(f"SELECT content FROM {table}").fetchone()[0] == "try [redacted] there, and [redacted] again"
            assert not _found(conn, table) and VALUE not in _rows(conn)
        assert ops.session_rows_with(VALUE) == [] and ops.replace_session_rows([(t, i, old, "x") for t, i, old in rows]) == 0
    finally:
        monkeypatch.undo()
        source.close(); target.close()


def test_notes_are_left_alone(orgs_root):  # noqa: F811
    from tools.graph.db import GraphDB
    for org in ("autonomy", "anchore"):
        GraphDB.create_org_db(org).close()
    ops.create_note(f"the word {VALUE} in a note", org="autonomy")
    assert ops.session_rows_with(VALUE, org="autonomy") == []
    with pytest.raises(ValueError):
        ops.replace_session_rows([("sources", "x", "a", "b")], org="autonomy")
