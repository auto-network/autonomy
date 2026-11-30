"""Ledger co-location: org-DB targeting, coexistence, retired tables, tamper."""

from __future__ import annotations

import sqlite3

import pytest

from tools.network.idkit import KeyPair
from tools.network.ledger import LedgerStore, org_ledger_db_path
from tools.network.ledger.errors import SchemaError
from tools.network.ledger.store import TamperError

from .conftest import Sim


@pytest.fixture(autouse=True)
def orgs_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path))
    return tmp_path


def _populate(store: LedgerStore) -> Sim:
    """A ledger with a role grant and a revocation race (DoD trace)."""
    sim = Sim()
    sim.role_define(sim.root, "member", scope_set=["link:publish"])
    persona = KeyPair.generate()
    sim.role_grant(sim.root, persona, "member")
    d1 = sim.delegate(sim.root, KeyPair.generate(), ["link:publish"])
    base = sorted(sim.ledger.heads())
    sim.revoke_event(sim.root, d1, parents=base)  # concurrent with the grant
    sim.delegate(sim.root, KeyPair.generate(), ["link:revoke"], parents=base)
    store.append_bundle(sim.ledger.events())
    return sim


def test_store_targets_org_db(orgs_dir):
    path = org_ledger_db_path("acme")
    assert path == orgs_dir / "acme.db"
    store = LedgerStore(path)
    try:
        _populate(store)
        tables = {
            r[0]
            for r in store.db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert {"ledger_meta", "ledger_projections", "settings"} <= tables
        # Events are Settings rows; the retired event tables are never created.
        assert not {"ledger_events", "ledger_parents"} & tables
        store.refresh_projections()
        assert store.load_projections()  # written into the co-located file
    finally:
        store.close()


def test_graph_and_ledger_coexist(orgs_dir):
    graphdb_mod = pytest.importorskip("tools.graph.db")
    graph = graphdb_mod.GraphDB.create_org_db("acme", root=orgs_dir)
    org_row = graph.conn.execute("SELECT id, slug FROM orgs").fetchone()
    user_version = graph.conn.execute("PRAGMA user_version").fetchone()[0]
    graph.conn.execute(
        "INSERT INTO sources(id, type, title) VALUES ('src-1', 'note', 'seeded')"
    )
    graph.conn.commit()
    graph.close()

    store = LedgerStore(org_ledger_db_path("acme"))
    try:
        _populate(store)
        assert len(store) > 0
    finally:
        store.close()

    reopened = graphdb_mod.GraphDB.open_org_db("acme", root=orgs_dir)
    try:
        assert tuple(
            reopened.conn.execute("SELECT id, slug FROM orgs").fetchone()
        ) == tuple(org_row)
        assert tuple(
            reopened.conn.execute("SELECT id FROM sources WHERE id='src-1'").fetchone()
        ) == ("src-1",)
        assert (
            reopened.conn.execute("PRAGMA user_version").fetchone()[0] == user_version
        )
    finally:
        reopened.close()

    # And the ledger still hydrates cleanly next to the graph tables.
    with LedgerStore(org_ledger_db_path("acme")) as again:
        assert len(again) > 0


def _create_retired_tables(path) -> None:
    """The two pre-Settings event tables, as stores before the cleanup made them."""
    raw = sqlite3.connect(path)
    with raw:
        raw.execute(
            "CREATE TABLE ledger_events (event_id TEXT PRIMARY KEY, event_type TEXT NOT NULL,"
            " author_key TEXT NOT NULL, hlc_ts INTEGER NOT NULL, hlc_count INTEGER NOT NULL,"
            " wire BLOB NOT NULL)"
        )
        raw.execute(
            "CREATE TABLE ledger_parents (event_id TEXT NOT NULL REFERENCES ledger_events(event_id),"
            " parent_id TEXT NOT NULL REFERENCES ledger_events(event_id),"
            " PRIMARY KEY (event_id, parent_id))"
        )
    raw.close()


def _tables(path) -> set:
    raw = sqlite3.connect(path)
    try:
        return {r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        raw.close()


def test_open_drops_empty_retired_event_tables(orgs_dir):
    path = org_ledger_db_path("acme")
    with LedgerStore(path) as store:
        _populate(store)
        count = len(store)
    _create_retired_tables(path)

    with LedgerStore(path) as store:
        assert len(store) == count  # events load from Settings, untouched
    assert not {"ledger_events", "ledger_parents"} & _tables(path)


def test_open_keeps_a_retired_table_that_holds_rows(orgs_dir, caplog):
    path = org_ledger_db_path("acme")
    LedgerStore(path).close()
    _create_retired_tables(path)
    raw = sqlite3.connect(path)
    with raw:
        raw.execute(
            "INSERT INTO ledger_events VALUES ('e1', 'genesis', 'k', 0, 0, x'00')"
        )
    raw.close()

    with caplog.at_level("WARNING", logger="tools.network.ledger.store"):
        LedgerStore(path).close()
    # The empty child goes; the table holding rows stays, and is named.
    assert "ledger_events" in _tables(path)
    assert "ledger_parents" not in _tables(path)
    assert "ledger_events still holds rows" in caplog.text


def test_tamper_survives_relocation(orgs_dir):
    store = LedgerStore(org_ledger_db_path("acme"))
    sim = _populate(store)
    victim = sim.ledger.events()[1].event_id
    store.close()

    import json as _json

    from tools.network.ledger.settings_bridge import SET_ID

    raw = sqlite3.connect(org_ledger_db_path("acme"))
    with raw:
        payload = raw.execute(
            'SELECT payload FROM settings WHERE set_id=? AND "key"=?', (SET_ID, victim)
        ).fetchone()[0]
        wire = _json.loads(payload)["wire"]
        tampered = wire[:-1] + chr(ord(wire[-1]) ^ 1)
        raw.execute(
            'UPDATE settings SET payload=? WHERE set_id=? AND "key"=?',
            (_json.dumps({"wire": tampered}), SET_ID, victim)
        )
    raw.close()
    with pytest.raises(TamperError):
        LedgerStore(org_ledger_db_path("acme"))


def test_append_refuses_an_unknown_event_type(orgs_dir):
    store = LedgerStore(org_ledger_db_path("acme"))
    try:
        _populate(store)
        fake = type("NotEvent", (), {"payload": {"type": "content.view"}})()
        with pytest.raises(SchemaError):
            store.append(fake)
    finally:
        store.close()
