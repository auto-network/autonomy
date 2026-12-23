"""Which commits one scanner job judges.

A reader who has read much judges the last pages worse, so a job is bounded by
what there is to read and not only by the number of commits.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

#: Commits one job judges at most (agents/librarians/disclosure_scanner/primer.py).
JOB_COMMITS = 20
#: Characters one job reads at most. A larger commit has a job of its own.
JOB_CHARACTERS = 150_000


def _characters(repo: Path, sha: str) -> int:
    return len(subprocess.run(
        ["git", "-C", str(repo), "show", "--no-ext-diff", "--no-textconv", "--no-color", "--unified=0",
         "--format=%B", "--patch", sha, "--"], capture_output=True, check=True).stdout.decode("utf-8", "replace"))


def batches(repo: Path, commits: list[tuple[str, str]]) -> list[list[tuple[str, str]]]:
    """*commits* ``(sha, key)`` in their order, cut into jobs."""
    out, room = [], 0
    for commit in commits:
        size = _characters(repo, commit[0])
        if not out or size > room or len(out[-1]) == JOB_COMMITS:
            out.append([])
            room = JOB_CHARACTERS
        out[-1].append(commit)
        room -= size
    return out
