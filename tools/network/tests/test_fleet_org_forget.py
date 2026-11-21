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
