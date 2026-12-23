"""A start that failed is started again with what was chosen for it: the
account, the model, the note handed over. What can't be had any more is said,
never replaced by something else."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from tools.dashboard import harness_accounts, server
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import SessionLifecycleStateWriter

CHOSEN = {"account": "acc-1", "account_org": "library", "model": "claude-x", "primer": "graph://note-1"}


@pytest.fixture
def jobs(tmp_path, monkeypatch):
    """The dashboard's create and retry over a real session table; what they
    hand to the lifecycle worker."""
    dashboard_db.init_db(tmp_path / "dashboard.db")
    taken = []
    monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue", lambda job: taken.append(job) or True)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda name: SimpleNamespace(
        id=name, name="Books", harness="claude", graph_project="library"))
    monkeypatch.setattr(harness_accounts, "check_account", lambda *a: None)

    async def note(url):
        return "the note"
    monkeypatch.setattr(server, "_resolve_primer", note)
    return taken


def _failed(jobs, **chosen):
    client = TestClient(server.app)
    made = client.post("/api/session/create", json={"project": "books", **chosen})
    assert made.status_code == 202, made.text
    name = made.json()["tmux_name"]
    SessionLifecycleStateWriter().fail(name, phase="preparing", reason="x")
    return client, name


def test_everything_chosen_is_there_again(jobs):
    client, name = _failed(jobs, **CHOSEN)
    assert client.post(f"/api/session/{name}/retry").status_code == 202
    first, again = (job.config for job in jobs)
    kept = ("project_id", "primer_url", "model", "account", "account_org")
    assert {k: again.get(k) for k in kept} == {k: first.get(k) for k in kept} == {
        "project_id": "books", "primer_url": "graph://note-1", "model": "claude-x",
        "account": "acc-1", "account_org": "library"}
    # and once more: the second attempt loses nothing either
    SessionLifecycleStateWriter().fail(name, phase="preparing", reason="x")
    assert client.post(f"/api/session/{name}/retry").status_code == 202
    assert jobs[-1].config["account"] == "acc-1"


def test_nothing_chosen_stays_nothing_chosen(jobs):
    client, name = _failed(jobs)
    assert client.post(f"/api/session/{name}/retry").status_code == 202
    assert [jobs[-1].config.get(k) for k in ("primer_url", "model", "account", "account_org")] == [None] * 4


def test_an_account_that_is_gone_is_said_and_no_other_is_taken(jobs, monkeypatch):
    client, name = _failed(jobs, **CHOSEN)
    asked = []
    monkeypatch.setattr(harness_accounts, "check_account",
                        lambda *a: asked.append(a) or (harness_accounts.ACCOUNT_NOT_FOUND, "no claude account acc-1"))
    refused = client.post(f"/api/session/{name}/retry")
    assert refused.status_code == 409 and "account" in refused.json()["error"]
    assert "acc-1" not in refused.json()["error"]
    assert asked == [("claude", "acc-1", "library")] and len(jobs) == 1
    assert dashboard_db.get_session(name)["state"] == "FAILED"


def test_a_note_that_cannot_be_read_is_said(jobs, monkeypatch):
    client, name = _failed(jobs, primer="graph://note-1")

    async def gone(url):
        return None
    monkeypatch.setattr(server, "_resolve_primer", gone)
    refused = client.post(f"/api/session/{name}/retry")
    assert refused.status_code == 409 and "note" in refused.json()["error"] and len(jobs) == 1


def _offered(client, name):
    return client.get(f"/api/session/{name}").json()["start_failure"]["start_again"]


def test_it_is_offered_where_the_choices_are_known(jobs):
    client, name = _failed(jobs, **CHOSEN)
    assert _offered(client, name) is True
    # a row from before the choices were kept, and another member's start
    dashboard_db.insert_session("auto-old", "container", "books")
    SessionLifecycleStateWriter().fail("auto-old", phase="preparing", reason="x")
    assert _offered(client, "auto-old") is False


@pytest.mark.parametrize("how, state", [("restart", "ACTIVE"), ("retry", "FAILED")])
def test_a_session_that_was_talked_to_goes_on_with_its_conversation(jobs, monkeypatch, tmp_path, how, state):
    """Its first note is not sent twice, and the account picked at its start,
    gone or left meanwhile, neither comes back nor stands in the way."""
    client, name = _failed(jobs, **CHOSEN)
    talk = tmp_path / "run" / "sessions" / "-workspace-repo" / "u-1.jsonl"
    talk.parent.mkdir(parents=True)
    talk.write_text("{}\n")
    conn = dashboard_db.get_conn()
    conn.execute("UPDATE tmux_sessions SET session_uuid='u-1', jsonl_path=?, state=? WHERE tmux_name=?",
                 (str(talk), state, name))
    conn.commit()
    monkeypatch.setattr(harness_accounts, "check_account", lambda *a: (harness_accounts.ACCOUNT_NOT_FOUND, "gone"))
    answer = client.post(f"/api/session/{name}/{how}")
    assert answer.status_code == 202, answer.text
    again = jobs[-1].config
    assert (jobs[-1].action, again["resume"], again["resume_uuid"]) == (how, True, "u-1")
    assert not {"primer_url", "primer_text", "account", "account_org", "first_message"} & set(again)
