"""A tmux command for a session reaches that session or nothing (auto-rnem8).

tmux reads ``-t auto-X`` as a prefix when no session is named ``auto-X``, so
stopping or messaging a closed session reached ``auto-X-96``. These drive the
dashboard's own calls against a private tmux server.
"""
from __future__ import annotations

import ast
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from tools.dashboard import server, terminal_stream, tmux_route, tmux_send

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")

SHORT = "auto-zz-exact"
LONG = "auto-zz-exact-96"


@pytest.fixture
def tmux(tmp_path_factory, monkeypatch):
    """A private tmux server: the dashboard's plain ``tmux`` reaches only it."""
    # A socket path has to be short.
    home = Path(subprocess.check_output(["mktemp", "-d", "/tmp/tx.XXXXXX"], text=True).strip())
    monkeypatch.setenv("TMUX_TMPDIR", str(home))
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.setattr(tmux_route, "LEGACY_HOST_TMPDIR", str(home / "none"))
    # The session table is another safeguard (test_session_table_lookup.py).
    monkeypatch.setattr(tmux_route, "live_session", lambda name: True)
    monkeypatch.setattr(tmux_route, "runtime_host", lambda _target: None)

    def run(*args):
        return subprocess.run(["tmux", *args], capture_output=True, text=True)

    def start(name):
        # -l: what is typed comes back on the screen, unread by any shell.
        assert run("-f", "/dev/null", "new-session", "-d", "-s", name,
                   "stty raw -echo; cat").returncode == 0

    def alive():
        return set(run("list-sessions", "-F", "#{session_name}").stdout.split())

    def screen(name):
        time.sleep(0.3)
        return run("capture-pane", "-p", "-t", f"={name}:").stdout

    run.start, run.alive, run.screen = start, alive, screen
    yield run
    run("kill-server")
    shutil.rmtree(home, ignore_errors=True)


def _send(name, text):
    tmux_send._tmux_paste(name, text)
    tmux_send._tmux_send_one_key(name, {"kind": "literal", "value": "+typed"})


def _stop(monkeypatch, name):
    real = subprocess.run

    def no_docker(argv, *args, **kwargs):
        if argv[0] == "docker":
            return subprocess.CompletedProcess(argv, 0, "", "")
        return real(argv, *args, **kwargs)

    monkeypatch.setattr(server.subprocess, "run", no_docker)
    server._teardown_stop_container_and_tmux(name)
    monkeypatch.setattr(server.subprocess, "run", real)


def test_both_alive_each_command_reaches_the_named_session(tmux, monkeypatch):
    tmux.start(SHORT)
    tmux.start(LONG)
    assert server._tmux_session_exists(SHORT)

    _send(SHORT, "hello")
    assert "hello+typed" in tmux.screen(SHORT)
    assert "hello" not in tmux.screen(LONG)
    assert "hello+typed" in tmux_send.capture_screen(SHORT)

    _stop(monkeypatch, SHORT)
    assert tmux.alive() == {LONG}


def test_only_the_longer_name_alive_nothing_reaches_it(tmux, monkeypatch):
    tmux.start(LONG)

    # status
    assert not server._tmux_session_exists(SHORT)
    assert not tmux_route.deliverable(SHORT)
    assert server._launch_client_alive(SHORT) is False

    # send
    _send(SHORT, "stray")
    with pytest.raises(tmux_send.TmuxSendError):
        tmux_send._tmux_paste_checked(SHORT, "stray")
    with pytest.raises(tmux_send.TmuxSendError):
        tmux_send.tmux_enter_checked_sync(SHORT)
    with pytest.raises(tmux_send.ScreenUnavailable):
        tmux_send.capture_screen(SHORT)
    assert "stray" not in tmux.screen(LONG) and "typed" not in tmux.screen(LONG)

    # resume: the launch's pane options, and a viewer's attach
    server._release_launch_pane(SHORT)
    assert tmux("show-options", "-w", "-v", "-t", f"={LONG}:", "remain-on-exit").stdout == ""
    target = terminal_stream.attach_argv(SHORT, False)[-1]
    assert tmux("has-session", "-t", target).returncode != 0

    # stop
    _stop(monkeypatch, SHORT)
    assert tmux.alive() == {LONG}


@pytest.mark.parametrize("name", ["", ":0", "$0", "%0", "@0", "=" + LONG])
def test_a_name_tmux_would_read_as_something_else_reaches_nothing(tmux, monkeypatch, name):
    tmux.start(LONG)

    assert not server._tmux_session_exists(name)
    _send(name, "stray")
    with pytest.raises(tmux_send.TmuxSendError):
        tmux_send.tmux_enter_checked_sync(name)
    with pytest.raises(tmux_send.ScreenUnavailable):
        tmux_send.capture_screen(name)
    server._release_launch_pane(name)
    _stop(monkeypatch, name)

    assert tmux.alive() == {LONG}
    assert "stray" not in tmux.screen(LONG) and "typed" not in tmux.screen(LONG)
    assert tmux("show-options", "-w", "-v", "-t", f"={LONG}:", "remain-on-exit").stdout == ""


def test_the_launch_keeps_the_pane_of_the_session_it_starts(tmux):
    assert tmux("-f", "/dev/null", "new-session", "-d", "-s", SHORT, "sleep 60",
                *server._launch_keep_pane(SHORT)).returncode == 0
    assert tmux("show-options", "-w", "-v", "-t", f"={SHORT}:",
                "remain-on-exit").stdout.strip() == "on"


def _is_exact(value: ast.expr) -> bool:
    """A call of session_target or pane_target, or a text that begins "="."""
    if isinstance(value, ast.Call):
        func = value.func
        name = getattr(func, "attr", None) or getattr(func, "id", None)
        return name in ("session_target", "pane_target")
    if isinstance(value, ast.JoinedStr) and value.values:
        value = value.values[0]
    return isinstance(value, ast.Constant) and str(value.value).startswith("=")


def test_no_tmux_command_names_a_session_without_the_exact_form():
    """A new ``-t <name>`` would bring the fault back."""
    tools = Path(__file__).resolve().parents[2]
    seen, bare = 0, []
    for path in [*(tools / "dashboard").glob("*.py"), tools / "graph" / "cli.py"]:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.List):
                items = node.elts
            elif isinstance(node, ast.Call):
                items = node.args
            else:
                continue
            words = [i.value for i in items if isinstance(i, ast.Constant)]
            if not any(w in words for w in _TMUX_COMMANDS):
                continue
            for flag, value in zip(items, items[1:]):
                if isinstance(flag, ast.Constant) and flag.value == "-t":
                    seen += 1
                    if not _is_exact(value):
                        bare.append(f"{path.name}:{value.lineno}")
    assert seen > 20 and not bare


_TMUX_COMMANDS = ("has-session", "kill-session", "attach-session", "send-keys",
                  "paste-buffer", "capture-pane", "set-option", "display-message",
                  "show-environment", "set-environment")
