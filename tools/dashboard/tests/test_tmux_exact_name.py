"""A command for a session finds the session of exactly that name, on a real
tmux server of its own."""
import shlex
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

def test_long_launch_and_resume_keep_pane_output_and_exit(tmux, tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    staged = []
    literal = "synthetic-private-value 'quoted' $NAME `echo unwanted` $(echo unwanted) \" double\nsecond line"
    print_value = "sleep 0.1; printf '%s\\n' " + shlex.quote(literal) + " >&2; "

    def pane_output():
        until = time.monotonic() + 5
        while time.monotonic() < until:
            pane = tmux("display-message", "-pt", f"={GONE}:", "#{pane_dead}")
            if pane.stdout.strip() == "1":
                return tmux("capture-pane", "-p", "-S", "-", "-t", f"={GONE}:").stdout
            time.sleep(0.02)
        pytest.fail(f"pane did not exit: {pane}")

    assert tmux(
        "new-session", "-d", "-s", GONE, "-x", "120", "-y", "40",
        print_value + "exit 0", *srv._launch_keep_pane(GONE),
    ).returncode == 0
    expected = pane_output().splitlines()[:2]
    assert expected == literal.splitlines()
    assert tmux("kill-session", "-t", GONE).returncode == 0
    for code in (0, 23, 0):
        command = "#" + "x" * 200_000 + "\n" + print_value + f"sh -c 'exit {code}'"
        name = srv._start_launch_pane(GONE, command, run_dir, deadline=time.monotonic() + 5)
        staged.append(name)
        assert pane_output().splitlines()[:2] == expected
        assert (run_dir / ".exit").read_text().splitlines()[-1].split()[0] == str(code)
        assert tmux("save-buffer", "-b", name, "-").returncode != 0
        assert tmux("kill-session", "-t", GONE).returncode == 0

    assert len(set(staged)) == 3
    assert list(run_dir.iterdir()) == [run_dir / ".exit"]
    assert literal.split()[0] not in (run_dir / ".exit").read_text()


def test_missing_launch_buffer_leaves_error_in_pane(tmux, tmp_path, monkeypatch):
    real = subprocess.run

    def drop_buffer(argv, **kwargs):
        if argv[:2] == ["tmux", "load-buffer"]:
            kwargs.pop("input")
            argv = ["tmux", "wait-for", "-S", argv[3]]
        return real(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", drop_buffer)
    command = "touch " + shlex.quote(str(tmp_path / "unexpected-launch"))
    srv._start_launch_pane(GONE, command, tmp_path, deadline=time.monotonic() + 5)
    until = time.monotonic() + 5
    while time.monotonic() < until:
        screen = tmux("capture-pane", "-p", "-S", "-", "-t", f"={GONE}:").stdout
        if "Could not read the session launch command from tmux." in screen:
            break
        time.sleep(0.02)
    else:
        pytest.fail(f"missing launch buffer did not leave a pane error: {screen}")
    assert not (tmp_path / "unexpected-launch").exists()
