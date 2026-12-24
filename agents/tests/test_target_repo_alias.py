"""A managed clone whose origin is a GitHub SSH alias (git@github-autonomy:...)
resolves to the platform checkout that follows https://github.com/... as its
merge target. Without that a VM session's worktree row on SJC-2 was never
stale, so graph worktree status said "Current: YES" for a clone still on the
repository cache's commit (2026-11-29). The repository is acme/platform
because a session's own git config rewrites auto-network/autonomy URLs."""
from __future__ import annotations

import subprocess
from pathlib import Path

from agents import workspace_manager as wm


def _g(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _repo(path: Path, origin: str) -> Path:
    path.mkdir(parents=True)
    _g(path, "init", "-q", "-b", "master")
    _g(path, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
       "--allow-empty", "-m", "v1")
    _g(path, "remote", "add", "origin", origin)
    return path


def test_a_clone_with_a_github_alias_origin_targets_the_platform_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(wm, "_clone_target_repo_memo", {})
    platform = _repo(tmp_path / "app", "https://github.com/acme/platform.git")
    monkeypatch.setattr(wm, "REPO_ROOT", platform)
    clone = _repo(tmp_path / "github-acme/acme/platform.git", "git@github-acme:acme/platform.git")
    assert wm._worktree_target_repo(clone) == platform


def test_another_repository_behind_an_alias_is_not_the_platforms(tmp_path, monkeypatch):
    monkeypatch.setattr(wm, "_clone_target_repo_memo", {})
    platform = _repo(tmp_path / "app", "https://github.com/acme/platform.git")
    monkeypatch.setattr(wm, "REPO_ROOT", platform)
    clone = _repo(tmp_path / "github-anchore/anchore/widgets.git", "git@github-anchore:anchore/widgets.git")
    assert wm._worktree_target_repo(clone) is None
