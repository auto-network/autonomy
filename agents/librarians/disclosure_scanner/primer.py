"""Primer of the disclosure scanner: which commit, in which clone, for whom.

Payload, all required: ``session`` (the author), ``repo`` (its name), ``sha``,
``key`` (tools.disclosure.scan_key of that commit) and ``org``. A job whose
commit is absent, or is no longer the change its key names, is refused.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from tools.disclosure.scan_key import scan_key

_FIELDS = ("session", "repo", "sha", "key", "org")
_SHA = re.compile(r"[0-9a-f]{40}")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SCANNER_DIR = Path(__file__).resolve().parent


def _checked(payload: dict) -> dict[str, str]:
    values = {}
    for name in _FIELDS:
        value = payload.get(name)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"disclosure_scan payload requires {name}")
        values[name] = value.strip()
    if not _SHA.fullmatch(values["sha"]):
        raise ValueError("disclosure_scan: sha must be a full commit id")
    # These reach a shell command in the prompt.
    for name in ("session", "repo", "org"):
        if not _NAME.fullmatch(values[name]):
            raise ValueError(f"disclosure_scan: {name} is not a name")
    return values


def clone_of(values: dict) -> Path:
    """The managed clone that holds the session's commits."""
    from tools.dashboard.microvm_worktrees import VmWorktreeError, _clone_for

    try:
        return Path(_clone_for(values["session"], values["repo"]))
    except VmWorktreeError as exc:
        raise ValueError(f"disclosure_scan: {exc}") from None


def mounts(payload: dict) -> dict[str, str]:
    """The container's extra mounts: the clone and the verifier, read-only."""
    return {str(clone_of(_checked(payload))): "/repo:ro", str(SCANNER_DIR): "/opt/disclosure:ro"}


def build_primer(payload: dict) -> str:
    values = _checked(payload)
    try:
        key = scan_key(clone_of(values), values["sha"])
    except (OSError, subprocess.CalledProcessError):
        raise ValueError(f"disclosure_scan: {values['sha'][:12]} is not in the managed clone") from None
    if key != values["key"]:
        raise ValueError(f"disclosure_scan: {values['sha'][:12]} is not the change that key names")
    return f"""# The change you judge

- Commit: `{values['sha']}`, in the read-only repository `/repo`
- Written by session: `{values['session']}`
- Verdict key: `{key}`
- Organization: `{values['org']}`

Judge this one commit and nothing else."""
