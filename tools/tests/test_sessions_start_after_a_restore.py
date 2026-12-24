"""A computer restored from a copy starts sessions: each clone knows where it is
from, and Autonomy's own code comes from the new installation. Real git."""
import subprocess
from pathlib import Path

import pytest

from agents import session_launcher
from agents import workspace_manager as wm
from tools import code_bundles as cb
from tools.portability import create_snapshot, restore_snapshot
from tools.tests.test_portability import _clear_store_environment, _seed_node  # noqa: F401 -- the fixture gives the node its own stores

SHED = "https://example.org/shed/tools.git"


def git(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=a", "-c", "user.email=a@b", *args], cwd=where, check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(where: Path, name: str) -> str:
    (where / name).write_text(name)
    git(where, "add", name)
    git(where, "commit", "-qm", name)
    return git(where, "rev-parse", "HEAD")


def _source(where: Path, branch: str) -> Path:
    where.mkdir(parents=True)
    git(where, "init", "-q", "-b", branch, ".")
    _commit(where, "first")
    return where


class Node:
    """A node's folders, and what a start of a session does with its clones."""

    def __init__(self, volume: Path, app: Path, monkeypatch) -> None:
        self.volume, self.app, self.repos = volume, app, volume / "repos"
        self.mp = monkeypatch
        self.own = str(volume / "workspace-repos" / "shed" / "notes")

    def _here(self, m) -> None:
        """Git runs only in copies that lie where this computer keeps them."""
        m.setattr(wm, "REPOS_DIR", self.repos)
        m.setattr(wm, "LOCAL_WORKSPACE_REPOS_DIR", self.volume / "workspace-repos")
        m.setattr(wm, "REPO_ROOT", self.app)

    def snapshot(self) -> Path:
        """What every session has at /workspace/repo."""
        real = wm.ensure_managed_clone
        with self.mp.context() as m:
            self._here(m)
            m.setattr(session_launcher, "REPO_ROOT", self.app)
            m.setattr(wm, "ensure_managed_clone", lambda url, **kw: real(url, **{"repos_dir": self.repos, **kw}))
            # The app's folder lies at the same place on every computer.
            m.setattr(wm, "managed_clone_path", lambda url, *, repos_dir=self.repos, _was=wm.managed_clone_path:
                      self.volume / cb.OWN_CODE if url == str(self.app) else _was(url, repos_dir=repos_dir))
            return Path(session_launcher._ensure_platform_snapshot())

    def session(self, url: str, name: str) -> Path:
        with self.mp.context() as m:
            self._here(m)
            clone = wm.ensure_managed_clone(url, repos_dir=self.repos)
            worktree = self.volume / "worktrees" / name / Path(url).stem
            wm.create_worktree(clone, worktree, f"session/{name}")
        return worktree


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A computer in ordinary use: Autonomy's own code, a workspace with a
    repository of its own, and one with a repository on a server."""
    server = _source(tmp_path / "server", "develop")
    for n, (key, value) in enumerate({f"url.{server}.insteadOf": SHED, "user.name": "a", "user.email": "a@b"}.items()):
        monkeypatch.setenv(f"GIT_CONFIG_KEY_{n}", key)
        monkeypatch.setenv(f"GIT_CONFIG_VALUE_{n}", value)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "3")
    monkeypatch.setattr(cb, "OWN_CODE", "repos/local/app.git")
    monkeypatch.setattr(cb, "APP_DATA", str(tmp_path / "new"))      # where the copy is brought back to
    _seed_node(tmp_path / "old")
    old = Node(tmp_path / "old", _source(tmp_path / "app", "master"), monkeypatch)
    wm.create_local_repository(Path(old.own))
    old.snapshot()
    commits = {url: _commit(old.session(url, "s1"), "never-pushed") for url in (old.own, SHED)}
    new = Node(tmp_path / "new", _source(tmp_path / "newer-app", "master"), monkeypatch)
    return type("World", (), dict(old=old, new=new, server=server, tmp=tmp_path, commits=commits, monkeypatch=monkeypatch))


def _move(world) -> tuple[dict, list[str]]:
    manifest = create_snapshot(world.old.volume, world.tmp / "copy.tar.gz", running=True)
    said = restore_snapshot(world.tmp / "copy.tar.gz", world.new.volume)["code_said"]
    return {row["path"]: row for row in manifest["code"]}, said


def test_sessions_start_on_the_restored_computer(world):
    rows, said = _move(world)
    assert set(rows) == {"repos/example.org/shed/tools.git", "repos/local/shed/notes.git", "workspace-repos/shed/notes"} and said == []
    assert (world.new.snapshot() / "first").is_file()
    later = _commit(world.server, "later")
    for was, url in ((world.old.own, world.new.own), (SHED, SHED)):
        new = world.new.session(url, "s2")                   # begins where the original stands now
        assert git(new, "rev-parse", "HEAD") == (later if url == SHED else git(Path(url), "rev-parse", "HEAD"))
        assert git(new, "log", "-1", "--format=%s", "session/s1") == "never-pushed"
        assert git(new, "rev-parse", "session/s1") == world.commits[was]
        old = world.new.session(url, "s1")                   # one from the old computer goes on where it was
        assert git(old, "rev-parse", "HEAD") == world.commits[was] and git(old, "branch", "--show-current") == "session/s1"


def test_a_persons_commit_in_autonomys_own_code_comes_back_beside_it(world):
    clone = world.old.volume / cb.OWN_CODE
    git(clone, "worktree", "add", "-q", str(world.tmp / "w"), "-b", "mine")
    mine = _commit(world.tmp / "w", "mine")
    rows, said = _move(world)
    beside = "repos/local/autonomy-from-copy.git"
    assert cb.OWN_CODE not in rows and rows[beside]["beside"] and beside in said[0]
    assert git(world.new.volume / beside, "rev-parse", "mine") == mine
    snapshot = world.new.snapshot()                          # the new computer's own is its own
    assert git(snapshot, "rev-parse", "HEAD") == git(world.new.app, "rev-parse", "HEAD")
    # A copy of the new computer has it still, and a second one has its own name.
    git(snapshot, "worktree", "add", "-q", str(world.tmp / "w2"), "-b", "mine-too")
    _commit(world.tmp / "w2", "mine-too")
    again = {r["path"] for r in create_snapshot(world.new.volume, world.tmp / "copy2.tar.gz", running=True)["code"]}
    assert {beside, "repos/local/autonomy-from-copy-1.git"} <= again or {beside, "repos/local/autonomy-from-copy-2.git"} <= again


def test_an_update_leaves_nothing_of_a_persons_in_autonomys_own_code(world):
    _commit(world.old.app, "update")
    world.old.snapshot()
    git(world.old.app, "checkout", "-q", "--detach")         # a release is a commit, no branch
    _commit(world.old.app, "release")
    world.old.snapshot()
    assert cb.OWN_CODE not in _move(world)[0] and not any("autonomy-from-copy" in p for p in _move_rows(world))


def _move_rows(world) -> list[str]:
    return [r["path"] for r in create_snapshot(world.old.volume, world.tmp / "again.tar.gz", running=True)["code"]]


def test_a_clone_that_lost_its_origin_gets_it_back_at_the_start(world):
    clone = world.old.repos / "example.org/shed/tools.git"
    git(clone, "remote", "remove", "origin")
    later = _commit(world.server, "later")
    assert git(world.old.session(SHED, "s3"), "rev-parse", "HEAD") == later
    assert git(clone, "config", "--get", "remote.origin.url") == SHED
