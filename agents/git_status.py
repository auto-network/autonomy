"""Shared git status helpers for dispatcher and workspace cleanup paths."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from agents import git_safe


def _plain(args: list[str], cwd: Path, *, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True, timeout=timeout, cwd=str(cwd))


def _nested(repo: Path, git, timeout: int) -> tuple[int, list[str]]:
    """``(returncode, a line for each repository inside *repo* that has files)``."""
    listed = git(["ls-files", "--stage", "-z"], repo, timeout=timeout)
    paths = re.findall(r"(?:^|\0)160000 [0-9a-f]+ \d\t([^\0]+)", listed.stdout)
    return listed.returncode, [f" ? {path}" for path in paths
                               if os.path.lexists(os.path.join(repo, path, ".git"))]


def git_status_porcelain_lines(
    repo: Path,
    *,
    untracked: str = "normal",
    timeout: int = 15,
    git=_plain,
    nested: bool = False,
) -> tuple[int, list[str]]:
    """Return ``(returncode, non-empty porcelain lines)`` for ``repo``.

    *git* runs a command there: the plain one is for a repository of our own,
    a session's worktree needs ``workspace_manager.git_at`` or the like, which
    keeps git out of repositories inside it. With *nested* each of those that
    has files is a line too.

    ``untracked`` mirrors git's ``--untracked-files`` modes: ``normal``,
    ``all``, or ``no``. Callers decide whether a non-zero return code should
    be treated as clean, dirty, or an exceptional path.
    """
    if untracked not in {"normal", "all", "no"}:
        raise ValueError(f"unsupported untracked mode: {untracked!r}")
    args = ["status", "--porcelain"]
    if untracked != "normal":
        args.append(f"--untracked-files={untracked}")
    try:
        result = git(args, repo, timeout=timeout)
    except git_safe.RefusedCopy as exc:
        return 128, [f"!! {exc}"]
    lines = [line for line in result.stdout.splitlines() if line]
    if nested and result.returncode == 0:
        rc, more = _nested(repo, git, timeout)
        return rc, lines + more
    return result.returncode, lines


def summarize_git_status_lines(lines: list[str], *, max_entries: int = 10) -> str:
    """Format porcelain lines into the dispatcher's compact summary string."""
    if not lines:
        return ""
    summary = "; ".join(lines[:max_entries])
    if len(lines) > max_entries:
        summary += f" ... and {len(lines) - max_entries} more"
    return summary


def working_tree_clean_and_summary(
    repo: Path,
    *,
    untracked: str = "normal",
    timeout: int = 10,
    git=_plain,
) -> tuple[bool, str]:
    """Return ``(is_clean, summary)`` for a repo working tree.

    This intentionally preserves the dispatcher's historical behavior: only
    the porcelain output drives cleanliness, so callers that were already
    treating an empty stdout as clean keep doing so even if ``git status``
    exits non-zero.
    """
    _rc, lines = git_status_porcelain_lines(repo, untracked=untracked, timeout=timeout, git=git)
    if not lines:
        return True, ""
    return False, summarize_git_status_lines(lines)


def has_working_tree_changes(
    repo: Path,
    *,
    untracked: str = "normal",
    timeout: int = 15,
    error_is_dirty: bool = True,
    git=_plain,
    nested: bool = False,
) -> bool:
    """Return True if ``git status --porcelain`` reports any changes."""
    rc, lines = git_status_porcelain_lines(repo, untracked=untracked, timeout=timeout, git=git,
                                           nested=nested)
    if rc != 0:
        return error_is_dirty
    return bool(lines)
