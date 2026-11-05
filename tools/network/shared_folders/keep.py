"""Which shared folders this machine keeps (graph://0fba493b-78d v12).

Every shared folder of every organization this machine syncs, in the
background -- unless it is disabled here. The folders are the
``autonomy.org.shared-folder`` rows; the organizations are the ones the
fleet-sync scheduler carries; the disabled ones are this machine's
``autonomy.machine.shared-folder-disabled`` rows (:class:`MachineDisabledFolders`).
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Iterable

from tools.graph.schemas.machine_shared_folder_disabled import (
    SCHEMA_REVISION as DISABLED_REVISION,
    SET_ID as DISABLED_SET_ID,
)
from tools.graph.schemas.shared_folder import SHARED_FOLDER_SET_ID, valid_folder_id

logger = logging.getLogger(__name__)


def synced_orgs() -> list[str]:
    """The organizations this machine syncs: the scheduler's org channels.
    None while fleet sync is not armed in this process."""
    try:
        from tools.network.fleet_sync_scheduler import dashboard_fleet_sync_service
        scheduler = dashboard_fleet_sync_service.scheduler
        if scheduler is None:
            return []
        return sorted(scheduler._org_channels())
    except Exception:
        logger.debug("shared folders: synced organizations unreadable", exc_info=True)
        return []


def org_folders(*, orgs: Callable[[], Iterable[str]] | None = None,
                read_set: Callable[..., Any] | None = None) -> set[tuple[str, str]]:
    """Every ``(org, folder_id)`` of the organizations this machine syncs.

    An org whose rows cannot be read here contributes nothing and is logged
    rather than raised: one unreadable org must not stop the others."""
    if read_set is None:
        from tools.graph import ops
        read_set = ops.read_set
    found: set[tuple[str, str]] = set()
    for org in (orgs or synced_orgs)():
        try:
            members = read_set(SHARED_FOLDER_SET_ID, org=org, peers=[])
        except Exception:
            logger.warning("shared folders: folder rows of %s unreadable", org, exc_info=True)
            continue
        for member in getattr(members, "members", []) or []:
            key = getattr(member, "key", None)
            if valid_folder_id(key):
                found.add((org, key))
    return found


class MachineDisabledFolders:
    """The folders disabled on this machine, in its own store. Without a
    machine store (a test, a node not yet set up) they are kept in memory
    and the log says so."""

    def __init__(self):
        self._memory: dict[tuple[str, str], dict] = {}

    def is_disabled(self, org: str, folder_id: str) -> bool:
        try:
            from tools.graph import ops
            return ops.read_set_key(DISABLED_SET_ID, f"{org}:{folder_id}",
                                    org="machine", peers=[]) is not None
        except Exception:
            return (org, folder_id) in self._memory

    def disable(self, org: str, folder_id: str, *, now: int) -> None:
        self._memory[(org, folder_id)] = {"disabled_at": now}
        try:
            from tools.graph import ops
            ops.upsert_by_key(DISABLED_SET_ID, DISABLED_REVISION, f"{org}:{folder_id}",
                              {"disabled_at": now}, org="machine")
        except Exception:
            logger.warning("shared folder %s/%s: disabled in memory only", org, folder_id,
                           exc_info=True)

    def enable(self, org: str, folder_id: str) -> None:
        self._memory.pop((org, folder_id), None)
        try:
            from tools.graph import ops, settings_ops
            row = ops.read_set_key(DISABLED_SET_ID, f"{org}:{folder_id}",
                                   org="machine", peers=[])
            if row and row.get("id"):
                settings_ops.remove_setting(row["id"], org="machine")
        except Exception:
            logger.warning("shared folder %s/%s: clearing the stored disable failed",
                           org, folder_id, exc_info=True)
