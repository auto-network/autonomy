"""What is kept before a session's worktree is removed (agents/kept_work.py)."""
from __future__ import annotations

import os
import stat
import subprocess
import tarfile
import time

import pytest

from agents import kept_work
from agents import workspace_manager as wm

NAME = "auto-1"


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@t", "-c",
                           "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def w(tmp_path, monkeypatch):
    """A session's worktree of a managed clone, all of it on master."""
    monkeypatch.setenv("AUTONOMY_KEPT_WORK_DIR", str(tmp_path / "kept"))
    monkeypatch.setattr(wm, "_delete_review_bindings_for_session", lambda name: 0)
    monkeypatch.setattr(wm, "_delete_review_bindings_for_session_repo", lambda *a: 0)
    monkeypatch.setattr(wm, "_live_session_names", lambda: set())
    origin, repos = tmp_path / "origin", tmp_path / "repos"
    origin.mkdir()
    git(origin, "init", "-qb", "master")
    (origin / "a").write_text("one\n")
    (origin / ".gitignore").write_text("ignored\n")
    git(origin, "add", ".")
    git(origin, "commit", "-qm", "one")
    clone = repos / "host" / "org" / "thing.git"
    clone.parent.mkdir(parents=True)
    git(tmp_path, "clone", "-q", str(origin), str(clone))
    tree = tmp_path / "trees" / NAME / f"thing-{NAME}"      # as wm._session_worktree_dir names it
    tree.parent.mkdir(parents=True)
    git(clone, "worktree", "add", "-q", "-b", f"session/{NAME}", str(tree))

    class World:
        pass

    world = World()
    world.tmp, world.repos, world.clone, world.tree = tmp_path, repos, clone, tree
    world.clean = lambda force=False: wm.cleanup_session_worktrees(NAME, force=force, worktrees_dir=tmp_path / "trees")
    world.kept = lambda: kept_work.listing(repos_dir=repos)
    return world


def names(archive):
    with tarfile.open(archive) as tar:
        return {m.name: m for m in tar}


def test_a_new_file_is_kept_and_comes_back(w):
    (w.tree / "notes").mkdir()
    (w.tree / "notes" / "plan.md").write_text("never added")
    (w.tree / "ignored").write_text("left to git's own rule")
    assert w.clean().removed == [str(w.tree)] and not w.tree.exists()
    (row,) = w.kept()
    assert set(names(row["archive"])) == {"notes/plan.md"}
    assert stat.S_IMODE(row["archive"].stat().st_mode) == 0o600
    assert {stat.S_IMODE(p.stat().st_mode) for p in (row["archive"].parent, kept_work.root())} == {0o700}
    kept_work.unpack(NAME, w.tmp / "back", repos_dir=w.repos)
    assert next((w.tmp / "back").rglob("plan.md")).read_text() == "never added"
    with pytest.raises(FileExistsError):
        kept_work.unpack(NAME, w.tmp / "back", repos_dir=w.repos)


def test_a_worktree_with_nothing_of_its_own_leaves_nothing(w):
    assert w.clean().removed and w.kept() == []


@pytest.mark.parametrize("one_repo", [False, True])
def test_a_forced_removal_keeps_commits_and_changes(w, one_repo):
    (w.tree / "work").write_text("mine")
    git(w.tree, "add", ".")
    git(w.tree, "commit", "-qm", "unlanded")
    sha = git(w.tree, "rev-parse", "HEAD")
    (w.tree / "a").write_text("changed, not committed\n")
    if one_repo:
        wm.cleanup_session_worktree(NAME, "thing", force=True, worktrees_dir=w.tmp / "trees")
    else:
        w.clean(force=True)
    assert not w.tree.exists() and not git(w.clone, "branch", "--list", f"session/{NAME}")
    commits, files = sorted(w.kept(), key=lambda r: "archive" in r)
    assert git(w.clone, "rev-parse", commits["ref"]) == sha
    assert set(names(files["archive"])) == {"a"}
    kept_work.unpack(NAME, w.tmp / "back", repos_dir=w.repos)
    bundle = next((w.tmp / "back").glob("*.bundle"))
    git(w.tmp / "origin", "fetch", "-q", str(bundle), f"{commits['ref']}:refs/heads/kept")
    assert git(w.tmp / "origin", "rev-parse", "kept") == sha


def test_links_are_stored_never_followed_and_nothing_waits_on_a_pipe(w):
    secret = w.tmp / "secret"
    secret.mkdir()
    (secret / "key").write_text("the dashboard's own")
    (w.tree / "link").symlink_to(secret / "key")
    (w.tree / "folder").symlink_to(secret)
    os.mkfifo(w.tree / "pipe")
    assert w.clean().removed
    kept = names(w.kept()[0]["archive"])
    assert {n: (m.issym(), m.size) for n, m in kept.items()} == {"link": (True, 0), "folder": (True, 0)}
    said = kept_work.unpack(NAME, w.tmp / "back", repos_dir=w.repos)
    assert "not made: " in said[0] and not list((w.tmp / "back").rglob("link"))


def test_a_file_named_anything_is_kept(w):
    odd = [b"new\nline", b"\xff\xfe", b"-rf", "ü".encode()]
    for name in odd:
        with open(os.path.join(os.fsencode(w.tree), name), "w") as f:
            f.write("x")
    assert w.clean().removed
    assert {os.fsencode(n) for n in names(w.kept()[0]["archive"])} == set(odd)


@pytest.mark.parametrize("why", ["file too big", "all too big", "full", "own repository", "disk", "git"])
def test_what_cannot_be_kept_keeps_the_worktree_unless_forced(w, monkeypatch, why, caplog):
    (w.tree / "b1").write_text("x" * 60)
    (w.tree / "b2").write_text("x" * 60)
    if why == "file too big":
        monkeypatch.setattr(kept_work, "FILE_MAX_BYTES", 50)
    elif why == "all too big":
        monkeypatch.setattr(kept_work, "ARCHIVE_MAX_BYTES", 100)
    elif why == "full":
        monkeypatch.setattr(kept_work, "TOTAL_MAX_BYTES", 100)
    elif why == "own repository":
        git(w.tree, "init", "-q", "inner")
        (w.tree / "inner" / "f").write_text("x")
        git(w.tree / "inner", "add", ".")
        git(w.tree / "inner", "commit", "-qm", "x")
    elif why == "disk":
        def no_space(*a, **k):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(kept_work.os, "rename", no_space)
    else:
        real = wm._git_output_bytes
        monkeypatch.setattr(wm, "_git_output_bytes", lambda args, *a, **k: (
            (124, b"", b"timeout") if args[0] == "ls-files" else real(args, *a, **k)))
    result = w.clean()
    assert result.removed == [] and w.tree.exists() and w.kept() == []
    assert "could not be kept" in result.preserved[0][1]
    assert not list(w.tmp.glob("kept/*/.*")), "no half-written archive"
    assert w.clean(force=True).removed == [str(w.tree)]
    assert "WITHOUT keeping" in caplog.text


def test_everything_is_kept_before_anything_is_removed(w, monkeypatch):
    """Killed between the two, nothing is lost: it is there twice."""
    (w.tree / "new").write_text("x")

    def killed(*a):
        raise KeyboardInterrupt

    monkeypatch.setattr(wm, "_worktree_remove", killed)
    with pytest.raises(KeyboardInterrupt):
        w.clean()
    assert (w.tree / "new").exists() and set(names(w.kept()[0]["archive"])) == {"new"}


def test_what_is_too_old_goes_and_nothing_else(w):
    (w.tree / "new").write_text("x")
    git(w.tree, "commit", "-q", "--allow-empty", "-m", "unlanded")
    w.clean(force=True)
    git(w.clone, "update-ref", "refs/kept/20260101/abc", "HEAD")     # set by hand
    assert len(w.kept()) == 2
    day = 86400
    assert kept_work.expire(now=time.time() + 29 * day, repos_dir=w.repos)["removed"] == 0
    assert kept_work.expire(now=time.time() + 31 * day, repos_dir=w.repos)["removed"] == 2
    assert w.kept() == [] and git(w.clone, "rev-parse", "refs/kept/20260101/abc")


def test_forced_removals_leave_room_for_ordinary_ones(w, monkeypatch, caplog):
    monkeypatch.setattr(kept_work, "FORCED_MAX_BYTES", 100)
    (w.tree / "b").write_text("x" * 200)
    assert w.clean(force=True).removed and "forced removals hold" in caplog.text and w.kept() == []
    git(w.clone, "worktree", "add", "-q", "-b", f"session/{NAME}", str(w.tree))
    (w.tree / "b").write_text("x" * 200)
    assert w.clean().removed and len(w.kept()) == 1


def test_the_log_names_an_ignored_env_file_and_nothing_of_it(w, caplog):
    (w.tree / "sub").mkdir()
    (w.tree / "sub" / ".env.local").write_text("TOKEN=very-secret")
    exclude = w.clone / ".git" / "info" / "exclude"
    exclude.write_text(".env*\n")
    with caplog.at_level("INFO"):
        assert w.clean().removed
    assert "sub/.env.local" in caplog.text and "very-secret" not in caplog.text and w.kept() == []


@pytest.mark.parametrize("one_repo", [False, True])
def test_a_folder_whose_repository_is_gone_stays_unless_empty_or_forced(w, one_repo):
    def clean(force=False):
        if one_repo:
            return wm.cleanup_session_worktree(NAME, "thing", force=force, worktrees_dir=w.tmp / "trees")
        return w.clean(force)

    (w.tree / ".git").unlink()
    git(w.tmp, "init", "-q")                     # the repository around it, which would answer "clean"
    result = clean()
    assert result.removed == [] and "can't be found" in result.preserved[0][1] and w.tree.exists()
    assert clean(force=True).removed == [str(w.tree)]


def test_expiry_runs_once_a_day(monkeypatch):
    ran, clock = [], [1000.0]
    monkeypatch.setattr(kept_work, "_expired_at", None)
    monkeypatch.setattr(kept_work, "expire", lambda: ran.append(1))
    monkeypatch.setattr(kept_work.time, "monotonic", lambda: clock[0])
    for at in (1000.0, 1600.0, 80000.0, 88000.0):
        clock[0] = at
        kept_work.expire_daily()
    assert len(ran) == 2
