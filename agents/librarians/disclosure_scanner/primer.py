"""Primer of the disclosure scanner: which commits, in which clone, for whom.

Payload, all required but the second: ``session`` (the author), ``clone_session``
(the session whose managed clone holds the commits; the author by default),
``repo`` (its name), ``org``, and ``commits``: 1 to 20 of ``{sha, key}``, oldest first, each key
tools.disclosure.scan_key of its commit. One job judges a whole stack and
records one verdict for each commit. A job with a commit that is absent, or is
no longer the change its key names, is refused.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from agents.machine_reach import Ours
from tools.disclosure.scan_key import scan_key

_FIELDS = ("session", "repo", "org")
MAX_COMMITS = 20
_SHA = re.compile(r"[0-9a-f]{40}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SCANNER_DIR = Path(__file__).resolve().parent


def _checked(payload: dict) -> dict:
    values: dict = {}
    for name in _FIELDS:
        value = payload.get(name)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"disclosure_scan payload requires {name}")
        values[name] = value.strip()
        # These reach a shell command in the prompt.
        if not _NAME.fullmatch(values[name]):
            raise ValueError(f"disclosure_scan: {name} is not a name")
    clone_session = payload.get("clone_session") or values["session"]
    if not isinstance(clone_session, str) or not _NAME.fullmatch(clone_session):
        raise ValueError("disclosure_scan: clone_session is not a name")
    values["clone_session"] = clone_session
    commits = payload.get("commits")
    if not isinstance(commits, list) or not 1 <= len(commits) <= MAX_COMMITS:
        raise ValueError(f"disclosure_scan payload requires commits: 1 to {MAX_COMMITS} of {{sha, key}}")
    for commit in commits:
        if not isinstance(commit, dict) or set(commit) != {"sha", "key"} \
                or not all(isinstance(value, str) for value in commit.values()) \
                or not _SHA.fullmatch(commit["sha"]):
            raise ValueError("disclosure_scan: each of commits is {sha, key}, sha a full commit id")
    values["commits"] = commits
    return values


def clone_of(values: dict) -> Path:
    """The managed clone that holds the session's commits."""
    from tools.dashboard.microvm_worktrees import VmWorktreeError, _clone_for

    try:
        return Path(_clone_for(values.get("clone_session") or values["session"], values["repo"]))
    except VmWorktreeError as exc:
        raise ValueError(f"disclosure_scan: {exc}") from None


def mounts(payload: dict) -> dict[str, str]:
    """The container's extra mounts: the clone and the verifier, read-only."""
    return {Ours(clone_of(_checked(payload))): "/repo:ro", Ours(SCANNER_DIR): "/opt/disclosure:ro"}


def build_primer(payload: dict) -> str:
    values = _checked(payload)
    clone, lines = clone_of(values), []
    for number, commit in enumerate(values["commits"], 1):
        sha = commit["sha"]
        try:
            key = scan_key(clone, sha)
        except (OSError, subprocess.CalledProcessError):
            raise ValueError(f"disclosure_scan: {sha[:12]} is not in the managed clone") from None
        if key != commit["key"]:
            raise ValueError(f"disclosure_scan: {sha[:12]} is not the change that key names")
        lines.append(f"{number}. Commit `{sha}`, verdict key `{key}`")
    listed = "\n".join(lines)
    return f"""# What you judge

{listed}

- Repository: `/repo`, read-only
- Written by session: `{values['session']}`
- Organization: `{values['org']}`

Judge each of these commits by itself, and no other."""
