import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.graph.capability_chain import CapabilityChainIssue
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import LifecycleJob, SessionLifecycleStateWriter


@pytest.fixture(autouse=True)
def _close_dashboard_db_after_test():
    yield
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None


def _init_db(tmp_path):
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None
    dashboard_db.init_db(tmp_path / "dashboard.db")


def _project():
    return SimpleNamespace(
        id="blindhash-operations",
        name="BlindHash Operations",
        graph_project="blindhash",
        default_tags=[],
        env={},
        env_from_host=[],
        startup=None,
        working_dir="/workspace/repo",
        image="autonomy-session-platform",
        harness="claude",
        model=None,
        needs_nested_docker=False,
        session_runtime="standard",
        network_host=False,
        capabilities=("capability-one",),
        capability_issues=(),
    )


@pytest.mark.asyncio
async def test_terminal_transition_publishes_a_complete_recent_card(monkeypatch, tmp_path):
    """A terminal lifecycle transition is an explicit card event, not an omission."""
    from tools.dashboard.session_monitor import SessionMonitor

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-ended-card",
        session_type="container",
        project="autonomy",
        harness="claude",
    )
    dashboard_db.update_label("auto-ended-card", "Ended card")
    SessionLifecycleStateWriter().set_state("auto-ended-card", "dead")
    monkeypatch.setattr(
        "tools.dashboard.org_identity.resolve_session_org",
        lambda _row: {"slug": "autonomy", "name": "Autonomy"},
    )

    seen = []

    class EventBus:
        async def broadcast(self, topic, payload, dedup=True):
            seen.append((topic, payload))

    monitor = SessionMonitor()
    monitor._event_bus = EventBus()
    await monitor.broadcast_terminal_session("auto-ended-card")

    assert seen and seen[0][0] == "session:ended"
    payload = seen[0][1]
    assert payload["tmux_session"] == "auto-ended-card"
    assert payload["title"] == "Ended card"
    assert payload["session_type"] == "interactive"
    assert payload["is_live"] is False
    assert payload["org"]["slug"] == "autonomy"


def test_worker_first_message_appends_one_sentence_for_degraded_workspace(monkeypatch):
    from tools.dashboard import server

    proj = _project()
    proj.capability_issues = (
        CapabilityChainIssue(
            kind="missing_capability_install",
            detail="enabled contract has no organization installation",
            field="contract",
            subject="video_tooling@1",
            looked_in="organization installations",
            thing="capability:video_tooling",
            name="video_tooling",
        ),
        CapabilityChainIssue(
            kind="missing_capability_implementation_version",
            detail="pinned implementation version does not resolve",
            field="implementation_version",
            subject="autonomy/video@3",
            looked_in="capability implementations",
            thing="capability:video_tooling",
            name="video_tooling",
        ),
        CapabilityChainIssue(
            kind="missing_capability_install",
            detail="enabled contract has no organization installation",
            field="contract",
            subject="browser",
            looked_in="organization installations",
            thing="capability:browser",
            name="browser",
        ),
    )
    monkeypatch.setattr(server, "_resolve_primer_sync", lambda _primer: "# Task")

    message, used_primer = server._render_worker_first_message(
        tmux_name="auto-life",
        proj=proj,
        primer_url="graph://task",
    )

    assert used_primer is True
    assert message == (
        "# Task\n\nStartup degraded: 2 capabilities unavailable "
        "(video_tooling, browser); diagnose with "
        "`graph workspace doctor --workspace blindhash-operations`."
    )


def test_worker_first_message_carries_the_repair_when_it_is_known(monkeypatch):
    """The notice is the whole answer: a reader should not have to run the
    doctor, or anything else, to learn what to run."""
    from tools.dashboard import server

    fix = (
        "graph set add autonomy.capability.contract#1 --key browser "
        "--from agents/capabilities/browser/contract.json",
        "graph set add autonomy.capability.impl#2 --key autonomy/browser "
        "--from agents/capabilities/browser/manifest.json",
    )
    proj = _project()
    proj.capability_issues = tuple(
        CapabilityChainIssue(
            kind=kind, detail="missing", field="version", subject=subject,
            looked_in="capability rows", thing="capability:browser",
            name="browser", fix=fix,
        )
        for kind, subject in (
            ("missing_capability_contract", "browser@1"),
            ("missing_capability_implementation", "autonomy/browser@1"),
        )
    )
    monkeypatch.setattr(server, "_resolve_primer_sync", lambda _primer: "# Task")

    message, _ = server._render_worker_first_message(
        tmux_name="auto-life", proj=proj, primer_url="graph://task",
    )

    assert "1 capability unavailable (browser)" in message
    assert f"```bash\n{fix[0]}\n{fix[1]}\n```" in message
    assert "`graph workspace doctor --workspace blindhash-operations`" in message


def test_worker_first_message_is_unchanged_without_startup_issues(monkeypatch):
    from tools.dashboard import server

    monkeypatch.setattr(server, "_resolve_primer_sync", lambda _primer: "# Task")

    assert server._render_worker_first_message(
        tmux_name="auto-life",
        proj=_project(),
        primer_url="graph://task",
    ) == ("# Task", True)


def test_project_start_handler_prepares_launches_registers_without_event_loop(monkeypatch, tmp_path):
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life",
        session_type="container",
        project="blindhash-operations",
        harness="claude",
    )
    proj = _project()
    calls = {"tmux": [], "prepare": []}

    monkeypatch.setattr(server, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _project_id: proj)
    monkeypatch.setattr(
        server.workspace_settings, "materialize_startup_script",
        lambda _proj, _run_dir: None,
    )
    monkeypatch.setattr(server, "render_workspace_primer", lambda _proj, **_kw: "primer")

    def fake_prepare(workspace, tmux_name, **kwargs):
        calls["prepare"].append((workspace.id, tmux_name, kwargs))
        return {str(tmp_path / "repo"): "/workspace/repo"}

    def fake_launch_session(**kwargs):
        assert kwargs["name"] == "auto-life"
        assert kwargs["metadata"]["project"] == "blindhash-operations"
        assert kwargs["mounts"] == {str(tmp_path / "repo"): "/workspace/repo"}
        assert kwargs["capabilities"] == proj.capabilities
        return "echo launched"

    def fake_subprocess_run(cmd, **kwargs):
        calls["tmux"].append((cmd, kwargs))
        return SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(server, "prepare_session_mounts", fake_prepare)
    monkeypatch.setattr(server, "launch_session", fake_launch_session)
    monkeypatch.setattr(server.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(server, "_wait_for_setup_complete", lambda **_kwargs: None)
    monkeypatch.setattr(server, "_wait_for_prompt", lambda **_kwargs: None)
    monkeypatch.setattr(server, "_render_worker_first_message", lambda **_kwargs: ("Hello", False))
    monkeypatch.setattr(server, "_inject_echo_verified", lambda **_kwargs: None)

    server._run_project_session_start(
        LifecycleJob("start", "auto-life", {"project_id": "blindhash-operations"}),
        SessionLifecycleStateWriter(),
    )

    row = dashboard_db.get_session("auto-life")
    assert row is not None
    assert row["startup_state"] is None
    assert row["state"] == "ACTIVE"
    assert row["project"] == "blindhash-operations"
    assert row["resolution_dir"].endswith("/sessions")
    assert row["last_message"] == "Starting..."
    assert row["lifecycle_detail"] is None
    assert calls["prepare"][0][2]["git_timeout"] == 120
    assert calls["prepare"][0][2]["refresh_existing_worktree"] is True
    assert calls["tmux"][0][0][:6] == [
        "tmux", "new-session", "-d", "-s", "auto-life", "-x",
    ]
    assert all("timeout" in kwargs for _cmd, kwargs in calls["tmux"])


def test_project_start_handler_failure_writes_lifecycle_detail(monkeypatch, tmp_path):
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life",
        session_type="container",
        project="blindhash-operations",
        harness="claude",
    )

    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _project_id: _project())
    monkeypatch.setattr(
        server.workspace_settings, "materialize_startup_script",
        lambda _proj, _run_dir: None,
    )
    monkeypatch.setattr(server, "prepare_session_mounts", lambda *_a, **_kw: {})
    monkeypatch.setattr(server, "render_workspace_primer", lambda _proj, **_kw: "primer")
    monkeypatch.setattr(server, "launch_session", lambda **_kw: None)
    monkeypatch.setattr(server, "_assistant_sign_in_missing", lambda harness: None)
    cleanup_calls = []
    monkeypatch.setattr(
        server,
        "_cleanup_after_lifecycle_failure",
        lambda **kwargs: cleanup_calls.append(kwargs) or [],
    )

    server._run_project_session_start(
        LifecycleJob("start", "auto-life", {"project_id": "blindhash-operations"}),
        SessionLifecycleStateWriter(),
    )

    row = dashboard_db.get_session("auto-life")
    assert row is not None
    assert row["startup_state"] == "setup_failed"
    assert row["state"] == "FAILED"
    assert "launch_session failed" in row["lifecycle_detail"]
    assert cleanup_calls and cleanup_calls[0]["tmux_name"] == "auto-life"


def test_project_start_handler_cleanup_error_preserves_failed_state(monkeypatch, tmp_path):
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life",
        session_type="container",
        project="blindhash-operations",
        harness="claude",
    )

    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _project_id: _project())
    monkeypatch.setattr(
        server.workspace_settings, "materialize_startup_script",
        lambda _proj, _run_dir: None,
    )
    monkeypatch.setattr(server, "prepare_session_mounts", lambda *_a, **_kw: {})
    monkeypatch.setattr(server, "render_workspace_primer", lambda _proj, **_kw: "primer")
    monkeypatch.setattr(server, "launch_session", lambda **_kw: None)
    monkeypatch.setattr(server, "_assistant_sign_in_missing", lambda harness: None)
    monkeypatch.setattr(
        server,
        "_cleanup_after_lifecycle_failure",
        lambda **_kwargs: ["stop_container_tmux failed"],
    )

    server._run_project_session_start(
        LifecycleJob("start", "auto-life", {"project_id": "blindhash-operations"}),
        SessionLifecycleStateWriter(),
    )

    row = dashboard_db.get_session("auto-life")
    assert row is not None
    assert row["startup_state"] == "setup_failed"
    assert row["state"] == "FAILED"
    assert "launch_session failed" in row["lifecycle_detail"]
    assert "cleanup errors" in row["lifecycle_detail"]


def test_inject_echo_verified_pastes_before_enter(monkeypatch):
    from tools.dashboard import server

    calls = []

    def fake_capture(tmux_name, *, timeout=None):
        calls.append(("capture", tmux_name, timeout))
        if any(call[0] == "paste" for call in calls):
            return "> Lifecycle hello"
        return "> "

    def fake_paste(tmux_name, message, *, timeout):
        calls.append(("paste", tmux_name, message, timeout))

    def fake_enter(tmux_name, *, timeout):
        calls.append(("enter", tmux_name, timeout))

    monkeypatch.setattr(server, "_run_tmux_capture", fake_capture)
    monkeypatch.setattr(server, "tmux_paste_checked_sync", fake_paste)
    monkeypatch.setattr(server, "tmux_enter_checked_sync", fake_enter)

    server._inject_echo_verified(
        tmux_name="auto-life",
        message="Lifecycle hello",
        harness_name="claude",
        deadline=server.time.monotonic() + 30,
    )

    assert [call[0] for call in calls] == ["capture", "paste", "capture", "enter"]


class _Screen:
    """A harness whose screen shows what was pasted only *late* seconds after
    the paste; the first *lost* pastes never arrive. Time runs only in here."""

    def __init__(self, monkeypatch, *, late=0.0, lost=0, shows=lambda m: m, noise=lambda now: ""):
        from tools.dashboard import server
        self.now, self.pastes, self.enters, self.looks = 0.0, [], [], 0
        self.late, self.lost, self.shows, self.noise = late, lost, shows, noise
        monkeypatch.setattr(server, "time", SimpleNamespace(
            monotonic=lambda: self.now, sleep=lambda s: setattr(self, "now", self.now + s), time=lambda: self.now))
        monkeypatch.setattr(server, "_run_tmux_capture", self.look)
        monkeypatch.setattr(server, "tmux_paste_checked_sync", lambda _n, m, *, timeout: self.pastes.append((self.now, m)))
        monkeypatch.setattr(server, "tmux_enter_checked_sync", lambda _n, *, timeout: self.enters.append(self.now))
        self.start = lambda message, harness="claude", deadline=30: server._inject_echo_verified(
            tmux_name="auto-life", message=message, harness_name=harness, deadline=deadline)

    def look(self, _name, *, timeout=None):
        self.looks += 1
        there = [self.shows(m) for at, m in self.pastes[self.lost:] if self.now >= at + self.late]
        return "> " + " ".join(there) + self.noise(self.now)


LONG = "\n".join(f"Line {i} of a first message for a session." for i in range(30))


@pytest.mark.parametrize("message, shows", [("Lifecycle hello", lambda m: m), (LONG, lambda _m: "[Pasted text #1 +29 lines]")])
@pytest.mark.parametrize("late", [0.0, 3.0, 9.0])
def test_a_message_that_shows_late_is_pasted_once(monkeypatch, message, shows, late):
    screen = _Screen(monkeypatch, late=late, shows=shows)
    screen.start(message)
    assert len(screen.pastes) == 1 and len(screen.enters) == 1
    assert late <= screen.enters[0] <= late + 0.41
    if not late:
        assert screen.enters == [0.2] and screen.looks == 2, "the usual start is as fast as it was"


def test_a_paste_that_was_lost_is_repeated_and_looked_for_right_before(monkeypatch):
    screen = _Screen(monkeypatch, lost=1)
    screen.start(LONG)
    assert [round(at) for at, _ in screen.pastes] == [0, 10] and len(screen.enters) == 1


def test_a_screen_that_changes_by_itself_is_not_taken_for_the_message(monkeypatch):
    screen = _Screen(monkeypatch, lost=1, noise=lambda now: " a hint" if now > 2 else "")
    screen.start(LONG)
    assert len(screen.pastes) == 2 and screen.enters[0] > 10
    resumed = _Screen(monkeypatch, late=3, shows=lambda _m: "[Pasted text #2 +29 lines]", noise=lambda _now: " [Pasted text #1 +29 lines]")
    resumed.start(LONG)
    assert len(resumed.pastes) == 1 and 3 <= resumed.enters[0] < 3.5, "an earlier one on the screen is not this one"
    other = _Screen(monkeypatch, late=3, shows=lambda _m: "(30 lines)")
    other.start(LONG, harness="grok")
    assert len(other.pastes) == 1 and 3 <= other.enters[0] < 3.5, "of another harness a change counts, as before"


def test_a_message_that_never_shows_ends_at_the_deadline(monkeypatch):
    screen = _Screen(monkeypatch, late=1e9)
    with pytest.raises(TimeoutError, match="injecting timed out"):
        screen.start(LONG)
    assert len(screen.pastes) == 3 and not screen.enters and 30 <= screen.now < 30.5


def test_inject_echo_verified_codex_submits_once_without_visible_echo(monkeypatch):
    """Codex can hold a paste without exposing its bytes to capture-pane.

    A successful tmux paste must still be submitted exactly once; retrying
    duplicates hidden input and eventually kills a healthy session.
    """
    from tools.dashboard import server

    calls = []
    monkeypatch.setattr(server.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        server,
        "_run_tmux_capture",
        lambda tmux_name, *, timeout=None: "> ",
    )
    monkeypatch.setattr(
        server,
        "tmux_paste_checked_sync",
        lambda tmux_name, message, *, timeout: calls.append(("paste", message)),
    )
    monkeypatch.setattr(
        server,
        "tmux_enter_checked_sync",
        lambda tmux_name, *, timeout: calls.append(("enter", tmux_name)),
    )

    server._inject_echo_verified(
        tmux_name="auto-codex",
        message="A long orientation message\nwith multiple lines",
        harness_name="codex",
        deadline=server.time.monotonic() + 30,
    )

    assert calls == [
        ("paste", "A long orientation message\nwith multiple lines"),
        ("enter", "auto-codex"),
    ]


def test_inject_echo_verified_codex_has_no_fixed_settle_delay(monkeypatch):
    """Composer readiness is a screen-state fact, not a timing guess."""
    from tools.dashboard import server

    sleeps = []
    monkeypatch.setattr(server.time, "sleep", sleeps.append)
    monkeypatch.setattr(server, "_run_tmux_capture", lambda *_a, **_kw: "> ")
    monkeypatch.setattr(server, "tmux_paste_checked_sync", lambda *_a, **_kw: None)
    monkeypatch.setattr(server, "tmux_enter_checked_sync", lambda *_a, **_kw: None)

    server._inject_echo_verified(
        tmux_name="auto-codex",
        message="Hello",
        harness_name="codex",
        deadline=server.time.monotonic() + 30,
    )

    assert 1.5 not in sleeps


def test_wait_for_prompt_waits_for_poller_signal(monkeypatch, tmp_path):
    """_wait_for_prompt is a signal-waiter: the pane-poller is the single
    pane reader/keystroke sender; the worker step waits on the durable
    harness_state.composer_ready flag it persists."""
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life",
        session_type="container",
        project="blindhash-operations",
        harness="claude",
    )

    sleeps = []

    def _sleep_then_signal(seconds):
        sleeps.append(seconds)
        # Simulate the pane-poller confirming the composer on the second
        # worker poll.
        if len(sleeps) == 2:
            dashboard_db.update_tail_state(
                "auto-life", harness_state='{"composer_ready": true}',
            )

    monkeypatch.setattr(server.time, "sleep", _sleep_then_signal)

    server._wait_for_prompt(
        tmux_name="auto-life",
        deadline=server.time.monotonic() + 30,
    )

    assert len(sleeps) >= 2  # waited, did not return before the signal


def test_wait_for_prompt_times_out_without_signal(monkeypatch, tmp_path):
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life",
        session_type="container",
        project="blindhash-operations",
        harness="claude",
    )

    with pytest.raises(TimeoutError):
        server._wait_for_prompt(
            tmux_name="auto-life",
            deadline=server.time.monotonic(),  # already expired
        )


def test_an_assistant_that_ends_at_once_is_said_at_once(monkeypatch, tmp_path):
    from tools.dashboard import launch_failures, server

    _init_db(tmp_path)
    dashboard_db.insert_session(tmux_name="auto-life", session_type="container", project="desk", harness="grok")
    monkeypatch.setattr(server, "_CONTAINER_LOOK_S", 0)
    monkeypatch.setattr(server.time, "sleep", lambda s: None)

    def wait(answers, **kw):
        looks = iter(answers)
        monkeypatch.setattr(server, "_container_exists", lambda name: next(looks))
        server._wait_for_prompt(tmux_name="auto-life", deadline=server.time.monotonic() + 5, in_container=True, **kw)
    with pytest.raises(launch_failures.LaunchFailure, match="stopped right after its start"):
        wait([True, False, None, False, True, False, False])
    # Nobody looks where there is no container here, and one look is no proof.
    monkeypatch.setattr(server, "_container_exists", lambda name: pytest.fail("looked"))
    with pytest.raises(TimeoutError):
        server._wait_for_prompt(tmux_name="auto-life", deadline=server.time.monotonic() + 0.05)


def test_resume_start_handler_host_kind_runs_to_running(monkeypatch, tmp_path):
    """Host resume through the worker: the host terminal is relaunched as a
    node session container through the launcher's host-terminal profile,
    resuming its own transcript from its run dir; tmux gets no -c and no
    login shell; the container is verified; the resume message is injected
    and the row lands running."""
    from agents import primer_renderer
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="host-life",
        session_type="host",
        project="host",
        harness="claude",
    )
    run_dir = tmp_path / "agent-runs" / "host-life-20260926-000000"
    calls = {"tmux": [], "inject": [], "launch": [], "verify": []}

    def fake_subprocess_run(cmd, **kwargs):
        if cmd[:2] == ["tmux", "load-buffer"]:
            calls["staged_command"] = kwargs["input"].decode()
        calls["tmux"].append((cmd, kwargs))
        return SimpleNamespace(returncode=0, stderr=b"")

    def fake_launch_session(**kwargs):
        calls["launch"].append(kwargs)
        return "docker run host-terminal"

    monkeypatch.setattr(primer_renderer, "render_host_terminal_primer", lambda: "host primer")
    # A host terminal prepares no worktree, so no worktree record can refuse it.
    monkeypatch.setattr(server, "prepare_session_mounts",
                        lambda *a, **k: pytest.fail("a host terminal reached the worktrees"))
    monkeypatch.setattr(server, "launch_session", fake_launch_session)
    monkeypatch.setattr(server.subprocess, "run", fake_subprocess_run)
    monkeypatch.setattr(
        server, "_verify_container_started",
        lambda **kwargs: calls["verify"].append(kwargs),
    )
    monkeypatch.setattr(server, "_wait_for_prompt", lambda **_kwargs: None)
    monkeypatch.setattr(
        server, "_render_resume_message", lambda **_kwargs: "resumed orientation",
    )
    monkeypatch.setattr(
        server, "_inject_echo_verified",
        lambda **kwargs: calls["inject"].append(kwargs),
    )

    server._run_session_resume_start(
        LifecycleJob("start", "host-life", {
            "resume": True,
            "kind": "host",
            "by_operator": True,
            "output_dir": str(run_dir),
            "jsonl_path": str(run_dir / "sessions" / "-workspace-repo" / "abc.jsonl"),
            "resume_uuid": "abc",
            "harness": "claude",
            "revived": True,
        }),
        SessionLifecycleStateWriter(),
    )

    row = dashboard_db.get_session("host-life")
    assert row["startup_state"] is None
    assert row["state"] == "ACTIVE"
    launch = calls["launch"][0]
    assert launch["host_terminal"] is True
    assert launch["resume_uuid"] == "abc"
    assert launch["output_dir"] == str(run_dir)
    assert launch["metadata"] == {
        "tmux_session": "host-life", "org": "personal", "type": "host",
    }
    assert (run_dir / ".claude_md").read_text() == "host primer"
    assert str(launch["global_claude_md"]) == str(run_dir / ".claude_md")
    spawn_cmd = calls["tmux"][0][0]
    assert spawn_cmd == [
        "tmux", "new-session", "-d", "-s", "host-life", "-x", "120", "-y", "40",
        spawn_cmd[9],
        # Keep the pane if docker run dies at once, so its error is captured.
        ";", "set-option", "-t", "=host-life:", "remain-on-exit", "on",
    ]
    assert calls["staged_command"] == server._record_exit("docker run host-terminal", run_dir)
    assert any(cmd[:2] == ["tmux", "delete-buffer"] for cmd, _ in calls["tmux"])
    # Released once the container is verified: a harness exit ends the session.
    assert any(
        cmd[-4:] == ["-t", "=host-life:", "remain-on-exit", "off"] for cmd, _ in calls["tmux"]
    )
    assert calls["verify"], "a host terminal is a container and is verified"
    assert calls["inject"] and calls["inject"][0]["message"] == "resumed orientation"


def test_simple_start_handler_host_kind_launches_a_node_container(monkeypatch, tmp_path):
    """A fresh host terminal: launch_session(host_terminal=True) into a new
    run dir, registered as a host row whose transcript dir is that run dir's
    sessions/ — the same place every container session writes."""
    from agents import primer_renderer
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="host-new", session_type="host", project="host", harness="claude",
    )
    calls = {"launch": [], "register": [], "verify": [], "inject": []}

    def fake_launch_session(**kwargs):
        calls["launch"].append(kwargs)
        return "docker run host-terminal"

    async def fake_register(**kwargs):
        calls["register"].append(kwargs)

    monkeypatch.setattr(server, "DATA_ROOT", tmp_path)
    monkeypatch.setenv("DASHBOARD_AGENT_RUNS_DIR", str(tmp_path / "agent-runs"))
    monkeypatch.setattr(primer_renderer, "render_host_terminal_primer", lambda: "host primer")
    monkeypatch.setattr(server, "launch_session", fake_launch_session)
    monkeypatch.setattr(
        server.subprocess, "run",
        lambda cmd, **kw: SimpleNamespace(returncode=0, stderr=b""),
    )
    monkeypatch.setattr(
        server, "_verify_container_started",
        lambda **kwargs: calls["verify"].append(kwargs),
    )
    monkeypatch.setattr(server.session_monitor, "register", fake_register)
    monkeypatch.setattr(server, "_wait_for_prompt", lambda **_kwargs: None)
    monkeypatch.setattr(
        server, "_inject_echo_verified",
        lambda **kwargs: calls["inject"].append(kwargs),
    )

    import asyncio
    import threading

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        server._run_simple_session_start(
            LifecycleJob("start", "host-new", {
                "kind": "host",
                "by_operator": True,
                "harness": "claude",
                "model": "claude-opus-5-5",
                "claude_alias": "work",
                "register_project": "host",
                "first_message": "welcome",
                "event_loop": loop,
            }),
            SessionLifecycleStateWriter(),
        )
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5)
        loop.close()

    launch = calls["launch"][0]
    assert launch["host_terminal"] is True
    assert launch["claude_alias"] == "work"
    assert launch["model"] == "claude-opus-5-5"
    run_dir = Path(launch["output_dir"])
    assert run_dir.parent == tmp_path / "agent-runs"
    assert run_dir.name.startswith("host-new-")
    register = calls["register"][0]
    assert register["session_type"] == "host"
    assert register["project"] == "host"
    assert register["jsonl_path"] == run_dir / "sessions"
    assert calls["verify"]
    assert calls["inject"][0]["message"] == "welcome"


def test_resume_start_handler_failure_preserves_worktrees(monkeypatch, tmp_path):
    """A failed RESUME must never delete the session's worktrees — they
    carry the session's whole uncommitted/unmerged history."""
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life",
        session_type="container",
        project="blindhash-operations",
        harness="claude",
    )
    proj = _project()
    wt_cleanups = []

    monkeypatch.setattr(server, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _pid: proj)
    monkeypatch.setattr(
        server.workspace_settings, "materialize_startup_script",
        lambda _proj, _run_dir: None,
    )
    monkeypatch.setattr(server, "render_workspace_primer", lambda _proj, **_kw: "primer")
    monkeypatch.setattr(
        server, "prepare_session_mounts", lambda *_a, **_kw: {},
    )
    monkeypatch.setattr(server, "launch_session", lambda **_kw: "echo launched")
    monkeypatch.setattr(
        server, "cleanup_session_worktrees",
        lambda *_a, **_kw: wt_cleanups.append(True),
    )

    def failing_tmux(cmd, **kwargs):
        return SimpleNamespace(returncode=1, stderr=b"tmux exploded")

    monkeypatch.setattr(server.subprocess, "run", failing_tmux)

    server._run_session_resume_start(
        LifecycleJob("start", "auto-life", {
            "resume": True,
            "kind": "project",
            "project_id": "blindhash-operations",
            "output_dir": str(tmp_path / "run"),
            "jsonl_path": str(tmp_path / "x.jsonl"),
            "resume_uuid": "abc",
            "harness": "claude",
            "revived": True,
        }),
        SessionLifecycleStateWriter(),
    )

    row = dashboard_db.get_session("auto-life")
    assert row["state"] == "FAILED"
    assert "tmux creation failed" in row["lifecycle_detail"]
    assert wt_cleanups == []  # worktrees untouched


@pytest.mark.parametrize("kind", ["project", "container"])
@pytest.mark.parametrize("kept", [{}, {"account_id": "a1"}])
def test_a_resume_starts_with_the_account_that_is_kept(monkeypatch, tmp_path, kind, kept):
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(tmux_name="auto-life", session_type="container",
                                project="blindhash-operations", harness="claude")
    dashboard_db.set_account_selection("auto-life", {"harness": "claude", "account_id": "first", "method": "explicit"})
    seen = []
    chosen = {"harness": "claude", "account_id": kept.get("account_id") or "a2", "method": "headroom", "source": "personal"}
    monkeypatch.setattr(server, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _pid: _project())
    monkeypatch.setattr(server.workspace_settings, "materialize_startup_script", lambda *_a: None)
    monkeypatch.setattr(server, "render_workspace_primer", lambda _proj, **_kw: "primer")
    monkeypatch.setattr(server, "prepare_session_mounts", lambda *_a, **_kw: {})
    monkeypatch.setattr(server.refused_signin, "kept", lambda row: kept if row["tmux_name"] == "auto-life" else None)
    monkeypatch.setattr(server, "launch_session", lambda **kw: seen.append(kw) or kw["selection_out"].update(chosen) or "echo launched")
    monkeypatch.setattr(server.subprocess, "run", lambda cmd, **_kw: SimpleNamespace(returncode=1, stderr=b"stop here"))
    server._run_session_resume_start(
        LifecycleJob("start", "auto-life", {
            "resume": True, "kind": kind, "project_id": "blindhash-operations", "org": "autonomy",
            "register_project": "autonomy", "output_dir": str(tmp_path / "run"),
            "jsonl_path": str(tmp_path / "x.jsonl"), "resume_uuid": "abc", "harness": "claude", "revived": True}),
        SessionLifecycleStateWriter())
    assert [kw.get("account_id") for kw in seen] == [kept.get("account_id")]
    # A session it starts from here on gets the account it has now, not the one of its first start.
    row = dashboard_db.get_session("auto-life")
    assert json.loads(row["account_selection"]) == chosen
    assert server._pinned_vault_account(row, "claude") == (chosen["account_id"], None)


def test_stop_handler_reaches_dead_despite_step_errors(monkeypatch, tmp_path):
    """STOP runs stopping -> cleaning -> dead with bounded, idempotent
    steps; a failing step degrades to a warning and the session still
    reaches dead — a half-stopped session must not stay running."""
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life",
        session_type="container",
        project="blindhash-operations",
        harness="claude",
    )

    def exploding_kill(cmd, **kwargs):
        raise RuntimeError("docker unreachable")

    monkeypatch.setattr(server.subprocess, "run", exploding_kill)
    monkeypatch.setattr(server.auth_db, "revoke_token", lambda _name: None)

    server._run_session_stop(
        LifecycleJob("stop", "auto-life", {}),
        SessionLifecycleStateWriter(),
    )

    row = dashboard_db.get_session("auto-life")
    assert row["state"] == "ENDED"
    assert row["startup_state"] is None


def test_stop_handler_runs_vault_release_teardown(monkeypatch, tmp_path):
    """STOP's cleaning phase calls vault_release_sweeper.on_session_end for
    the stopping session — timely reclaim is the launcher's job; the 30s
    periodic sweep is only the crash backstop (auto-pw9bs.5). Running it as
    a stop step also orders it before a restart's re-provision."""
    from tools.dashboard import server, vault_release_sweeper

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life",
        session_type="container",
        project="autonomy",
        harness="claude",
    )

    monkeypatch.setattr(server.subprocess, "run", lambda cmd, **kw: None)
    monkeypatch.setattr(server.auth_db, "revoke_token", lambda _name: None)
    torn_down = []
    monkeypatch.setattr(
        vault_release_sweeper, "on_session_end",
        lambda session, **kw: torn_down.append(session) or {},
    )

    server._run_session_stop(
        LifecycleJob("stop", "auto-life", {}),
        SessionLifecycleStateWriter(),
    )

    assert torn_down == ["auto-life"]
    assert dashboard_db.get_session("auto-life")["state"] == "ENDED"


def test_restart_handler_waits_after_ended_before_relaunch(monkeypatch, tmp_path):
    """Restart must expose ENDED, settle, then start the same session."""
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life",
        session_type="container",
        project="autonomy",
        harness="claude",
    )
    observed = []

    def fake_stop(job, writer):
        writer.set_state(job.tmux_name, "stopping")
        writer.set_state(job.tmux_name, "dead")
        observed.append(("stopped", dashboard_db.get_session(job.tmux_name)["state"]))

    def fake_sleep(seconds):
        observed.append(("settled", seconds, dashboard_db.get_session("auto-life")["state"]))

    def fake_start(job, _writer):
        observed.append(("started", dashboard_db.get_session(job.tmux_name)["state"]))

    monkeypatch.setattr(server, "_run_session_stop", fake_stop)
    monkeypatch.setattr(server, "_run_session_start", fake_start)
    monkeypatch.setattr(server.time, "sleep", fake_sleep)

    server._run_session_restart(
        LifecycleJob(
            "restart",
            "auto-life",
            {
                "settle_seconds": 5.0,
                "session_type": "container",
                "register_project": "autonomy",
                "harness": "claude",
            },
        ),
        SessionLifecycleStateWriter(),
    )

    assert observed == [
        ("stopped", "ENDED"),
        ("settled", 5.0, "ENDED"),
        ("started", "ENDED"),
    ]


def test_verify_container_started_fails_fast_with_pane_tail(monkeypatch):
    """docker run producing NO container must fail the launch within the
    verification window — not sit in phantom setup for the full 600s
    budget (auto-0709-092918: an OCI mount error printed in the pane in
    2s; the launch waited 600s, three times)."""
    from tools.dashboard import server

    monkeypatch.setattr(server, "_container_exists", lambda _n: False)
    monkeypatch.setattr(server, "_launch_client_alive", lambda _n: None)
    monkeypatch.setattr(
        server, "_run_tmux_capture",
        lambda _n, **_kw: "docker: OCI runtime create failed: ro mkdir\n",
    )
    monkeypatch.setattr(server.time, "sleep", lambda _s: None)

    with pytest.raises(RuntimeError) as exc:
        server._verify_container_started(
            tmux_name="auto-life",
            deadline=server.time.monotonic() + 0.2,  # a couple of probes
        )
    assert "no container" in str(exc.value)
    assert "OCI runtime create failed" in str(exc.value)


def test_verify_container_probe_failure_is_not_a_verdict(monkeypatch):
    """A failing docker probe (fork pressure) must not claim 'no
    container' — same fail-safe contract as the tmux liveness probe."""
    from tools.dashboard import server

    monkeypatch.setattr(server, "_container_exists", lambda _n: None)
    monkeypatch.setattr(server, "_run_tmux_capture", lambda _n, **_kw: "")
    monkeypatch.setattr(server.time, "sleep", lambda _s: None)

    with pytest.raises(RuntimeError) as exc:
        server._verify_container_started(
            tmux_name="auto-life",
            deadline=server.time.monotonic(),
        )
    assert "could not be verified" in str(exc.value)


class _LaunchClock:
    """monotonic() that advances only when the check sleeps."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def _stub_launch_wait(monkeypatch, server, *, container_at, client_alive):
    clock = _LaunchClock()
    monkeypatch.setattr(server.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(server.time, "sleep", clock.sleep)
    start = clock.now
    monkeypatch.setattr(
        server, "_container_exists",
        lambda _n: container_at is not None and clock.now - start >= container_at,
    )
    monkeypatch.setattr(server, "_launch_client_alive", lambda _n: client_alive(clock.now - start))
    monkeypatch.setattr(
        server, "_run_tmux_capture",
        lambda _n, **_kw: "docker: Error response from daemon: invalid mount config\n",
    )
    return clock, start


def test_verify_container_accepts_a_slow_create_while_docker_run_lives(monkeypatch):
    """auto-tszqp: under dind/vfs two concurrent creates took ~27 s. A
    container that appears after 25 s while its docker run client is
    still working is a successful launch, not a 20 s timeout."""
    from tools.dashboard import server

    clock, start = _stub_launch_wait(
        monkeypatch, server, container_at=25.0, client_alive=lambda _t: True,
    )
    server._verify_container_started(
        tmux_name="auto-life", deadline=start + server._LIFECYCLE_LAUNCHING_TIMEOUT_S,
    )
    assert 25.0 <= clock.now - start < 27.0


def test_verify_container_fails_within_2s_when_docker_run_exits(monkeypatch):
    from tools.dashboard import server

    clock, start = _stub_launch_wait(
        monkeypatch, server, container_at=None, client_alive=lambda t: t < 1.0,
    )
    with pytest.raises(RuntimeError) as exc:
        server._verify_container_started(
            tmux_name="auto-life", deadline=start + server._LIFECYCLE_LAUNCHING_TIMEOUT_S,
        )
    assert clock.now - start <= 2.0
    assert "exited and no container remains" in str(exc.value)
    assert "invalid mount config" in str(exc.value)


def test_verify_container_fails_at_the_step_deadline_while_docker_run_lives(monkeypatch):
    from tools.dashboard import server

    clock, start = _stub_launch_wait(
        monkeypatch, server, container_at=None, client_alive=lambda _t: True,
    )
    deadline = start + server._LIFECYCLE_LAUNCHING_TIMEOUT_S
    with pytest.raises(RuntimeError) as exc:
        server._verify_container_started(tmux_name="auto-life", deadline=deadline)
    assert deadline <= clock.now < deadline + 2.0
    assert "before the launch deadline" in str(exc.value)


def test_launch_client_alive_reads_pane_dead_and_a_missing_session(monkeypatch):
    """#{pane_dead} is the signal (pane_current_command names the wrapper
    shell). A missing session makes display-message print nothing with
    rc 0, so has-session settles it; any other tmux failure is unknown."""
    from tools.dashboard import server

    replies = {}

    def fake_run(argv, **_kw):
        verb = "display-message" if "display-message" in argv else "has-session"
        rc, out, err = replies[verb]
        return subprocess.CompletedProcess(argv, rc, out, err)

    monkeypatch.setattr(server.subprocess, "run", fake_run)
    replies["display-message"] = (0, "0\n", "")
    assert server._launch_client_alive("auto-life") is True
    replies["display-message"] = (0, "1\n", "")
    assert server._launch_client_alive("auto-life") is False
    replies["display-message"] = (0, "\n", "")
    replies["has-session"] = (1, "", "can't find session: auto-life\n")
    assert server._launch_client_alive("auto-life") is False
    replies["has-session"] = (1, "", "error connecting to /tmp/tmux-1000/default\n")
    assert server._launch_client_alive("auto-life") is None


def test_wait_for_setup_fails_when_container_dies_mid_setup(monkeypatch, tmp_path):
    """A container that dies during setup can never write .setup-exit —
    two consecutive authoritative 'gone' probes fail the step immediately
    instead of waiting out the 600s budget."""
    from tools.dashboard import server

    monkeypatch.setattr(server, "_container_exists", lambda _n: False)
    monkeypatch.setattr(
        server, "_run_tmux_capture", lambda _n, **_kw: "container exited\n",
    )
    monkeypatch.setattr(server.time, "sleep", lambda _s: None)

    with pytest.raises(RuntimeError) as exc:
        server._wait_for_setup_complete(
            tmux_name="auto-life",
            run_dir=tmp_path,
            startup_script=tmp_path / "startup.sh",
            deadline=server.time.monotonic() + 60,
        )
    assert "died during setup" in str(exc.value)


def test_first_message_does_not_wait_for_setup(monkeypatch, tmp_path, caplog):
    """The first message goes in while /startup.sh is still running; the
    setup outcome is reported afterwards. Widgets NG's setup held the
    first message ~70 s after the composer was ready."""
    import logging
    import threading
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life",
        session_type="container",
        project="blindhash-operations",
        harness="claude",
    )
    script = tmp_path / "startup.sh"
    script.write_text("#!/bin/sh\n")
    monkeypatch.setattr(server, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _project_id: _project())
    monkeypatch.setattr(
        server.workspace_settings, "materialize_startup_script",
        lambda _proj, _run_dir: script,
    )
    monkeypatch.setattr(server, "render_workspace_primer", lambda _proj, **_kw: "primer")
    monkeypatch.setattr(server, "prepare_session_mounts", lambda *_a, **_kw: {})
    monkeypatch.setattr(server, "launch_session", lambda **_kw: "echo launched")
    monkeypatch.setattr(
        server.subprocess, "run",
        lambda cmd, **kw: SimpleNamespace(returncode=0, stderr=b""),
    )
    setup_may_finish = threading.Event()
    setup_finished = threading.Event()

    def setup_still_running(**_kwargs):
        try:
            assert setup_may_finish.wait(10)
            raise RuntimeError("setup exited 1: poetry install failed")
        finally:
            setup_finished.set()

    injected = []
    monkeypatch.setattr(server, "_wait_for_setup_complete", setup_still_running)
    monkeypatch.setattr(server, "_wait_for_prompt", lambda **_kwargs: None)
    monkeypatch.setattr(server, "_render_worker_first_message", lambda **_kwargs: ("Hello", False))
    monkeypatch.setattr(server, "_inject_echo_verified", lambda **kw: injected.append(kw["message"]))

    server._run_project_session_start(
        LifecycleJob("start", "auto-life", {"project_id": "blindhash-operations"}),
        SessionLifecycleStateWriter(),
    )

    assert injected == ["Hello"]
    assert dashboard_db.get_session("auto-life")["state"] == "ACTIVE"
    with caplog.at_level(logging.WARNING, logger=server.logger.name):
        setup_may_finish.set()
        assert setup_finished.wait(10)
        for thread in threading.enumerate():
            if thread.name == "setup-watch-auto-life":
                thread.join(10)
    assert "setup failed tmux=auto-life: setup exited 1" in caplog.text
    # The card shows it on the live row: still ACTIVE (the container runs),
    # startup_state setup_failed, the reason in lifecycle_detail.
    row = dashboard_db.get_session("auto-life")
    assert row["state"] == "ACTIVE"
    assert row["startup_state"] == "setup_failed"
    detail = json.loads(row["lifecycle_detail"])
    assert detail["failed_phase"] == "setup"
    assert "poetry install failed" in detail["reason"]


def test_retry_of_live_setup_failed_session_relaunches_cleanly(monkeypatch, tmp_path, caplog):
    """Retry from ACTIVE + startup_state setup_failed ends the row first, so
    the relaunch enters LAUNCHING (ACTIVE never becomes LAUNCHING) and every
    launch-phase write lands."""
    import logging
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life",
        session_type="container",
        project="blindhash-operations",
        harness="claude",
    )
    seen = []
    writer = SessionLifecycleStateWriter(on_transition=lambda t: seen.append(t.state))
    writer.set_state("auto-life", "running")
    assert writer.record_setup_failure("auto-life", reason="setup exited 1")
    seen.clear()

    monkeypatch.setattr(server, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(server, "_teardown_stop_container_and_tmux", lambda _n: None)
    monkeypatch.setattr(server, "_teardown_remove_watches", lambda _n: None)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _project_id: _project())
    monkeypatch.setattr(
        server.workspace_settings, "materialize_startup_script",
        lambda _proj, _run_dir: None,
    )
    monkeypatch.setattr(server, "render_workspace_primer", lambda _proj, **_kw: "primer")
    monkeypatch.setattr(server, "prepare_session_mounts", lambda *_a, **_kw: {})
    monkeypatch.setattr(server, "launch_session", lambda **_kw: "echo launched")
    monkeypatch.setattr(
        server.subprocess, "run",
        lambda cmd, **kw: SimpleNamespace(returncode=0, stderr=b""),
    )
    monkeypatch.setattr(server, "_wait_for_prompt", lambda **_kwargs: None)
    monkeypatch.setattr(server, "_render_worker_first_message", lambda **_kwargs: ("Hello", False))
    monkeypatch.setattr(server, "_inject_echo_verified", lambda **_kwargs: None)

    with caplog.at_level(logging.WARNING):
        server._run_session_retry(
            LifecycleJob("retry", "auto-life", {"project_id": "blindhash-operations", "attempt": 2}),
            writer,
        )

    assert "ILLEGAL transition refused" not in caplog.text
    assert seen[0] == "ENDED" and "LAUNCHING" in seen and seen[-1] == "ACTIVE"
    row = dashboard_db.get_session("auto-life")
    assert row["state"] == "ACTIVE"
    assert row["startup_state"] is None


def _start_until_waiting_ready_timeout(monkeypatch, tmp_path, server, capture):
    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life",
        session_type="container",
        project="blindhash-operations",
        harness="claude",
    )
    monkeypatch.setenv("DASHBOARD_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(server, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _project_id: _project())
    monkeypatch.setattr(
        server.workspace_settings, "materialize_startup_script",
        lambda _proj, _run_dir: None,
    )
    monkeypatch.setattr(server, "render_workspace_primer", lambda _proj, **_kw: "primer")
    monkeypatch.setattr(server, "prepare_session_mounts", lambda *_a, **_kw: {})
    monkeypatch.setattr(server, "launch_session", lambda **_kw: "echo launched")
    monkeypatch.setattr(
        server.subprocess, "run",
        lambda cmd, **kw: SimpleNamespace(returncode=0, stderr=b""),
    )
    monkeypatch.setattr(server, "_wait_for_setup_complete", lambda **_kwargs: None)

    def hung(**_kwargs):
        raise TimeoutError("waiting_ready timed out after 60.0s")

    monkeypatch.setattr(server, "_wait_for_prompt", hung)
    monkeypatch.setattr(server, "_run_tmux_capture", capture)
    saved_at_cleanup = []
    monkeypatch.setattr(
        server,
        "_cleanup_after_lifecycle_failure",
        lambda **kwargs: saved_at_cleanup.append(
            sorted((tmp_path / "logs" / "startup-failures").glob("auto-life-*.txt"))
        ) or [],
    )
    server._run_project_session_start(
        LifecycleJob("start", "auto-life", {"project_id": "blindhash-operations"}),
        SessionLifecycleStateWriter(),
    )
    return saved_at_cleanup


def test_waiting_ready_timeout_saves_pane_before_cleanup_kills_it(monkeypatch, tmp_path):
    from tools.dashboard import server

    saved_at_cleanup = _start_until_waiting_ready_timeout(
        monkeypatch, tmp_path, server,
        lambda tmux_name, **_kw: "Welcome to Claude Code\nDo you trust the files in this folder?\n",
    )

    assert len(saved_at_cleanup) == 1 and len(saved_at_cleanup[0]) == 1
    text = saved_at_cleanup[0][0].read_text()
    assert "tmux: auto-life" in text
    assert "reason: waiting_ready timed out after 60.0s" in text
    assert "Do you trust the files in this folder?" in text
    assert dashboard_db.get_session("auto-life")["state"] == "FAILED"


def test_capture_failure_does_not_stop_cleanup(monkeypatch, tmp_path):
    from tools.dashboard import server

    def gone(tmux_name, **_kw):
        raise RuntimeError("can't find session: auto-life")

    saved_at_cleanup = _start_until_waiting_ready_timeout(monkeypatch, tmp_path, server, gone)

    assert saved_at_cleanup == [[]]
    assert dashboard_db.get_session("auto-life")["state"] == "FAILED"



def test_terminals_poll_never_kills_a_launching_session(monkeypatch, tmp_path):
    """/terminal polls /api/terminals. A LAUNCHING row has no tmux session
    until its launch creates one; the poll must not mark it dead (it did, at
    +170 ms, for a host terminal on a fresh published install, 2026-09-26),
    while an ACTIVE row whose tmux is gone is still marked dead."""
    import asyncio
    import json

    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="host-launching", session_type="host", project="host",
        harness="claude", state="LAUNCHING",
    )
    dashboard_db.insert_session(
        tmux_name="auto-gone", session_type="container", project="p", harness="claude",
    )
    monkeypatch.setattr(server, "_list_dashboard_tmux", lambda: [])
    killed = []
    monkeypatch.setattr(server.dashboard_db, "mark_dead", lambda name: killed.append(name))

    resp = asyncio.run(server.api_terminals(SimpleNamespace(query_params={}, state=SimpleNamespace())))

    assert json.loads(resp.body) == [] or isinstance(json.loads(resp.body), list)
    assert "host-launching" not in killed
    assert "auto-gone" in killed


def test_codex_project_start_passes_the_first_message_at_launch_and_never_pastes(monkeypatch, tmp_path):
    """Codex 0.157 draws a provisional input line before its daemon is
    installed; the pasted startup message was discarded (auto-1003-141631).
    A Codex launch carries the message as its launch prompt: no wait for the
    input box, no paste."""
    from tools.dashboard import server

    _init_db(tmp_path)
    dashboard_db.insert_session(
        tmux_name="auto-life", session_type="container",
        project="blindhash-operations", harness="codex",
    )
    proj = SimpleNamespace(**{**vars(_project()), "harness": "codex"})
    launched = {}

    monkeypatch.setattr(server, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _project_id: proj)
    monkeypatch.setattr(
        server.workspace_settings, "materialize_startup_script",
        lambda _proj, _run_dir: None,
    )
    monkeypatch.setattr(server, "render_workspace_primer", lambda _proj, **_kw: "primer")
    monkeypatch.setattr(
        server, "prepare_session_mounts",
        lambda workspace, tmux_name, **kw: {str(tmp_path / "repo"): "/workspace/repo"},
    )

    def fake_launch_session(**kwargs):
        launched.update(kwargs)
        return "echo launched"

    def must_not_run(**_kwargs):
        raise AssertionError("a Codex launch must not wait for the screen or paste")

    monkeypatch.setattr(server, "launch_session", fake_launch_session)
    monkeypatch.setattr(
        server.subprocess, "run",
        lambda cmd, **kw: SimpleNamespace(returncode=0, stderr=b""),
    )
    monkeypatch.setattr(server, "_wait_for_setup_complete", lambda **_kwargs: None)
    monkeypatch.setattr(server, "_render_worker_first_message", lambda **_kwargs: ("Hello", False))
    monkeypatch.setattr(server, "_wait_for_prompt", must_not_run)
    monkeypatch.setattr(server, "_inject_echo_verified", must_not_run)

    server._run_project_session_start(
        LifecycleJob("start", "auto-life", {"project_id": "blindhash-operations"}),
        SessionLifecycleStateWriter(),
    )

    assert launched["initial_message"] == "Hello"
    row = dashboard_db.get_session("auto-life")
    assert row["state"] == "ACTIVE"
    assert row["lifecycle_detail"] is None


def test_pane_command_records_the_sessions_exit_code_in_its_run_dir(tmp_path):
    """The container runs --rm and the pane closes with it: the exit code
    and time are the only record of how a session that ended on its own
    ended."""
    from tools.dashboard import server

    cmd = server._record_exit("sh -c 'exit 3'", tmp_path)
    assert subprocess.run(["sh", "-c", cmd]).returncode == 3
    code, at = (tmp_path / ".exit").read_text().split()
    assert code == "3" and at.endswith("Z")


@pytest.mark.parametrize("left", ["a link", "a link to nothing", "a pipe"])
def test_and_in_no_other_file_whatever_the_session_left_there(tmp_path, left):
    import os

    from tools.dashboard import server

    run = tmp_path / "it's a run"
    run.mkdir()
    (tmp_path / "kept").write_text("kept")
    if left == "a pipe":
        os.mkfifo(run / ".exit")
    else:
        (run / ".exit").symlink_to(tmp_path / ("kept" if left == "a link" else "new"))
    cmd = server._record_exit("sh -c 'exit 3'", run)
    for _ in range(2):
        assert subprocess.run(["sh", "-c", cmd], timeout=10).returncode == 3
    assert not (run / ".exit").is_symlink() and [line.split()[0] for line in (run / ".exit").read_text().splitlines()] == ["3", "3"]
    assert (tmp_path / "kept").read_text() == "kept" and not (tmp_path / "new").exists()


# ── a session that works before the poller sees its prompt (auto-xztgt) ──

def _working_session(server, monkeypatch, tmp_path, *, turn_at, exists=True):
    """A project launch whose screen never shows the idle prompt. Its
    transcript shows a turn at *turn_at* seconds from now (None: none)."""
    from datetime import datetime, timedelta, timezone

    calls = SimpleNamespace(injected=[], cleaned=[])
    _init_db(tmp_path)
    dashboard_db.insert_session(tmux_name="auto-life", session_type="container",
                                project="blindhash-operations", harness="claude")
    if turn_at is not None:
        at = (datetime.now(timezone.utc) + timedelta(seconds=turn_at)).isoformat().replace("+00:00", "Z")
        dashboard_db.update_tail_state("auto-life", harness_state=json.dumps({"last_user_message_at": at}))
    monkeypatch.setenv("DASHBOARD_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(server, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda _id: _project())
    monkeypatch.setattr(server.workspace_settings, "materialize_startup_script", lambda _p, _r: None)
    monkeypatch.setattr(server, "render_workspace_primer", lambda _proj, **_kw: "primer")
    monkeypatch.setattr(server, "prepare_session_mounts", lambda *_a, **_kw: {})
    monkeypatch.setattr(server, "launch_session", lambda **_kw: "echo launched")
    monkeypatch.setattr(server.subprocess, "run", lambda cmd, **kw: SimpleNamespace(returncode=0, stderr=b""))
    monkeypatch.setattr(server, "_wait_for_setup_complete", lambda **_kwargs: None)
    monkeypatch.setattr(server, "_verify_container_started", lambda **_kwargs: None)
    monkeypatch.setattr(server, "_container_exists", lambda _name: exists)
    monkeypatch.setattr(server, "_run_tmux_capture", lambda *_a, **_kw: "Working (esc to interrupt)")
    monkeypatch.setattr(server, "_LIFECYCLE_WAITING_READY_TIMEOUT_S", 0.3)
    monkeypatch.setattr(server.time, "sleep", lambda _s, _real=server.time.sleep: _real(0.01))
    monkeypatch.setattr(server, "_inject_echo_verified", lambda **kw: calls.injected.append(kw["message"]))
    monkeypatch.setattr(server, "_cleanup_after_lifecycle_failure", lambda **_kw: calls.cleaned.append(1) or [])
    return calls


def _start(server):
    server._run_project_session_start(
        LifecycleJob("start", "auto-life", {"project_id": "blindhash-operations"}), SessionLifecycleStateWriter())
    return dashboard_db.get_session("auto-life")


def test_a_session_busy_from_the_start_is_kept_and_gets_its_first_message_once(monkeypatch, tmp_path):
    from tools.dashboard import server

    calls = _working_session(server, monkeypatch, tmp_path, turn_at=5)
    row = _start(server)
    assert (row["state"], row["startup_state"]) == ("ACTIVE", None)
    assert len(calls.injected) == 1 and calls.cleaned == []


@pytest.mark.parametrize("turn_at", [None, -3600])
def test_no_turn_in_this_launch_still_fails_with_its_reason(monkeypatch, tmp_path, turn_at):
    """No turn, or only turns from before a resume: the harness never came up."""
    from tools.dashboard import server

    calls = _working_session(server, monkeypatch, tmp_path, turn_at=turn_at)
    row = _start(server)
    assert row["state"] == "FAILED" and calls.cleaned == [1] and calls.injected == []
    assert "waiting_ready timed out" in json.loads(row["lifecycle_detail"])["reason"]


@pytest.mark.parametrize("exists, kept", [(True, True), (None, True), (False, False)])
def test_a_failed_first_message_removes_no_working_session(monkeypatch, tmp_path, exists, kept):
    from tools.dashboard import server

    calls = _working_session(server, monkeypatch, tmp_path, turn_at=5, exists=exists)

    def unseen(**_kw):
        raise TimeoutError("injecting timed out: paste echo was not visible")

    monkeypatch.setattr(server, "_inject_echo_verified", unseen)
    row = _start(server)
    assert row["state"] == ("ACTIVE" if kept else "FAILED")
    assert calls.cleaned == ([] if kept else [1])
