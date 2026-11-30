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


@pytest.fixture
def built(monkeypatch):
    handed = []
    monkeypatch.setattr(folder_cmd, "_build_and_hand_over",
                        lambda folder, release: handed.append((folder, release)) or dict(PREPARED))
    return handed


def test_commit_builds_hands_over_shows_the_cost_and_stops(server, built, capsys):
    calls, _replies = server
    folder_cmd.cmd_folder_commit(_args())
    out = capsys.readouterr().out
    assert "sends 0.0 MB" in out and "--confirm c-1" in out
    assert built == [("librarian-db", False)] and calls == []


def test_a_stated_ceiling_that_covers_the_cost_confirms(server, built, capsys):
    calls, replies = server
    replies += [{"ok": True, "state": "committed", "commit_bytes": 5_000, "generation": 3}]
    args = _args()
    args.max_bytes = 5_000
    folder_cmd.cmd_folder_commit(args)
    assert calls == [("commit", "confirm")]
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


def test_the_build_runs_here_between_begin_and_prepare(server, monkeypatch, tmp_path):
    calls, replies = server
    replies += [{"ok": True, "state": "frozen", "commit_dir": str(tmp_path / "c"),
                 "working_path": str(tmp_path / "w")}, PREPARED]
    from tools.network.shared_folders import candidate
    seen = []
    monkeypatch.setattr(candidate, "build", lambda c, w, s: seen.append((str(c), str(w))) or
                        {"base": None, "changed": ["a"], "deleted": [], "candidate_bytes": 9})
    body = folder_cmd._build_and_hand_over("librarian-db", True)
    assert calls == [("commit", "begin"), ("commit", "prepare")]
    assert seen == [(str(tmp_path / "c"), str(tmp_path / "w"))] and body["commit_id"] == "c-1"


def test_a_failed_build_still_hands_over_so_the_host_thaws(server, monkeypatch, tmp_path):
    calls, replies = server
    replies += [{"ok": True, "state": "frozen", "commit_dir": "/c", "working_path": "/w"}]
    from tools.network.shared_folders import candidate

    def boom(*a):
        raise RuntimeError("desync missing")

    def post(folder, which, body):
        calls.append((which, body["action"]))
        if body["action"] == "prepare":
            raise folder_cmd.FolderCommandError("no candidate", {"error": "no_candidate"})
        return 200, replies.pop(0)

    monkeypatch.setattr(candidate, "build", boom)
    monkeypatch.setattr(folder_cmd, "_post", post)
    with pytest.raises(folder_cmd.FolderCommandError, match="desync missing"):
        folder_cmd._build_and_hand_over("librarian-db", False)
    assert calls == [("commit", "begin"), ("commit", "prepare")]


def test_a_vm_session_runs_with_no_token_and_sends_no_bearer(monkeypatch):
    """A microVM session holds no CROSSTALK_TOKEN: its calls go through the
    guest's relay, where the channel is the identity (the CLI's
    _resolve_crosstalk_token rule). graph folder refused to run there
    (a newly joined organization on SJC-3, 2026-11-29)."""
    import io
    import urllib.request

    from tools.graph import folder_cmd

    seen = []

    class _Reply(io.BytesIO):
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout=None, context=None):
        seen.append(dict(request.header_items()))
        return _Reply(b'{"state": "none"}')

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.delenv("CROSSTALK_TOKEN", raising=False)
    monkeypatch.setenv("AUTONOMY_SESSION_BACKEND", "microvm")
    assert folder_cmd._request("/api/shared-folders/f/lease", {})[1] == {"state": "none"}
    assert not any(k.lower() == "authorization" for k in seen[0])
    monkeypatch.delenv("AUTONOMY_SESSION_BACKEND")
    with pytest.raises(folder_cmd.FolderCommandError, match="CROSSTALK_TOKEN"):
        folder_cmd._request("/api/shared-folders/f/lease", {})


def test_a_commit_the_host_lost_to_a_restart_is_started_again(monkeypatch, capsys):
    """auto-zpbpr: an update restarts the host service between the command's
    steps and the host forgets the prepared commit (unknown_commit); the
    command builds, hands over and confirms again, and commits."""
    handed, confirms = [], []
    monkeypatch.setattr(folder_cmd, "_build_and_hand_over",
                        lambda folder, release: handed.append(folder) or dict(PREPARED))

    def post(folder, which, body):
        confirms.append(body["action"])
        if len(confirms) == 1:
            raise folder_cmd.FolderCommandError("no such prepared commit; prepare again",
                                                {"error": "unknown_commit"})
        return 200, {"ok": True, "state": "committed", "commit_bytes": 5_000, "generation": 4}

    monkeypatch.setattr(folder_cmd, "_post", post)
    args = _args()
    args.max_bytes = 5_000
    folder_cmd.cmd_folder_commit(args)
    out = capsys.readouterr().out
    assert handed == ["librarian-db", "librarian-db"] and confirms == ["confirm", "confirm"]
    assert "restarted during the commit" in out and "generation 4" in out


def test_a_lost_commit_named_with_confirm_says_to_run_the_commit_again(monkeypatch, capsys):
    def post(folder, which, body):
        raise folder_cmd.FolderCommandError("no such prepared commit", {"error": "unknown_commit"})

    monkeypatch.setattr(folder_cmd, "_post", post)
    args = _args()
    args.confirm = "c-1"
    with pytest.raises(SystemExit):
        folder_cmd.cmd_folder_commit(args)
    assert "run graph folder commit librarian-db again" in capsys.readouterr().err
