"""Retry, resume and restart of a VM session are milestone 2
(graph://11b8d0f1-4b0 §10.1): until then Home answers each with one typed
refusal for a microvm row, enqueues no lifecycle job, changes no row, and
never relaunches it as a local container (auto-2uxol.6). A container row
behaves as before.
"""

from __future__ import annotations

import pytest

from tools.dashboard import remote_api, server, session_presence
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY

NAME = "auto-test-designer"     # seeded by conftest.test_db
HOME_PUB = "a0" * 32
HOST_PUB = "f3" * 32
UUID = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def queued(monkeypatch):
    jobs = []
    monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue",
                        lambda job: jobs.append(job) or True)
    return jobs


@pytest.fixture
def no_forward(monkeypatch):
    """Nothing of these is ever sent to the VM's host."""
    async def call(*a, **k):
        raise AssertionError(f"forwarded to a host: {a[:3]}")

    monkeypatch.setattr(remote_api, "call", call)
    monkeypatch.setattr(remote_api, "call_json", call)


def _vm(monkeypatch, tmp_path, state: str):
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(HOME_PUB, "machine-home"))
    # Its transcript copy, where Home's receiver writes it: a run directory
    # under agent-runs/ (microvm_transcript), which a resume accepts.
    from tools import data_paths

    # This test's data root is tmp_path, not the checkout's.
    monkeypatch.setattr(data_paths, "local_session_path", lambda path: path)
    sessions = tmp_path / "agent-runs" / f"{NAME}-20261120-030000" / "sessions"
    sessions.mkdir(parents=True)
    jsonl = sessions / f"{UUID}.jsonl"
    jsonl.write_text("{}\n")
    dashboard_db.get_conn().execute(
        "UPDATE tmux_sessions SET session_uuid = ?, jsonl_path = ? WHERE tmux_name = ?",
        (UUID, str(jsonl), NAME))
    dashboard_db.get_conn().commit()
    dashboard_db.set_session_placement(NAME, backend="microvm", host="SJC-3",
                                       host_machine_pub=HOST_PUB, grant_id="g-1")
    if state == "FAILED":
        STATE_AUTHORITY.transition(NAME, "FAILED", cause="t", failed_phase="waiting_ready",
                                   reason="boom")
    elif state == "ENDED":
        STATE_AUTHORITY.transition(NAME, "ENDED", cause="t")
    return str(jsonl)


def _snapshot():
    row = dashboard_db.get_session(NAME)
    return {k: row[k] for k in ("state", "startup_state", "lifecycle_detail", "backend",
                                "host_machine_pub", "grant_id")}


def _assert_refused(resp, operation):
    assert resp.status_code == 409, resp.text[:300]
    body = resp.json()
    assert "refusal" in body, resp.text[:300]
    assert body["refusal"] == server.VM_RELAUNCH_REFUSED
    assert body["operation"] == operation and body["tmux_name"] == NAME
    assert "not available for a VM session" in body["error"]


@pytest.mark.parametrize("state, operation, call", [
    ("FAILED", "retry", lambda c, jsonl: c.post(f"/api/session/{NAME}/retry")),
    ("ACTIVE", "restart", lambda c, jsonl: c.post(f"/api/session/{NAME}/restart")),
    ("ENDED", "resume", lambda c, jsonl: c.post(f"/api/session/{NAME}/resume", json={})),
    ("ENDED", "resume", lambda c, jsonl: c.post(
        "/api/session/resume", json={"session_uuid": UUID, "file_path": jsonl})),
])
def test_each_relaunch_of_a_vm_session_is_the_same_typed_refusal(
        test_client, queued, no_forward, monkeypatch, tmp_path, state, operation, call):
    jsonl = _vm(monkeypatch, tmp_path, state)
    before = _snapshot()
    _assert_refused(call(test_client, jsonl), operation)
    assert queued == []
    assert _snapshot() == before


def test_a_container_row_still_retries(test_client, queued, monkeypatch):
    STATE_AUTHORITY.transition(NAME, "FAILED", cause="t", failed_phase="waiting_ready",
                               reason="boom")
    resp = test_client.post(f"/api/session/{NAME}/retry")
    assert resp.status_code == 202, resp.text[:300]
    assert [j.action for j in queued] == ["retry"]


def test_a_container_row_still_restarts(test_client, queued):
    resp = test_client.post(f"/api/session/{NAME}/restart")
    assert resp.status_code == 202, resp.text[:300]
    assert [j.action for j in queued] == ["restart"]
