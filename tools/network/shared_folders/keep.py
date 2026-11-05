"""Which shared folders this machine keeps current (graph://0fba493b-78d
rule 8, R26).

A machine keeps every shared folder declared, by an
``autonomy.workspace.mount`` row with ``shared_folder``, by a workspace
whose sessions have run on it. "Has run on it" is the machine-homed
``autonomy.machine.workspace-run`` row, written at launch by
:func:`record_workspace_run`.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from tools.graph.schemas.machine_workspace_run import (
    SCHEMA_REVISION as RUN_REVISION,
    SET_ID as RUN_SET_ID,
)

logger = logging.getLogger(__name__)

MOUNT_SET_ID = "autonomy.workspace.mount"
MOUNT_REVISION = 3
#: A launch refreshes ``last_run_at`` at most this often (seconds).
RUN_REFRESH_S = 24 * 3600


def _ops():
    from tools.graph import ops
    return ops


def record_workspace_run(org: str, workspace_id: str, *, now: int | None = None,
                         read_key: Callable[..., Any] | None = None,
                         upsert: Callable[..., Any] | None = None) -> bool:
    """Record that a session of *org*'s *workspace_id* is launching here.

    Writes only when there is no row or its ``last_run_at`` is a day old.
    Returns whether it wrote. Never raises: a launch must not fail because
    this bookkeeping did (the folder simply is not kept until a later
    launch records it)."""
    if not org or not workspace_id:
        return False
    now = int(time.time() if now is None else now)
    key = f"{org}:{workspace_id}"
    try:
        read_key = read_key or _ops().read_set_key
        upsert = upsert or _ops().upsert_by_key
        row = read_key(RUN_SET_ID, key, org="machine", peers=[])
        stored = (row or {}).get("payload") or {}
        first = stored.get("first_run_at")
        last = stored.get("last_run_at")
        if isinstance(last, int) and now - last < RUN_REFRESH_S:
            return False
        upsert(RUN_SET_ID, RUN_REVISION, key, {
            "first_run_at": first if isinstance(first, int) and first <= now else now,
            "last_run_at": now,
        }, org="machine")
        return True
    except Exception:
        logger.warning("recording workspace run %s failed", key, exc_info=True)
        return False


@dataclass(frozen=True)
class KeptFolder:
    """One shared folder this machine keeps, and the mounts that declare it."""

    org: str
    folder_id: str
    mounts: tuple[str, ...] = field(default=())   # mount keys <workspace>:<name>


def workspaces_run_here(*, read_set: Callable[..., Any] | None = None
                        ) -> dict[str, set[str]]:
    """``{org: {workspace_id, ...}}`` from this machine's run records."""
    read_set = read_set or _ops().read_set
    out: dict[str, set[str]] = {}
    for member in getattr(read_set(RUN_SET_ID, org="machine", peers=[]), "members", []) or []:
        org, sep, workspace = str(getattr(member, "key", "")).partition(":")
        if sep and org and workspace:
            out.setdefault(org, set()).add(workspace)
    return out


def kept_folders(*, read_set: Callable[..., Any] | None = None
                 ) -> dict[tuple[str, str], KeptFolder]:
    """Every ``(org, folder_id)`` this machine keeps current.

    An org whose mount rows cannot be read here (no database for it on this
    machine) contributes nothing, and is logged rather than raised: one
    unreadable org must not stop the others' folders syncing."""
    read_set = read_set or _ops().read_set
    found: dict[tuple[str, str], list[str]] = {}
    for org, workspaces in sorted(workspaces_run_here(read_set=read_set).items()):
        try:
            members = read_set(MOUNT_SET_ID, org=org, peers=[],
                               target_revision=MOUNT_REVISION)
        except Exception:
            logger.warning("shared folders: mount rows of %s unreadable", org, exc_info=True)
            continue
        for member in getattr(members, "members", []) or []:
            key = str(getattr(member, "key", ""))
            payload = getattr(member, "payload", None)
            folder = payload.get("shared_folder") if isinstance(payload, dict) else None
            workspace = key.split(":", 1)[0]
            if isinstance(folder, str) and folder and workspace in workspaces:
                found.setdefault((org, folder), []).append(key)
    return {
        address: KeptFolder(address[0], address[1], tuple(sorted(keys)))
        for address, keys in found.items()
    }
