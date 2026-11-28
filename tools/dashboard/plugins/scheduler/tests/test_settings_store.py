"""The live store against a real (temporary) org database: the engine's
writes pass the route-owned guard only through the store, and the bounded
reads (key prefix, indexed status) return what the engine wrote."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from tools.dashboard.plugins.scheduler import model
from tools.dashboard.plugins.scheduler.entrypoints import schemas as S
from tools.dashboard.plugins.scheduler.store import SettingsStore
from tools.dashboard.plugins.scheduler.tests import helpers as h
from tools.graph import settings_ops
from tools.graph.db import GraphDB

ORG = "acme"


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    GraphDB.create_org_db(ORG).close()
    yield SettingsStore(orgs=[ORG])
    GraphDB.close_all_pooled()


def test_tasks_enables_and_runs_round_trip(store):
    store.put_task(ORG, "release-manager-weekly", dict(h.RELEASE_MANAGER))
    assert store.task(ORG, "release-manager-weekly")["title"] == "Weekly release manager"
    pinned = model.definition(h.RELEASE_MANAGER)
    store.put_enable(ORG, "release-manager-weekly", {
        "enabled": True, "host": h.HOME, "task_sha256": model.task_sha(pinned), "pinned": pinned,
        "enabled_at": "2026-11-28T00:00:00+00:00",
        "history": [{"act": "enabled", "by": "persona:operator", "at": "2026-11-28T00:00:00+00:00"}]})
    assert store.enables(ORG)["release-manager-weekly"]["host"] == h.HOME
    now = datetime.now(timezone.utc)
    key = model.run_key("release-manager-weekly", now)
    store.put_run(ORG, key, {"run_id": "s-x", "status": "running", "trigger": "slot x"})
    store.put_run(ORG, model.run_key("other-task", now), {"run_id": "s-y", "status": "succeeded",
                                                          "trigger": "slot y"})
    assert list(store.runs(ORG, "release-manager-weekly")) == [key]
    assert list(store.running(ORG)) == [key]
    store.remove_task(ORG, "release-manager-weekly")
    assert store.task(ORG, "release-manager-weekly") is None


def test_the_generic_write_path_is_refused_for_route_owned_sets(store):
    with pytest.raises(settings_ops.ProtectedSettingError):
        settings_ops.upsert_by_key(S.RUN_SET_ID, 1, "release-manager-weekly:20261128T000000Z",
                                   {"run_id": "s", "status": "running", "trigger": "t"}, org=ORG)
    with pytest.raises(settings_ops.ProtectedSettingError):
        settings_ops.upsert_by_key(S.ENABLE_SET_ID, 1, "release-manager-weekly",
                                   {"enabled": False}, org=ORG)
