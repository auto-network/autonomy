"""A command for a session finds the session of exactly that name, on a real
tmux server of its own."""
import shutil
import subprocess
import time

import pytest

from tools.dashboard import server as srv, terminal_stream, tmux_route, tmux_send

pytestmark = pytest.mark.skipif(shutil.which("tmux") is None, reason="needs tmux")
RUNNING, GONE = "auto-X-58", "auto-X"
#: What tmux itself would take for the pane of RUNNING, or for any pane.
NO_NAMES = [GONE, "auto-X-5", "auto-X*", f"{RUNNING}:0", f"{RUNNING}:@0", f"{RUNNING}:+0@foo", f"{RUNNING}.-@foo", f"{RUNNING}.0",
            "@0", ":@0", "%0", "$0", f"={RUNNING}", ":", "", "="]


@pytest.fixture
def tmux(monkeypatch, tmp_path):
    monkeypatch.setenv("TMUX_TMPDIR", str(tmp_path))
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.setattr(tmux_route, "legacy_socket", lambda: None)
    monkeypatch.setattr(tmux_route, "runtime_host", lambda target: None)
    # The session table is another safeguard (test_session_table_lookup.py).
    monkeypatch.setattr(tmux_route, "live_session", lambda name: True)

    def run(*args):
        return subprocess.run(["tmux", *args], capture_output=True, text=True)
    assert run("-f", "/dev/null", "new-session", "-d", "-s", RUNNING, "-x", "200", "-y", "50", "cat").returncode == 0
    yield run
    run("kill-server")


def _screen(tmux):
    time.sleep(0.2)
    return tmux("capture-pane", "-p", "-t", f"={RUNNING}:").stdout


def test_the_session_itself_is_found_and_gets_its_text(tmux):
    assert tmux_route.deliverable(RUNNING) and srv._tmux_session_exists(RUNNING)
    tmux_send._tmux_paste(RUNNING, "first")
    tmux_send._tmux_enter(RUNNING)
    tmux_send._tmux_paste_checked(RUNNING, "second")
    tmux_send._tmux_enter_checked(RUNNING)
    assert "first" in _screen(tmux) and "second" in _screen(tmux)
    assert subprocess.run(tmux_route.argv(RUNNING, "kill-session", "-t", RUNNING)).returncode == 0
    assert not tmux_route.deliverable(RUNNING)


@pytest.mark.parametrize("name", NO_NAMES)
def test_another_name_finds_nothing_gets_nothing_and_ends_nothing(tmux, name):
    assert not tmux_route.deliverable(name) and not srv._tmux_session_exists(name)
    tmux_send._tmux_paste(name, "stray")
    with pytest.raises(tmux_send.TmuxSendError):
        tmux_send._tmux_paste_checked(name, "stray")
    with pytest.raises(tmux_send.TmuxSendError):
        tmux_send._tmux_enter_checked(name)
    assert "stray" not in _screen(tmux)
    assert subprocess.run(tmux_route.argv(name, "kill-session", "-t", name), capture_output=True).returncode != 0
    assert tmux_route.deliverable(RUNNING)


def test_a_terminal_attaches_to_the_exact_name(tmux):
    assert terminal_stream.attach_argv(GONE, False) == ["tmux", "attach-session", "-t", f"={GONE}:"]
    assert terminal_stream.attach_argv(GONE, True)[-1] == "-r"


def test_the_option_chained_to_a_launch_is_set_on_the_new_session(tmux):
    assert tmux("new-session", "-d", "-s", GONE, "cat", *srv._launch_keep_pane(GONE)).returncode == 0
    assert "on" in tmux("show-options", "-t", f"={GONE}:", "remain-on-exit").stdout + tmux(
        "show-options", "-w", "-t", f"={GONE}:", "remain-on-exit").stdout
    assert "on" not in tmux("show-options", "-w", "-t", f"={RUNNING}:", "remain-on-exit").stdout
