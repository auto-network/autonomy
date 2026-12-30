"""Fetching a repository ends when nothing moves any more, never because it
takes long (seen by reading, 2026-12-24: 120 seconds for all of it, so a slow
line never got a large one). With the real git and a server that stalls."""

from __future__ import annotations

import http.server
import subprocess
import threading
import time
from pathlib import Path

import pytest

from agents import workspace_manager as wm


@pytest.fixture
def served(tmp_path):
    """A repository over http whose files come *pause* seconds apart, or not
    at all once ``silent``."""
    source = tmp_path / "source"
    run = lambda *a: subprocess.run(["git", "-C", str(source), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True)
    source.mkdir()
    run("init", "-q", "-b", "master")
    for n in range(6):
        (source / f"f{n}").write_text(str(n))
        run("add", "-A")
        run("commit", "-qm", str(n))
    run("update-server-info")

    class Slowly(http.server.SimpleHTTPRequestHandler):
        pause, silent = 0.0, threading.Event()

        def __init__(self, *a):
            super().__init__(*a, directory=str(source / ".git"))

        def do_GET(self):
            time.sleep(self.pause)
            if self.silent.is_set():
                time.sleep(6)
                return
            super().do_GET()

        def log_message(self, *_):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Slowly)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Slowly.url, Slowly.run = f"http://127.0.0.1:{server.server_port}/", staticmethod(run)
    yield Slowly
    server.shutdown()


def _fetch(served, tmp_path, **kw):
    return wm.ensure_managed_clone(served.url + "library/books.git", repos_dir=tmp_path / "repos", **kw)


@pytest.fixture
def one_repository(monkeypatch, served):
    """Every address leads to the served one."""
    real = wm._run_git
    monkeypatch.setattr(wm, "_run_git", lambda args, **kw: real(
        [served.url if str(a).startswith(served.url) else a for a in args], **kw))


def test_a_silent_server_ends_it_with_that_reason_and_leaves_nothing_half(served, one_repository, tmp_path, monkeypatch):
    monkeypatch.setattr(wm, "STANDSTILL_S", 1)
    served.silent.set()
    began = time.monotonic()
    with pytest.raises(wm.NothingComes) as failed:
        _fetch(served, tmp_path)
    assert time.monotonic() - began < 5
    from tools.dashboard import launch_failures
    assert launch_failures._named(failed.value.kind, failed.value.about)["reason"] == (
        "Fetching the code stalled: no data for 1 seconds.")
    assert not [p for p in (tmp_path / "repos").rglob("*") if p.is_dir() and p.name.endswith((".git", ".partial"))]
    served.silent.clear()
    clone = _fetch(served, tmp_path)
    assert (clone / "f5").read_text() == "5"
    # a refresh that stalls ends alike, and what is here stays whole
    served.silent.set()
    with pytest.raises(wm.NothingComes):
        _fetch(served, tmp_path)
    assert subprocess.run(["git", "-C", str(clone), "fsck"], capture_output=True).returncode == 0


def test_the_whole_may_take_longer_than_any_silence_and_says_that_it_moves(tmp_path, monkeypatch):
    """A git that gets on slowly: longer than the standstill in all."""
    git = tmp_path / "bin" / "git"
    git.parent.mkdir()
    git.write_text("#!/bin/sh\nfor i in 1 2 3 4 5 6; do printf 'Receiving objects: %s%%\\r' $i >&2; sleep 0.4; done\n"
                   "[ -z \"$FAILS\" ] || { printf 'Permission denied (publickey).\\r\\nfatal: early EOF\\n' >&2; exit 128; }\necho out\n")
    git.chmod(0o755)
    monkeypatch.setenv("PATH", f"{git.parent}:/usr/bin:/bin")
    moved = []
    assert wm._run_git(["fetch", "origin"], standstill=1, moved=lambda: moved.append(1)) == "out\n"
    assert moved
    monkeypatch.setenv("FAILS", "1")
    with pytest.raises(wm.WorkspaceError) as failed:
        wm._run_git(["fetch", "origin"], standstill=1)
    assert "early EOF" in str(failed.value) and wm.sign_in_wanted(failed.value) and "Receiving" not in str(failed.value)
    # who has a limit for the whole keeps it
    with pytest.raises(wm.WorkspaceError, match="timed out after 1s"):
        wm._run_git(["fetch", "origin"], standstill=5, timeout=1)


def test_a_clone_that_an_earlier_process_left_half_is_made_anew(served, one_repository, tmp_path):
    path = wm.managed_clone_path(served.url + "library/books.git", repos_dir=tmp_path / "repos")
    left = path.with_name(f".{path.name}.partial")
    left.mkdir(parents=True)
    (left / "half").write_text("x")
    assert (_fetch(served, tmp_path) / "f5").exists() and not left.exists()


def test_whoever_waits_for_the_same_code_moves_with_it(tmp_path):
    clone, moved, inside = tmp_path / "books.git", threading.Event(), []
    with wm._clone_lock(clone):
        def second():
            with wm._clone_lock(clone, moved.set):
                inside.append(1)
        waits = threading.Thread(target=second, daemon=True)
        waits.start()
        assert moved.wait(5) and not inside
    waits.join(5)
    assert inside


def test_a_start_that_is_taken_back_ends_the_fetch(served, one_repository, tmp_path):
    class Ended(Exception):
        pass

    def ended():
        raise Ended
    served.pause = 1.0
    began = time.monotonic()
    with pytest.raises(Ended):
        _fetch(served, tmp_path, moved=ended)
    assert time.monotonic() - began < 4
    assert not [p for p in (tmp_path / "repos").rglob("*.partial")]
