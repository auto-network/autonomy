"""Isolation: POST /api/session/resume with direct {session_uuid, file_path}
from an organization-bound session bearer (sweep finding E11).

The org check in ``_resume_session`` runs only on the ``source_id`` branch.
These tests drive the real route with an org-B session bearer (authenticated
the way tools/dashboard/tests/resume/test_api.py does: ``auth_db.resolve_token``
answers for the bearer) against the real dashboard.db lookups
(``find_dead_session`` / ``find_live_session`` / ``revive_session``). The
only stub at the launch boundary is the lifecycle worker's ``enqueue``,
captured by the shared resume fixture: a queued ``start`` job IS what would
have been launched (its config carries tmux name, org, run dir, transcript).
"""

from __future__ import annotations

import json

import pytest

from tools.dashboard.tests.resume.conftest import (  # noqa: F401 (fixtures)
    mock_fixture,
    resume_env,
    test_client,
)


ORG_A_WORKSPACE = "autonomy"   # fixture workspace; graph_project "autonomy"
ORG_B = "orgb"
ORG_A_UUID = "aaaaaaaa-0000-4000-8000-00000000000a"
ORG_A_TMUX = "auto-1031-120000"


@pytest.fixture
def _real_ddb():
    """Capture the real dashboard.db lookups before the shared resume
    fixture replaces them with dict fakes."""
    from tools.dashboard.dao import dashboard_db as ddb
    return {name: getattr(ddb, name)
            for name in ("find_dead_session", "find_live_session", "revive_session")}


@pytest.fixture
def client(_real_ddb, test_client, resume_env, monkeypatch):  # noqa: F811
    from tools.dashboard import server
    from tools.dashboard.dao import dashboard_db as ddb

    for name, fn in _real_ddb.items():
        monkeypatch.setattr(ddb, name, fn)
    monkeypatch.setattr(
        server.auth_db, "resolve_token",
        lambda _token_hash: ("auto-1101-000001", ORG_B),
    )

    data = resume_env["tmp_path"] / "data" / "agent-runs"
    # Organization A's ended session: its own run dir and transcript.
    a_jsonl = data / f"{ORG_A_TMUX}-20261031-120000" / "sessions" / "-workspace-repo" / f"{ORG_A_UUID}.jsonl"
    a_jsonl.parent.mkdir(parents=True)
    a_jsonl.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "A"}}) + "\n")
    ddb.insert_session(
        ORG_A_TMUX, "container", ORG_A_WORKSPACE,
        jsonl_path=str(a_jsonl), session_uuid=ORG_A_UUID,
    )
    ddb.get_conn().execute(
        "UPDATE tmux_sessions SET state='ENDED' WHERE tmux_name=?", (ORG_A_TMUX,))
    ddb.get_conn().commit()

    # Organization B's own transcript, in its own (session-writable) run dir.
    b_jsonl = data / "auto-1101-000001-20261101-000001" / "sessions" / "-workspace-repo" / "bbbbbbbb-0000-4000-8000-00000000000b.jsonl"
    b_jsonl.parent.mkdir(parents=True)
    b_jsonl.write_text(json.dumps({"type": "user", "message": {"role": "user", "content": "B"}}) + "\n")

    test_client._a_jsonl = str(a_jsonl)
    test_client._b_jsonl = str(b_jsonl)
    return test_client


def _post(client, body):
    return client.post(
        "/api/session/resume", json=body,
        headers={"Authorization": "Bearer org-b-session-token"},
    )


def _jobs(client):
    return [{"tmux": j.tmux_name, "org": j.config.get("org"),
             "register_project": j.config.get("register_project"),
             "output_dir": j.config.get("output_dir"),
             "revived": j.config.get("revived")}
            for j in client._queued_jobs]


@pytest.mark.parametrize("which_transcript", ["own_b_transcript", "a_transcript"])
def test_isolation_org_b_session_cannot_resume_org_a_dead_session_by_uuid(client, which_transcript):
    """A session of organization B cannot resume a dead session of
    organization A by giving its session_uuid: the request is refused and
    nothing is launched."""
    from tools.dashboard.dao import dashboard_db as ddb

    file_path = client._b_jsonl if which_transcript == "own_b_transcript" else client._a_jsonl
    resp = _post(client, {"session_uuid": ORG_A_UUID, "file_path": file_path})

    assert _jobs(client) == [], (
        f"org-B bearer queued a launch: {_jobs(client)} (HTTP {resp.status_code})"
    )
    assert resp.status_code in (403, 404), resp.text
    assert ddb.get_session(ORG_A_TMUX)["state"] == "ENDED"


def test_isolation_org_b_resume_never_launches_in_personal_org(client):
    """A resume request from an organization B session never launches a
    container in the personal organization."""
    from tools.dashboard.dao import dashboard_db as ddb

    resp = _post(client, {
        "session_uuid": "cccccccc-0000-4000-8000-00000000000c",
        "file_path": client._b_jsonl,
    })

    personal = [j for j in _jobs(client)
                if j["org"] == "personal" or j["register_project"] == "personal"]
    assert personal == [], (
        f"org-B bearer queued a personal-org launch: {personal} (HTTP {resp.status_code})"
    )
    rows = ddb.get_conn().execute(
        "SELECT tmux_name FROM tmux_sessions WHERE project='personal'").fetchall()
    assert rows == [], [tuple(r) for r in rows]
    for job in _jobs(client):
        assert job["org"] == ORG_B, job
