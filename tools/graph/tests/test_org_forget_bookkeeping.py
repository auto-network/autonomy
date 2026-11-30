"""auto-9oai6 (Home, 2026-11-21 20:51Z): after ozhzm landed, `graph org remove
boatlore` and the acme-peer one, run without force, were each refused on three
cross-DB references that every installed organization has:
personal/autonomy.beads.tracker-home key=<slug>,
machine/autonomy.machine.org-install-seed key=<slug>:member_profile:<hex>,
machine/autonomy.machine.fleet-sync-best-known key=<slug>. So every Forget was
refused, and force would have orphaned them unreported.

They are the organization's own bookkeeping. The install seed and fleet
sync's best-known cursors (and its per-peer rows for the scope, keyed
<peer>:<slug>, which the scan never names) mean nothing once the org is
forgotten, so they are deleted in the same request. The tracker-home row
records which machine holds the org's bead tracker, a Dolt database Forget
does not delete, so it is kept and named. A genuine reference still refuses.
Real personal and machine stores, under tmp_path.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from tools import data_paths
from tools.graph import org_ops, settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.beads_tracker_home import TRACKER_HOME_SET_ID
from tools.graph.schemas.fleet_sync_best_known import FLEET_SYNC_BEST_KNOWN_SET_ID
from tools.graph.schemas.fleet_sync_peer_scope import FLEET_SYNC_PEER_SCOPE_SET_ID
from tools.graph.schemas.org_install_seed import ORG_INSTALL_SEED_SET_ID
from tools.network import fleet_sync_peer_scope

PEER = "cd" * 32


@pytest.fixture
def stores(tmp_path, monkeypatch):
    root = tmp_path / "data" / "orgs"
    root.mkdir(parents=True)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.close_all_pooled()
    data_paths._LEGACY_STORE_CLASSIFICATION.clear()
    for name in ("personal", "machine"):
        GraphDB.create_org_db(name, type_="personal", path=root.parent / f"{name}.db").close()
    GraphDB.close_all_pooled()
    yield root
    GraphDB.close_all_pooled()


def _raw(store_path, set_id, key, payload):
    conn = sqlite3.connect(str(store_path))
    try:
        conn.execute(
            "INSERT INTO settings(id, set_id, schema_revision, key, payload, publication_state, "
            "created_at, updated_at) VALUES(?, ?, 1, ?, ?, 'raw', 't', 't')",
            (f"{set_id}:{key}", set_id, key, json.dumps(payload)))
        conn.commit()
    finally:
        conn.close()


def _installed(root, slug):
    """An org as Home holds one: its file plus its three bookkeeping rows."""
    GraphDB.create_org_db(slug).close()
    GraphDB.close_all_pooled()
    _raw(root.parent / "personal.db", TRACKER_HOME_SET_ID, slug, {"machine_pub": "ab" * 32})
    _raw(root.parent / "machine.db", ORG_INSTALL_SEED_SET_ID,
         f"{slug}:member_profile:{'ef' * 32}", {"row": {}})
    _raw(root.parent / "machine.db", FLEET_SYNC_BEST_KNOWN_SET_ID, slug, {})
    fleet_sync_peer_scope._write(fleet_sync_peer_scope.peer_scope_key(PEER, slug),
                                 fleet_sync_peer_scope._zero_payload(), org="machine")
    # Fleet sync's per-scope counters (auto-2rqvu): telemetry and traffic.
    import time

    from tools.network import fleet_sync_telemetry, fleet_sync_traffic

    fleet_sync_traffic.record_bytes(transport="direct", direction="sent", scope=slug, amount=10)
    fleet_sync_telemetry.record_iteration(
        PEER, channel="direct", direction="pull", mode="delta", outcome="success",
        started_at_ns=time.time_ns(), duration_ms=1, scope=slug)
    GraphDB.close_all_pooled()


def _keys(store, set_id):
    return sorted(m.key for m in settings_ops.read_set(set_id, org=store)) if set_id != TRACKER_HOME_SET_ID \
        else sorted(r[0] for r in sqlite3.connect(str(store)).execute(
            "SELECT key FROM settings WHERE set_id = ?", (set_id,)))


def test_forget_owns_the_orgs_bookkeeping_and_names_the_tracker_it_keeps(stores):
    root = stores
    for slug in ("boatlore", "ember"):
        _installed(root, slug)

    report = org_ops.remove_org("boatlore")                 # no force

    assert not (root / "boatlore.db").exists()
    by_set = {}
    for row in report.leftovers:
        by_set.setdefault(row.set_id, []).append(row)
    assert [r.removed for r in by_set[ORG_INSTALL_SEED_SET_ID]] == [True]
    assert [r.removed for r in by_set[FLEET_SYNC_BEST_KNOWN_SET_ID]] == [True]
    assert [(r.key, r.removed) for r in by_set[FLEET_SYNC_PEER_SCOPE_SET_ID]] == [(f"{PEER}:boatlore", True)]
    assert [(r.key, r.removed) for r in by_set["autonomy.machine.fleet-sync-traffic"]] == \
        [("direct:sent:boatlore", True)]
    assert [r.removed for r in by_set["autonomy.machine.fleet-sync-telemetry"]] == [True]
    assert by_set["autonomy.machine.fleet-sync-telemetry"][0].key.endswith(":boatlore")
    tracker = by_set[TRACKER_HOME_SET_ID]
    assert [(r.key, r.removed) for r in tracker] == [("boatlore", False)]
    assert "bead tracker" in tracker[0].note and "data/.beads/orgs/boatlore/" in tracker[0].note
    assert report.references == []

    machine = root.parent / "machine.db"
    rows = sqlite3.connect(str(machine)).execute(
        "SELECT set_id, key FROM settings ORDER BY set_id, key").fetchall()
    assert all("boatlore" not in key for _set, key in rows), rows
    assert (ORG_INSTALL_SEED_SET_ID, f"ember:member_profile:{'ef' * 32}") in rows   # another org untouched
    assert (FLEET_SYNC_PEER_SCOPE_SET_ID, f"{PEER}:ember") in rows
    assert ("autonomy.machine.fleet-sync-traffic", "direct:sent:ember") in rows
    assert _keys(root.parent / "personal.db", TRACKER_HOME_SET_ID) == ["boatlore", "ember"]


def test_a_genuine_reference_still_refuses_and_deletes_nothing(stores):
    root = stores
    _installed(root, "boatlore")
    _raw(root.parent / "personal.db", "autonomy.org.identity-override", "boatlore", {"name": "B"})
    with pytest.raises(org_ops.OrgReferencedError) as refused:
        org_ops.remove_org("boatlore")
    assert [r.set_id for r in refused.value.references] == ["autonomy.org.identity-override"]
    assert (root / "boatlore.db").exists()
    rows = sqlite3.connect(str(root.parent / "machine.db")).execute(
        "SELECT key FROM settings WHERE key LIKE '%boatlore%'").fetchall()
    assert len(rows) == 5          # install seed, best-known, peer scope, traffic, telemetry


def test_forget_removes_the_shell_default_that_names_the_org(stores):
    """First run seeds dashboard.shell.default-org from the installer's first
    org. It carries no authority and its resolver falls back when absent, so
    it is bookkeeping: Leave on the installer's org removes it instead of
    refusing (Grok Bot's install, 2026-11-30: a 409 on exactly this row)."""
    from tools.graph.schemas.dashboard_shell import SHELL_DEFAULT_ORG_SET_ID

    root = stores
    _installed(root, "boatlore")
    _installed(root, "ember")
    _raw(root.parent / "machine.db", SHELL_DEFAULT_ORG_SET_ID, "default", {"org": "boatlore"})

    org_ops.remove_org("ember")                              # names another org: untouched
    assert _keys("machine", SHELL_DEFAULT_ORG_SET_ID) == ["default"]

    report = org_ops.remove_org("boatlore")                 # no force
    assert report.references == []
    assert not (root / "boatlore.db").exists()
    shell = [r for r in report.leftovers if r.set_id == SHELL_DEFAULT_ORG_SET_ID]
    assert [(r.key, r.removed) for r in shell] == [("default", True)]
    assert _keys("machine", SHELL_DEFAULT_ORG_SET_ID) == []


def test_a_same_name_org_created_after_forget_is_read_from_its_new_file(stores):
    """auto-bsc9l: remove_org unlinked the file while the connection pool still
    held handles on it, so a pooled read of the same slug kept answering from
    the deleted inode after the org was created again."""
    root = stores
    _installed(root, "boatlore")
    before = GraphDB.for_org("boatlore", mode="ro")
    old_id = before.conn.execute("SELECT id FROM orgs").fetchone()[0]

    org_ops.remove_org("boatlore")
    assert ("boatlore", "ro") not in GraphDB.pooled_slots()

    GraphDB.create_org_db("boatlore").close()
    after = GraphDB.for_org("boatlore", mode="ro")
    new_id = after.conn.execute("SELECT id FROM orgs").fetchone()[0]
    assert new_id != old_id
