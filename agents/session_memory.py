"""The memory limit of a session container: what it is, and setting it.

First that applies wins: the session's own limit (autonomy.session.
memory-limit), its workspace's (``memory_limit_mib``), this machine's default
(autonomy.session.memory-default). A workspace's row may be written by a
session of its organization, so it can lower the limit but not raise it above
the default; the operator alone gives a session more, at most CEILING_PERCENT
of the machine's RAM.

The limit covers memory and swap together (``--memory-swap`` equal to
``--memory``): limiting memory alone moves a runaway process into swap, which
stalls the whole machine.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path
from typing import NamedTuple

from tools.graph.schemas.session_memory import (
    CEILING_PERCENT, DEFAULT_SET_ID, LIMIT_SET_ID, SCHEMA_REVISION, default_limit_mib,
)

logger = logging.getLogger(__name__)

_MEMINFO = Path("/proc/meminfo")


class Limit(NamedTuple):
    mib: int
    source: str     # session | workspace | machine


def machine_mib() -> int:
    """This machine's RAM in MiB (0 when it can't be read). /proc/meminfo
    shows the machine's also inside the dashboard's container."""
    try:
        for line in _MEMINFO.read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def ceiling_mib() -> int:
    return machine_mib() * CEILING_PERCENT // 100


def _payload(set_id: str, key: str) -> dict:
    from tools.graph import ops
    row = ops.read_set_key(set_id, key, org="machine", peers=[])
    return (row or {}).get("payload") or {}


def default_mib() -> int:
    try:
        own = _payload(DEFAULT_SET_ID, "default").get("limit_mib")
    except Exception:
        # A store that can't be read must not launch a session without a limit.
        logger.exception("session_memory: machine default unreadable")
        own = None
    if own:
        return min(own, ceiling_mib())
    return default_limit_mib(machine_mib())


def resolve(session: str, workspace_mib: int | None = None) -> Limit | None:
    """The limit *session* starts with. None only when this machine's RAM
    can't be read."""
    ceiling = ceiling_mib()
    if not ceiling:
        logger.error("session_memory: RAM unreadable; %s starts without a limit", session)
        return None
    try:
        own = _payload(LIMIT_SET_ID, session).get("limit_mib")
    except Exception:
        logger.exception("session_memory: %s's own limit unreadable", session)
        own = None
    if own:
        return Limit(min(own, ceiling), "session")
    default = default_mib()
    if workspace_mib and workspace_mib > default:
        logger.warning("session_memory: %s's workspace asks for %d MiB; it gets this "
                       "machine's default, %d MiB", session, workspace_mib, default)
    elif workspace_mib:
        return Limit(workspace_mib, "workspace")
    return Limit(default, "machine")


def docker_args(limit: Limit | None) -> list[str]:
    if limit is None:
        return []
    return ["--memory", f"{limit.mib}m", "--memory-swap", f"{limit.mib}m"]


def remember(session: str, mib: int) -> None:
    """Keep *mib* as the session's own limit, for its next start too."""
    from tools.graph import ops
    ops.upsert_by_key(LIMIT_SET_ID, SCHEMA_REVISION, session, {"limit_mib": mib},
                      org="machine")


def remember_default(mib: int) -> None:
    from tools.graph import ops
    ops.upsert_by_key(DEFAULT_SET_ID, SCHEMA_REVISION, "default", {"limit_mib": mib},
                      org="machine")


def apply(session: str, mib: int) -> str | None:
    """Change the running container's limit in place. Docker's reason when it
    refused, else None."""
    try:
        done = subprocess.run(
            ["docker", "update", *docker_args(Limit(mib, "session")), session],
            capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    return None if done.returncode == 0 else (done.stderr.strip() or "docker update failed")
