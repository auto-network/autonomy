"""The platform snapshot works when the node's checkout is on a detached HEAD.

Release 2026.09.27-2968acc7 was built from a checkout of a commit, not a
branch. Its image's /app clones with no default branch and no origin/HEAD, so
``_update_readonly_clone`` ran ``git checkout --detach origin/HEAD`` and failed,
and every Getting Started session on the Windows test node launched without
/workspace/repo: ``graph`` failed with "No module named 'tools'". The snapshot
now falls back to the exact commit the checkout is on.

Real git in tmp directories; nothing touches the live checkout.
"""

import subprocess
from pathlib import Path

import pytest

from agents import session_launcher, workspace_manager


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def _source(tmp_path: Path, *, detached: bool) -> Path:
    src = tmp_path / "app"
    src.mkdir()
    _git(src, "init", "-q", "-b", "master")
    _git(src, "config", "user.email", "t@example.com")
    _git(src, "config", "user.name", "t")
    (src / "tools").mkdir()
    (src / "tools" / "__init__.py").write_text("")
    _git(src, "add", ".")
    _git(src, "commit", "-q", "-m", "one")
    if detached:
        _git(src, "checkout", "-q", "--detach", "HEAD")
        _git(src, "branch", "-q", "-D", "master")
    return src


def _point_at(monkeypatch, tmp_path: Path, src: Path) -> None:
    monkeypatch.setattr(session_launcher, "REPO_ROOT", src)
    real = workspace_manager.ensure_managed_clone
    monkeypatch.setattr(
        workspace_manager, "ensure_managed_clone",
        lambda url, **kw: real(url, repos_dir=tmp_path / "repos", **kw),
    )


def test_snapshot_of_a_detached_checkout_is_its_commit(monkeypatch, tmp_path):
    src = _source(tmp_path, detached=True)
    _point_at(monkeypatch, tmp_path, src)
    snap = session_launcher._ensure_platform_snapshot()
    assert snap is not None, "launch would go ahead without /workspace/repo"
    assert _git(Path(snap), "rev-parse", "HEAD") == _git(src, "rev-parse", "HEAD")
    assert (Path(snap) / "tools" / "__init__.py").is_file()


def test_snapshot_of_a_branch_checkout_is_unchanged(monkeypatch, tmp_path):
    src = _source(tmp_path, detached=False)
    _point_at(monkeypatch, tmp_path, src)
    snap = session_launcher._ensure_platform_snapshot()
    assert snap is not None
    assert _git(Path(snap), "rev-parse", "HEAD") == _git(src, "rev-parse", "HEAD")


# ── sessions started in the same moment (auto-4t9b1) ─────────────────────


def _watch_git(monkeypatch):
    """Record how many git commands run in one clone at the same time."""
    import threading
    import time

    real, lock, running, most = workspace_manager._run_git, threading.Lock(), {}, {}

    def run_git(args, *a, cwd=None, **kw):
        with lock:
            running[cwd] = running.get(cwd, 0) + 1
            most[cwd] = max(most.get(cwd, 0), running[cwd])
        try:
            time.sleep(0.01)
            return real(args, *a, cwd=cwd, **kw)
        finally:
            with lock:
                running[cwd] -= 1

    monkeypatch.setattr(workspace_manager, "_run_git", run_git)
    return most


@pytest.mark.parametrize("detached", [True, False])
def test_sessions_started_together_all_get_the_snapshot(monkeypatch, tmp_path, detached):
    from concurrent.futures import ThreadPoolExecutor

    src = _source(tmp_path, detached=detached)
    _point_at(monkeypatch, tmp_path, src)
    session_launcher._ensure_platform_snapshot()
    most = _watch_git(monkeypatch)
    with ThreadPoolExecutor(4) as pool:
        snaps = list(pool.map(lambda _n: session_launcher._ensure_platform_snapshot(), range(4)))
    assert len(set(snaps)) == 1 and (Path(snaps[0]) / "tools" / "__init__.py").is_file()
    assert most[Path(snaps[0])] == 1, "two git commands ran in the shared clone at once"


def test_another_process_in_the_clone_is_waited_for(monkeypatch, tmp_path):
    """The dispatcher and the dashboard's successive workers are processes of
    their own, so the turn is a file lock."""
    import fcntl
    import threading

    src = _source(tmp_path, detached=False)
    _point_at(monkeypatch, tmp_path, src)
    clone = Path(session_launcher._ensure_platform_snapshot())
    done = threading.Event()
    with open(workspace_manager._clone_lock_file(clone), "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        threading.Thread(target=lambda: (session_launcher._ensure_platform_snapshot(), done.set())).start()
        assert not done.wait(0.4), "it did not wait for the other process"
        fcntl.flock(held, fcntl.LOCK_UN)
    assert done.wait(20)


def test_a_snapshot_that_cannot_be_prepared_is_a_failure_the_person_can_read(monkeypatch, tmp_path):
    from tools.dashboard import launch_failures

    _point_at(monkeypatch, tmp_path, tmp_path / "gone")
    with pytest.raises(launch_failures.LaunchFailure) as failed:
        session_launcher._ensure_platform_snapshot()
    assert failed.value.kind == "tools-not-ready"
    assert "tools" in str(failed.value) and "/" not in str(failed.value)
