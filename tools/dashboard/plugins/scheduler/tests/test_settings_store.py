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


def test_a_sessions_generic_write_to_each_engine_set_is_refused(store):
    """Security re-review: ``graph set add scheduler.run#1 ...`` from any
    session (the generic path, signed by the dashboard's delegate, which
    resolves to the operator) could fill the hourly limit, block slots or
    forge lineage. Both engine sets declare @written_by("dashboard"), so
    the substrate refuses the generic path; tasks stay writable by anyone."""
    from tools.graph import settings_ops
    from tools.graph.schemas import declared_writer

    assert declared_writer(S.RUN_SET_ID) == "dashboard"
    assert declared_writer(S.FIRE_STATE_SET_ID) == "dashboard"
    assert declared_writer(S.TASK_SET_ID) is None
    run = {"run_id": "s-forged", "status": "succeeded", "trigger": "slot x"}
    with settings_ops.generic_write():
        with pytest.raises(Exception, match=r"written only by the dashboard itself"):
            settings_ops.upsert_by_key(S.RUN_SET_ID, 1, "release-manager-weekly:20261128T000000Z",
                                       run, org=ORG)
        with pytest.raises(Exception, match=r"written only by the dashboard itself"):
            settings_ops.add_setting(S.FIRE_STATE_SET_ID, 1, f"{ORG}:release-manager-weekly",
                                     {"last_slot": "20991231T0000Z"}, org="machine")
        settings_ops.upsert_by_key(S.TASK_SET_ID, 1, "release-manager-weekly",
                                   dict(h.RELEASE_MANAGER), org=ORG)
    # The engine's own write, outside the generic path, goes through.
    store.put_run(ORG, "release-manager-weekly:20261128T000000Z", run)


def test_the_generic_settings_routes_enter_the_generic_write_context():
    """Every generic Settings write route runs inside generic_write()."""
    from tools.dashboard import server

    wrapped = {(r.path, tuple(sorted(r.methods or ()))): r.endpoint
               for r in server.app.routes if getattr(r, "path", "").startswith("/api/graph/setting")}
    for path, method in [("/api/graph/setting", "POST"),
                         ("/api/graph/setting/{id}/override", "POST"),
                         ("/api/graph/setting/{id}/exclude", "POST"),
                         ("/api/graph/setting/{id}/promote", "POST"),
                         ("/api/graph/setting/{id}/deprecate", "POST"),
                         ("/api/graph/setting/{id}/undeprecate", "POST"),
                         ("/api/graph/setting/{id}", "DELETE"),
                         ("/api/graph/settings/{set_id}/migrate", "POST")]:
        endpoint = next(e for (p, m), e in wrapped.items() if p == path and method in m)
        assert _reaches_generic_wrapper(endpoint), path


def _reaches_generic_wrapper(endpoint, depth=4) -> bool:
    """Whether *endpoint*, under the route policy's own wrapper, is the
    function _generic_settings_write returned (it keeps ``__wrapped__``)."""
    if hasattr(endpoint, "__wrapped__"):
        return True
    if depth == 0:
        return False
    for cell in getattr(endpoint, "__closure__", None) or ():
        inner = cell.cell_contents
        if callable(inner) and _reaches_generic_wrapper(inner, depth - 1):
            return True
    return False


@pytest.mark.asyncio
async def test_the_wrapper_refuses_a_declared_set():
    from tools.dashboard import server
    from tools.graph import settings_ops

    async def handler(request):
        settings_ops._guard_protected_set(S.RUN_SET_ID)

    with pytest.raises(Exception, match=r"written only by the dashboard itself"):
        await server._generic_settings_write(handler)(None)
    settings_ops._guard_protected_set(S.RUN_SET_ID)        # outside: allowed


def test_written_by_names_a_known_writer():
    from tools.graph.schemas import written_by
    from tools.graph.schemas.registry import SchemaValidationError

    with pytest.raises(SchemaValidationError):
        written_by("anyone")
