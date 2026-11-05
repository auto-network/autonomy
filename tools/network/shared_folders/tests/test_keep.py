"""Which shared folders a machine keeps: every folder of every organization
it syncs, unless disabled on this machine (graph://0fba493b-78d v12)."""
from __future__ import annotations

from types import SimpleNamespace

from tools.network.shared_folders import keep


def _rows(by_org):
    def read_set(set_id, *, org, peers):
        if org == "gone":
            raise RuntimeError("no database for this org here")
        assert set_id == "autonomy.org.shared-folder"
        return SimpleNamespace(members=[SimpleNamespace(key=k, payload={"name": k})
                                        for k in by_org.get(org, [])])
    return read_set


def test_every_folder_of_every_synced_org_is_kept():
    found = keep.org_folders(
        orgs=lambda: ["autonomy", "anchore"],
        read_set=_rows({"autonomy": ["librarian-db", "home-data"], "anchore": ["feeds"],
                        "elsewhere": ["not-synced-here"]}))
    assert found == {("autonomy", "librarian-db"), ("autonomy", "home-data"),
                     ("anchore", "feeds")}


def test_an_unreadable_org_does_not_stop_the_others_and_bad_keys_are_skipped():
    found = keep.org_folders(orgs=lambda: ["autonomy", "gone"],
                             read_set=_rows({"autonomy": ["librarian-db", "Not An Id"]}))
    assert found == {("autonomy", "librarian-db")}


def test_without_fleet_sync_no_org_is_synced(monkeypatch):
    from tools.network import fleet_sync_scheduler
    monkeypatch.setattr(fleet_sync_scheduler, "dashboard_fleet_sync_service",
                        SimpleNamespace(scheduler=None))
    assert keep.synced_orgs() == []


def test_the_synced_orgs_are_the_schedulers_org_channels(monkeypatch):
    from tools.network import fleet_sync_scheduler
    monkeypatch.setattr(fleet_sync_scheduler, "dashboard_fleet_sync_service", SimpleNamespace(
        scheduler=SimpleNamespace(_org_channels=lambda: {"b": 1, "a": 2})))
    assert keep.synced_orgs() == ["a", "b"]


def test_disabled_folders_live_in_this_machines_own_store(tmp_path, monkeypatch):
    from tools.graph import ops
    from tools.graph.db import GraphDB

    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.close_all_pooled()
    try:
        store = keep.MachineDisabledFolders()
        assert not store.is_disabled("autonomy", "librarian-db")      # enabled by default
        store.disable("autonomy", "librarian-db", now=7)
        assert keep.MachineDisabledFolders().is_disabled("autonomy", "librarian-db")
        row = ops.read_set_key("autonomy.machine.shared-folder-disabled",
                               "autonomy:librarian-db", org="machine", peers=[])
        assert row["payload"] == {"disabled_at": 7}
        keep.MachineDisabledFolders().enable("autonomy", "librarian-db")
        assert not keep.MachineDisabledFolders().is_disabled("autonomy", "librarian-db")
    finally:
        GraphDB.close_all_pooled()
