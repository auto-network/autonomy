"""auto-5pafd (Home, 2026-11-21 21:06Z): Home forgot boatlore, and within a
minute its next sync round re-created data/orgs/boatlore.db from the fleet org
roster (materialize_org_scopes_from_roster) and bootstrapped it from SJC-2,
which still held it. A Forget is now a fleet-wide fact: it writes the roster's
kick for (slug, org id); no machine materializes the org again; a machine that
holds it forgets its own copy at its next round (backup kept); and an org under
the same slug with a different org id is not touched. Real personal and machine
stores under tmp_path."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from tools import data_paths
from tools.graph import org_ops
from tools.graph.db import GraphDB
from tools.network import fleet_org_roster
from tools.network.fleet_sync_scheduler import materialize_org_scopes_from_roster

ORG_ID = "6f1c2a8e-1d3b-4c5a-9e7f-0a1b2c3d4e5f"


@pytest.fixture
def machine(tmp_path, monkeypatch):
    root = tmp_path / "data" / "orgs"
    root.mkdir(parents=True)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.close_all_pooled()
    data_paths._LEGACY_STORE_CLASSIFICATION.clear()
    for name in ("personal", "machine"):
        GraphDB.create_org_db(name, type_="personal", path=root.parent / f"{name}.db").close()
    GraphDB.close_all_pooled()
    yield root
    GraphDB.close_all_pooled()


def _held(root, slug, org_id):
    GraphDB.create_org_db(slug, type_="shared", org_id=org_id, path=root / f"{slug}.db").close()
    GraphDB.close_all_pooled()


def test_a_forget_writes_the_kick_and_the_next_round_does_not_recreate_the_org(machine):
    root = machine
    _held(root, "boatlore", ORG_ID)
    fleet_org_roster.publish_org("boatlore", ORG_ID)           # the roster enrols it
    report = org_ops.remove_org("boatlore")
    assert not (root / "boatlore.db").exists()

    assert materialize_org_scopes_from_roster() == []           # the next round (Home re-created it here)
    assert not (root / "boatlore.db").exists()
    assert report.kicked is not None
    assert fleet_org_roster.kicked_orgs() == {("boatlore", ORG_ID)}


def test_a_machine_holding_a_kicked_org_forgets_it_with_a_backup(machine, caplog):
    from tools.network.fleet_sync_scheduler import forget_kicked_org_scopes

    root = machine
    _held(root, "boatlore", ORG_ID)
    fleet_org_roster.publish_org("boatlore", ORG_ID)
    fleet_org_roster.kick_org("boatlore", ORG_ID)              # written by another machine
    import sqlite3
    with sqlite3.connect(str(root.parent / "personal.db")) as personal:      # it was used here: no reason to keep it
        personal.execute("INSERT INTO settings (id, set_id, schema_revision, key, payload, publication_state, created_at, updated_at)"
                         " VALUES ('s1', 'autonomy.personal.session-presence', 1, 'ab:auto-1', '{\"org\": \"boatlore\"}', 'raw', 'x', 'x')")
    disarmed = []
    with caplog.at_level(logging.INFO):
        reports = forget_kicked_org_scopes(disarm=disarmed.append)
    assert [r.slug for r in reports] == ["boatlore"] and disarmed == ["boatlore"]
    assert not (root / "boatlore.db").exists()
    assert Path(reports[0].backup).exists()
    assert reports[0].kicked is None                            # it acts on the kick, writes none
    assert "forgot boatlore (forgotten on another machine): backup" in caplog.text
    assert materialize_org_scopes_from_roster() == []


def test_the_same_slug_under_a_new_org_id_is_not_forgotten(machine):
    from tools.network.fleet_sync_scheduler import forget_kicked_org_scopes

    root = machine
    fleet_org_roster.kick_org("boatlore", ORG_ID)              # the old org's kick
    new_id = "11111111-2222-4333-8444-555555555555"
    _held(root, "boatlore", new_id)                            # a different org, same slug
    assert fleet_org_roster.publish_org("boatlore", new_id) is True
    assert forget_kicked_org_scopes() == []
    assert (root / "boatlore.db").exists()
    assert fleet_org_roster.current_orgs()["boatlore"].org_id == new_id   # re-enrolled past the kick


# auto-iyv7w (Home, 2026-11-21 23:35Z): data/orgs/boatlore.db, an EMPTY ledger
# (no orgs row, no settings) born under the old creating scheduler, was
# skipped by list_orgs but discovered as a sync scope by the glob, pulled
# every round (the pulls kept writing it), and never cleared by boatlore's
# kick: forget_kicked_org_scopes matches (slug, org id), and a stub has none.

def _stub(root, slug):
    from tools.network.ledger.store import LedgerStore

    LedgerStore(root / f"{slug}.db").close()            # an empty ledger, no orgs row


def test_a_stub_is_not_a_scope_and_is_said_once(machine, caplog):
    from tools.network.fleet_sync_scheduler import discover_org_sync_scopes

    root = machine
    _held(root, "anchore", "22222222-3333-4444-8555-666666666666")
    _stub(root, "boatlore")
    with caplog.at_level(logging.WARNING):
        assert sorted(discover_org_sync_scopes()) == ["anchore"]
        assert sorted(discover_org_sync_scopes()) == ["anchore"]
    stub_lines = [r for r in caplog.records if "boatlore.db has no orgs row" in r.getMessage()]
    assert len(stub_lines) == 1


def test_a_kicked_slugs_stub_is_removed_without_a_backup(machine, caplog):
    from tools.network.fleet_sync_scheduler import forget_kicked_org_scopes

    root = machine
    _stub(root, "boatlore")
    _stub(root, "ember")                               # a stub of an org nobody kicked
    fleet_org_roster.kick_org("boatlore", ORG_ID)
    with caplog.at_level(logging.INFO):
        assert forget_kicked_org_scopes() == []          # no org was forgotten, a stub was removed
    assert not (root / "boatlore.db").exists()
    assert not list(root.glob("boatlore.db.forgotten-*"))
    assert "removed" in caplog.text and "empty stub" in caplog.text and "no backup kept" in caplog.text
    assert (root / "ember.db").exists()                # not kicked: untouched


def test_what_a_kicked_slugs_stub_holds_is_put_aside(machine):
    import sqlite3

    from tools.graph.db import GraphDB
    from tools.network.fleet_sync_scheduler import forget_kicked_org_scopes

    GraphDB(machine / "boatlore.db").close()             # opened before the kick arrived here
    with sqlite3.connect(machine / "boatlore.db") as conn:
        conn.execute("INSERT INTO tags(name, description) VALUES ('ladder', 'counted')")
    conn.close()
    fleet_org_roster.kick_org("boatlore", ORG_ID)
    forget_kicked_org_scopes()
    [kept] = machine.glob("boatlore.db.forgotten-*")
    assert not (machine / "boatlore.db").exists()
    assert sqlite3.connect(kept).execute("SELECT description FROM tags").fetchall() == [("counted",)]


def test_an_empty_file_is_cleared_and_one_they_follow_since_stays(machine):
    from tools.graph.db import GraphDB
    from tools.network.fleet_sync_scheduler import forget_kicked_org_scopes

    (machine / "boatlore.db").touch()                    # nothing in it, not even a table
    GraphDB.create_org_db("ember", type_="followed", org_id=ORG_ID).close()
    fleet_org_roster.kick_org("boatlore", ORG_ID)
    fleet_org_roster.kick_org("ember", ORG_ID)
    assert forget_kicked_org_scopes() == []
    assert not (machine / "boatlore.db").exists() and (machine / "ember.db").exists()
