"""The name of what a disclosure scan judged (graph://af863e80-ae6 §9.1).

A commit id changes when the commit is cherry-picked or rebased, which is how
every change lands; what it discloses does not. The scan key names the diff
and the message, so a verdict follows the change and lapses when either is
edited.

The diff includes the lines around each change. When those moved on before the
change landed, the key differs and the landed commit is scanned again.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

#: The patch id of a commit whose diff is empty.
EMPTY_DIFF = "empty"


def _git(repo: Path, *args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(["git", "-C", str(repo), *args], input=stdin,
                          capture_output=True, check=True).stdout


def scan_key(repo: Path, sha: str) -> str:
    """``<patch id>.<sha-256 of the message>`` of commit *sha* in *repo*."""
    # The user's diff settings must not change the key from machine to machine.
    patch = _git(repo, "-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false",
                 "show", "--no-ext-diff", "--no-textconv", "--no-color", "--format=",
                 "--patch", sha, "--")
    ids = _git(repo, "patch-id", "--stable", stdin=patch).split()
    message = _git(repo, "log", "-1", "--format=%B", sha, "--")
    return f"{ids[0].decode() if ids else EMPTY_DIFF}.{hashlib.sha256(message).hexdigest()}"
