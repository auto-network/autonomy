"""workspace_manager names the copy of a worktree only when both agree, and
keeps a copy's address by its place."""
from __future__ import annotations

import os
import subprocess

import pytest

from agents import git_safe
from agents import workspace_manager as wm


def sh(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=A", "-c", "user.email=a@example.com", *args],
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repos(tmp_path, monkeypatch):
    monkeypatch.setattr(wm, "REPOS_DIR", tmp_path / "repos")
    monkeypatch.setattr(wm, "LOCAL_WORKSPACE_REPOS_DIR", tmp_path / "stores")
    return tmp_path / "repos"


def copy_at(repos, name):
    place = repos / name
    place.mkdir(parents=True)
    sh("init", "-q", "-b", "main", cwd=place)
    sh("commit", "-q", "--allow-empty", "-m", name, cwd=place)
    return place


def test_the_copy_of_a_worktree(repos, tmp_path):
    copy = copy_at(repos, "github.com/a/one.git")
    git_safe.add_worktree(copy, tmp_path / "w", "main", new_branch="x")
    assert wm._find_managed_clone_for_worktree(tmp_path / "w") == copy
    assert wm._git_output(["log", "--format=%s"], tmp_path / "w")[1].strip() == "github.com/a/one.git"


def test_an_entry_that_is_a_link(repos, tmp_path):
    copy, other = copy_at(repos, "github.com/a/one.git"), copy_at(repos, "github.com/a/two.git")
    git_safe.add_worktree(copy, tmp_path / "w", "main", new_branch="x")
    git_safe.add_worktree(other, tmp_path / "v", "main", new_branch="x")
    entry = copy / ".git/worktrees/w"
    entry.rename(tmp_path / "aside")
    entry.symlink_to(other / ".git/worktrees/v")
    assert wm._find_managed_clone_for_worktree(tmp_path / "w") is None
    assert wm._git_output(["log"], tmp_path / "w")[0] == 128


def test_another_worktrees_entry_written_by_a_neighbour(repos, tmp_path):
    copy = copy_at(repos, "github.com/a/one.git")
    for name in ("w", "v"):
        git_safe.add_worktree(copy, tmp_path / name, "main", new_branch=name)
    (copy / ".git/worktrees/v/gitdir").write_text(f"{tmp_path}/w/.git\n")
    assert wm._find_managed_clone_for_worktree(tmp_path / "v") is None
    assert wm._find_managed_clone_for_worktree(tmp_path / "w") == copy


@pytest.mark.parametrize("place", [".", "github.com/a/one.git/inside.git", "../elsewhere.git"])
def test_a_repository_that_is_no_copy_of_ours(repos, tmp_path, place):
    if "one.git" in place:
        copy_at(repos, "github.com/a/one.git")
    repos.mkdir(exist_ok=True)
    fake = (repos / place).resolve()
    fake.mkdir(parents=True, exist_ok=True)
    sh("init", "-q", "-b", "main", cwd=fake)
    sh("commit", "-q", "--allow-empty", "-m", "x", cwd=fake)
    sh("worktree", "add", "-q", str(tmp_path / "w"), "-b", "x", cwd=fake)
    assert wm._find_managed_clone_for_worktree(tmp_path / "w") is None
    assert wm._git_output(["log"], fake)[0] == 128
    with pytest.raises(wm.WorkspaceError):
        wm._run_git(["log"], cwd=tmp_path / "w")


def test_the_address_is_the_places_not_the_copys(repos, tmp_path):
    copy = copy_at(repos, "github.com/a/one.git")
    sh("config", "remote.origin.url", "git@elsewhere.example:b/two.git", cwd=copy)
    assert wm.parse_repo_url(wm.recorded_address(copy)) == ("github.com", "a/one")
    assert wm.recorded_address(tmp_path) is None
    (tmp_path / "stores/org/space").mkdir(parents=True)
    assert wm.recorded_address(repos / "local/org/space.git") == str(tmp_path / "stores/org/space")
    assert wm.recorded_address(repos / "local/srv/code.git") == "/srv/code"


def test_the_platforms_checkout_when_tasks_run_here(repos, tmp_path, monkeypatch):
    checkout = tmp_path / "platform"
    checkout.mkdir()
    sh("init", "-q", "-b", "main", cwd=checkout)
    sh("commit", "-q", "--allow-empty", "-m", "x", cwd=checkout)
    (checkout / "f").write_text("1")
    sh("add", "f", cwd=checkout)
    sh("commit", "-qm", "f", cwd=checkout)
    sh("config", "user.name", "Ours", cwd=checkout)
    sh("config", "user.email", "ours@example.com", cwd=checkout)
    hook = checkout / ".git/hooks/post-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch {tmp_path}/ran\n")
    hook.chmod(0o755)
    monkeypatch.setattr(wm, "REPO_ROOT", checkout)
    monkeypatch.setattr(wm.tasks_rest, "resting", lambda: False)
    wm._run_git(["commit", "--allow-empty", "-m", "by the dashboard"], cwd=checkout)
    assert wm._run_git(["log", "-1", "--format=%an"], cwd=checkout) == "Ours\n"
    (checkout / "f").write_text("2")
    wm._run_git(["stash", "push"], cwd=checkout)
    wm._run_git(["stash", "pop"], cwd=checkout)
    assert (checkout / "f").read_text() == "2"
    assert not (tmp_path / "ran").exists()


@pytest.mark.parametrize("named", [True, False], ids=["with .gitmodules", "without"])
def test_a_filled_repository_inside_a_worktree_keeps_it_and_stops_no_merge(repos, tmp_path, named):
    copy = copy_at(repos, "github.com/a/one.git")
    tree = tmp_path / "w"
    git_safe.add_worktree(copy, tree, "main", new_branch="x")
    assert not wm._worktree_has_uncommitted_changes(tree, nested=True)
    inner = tree / "inner"
    inner.mkdir()
    sh("init", "-q", cwd=inner)
    sh("commit", "-q", "--allow-empty", "-m", "inner", cwd=inner)
    if named:
        (tree / ".gitmodules").write_text('[submodule "inner"]\n\tpath = inner\n\turl = ./x\n')
        sh("add", ".gitmodules", cwd=tree)
    sh("add", "inner", cwd=tree)
    sh("commit", "-qm", "with inner", cwd=tree)
    assert wm._worktree_has_uncommitted_changes(tree, nested=True)
    assert wm._reasons_to_preserve(tree, "x")[0] == ["uncommitted changes"]
    assert not wm._worktree_has_uncommitted_changes(tree)        # what a merge asks
    (inner / ".git").rename(tmp_path / "aside")     # not filled: nothing in it to lose
    assert not wm._worktree_has_uncommitted_changes(tree, nested=True)


def test_a_list_that_cannot_be_read_is_not_clean(repos, tmp_path):
    from agents.git_status import has_working_tree_changes

    def git(args, cwd, *, timeout):
        return subprocess.CompletedProcess(args, 0 if args[0] == "status" else 128, "", "")
    assert has_working_tree_changes(tmp_path, git=git, nested=True)
    assert not has_working_tree_changes(tmp_path, git=git)


def test_what_stands_in_a_hooks_place(repos, tmp_path):
    copy = copy_at(repos, "github.com/a/one.git")
    tree, outside = tmp_path / "w", tmp_path / "outside"
    git_safe.add_worktree(copy, tree, "main", new_branch="x")
    hooks = copy / ".git/hooks"
    hooks.mkdir(exist_ok=True)
    outside.write_text("theirs")
    os.mkfifo(hooks / "post-commit")
    os.mkfifo(hooks / "commit-msg")
    (hooks / ".post-merge.autonomy-tmp").symlink_to(outside)
    (hooks / "post-merge").symlink_to(outside)
    assert wm._install_invalidation_hooks(tree, "one") and wm._install_commit_msg_hook(tree)
    for name in ("post-commit", "post-merge", "commit-msg"):
        assert (hooks / name).is_file() and not (hooks / name).is_symlink()
    assert (hooks / "post-merge.autonomy-preserved").is_symlink()
    assert outside.read_text() == "theirs"
    (hooks / "commit-msg").unlink()
    (hooks / "commit-msg").symlink_to(outside)       # a repository's own hook stays
    assert not wm._install_commit_msg_hook(tree) and outside.read_text() == "theirs"


def test_a_worktree_whose_git_file_is_a_pipe(repos, tmp_path):
    copy = copy_at(repos, "github.com/a/one.git")
    git_safe.add_worktree(copy, tmp_path / "w", "main", new_branch="x")
    (tmp_path / "w/.git").unlink()
    os.mkfifo(tmp_path / "w/.git")
    assert wm._find_managed_clone_for_worktree(tmp_path / "w") is None
    assert wm.detect_worktree_registration_collisions(worktrees_dir=tmp_path) == {}
