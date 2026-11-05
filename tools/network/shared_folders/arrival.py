"""Shared-folder row arrivals: the wake signal a folder service reacts to
(graph://0fba493b-78d v6, "Synchronization and the folder service").

A folder service must act in the round a head row reaches its machine, not
on a timer. Rows reach a machine two ways, and both end here:

- **by fleet sync**: the scheduler's post-materialization hook
  (``fleet_sync_scheduler.set_settings_materialization_hook``) hands the
  dashboard payload-free addresses of every row a round applied, and the
  dashboard passes them to :func:`on_settings_materialized`;
- **by a local write**: the host that ran a commit writes the head row on
  its own machine, and the dashboard's settings emit hook passes that row's address
  to :func:`on_local_setting_changed`.

Either way, observers receive an :class:`Arrival`: which folders' rows
changed and whether some changes may have gone unnamed (``gap``, when a
round overflowed the hook's address limit or was a bootstrap sweep). An
arrival is a wake hint and carries no payload; the observer re-reads the
rows it cares about, so a missed or duplicated hint costs a round, never
correctness. Observer failure never reaches the caller: the sync worker
and the settings writer must not fail because a folder service did.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Callable, Iterable

from tools.graph.schemas.shared_folder import (
    SHARED_FOLDER_HEAD_SET_ID,
    SHARED_FOLDER_SET_ID,
    SHARED_FOLDER_SET_IDS,
)

logger = logging.getLogger(__name__)

#: Sets whose change can change WHICH folders this machine keeps: a mount
#: row naming a folder, or a record that a workspace ran here.
KEPT_SET_IDS = ("autonomy.workspace.mount", "autonomy.machine.workspace-run")


@dataclass(frozen=True, slots=True)
class Arrival:
    """Which shared folders' rows changed in one round.

    ``heads`` and ``folders`` are folder ids whose head row or folder row
    arrived. ``gap`` means the round may also have changed rows it did not
    name, so an observer must re-read every folder it keeps. ``source`` is
    ``"sync"`` or ``"local"``.
    """

    heads: frozenset[str]
    folders: frozenset[str]
    gap: bool
    source: str
    #: The kept set may have changed (a mount or workspace-run row arrived).
    kept_changed: bool = False

    @property
    def folder_ids(self) -> frozenset[str]:
        return self.heads | self.folders


Observer = Callable[[Arrival], object]

_lock = threading.Lock()
_observers: list[Observer] = []


def observe(observer: Observer) -> Callable[[], None]:
    """Register *observer* for every arrival; returns its unregister call."""
    if not callable(observer):
        raise TypeError("shared-folder arrival observer must be callable")
    with _lock:
        _observers.append(observer)

    def _unregister() -> None:
        with _lock:
            try:
                _observers.remove(observer)
            except ValueError:
                pass

    return _unregister


def arrival_from(addresses: Iterable[object] = (), *, gap: bool = False,
                 source: str = "sync") -> Arrival | None:
    """The :class:`Arrival` named by Settings *addresses*, or None when no
    shared-folder row is among them and there is no gap."""
    heads: set[str] = set()
    folders: set[str] = set()
    kept_changed = False
    for address in addresses or ():
        set_id = getattr(address, "set_id", None)
        key = getattr(address, "key", None)
        if set_id in KEPT_SET_IDS:
            kept_changed = True
            continue
        if set_id not in SHARED_FOLDER_SET_IDS or not isinstance(key, str):
            continue
        (heads if set_id == SHARED_FOLDER_HEAD_SET_ID else folders).add(key)
    if not heads and not folders and not gap and not kept_changed:
        return None
    return Arrival(frozenset(heads), frozenset(folders), bool(gap), source,
                   kept_changed or bool(gap))


def notify(arrival: Arrival) -> None:
    """Deliver *arrival* to every observer, synchronously, in the caller's
    thread. Observers must hand real work off (the folder service queues a
    pass on its own loop); a raising observer is logged and skipped."""
    with _lock:
        observers = list(_observers)
    for observer in observers:
        try:
            observer(arrival)
        except Exception:
            logger.warning("shared-folder arrival observer failed", exc_info=True)


def on_settings_materialized(addresses: Iterable[object] = (), gap: bool = False,
                             *, broadcast: Callable[[str, dict], object] | None = None,
                             ) -> Arrival | None:
    """The fleet-sync materialization hook's shared-folder step.

    Wakes observers when a round applied a folder or head row (or may have:
    ``gap``), and, through *broadcast*, tells open pages each set changed,
    as a local write would (sync applies rows without the settings emit
    hook). Returns the arrival delivered, for the caller's logging and tests.
    """
    arrival = arrival_from(addresses, gap=gap, source="sync")
    if arrival is None:
        return None
    notify(arrival)
    if broadcast is not None:
        for set_id, keys in ((SHARED_FOLDER_SET_ID, arrival.folders),
                             (SHARED_FOLDER_HEAD_SET_ID, arrival.heads)):
            if keys or (arrival.gap and arrival.source == "sync"):
                try:
                    broadcast("setting.changed", {
                        "set_id": set_id, "operation": "sync",
                        "keys": sorted(keys),
                    })
                except Exception:
                    logger.warning("shared-folder sync notice failed", exc_info=True)
    return arrival


def on_local_setting_changed(set_id: object, key: object) -> Arrival | None:
    """The settings emit hook's shared-folder step: a row written on this
    machine (a commit's head, or a mount or workspace-run row) wakes this machine's folder
    service in the same way a synced one does."""
    if (set_id not in SHARED_FOLDER_SET_IDS and set_id not in KEPT_SET_IDS) \
            or not isinstance(key, str):
        return None
    arrival = arrival_from(
        (_Address(set_id, key),), source="local",
    )
    if arrival is not None:
        notify(arrival)
    return arrival


@dataclass(frozen=True, slots=True)
class _Address:
    set_id: str
    key: str
