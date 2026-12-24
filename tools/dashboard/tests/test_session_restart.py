"""Session-card restart API and lifecycle admission tests."""

import pytest

from agents.workspace_settings import WorkspaceV1


@pytest.fixture(autouse=True)
def its_workspace(monkeypatch):
    """The workspace of the session, which is here."""
    from tools.dashboard import api_auth

    monkeypatch.setattr(api_auth, "workspace_of", lambda row: WorkspaceV1(
        id=row["project"], name="Desk", description="", image="x", graph_project="autonomy"))


def test_live_session_queues_restart_with_settle_window(test_client, monkeypatch):
    from tools.dashboard import server

    queued = []
    monkeypatch.setattr(
        server._SESSION_LIFECYCLE_WORKER,
        "try_enqueue",
        lambda job: queued.append(job) or True,
    )

    resp = test_client.post("/api/session/auto-test-designer/restart")

    assert resp.status_code == 202
    assert resp.json()["status"] == "restarting"
    assert len(queued) == 1
    assert queued[0].action == "restart"
    assert queued[0].tmux_name == "auto-test-designer"
    assert queued[0].config["settle_seconds"] == 5.0
    assert queued[0].config["resume"] is True


def test_full_queue_does_not_enqueue_a_stop_half(test_client, monkeypatch):
    from tools.dashboard import server

    attempted = []

    def reject(job):
        attempted.append(job)
        return False

    monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue", reject)

    resp = test_client.post("/api/session/auto-test-designer/restart")

    assert resp.status_code == 503
    assert len(attempted) == 1
    assert attempted[0].action == "restart"


def test_one_whose_workspace_is_gone_is_left_running(test_client, monkeypatch):
    """Ending it to bring it back without its workspace would take away what
    it works with."""
    from tools.dashboard import api_auth, server

    monkeypatch.setattr(api_auth, "workspace_of", lambda row: None)
    queued = []
    monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue", lambda job: queued.append(job) or True)
    resp = test_client.post("/api/session/auto-test-designer/restart")
    assert resp.status_code == 409 and "can't be started again" in resp.json()["error"]
    assert queued == []
