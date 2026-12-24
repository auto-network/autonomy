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
    show = ("-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false",
            "show", "--no-ext-diff", "--no-textconv", "--no-color", "--format=")
    if len(_git(repo, "rev-list", "--parents", "-1", sha, "--").split()) > 2:
        # A joining commit is named by its own lines, those neither parent has,
        # and by the file they make: of a binary one git shows nothing else. A
        # patch id reads none of this and would be the same for any text.
        own = b"\n".join(b"index " + line.rpartition(b"..")[2] if line.startswith(b"index ") else line
                         for line in _git(repo, *show, "--cc", "--full-index", sha, "--").split(b"\n")
                         if not line.startswith(b"@@@"))
        ids = [hashlib.sha1(own).hexdigest().encode()] if own.strip() else []
    else:
        ids = _git(repo, "patch-id", "--stable", stdin=_git(repo, *show, "--patch", sha, "--")).split()
    message = _git(repo, "log", "-1", "--format=%B", sha, "--")
    return f"{ids[0].decode() if ids else EMPTY_DIFF}.{hashlib.sha256(message).hexdigest()}"
