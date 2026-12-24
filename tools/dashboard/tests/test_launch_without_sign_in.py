"""What somebody is told about a session that did not start, and what never
goes out: a launch command with a workspace's keys, or a terminal's last lines."""

from __future__ import annotations

import asyncio
import json
import subprocess
from types import SimpleNamespace

import pytest

from tools.dashboard import launch_failures, server
from tools.dashboard.dao import dashboard_db, sessions
from tools.dashboard.session_lifecycle_worker import SessionLifecycleStateWriter
from tools.dashboard.session_monitor import SessionMonitor
from tools.graph import harness_credentials

KEY = "sk-made-up-0123456789"


def _account(*, openable=True, launchable=True):
    return SimpleNamespace(openable=openable, launchable=launchable)


LOCKED, RUN_OUT, USABLE = _account(openable=False, launchable=False), _account(launchable=False), _account()


@pytest.fixture(autouse=True)
def _no_override(monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)


def _accounts(monkeypatch, *accounts):
    monkeypatch.setattr(harness_credentials, "list_accounts", lambda harness, strict=False: list(accounts))


# ── which kind ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("accounts,kind", [
    ((), "assistant-none"), ((LOCKED,), "assistant-locked"), ((RUN_OUT,), "assistant-run-out"),
    ((RUN_OUT, LOCKED), "assistant-locked"),
])
def test_the_kind_of_a_missing_sign_in(monkeypatch, accounts, kind):
    _accounts(monkeypatch, *accounts)
    assert server._no_launch_command({}, "claude", "failed to build launch command").kind == kind


@pytest.mark.parametrize("accounts", [(LOCKED, USABLE), (USABLE, LOCKED), (RUN_OUT, USABLE), (USABLE, RUN_OUT)])
def test_with_one_usable_sign_in_something_else_was_wrong(monkeypatch, accounts):
    _accounts(monkeypatch, *accounts)
    assert str(server._no_launch_command({}, None, "the real one")) == "the real one"


@pytest.mark.parametrize("cfg", [{"account": "x"}, {"account_org": "o"}, {"claude_alias": "a"}, {"carried": True}])
def test_a_named_account_is_not_explained_away(monkeypatch, cfg):
    _accounts(monkeypatch)
    assert type(server._no_launch_command(cfg, "claude", "no")) is RuntimeError


@pytest.mark.parametrize("harness", ["codex", "grok"])
def test_the_others_start_without_a_sign_in(monkeypatch, harness):
    _accounts(monkeypatch)
    assert type(server._no_launch_command({}, harness, "no")) is RuntimeError


def test_a_store_that_cannot_be_read_is_not_no_sign_in(monkeypatch):
    """The real list_accounts, its reading broken underneath."""
    def broken(*_, **__):
        raise OSError("disk")
    monkeypatch.setattr(harness_credentials, "_read_all", broken)
    assert harness_credentials.list_accounts("claude") == []
    assert str(server._no_launch_command({}, "claude", "the real one")) == "the real one"
    assert "could not be read" in server._host_credential_refusal()


@pytest.mark.parametrize("runtime,here,kind", [
    ("sysbox", False, "sandbox-not-here"), ("sysbox", True, "assistant-none"), ("sysbox", None, "assistant-none"),
    ("privileged", False, "assistant-none"), ("standard", False, "assistant-none"), (None, False, "assistant-none"),
])
def test_a_computer_without_the_workspaces_protection(monkeypatch, runtime, here, kind):
    """It says so before anything else, and only where Docker is sure."""
    from agents import launch_preflight

    _accounts(monkeypatch)
    monkeypatch.setattr(launch_preflight, "runtime_available", lambda name: here)
    assert server._no_launch_command({}, "claude", "no", runtime).kind == kind


def test_every_sentence_is_plain():
    for kind, (sentence, needs) in [*launch_failures.KINDS.items(),
                                    *((k, (s, None)) for k, s in launch_failures.NAMED.items())]:
        assert sentence.endswith(".") and needs in (None, launch_failures.NEEDS_ASSISTANT)
        for technical in ("Error", "/", "docker", "launch command", "graph "):
            assert technical not in sentence, kind


# ── what goes out ─────────────────────────────────────────────────────────


@pytest.fixture
def db(tmp_path, monkeypatch):
    dashboard_db.init_db(tmp_path / "dashboard.db")
    dashboard_db.insert_session("auto-1", "container", "personal")
    monkeypatch.setattr("tools.graph.cross_org.all_store_slugs", lambda *a, **k: [])


def _recent():
    return sessions.get_recent_sessions(None, "lastActivity", "1w", "all", None, True)


def _everywhere() -> dict:
    """The three ways out: the broadcast, the list, the session's own page."""
    sent = []

    class Bus:
        async def broadcast(self, topic, data, dedup=True):
            sent.append((data, dedup))
    monitor = SessionMonitor.__new__(SessionMonitor)
    monitor._event_bus = Bus()
    asyncio.run(monitor.broadcast_terminal_session("auto-1"))
    return {"broadcast": sent[0][0], "again": sent[0][1], "list": _recent(),
            "page": server._start_failure(dashboard_db.get_session("auto-1"))}


def _row() -> str:
    return json.dumps(dashboard_db.get_session("auto-1"), default=str)


@pytest.mark.parametrize("error", [
    subprocess.TimeoutExpired(["tmux", "new-session", f"docker run -e API_KEY={KEY} image"], 30),
    subprocess.CalledProcessError(1, f"docker run -e API_KEY={KEY} image", stderr=KEY),
])
def test_a_command_with_a_key_is_in_none_of_them_nor_in_the_row(db, monkeypatch, tmp_path, error):
    def launch(**_):
        raise error
    monkeypatch.setattr(server, "launch_session", launch)
    monkeypatch.setattr(server, "resolve_store", lambda name: tmp_path)
    monkeypatch.setattr(server, "_cleanup_after_lifecycle_failure", lambda **_: [])
    monkeypatch.setattr(server, "_capture_startup_failure_screen", lambda *a, **k: None)
    server._run_simple_session_start(
        SimpleNamespace(tmux_name="auto-1", config={"kind": "container"}), SessionLifecycleStateWriter())
    out = _everywhere()
    assert KEY not in json.dumps(out, default=str) and KEY not in _row()
    assert out["page"]["reason"] == "Its container didn't start. The details are in the dashboard's log."


def test_a_key_printed_on_the_terminal_stays_in_the_row(db):
    SessionLifecycleStateWriter().fail(
        "auto-1", phase="launching",
        reason=f"RuntimeError: docker run exited and no container remains; pane tail: token {KEY}")
    assert KEY in _row()  # for the operator of this machine
    out = _everywhere()
    assert KEY not in json.dumps(out, default=str)
    assert [r["end_reason"] for r in out["list"]] == [out["broadcast"]["end_reason"]] == [out["page"]["reason"]]


@pytest.mark.parametrize("kind", launch_failures.KINDS)
def test_all_three_say_the_same_sentence_and_what_it_needs(db, kind):
    failure = launch_failures.LaunchFailure(kind)
    SessionLifecycleStateWriter().fail("auto-1", phase="launching", kind=failure.kind,
                                       reason=f"{failure}; cleanup errors: {KEY}")
    out = _everywhere()
    sentence, needs = launch_failures.KINDS[kind]
    assert out["again"] is False  # the same card, sent again after the clean-up
    assert (out["broadcast"]["end_reason"], out["broadcast"]["end_needs"]) == (sentence, needs)
    assert [(r["end_reason"], r["end_needs"], r["state"], r["resumable"]) for r in out["list"]] == [
        (sentence, needs, "FAILED", False)]
    assert out["page"] == {"reason": sentence, "needs": needs, "start_again": False}


ABOUT = {"org": "Lending Library", "secret": "GitHub {token}", "entry": "library:github.token"}


@pytest.mark.parametrize("kind", [k for k in launch_failures.NAMED if not k.startswith("code-") and k != "needs-the-operator"])
def test_all_three_name_the_secret_and_its_organization(db, monkeypatch, kind):
    """The real start: its folder needs a token, and the row, the card and the
    page say which."""
    from agents.workspace_manager import SecretNeeded

    def prepare(*_, **__):
        raise SecretNeeded(f"cannot fetch: {KEY}", kind=kind, about=ABOUT)
    monkeypatch.setattr(server, "prepare_session_mounts", prepare)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _: SimpleNamespace(harness="claude", graph_project="personal", image="x"))
    monkeypatch.setattr(server.image_build_worker, "look", lambda *_a, **_k: True)
    monkeypatch.setattr(server, "_cleanup_after_lifecycle_failure", lambda **_: [])
    monkeypatch.setattr(server, "_capture_startup_failure_screen", lambda *a, **k: None)
    server._run_project_session_start(
        SimpleNamespace(tmux_name="auto-1", config={"project_id": "p"}), SessionLifecycleStateWriter())
    out = _everywhere()
    said = out["page"]["reason"]
    assert "Lending Library" in said and said.endswith(".") and "log" not in said
    assert ("GitHub {token}" in said) == (kind != "github-no-token-named")
    assert out["page"]["needs"] == ("secret:library:github.token" if kind == "secret-missing" else None)
    assert (out["broadcast"]["end_reason"], out["broadcast"]["end_needs"]) == (said, out["page"]["needs"])
    assert [(r["end_reason"], r["end_needs"]) for r in out["list"]] == [(said, out["page"]["needs"])]
    assert KEY not in json.dumps(out, default=str) and KEY in _row()


@pytest.mark.parametrize("rights, declined, sentence, needs", [
    ("all-rights", False, "Not started yet. This workspace gets full rights on this computer, and that needs your yes.", "approval:" + "a" * 32),
    ("network", False, "Not started yet. This workspace gets more rights on this computer, and that needs your yes.", "approval:" + "a" * 32),
    ("all-rights", True, "Not started. You declined full rights for this workspace.", "ask-again"),
    ("network", True, "Not started. You declined more rights for this workspace.", "ask-again")])
def test_all_three_say_that_it_waits_for_the_persons_yes(db, monkeypatch, rights, declined, sentence, needs):
    """The real start: refused at the last line before its container."""
    from agents import machine_reach
    from tools.dashboard import workspace_reach_central

    def prepare(*_, **__):
        raise machine_reach.NeedsTheOperator(None, frozenset({rights}), "-:-:-", workspace=object())
    asked = []
    monkeypatch.setattr(workspace_reach_central, "ask_for", lambda _needs, by_person: asked.append(by_person) or (None if declined else "a" * 32))
    monkeypatch.setattr(server, "prepare_session_mounts", prepare)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _: SimpleNamespace(harness="claude", graph_project="personal", image="x"))
    monkeypatch.setattr(server.image_build_worker, "look", lambda *_a, **_k: True)
    monkeypatch.setattr(server, "_cleanup_after_lifecycle_failure", lambda **_: [])
    monkeypatch.setattr(server, "_capture_startup_failure_screen", lambda *a, **k: None)
    server._run_project_session_start(
        SimpleNamespace(tmux_name="auto-1", config={"project_id": "p", "by_person": True}), SessionLifecycleStateWriter())
    out = _everywhere()
    assert asked == [True]
    assert (out["page"]["reason"], out["page"]["needs"]) == (sentence, needs)
    assert (out["broadcast"]["end_reason"], out["broadcast"]["end_needs"]) == (sentence, needs)
    assert [(r["end_reason"], r["end_needs"]) for r in out["list"]] == [(sentence, needs)]


def test_what_git_said_stands_in_place_of_the_log(db):
    """Seen 2026-12-24: "The details are in the dashboard's log" is no answer."""
    from agents.workspace_manager import CodeNotFetched, WorkspaceError

    failed = CodeNotFetched(WorkspaceError(
        f"git clone https://x:{KEY}@github.com/library/books.git /data/x failed (cwd=None, rc=128): Cloning into 'x'...\n"
        f"ssh: Could not resolve hostname github.com: Temporary failure in name resolution\n"
        "fatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights"))
    SessionLifecycleStateWriter().fail("auto-1", phase="preparing", reason=str(failed), **launch_failures.told(failed))
    out = _everywhere()
    assert out["page"]["reason"] == ("Its code couldn't be fetched. Git says: \u201cCould not resolve hostname github.com: "
                                     "Temporary failure in name resolution\u201d.")
    assert KEY not in json.dumps(out, default=str)


@pytest.mark.parametrize("git_says, said", [
    ("git fetch failed (cwd=/x, rc=1): error: cannot lock ref 'refs/heads/a': is at 1 but expected 2",
     "cannot lock ref 'refs/heads/a': is at 1 but expected 2"),
    ("git clone failed (rc=128): remote: Repository not found.\nfatal: repository 'https://u:pw@github.com/a/b.git/' not found",
     "Repository not found"),
    ("git clone failed (rc=128): fatal: unable to access 'https://u:pw@github.com/a/b.git/': timed out",
     "unable to access 'https://github.com/a/b.git/': timed out"),
    ("git clone failed (rc=128): fatal: " + "x" * 500, "x" * 160),
])
def test_one_line_of_git_and_never_a_password(git_says, said):
    from agents.workspace_manager import CodeNotFetched, WorkspaceError

    assert CodeNotFetched(WorkspaceError(git_says)).about == {"said": said}


@pytest.mark.parametrize("about", [None, "x", {}, {"org": 3, "secret": "s", "entry": "e"}])
def test_a_kind_without_its_names_falls_back_to_the_step(db, about):
    SessionLifecycleStateWriter().fail("auto-1", phase="preparing", reason="x", kind="secret-missing", about=about)
    assert _everywhere()["page"] == {
        "reason": "Setting up its folder failed. The details are in the dashboard's log.", "needs": None, "start_again": False}


def test_a_session_ended_at_its_memory_limit_still_says_so(db):
    dashboard_db.mark_dead("auto-1", end_reason="It used all of its 4 GB of memory.")
    assert _everywhere()["broadcast"]["end_reason"] == "It used all of its 4 GB of memory."


@pytest.mark.parametrize("detail", ["null", "[1]", "{broken", '"x"', '{"reason": 3, "kind": ["x"], "failed_phase": {}}', None])
def test_one_odd_row_takes_no_list_away(db, detail):
    SessionLifecycleStateWriter().fail("auto-1", phase="launching", reason="x")
    dashboard_db.get_conn().execute("UPDATE tmux_sessions SET lifecycle_detail=?", (detail,))
    dashboard_db.get_conn().commit()
    out = _everywhere()
    assert len(out["list"]) == 1 and out["page"]["reason"].startswith("It didn't start.")


def test_it_is_listed_for_a_day(db, monkeypatch):
    SessionLifecycleStateWriter().fail("auto-1", phase="launching", reason="x")
    assert len(_recent()) == 1
    now = sessions.time.time()
    monkeypatch.setattr(sessions.time, "time", lambda: now + 25 * 3600)
    assert _recent() == []


@pytest.mark.parametrize("change", [{"bead_id": "auto-x"}, {"role": "librarian"}, {"type": "agentic"},
                                    {"jsonl_path": "/x.jsonl"}])
def test_runs_with_a_place_of_their_own_are_not_added(db, monkeypatch, change):
    SessionLifecycleStateWriter().fail("auto-1", phase="launching", reason="x")
    row = {**dashboard_db.get_session("auto-1"), **change}
    monkeypatch.setattr(sessions, "_db_all_sessions", lambda: [row])
    assert _recent() == []


def test_the_session_says_whether_it_runs(db):
    """What the onboarding waits for after starting the first session."""
    from starlette.testclient import TestClient

    client, writer = TestClient(server.app), SessionLifecycleStateWriter()
    dashboard_db.insert_session("auto-3", "container", "personal", state="LAUNCHING")  # as a create does

    def told():
        body = client.get("/api/session/auto-3").json()
        return body["state"], body["start_failure"]
    assert told() == ("LAUNCHING", None)
    writer.set_state("auto-3", "launching")
    assert told() == ("LAUNCHING", None)
    writer.set_state("auto-3", "running")
    assert told() == ("ACTIVE", None)
    dashboard_db.insert_session("auto-2", "container", "personal")
    writer.fail("auto-2", phase="launching", reason="x", kind="assistant-none")
    body = client.get("/api/session/auto-2").json()
    assert body["state"] == "FAILED" and body["start_failure"]["needs"] == launch_failures.NEEDS_ASSISTANT
