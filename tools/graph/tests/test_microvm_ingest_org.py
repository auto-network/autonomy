"""A microvm session's transcript is filed under the organization of Home's
own session record, even when a meta file in its run directory names
another: the guest controls that directory's copy (auto-2uxol.10, §11 P18)."""

from __future__ import annotations

import json

import pytest

from tools.dashboard.dao import auth_db, dashboard_db
from tools.graph import ingest

NAME = "auto-1120-034500"


@pytest.fixture
def run(tmp_path, monkeypatch):
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None
    dashboard_db.init_db(tmp_path / "dashboard.db")
    data = tmp_path / "data"
    monkeypatch.setattr(ingest, "DATA_ROOT", data)
    monkeypatch.setattr(auth_db, "org_for_session", lambda name: None)  # a VM has no token
    sessions = data / "agent-runs" / f"{NAME}-20261120-034500" / "sessions" / "-workspace-repo"
    sessions.mkdir(parents=True)
    transcript = sessions / "0b1c.jsonl"
    transcript.write_text('{"type":"user"}\n')
    # What a guest could plant: a meta naming another organization.
    (sessions.parent / ".session_meta.json").write_text(json.dumps({"org": "anchore"}))
    (sessions / ".session_meta.json").write_text(json.dumps({"org": "anchore"}))
    yield transcript
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None


def test_a_vm_session_s_transcript_is_filed_under_its_record_s_org(run, monkeypatch):
    from types import SimpleNamespace

    from agents import workspace_settings

    monkeypatch.setattr(workspace_settings, "get_workspace", lambda name: {
        "autonomy-developer": SimpleNamespace(graph_project="autonomy")}[name])
    dashboard_db.insert_session(tmux_name=NAME, session_type="container",
                                project="autonomy-developer", state="ACTIVE")
    dashboard_db.set_session_placement(NAME, backend="microvm", host="SJC-3",
                                       host_machine_pub="f3" * 32, grant_id="g")
    assert ingest.session_target_org(run) == "autonomy"


def test_a_container_session_is_resolved_as_before(run):
    """No microvm record: the existing order (here, the meta) still holds."""
    dashboard_db.insert_session(tmux_name=NAME, session_type="container", project="autonomy",
                                state="ACTIVE")
    assert ingest.session_target_org(run) == "anchore"


def test_a_vm_session_whose_record_names_no_org_is_not_ingested(run, caplog):
    """No fall-through to the guest's meta, which names another org: the
    transcript is not filed anywhere, and the session is named in a warning."""
    dashboard_db.insert_session(tmux_name=NAME, session_type="container",
                                project="no-such-workspace", state="ACTIVE")
    dashboard_db.set_session_placement(NAME, backend="microvm", host="SJC-3",
                                       host_machine_pub="f3" * 32, grant_id="g")
    with caplog.at_level("WARNING", logger="tools.graph.ingest"):
        assert ingest.session_target_org(run, default="personal") is None
    assert NAME in caplog.text and "not ingested" in caplog.text
