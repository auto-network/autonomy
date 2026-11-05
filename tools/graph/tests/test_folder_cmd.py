"""``graph folder commit``: the cost is shown before a commit is confirmed."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from tools.graph import folder_cmd

PREPARED = {"ok": True, "state": "prepared", "commit_id": "c-1", "commit_bytes": 5_000,
            "changed_files": 1, "deleted_files": 0, "approval_required": False}


@pytest.fixture
def server(monkeypatch):
    calls, replies = [], []

    def post(folder, which, body):
        calls.append((which, body["action"]))
        return 200, replies.pop(0)

    monkeypatch.setattr(folder_cmd, "_post", post)
    return calls, replies


def _args(**kw):
    return SimpleNamespace(folder="librarian-db", release=False, max_bytes=None, confirm=None, **kw)


def test_commit_prepares_shows_the_cost_and_stops(server, capsys):
    calls, replies = server
    replies.append(PREPARED)
    folder_cmd.cmd_folder_commit(_args())
    out = capsys.readouterr().out
    assert "sends 0.0 MB" in out and "--confirm c-1" in out
    assert calls == [("commit", "prepare")]


def test_a_stated_ceiling_that_covers_the_cost_confirms(server, capsys):
    calls, replies = server
    replies += [PREPARED, {"ok": True, "state": "committed", "commit_bytes": 5_000, "generation": 3}]
    args = _args()
    args.max_bytes = 5_000
    folder_cmd.cmd_folder_commit(args)
    assert calls == [("commit", "prepare"), ("commit", "confirm")]
    assert "generation 3" in capsys.readouterr().out


def test_confirm_waits_through_the_operators_approval(server, capsys):
    calls, replies = server
    waiting = {"ok": True, "state": "awaiting_approval", "approval_id": "ap-1",
               "commit_bytes": 200_000_000, "approval_required": True, "limit_bytes": 100_000_000}
    replies += [waiting, waiting, {**waiting, "state": "committed", "generation": 4}]
    args = _args()
    args.confirm = "c-1"
    folder_cmd.cmd_folder_commit(args)
    assert calls == [("commit", "confirm"), ("commit", "status"), ("commit", "status")]
    assert "approval (ap-1)" in capsys.readouterr().out


def test_a_declined_commit_exits_nonzero(server):
    _calls, replies = server
    replies += [{"ok": True, "state": "dropped", "reason": "approval_declined"}]
    args = _args()
    args.confirm = "c-1"
    with pytest.raises(SystemExit):
        folder_cmd.cmd_folder_commit(args)


def test_resume_calls_the_screens_route_for_the_sessions_org(monkeypatch, capsys):
    calls = []

    def request(path, body):
        calls.append((path, body))
        return 200, {"local": {"state": "behind"}, "resumed": True}

    monkeypatch.setattr(folder_cmd, "_request", request)
    import tools.graph.workspace_doctor_cmd as doctor
    import tools.graph.client as client
    monkeypatch.setattr(doctor, "_caller_org", lambda c: "autonomy")
    monkeypatch.setattr(client, "get_client", lambda: None)
    folder_cmd.cmd_folder_resume(SimpleNamespace(folder="librarian-db", org=None))
    assert calls == [("/api/orgs/autonomy/shared-folders/librarian-db/resume", {})]
    assert "resumed (behind)" in capsys.readouterr().out


def test_resume_of_a_folder_that_was_not_suspended_says_so(monkeypatch, capsys):
    monkeypatch.setattr(folder_cmd, "_request",
                        lambda path, body: (200, {"local": {"state": "current"}, "resumed": False}))
    folder_cmd.cmd_folder_resume(SimpleNamespace(folder="librarian-db", org="acme"))
    assert "was not suspended (current)" in capsys.readouterr().out
