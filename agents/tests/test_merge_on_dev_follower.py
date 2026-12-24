"""A session's merge on a machine that follows dev is refused, because the
machine's next update resets its checkout and removes the commit (auto-16gvd).
Real repositories; only the followed branch and the VM import are replaced."""

from __future__ import annotations

import asyncio
import subprocess

import pytest

from agents import workspace_manager as wm
from tools.dashboard import microvm_worktrees, software_update

SESSION = "sess-follower"


def _git(repo, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t",
         "-c", "commit.gpgsign=false", *args],
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _commit(repo, name: str) -> str:
    (repo / name).write_text(f"{name}\n")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", f"add {name}")
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def node(tmp_path, monkeypatch):
    """Origin, this machine's checkout, a managed clone, and a session
    worktree with one commit ahead."""
    upstream, checkout = tmp_path / "upstream.git", tmp_path / "autonomy"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(upstream)], check=True)
    subprocess.run(["git", "clone", "-q", str(upstream), str(checkout)], check=True,
                   capture_output=True)
    _git(checkout, "checkout", "-q", "-B", "master")
    _commit(checkout, "base.txt")
    _git(checkout, "push", "-q", "origin", "master")
    # The cherry-pick is committed by the checkout's own identity.
    _git(checkout, "config", "user.email", "t@t")
    _git(checkout, "config", "user.name", "t")
    monkeypatch.setattr(wm, "REPO_ROOT", checkout)
    monkeypatch.setattr(wm, "REPOS_DIR", tmp_path / "repos")

    clone = wm.ensure_managed_clone(str(upstream), repos_dir=tmp_path / "repos")
    worktrees = tmp_path / "worktrees"
    worktree = worktrees / SESSION / "autonomy"
    worktree.parent.mkdir(parents=True)
    _git(clone, "worktree", "add", "-q", "-b", f"session/{SESSION}", str(worktree), "master")
    head = _commit(worktree, "work.txt")
    return {"checkout": checkout, "clone": clone, "worktrees": worktrees,
            "head": head, "monkeypatch": monkeypatch}


def _follow(node, branch: str) -> None:
    node["monkeypatch"].setattr(software_update, "_track_branch", lambda: branch)


def _branch_merge(node):
    return wm.merge_session_worktree(SESSION, "autonomy", worktrees_dir=node["worktrees"])


def _commit_merge(node):
    return wm.merge_session_worktree_commit(
        SESSION, "autonomy", node["head"], worktrees_dir=node["worktrees"])


def _cherry_pick(node):
    # Only a branch that is not a fast-forward is cherry-picked.
    _commit(node["checkout"], "other.txt")
    wm._sync_managed_clone_branch_ref(node["clone"], node["checkout"], "master")
    return lambda: wm.cherry_pick_session_worktree(
        SESSION, "autonomy", worktrees_dir=node["worktrees"])


def _vm_merge(node):
    async def imported(*_args):
        return node["clone"], node["head"]

    node["monkeypatch"].setattr(microvm_worktrees, "import_session_branch", imported)
    return asyncio.run(microvm_worktrees.merge(SESSION, "autonomy", "host"))


PATHS = {
    "branch": lambda node: lambda: _branch_merge(node),
    "commit": lambda node: lambda: _commit_merge(node),
    "cherry-pick": _cherry_pick,
    "microvm": lambda node: lambda: _vm_merge(node),
}


@pytest.mark.parametrize("path", PATHS)
def test_a_machine_that_follows_dev_refuses_and_moves_nothing(node, path):
    _follow(node, "dev")
    merge = PATHS[path](node)
    before = _git(node["checkout"], "rev-parse", "refs/heads/master")
    clone_before = _git(node["clone"], "rev-parse", "refs/heads/master")

    with pytest.raises((wm.WorkspaceError, microvm_worktrees.VmWorktreeError)) as refused:
        merge()

    assert "follows dev" in str(refused.value)
    assert "merge coordinator on Home" in str(refused.value)
    assert _git(node["checkout"], "rev-parse", "refs/heads/master") == before
    assert _git(node["clone"], "rev-parse", "refs/heads/master") == clone_before
    assert not (node["checkout"] / "work.txt").exists()


@pytest.mark.parametrize("path", PATHS)
def test_a_machine_that_follows_master_still_lands_it(node, path):
    _follow(node, "master")
    merge = PATHS[path](node)

    result = merge()

    assert result["commit"] == _git(node["checkout"], "rev-parse", "refs/heads/master")
    assert (node["checkout"] / "work.txt").exists()


def test_another_repository_still_merges_while_the_machine_follows_dev(node, tmp_path):
    _follow(node, "dev")
    backing = tmp_path / "local-repos" / "notes.git"
    node["monkeypatch"].setattr(wm, "LOCAL_WORKSPACE_REPOS_DIR", backing.parent)
    subprocess.run(["git", "clone", "-q", "--bare", str(node["checkout"]), str(backing)], check=True)
    clone = tmp_path / "repos" / "local" / "notes.git.git"      # made from notes.git
    subprocess.run(["git", "clone", "-q", "--bare", str(backing), str(clone)], check=True)
    _git(clone, "fetch", "-q", str(node["clone"]), f"session/{SESSION}:session/{SESSION}")

    result = wm.merge_branch_from_clone(clone, "notes", f"session/{SESSION}")

    assert result["commit"] == node["head"]
    assert _git(backing, "rev-parse", "refs/heads/master") == node["head"]
