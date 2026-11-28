"""The live store against a real (temporary) org database for tasks, and
its verified reads: enable and run rows count only when their signature
resolves to this dashboard's operator (jobs._read_rows' verdict)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from tools.dashboard.plugins.scheduler import model
from tools.dashboard.plugins.scheduler.entrypoints import schemas as S
from tools.dashboard.plugins.scheduler.store import SettingsStore
from tools.dashboard.plugins.scheduler.tests import helpers as h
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


def test_tasks_round_trip_through_real_settings(store):
    store.put_task(ORG, "release-manager-weekly", dict(h.RELEASE_MANAGER))
    assert store.task(ORG, "release-manager-weekly")["title"] == "Weekly release manager"
    assert list(store.tasks(ORG)) == ["release-manager-weekly"]
    store.remove_task(ORG, "release-manager-weekly")
    assert store.task(ORG, "release-manager-weekly") is None


def test_verified_reads_keep_only_this_operators_rows(store, monkeypatch):
    from tools.dashboard import jobs

    now = datetime.now(timezone.utc)
    mine = model.run_key("release-manager-weekly", now)
    theirs = model.run_key("release-manager-weekly", now.replace(microsecond=0)) + "x"
    seen = {}

    def read_rows(org, set_id, clause, params):
        seen[set_id] = (clause, params)
        return "genesis", [
            ({"key": mine, "payload": '{"run_id": "s-1", "status": "running"}'}, "op", False),
            ({"key": theirs, "payload": '{"run_id": "s-2", "status": "running"}'}, "other", True),
            ({"key": "unsigned", "payload": '{"status": "running"}'}, None, False),
        ]

    monkeypatch.setattr(jobs, "_read_rows", read_rows)
    monkeypatch.setattr(jobs, "operator_persona", lambda genesis: "op")
    assert list(store.runs(ORG, "release-manager-weekly")) == [mine]
    assert 'LIKE' in seen[S.RUN_SET_ID][0] and seen[S.RUN_SET_ID][1] == ("release-manager-weekly:%",)
    assert list(store.running(ORG)) == [mine]
    assert "status" in seen[S.RUN_SET_ID][0]
    assert list(store.enables(ORG)) == [mine]


def test_an_unverifiable_store_trusts_nothing(store, monkeypatch):
    from tools.dashboard import jobs

    def no_ledger(*a, **k):
        raise jobs.JobRefused("no organization ledger")

    monkeypatch.setattr(jobs, "_read_rows", no_ledger)
    assert store.enables(ORG) == {} and store.running(ORG) == {}
