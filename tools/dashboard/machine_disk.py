"""Once an hour: how much disk this machine has left, kept for the operator's
front page (autonomy.machine.disk, graph://72807b3c-4b8).

Measuring must never get in anything's way. A machine whose disk is full
cannot write its row either; its last one then says when it last reported.
"""

from __future__ import annotations

import logging
import os
import shutil
import time
from datetime import datetime, timezone

from tools.graph.schemas.machine_disk import KEEP_DAYS, SCHEMA_REVISION, SET_ID

logger = logging.getLogger(__name__)

STORE = "personal"
INTERVAL_S = 3600.0
_GIB = 1024 ** 3
_DAY_S = 86400.0

#: The pace is measured over at most this long, and not before this long.
PACE_WINDOW_S = 14 * _DAY_S
PACE_MIN_S = 3 * _DAY_S

_last_failure: str | None = None


def measure(paths: tuple[str, ...] | None = None) -> tuple[int, int]:
    """(free, total) bytes of the fuller of the disk with the data root and
    the one Docker writes containers to. The dashboard's own root file system
    is a container's, so its figures are Docker's disk."""
    if paths is None:
        from tools.data_paths import DATA_ROOT
        paths = (os.fspath(DATA_ROOT), "/")
    disks = [shutil.disk_usage(p) for p in paths]
    fullest = min(disks, key=lambda d: d.free / d.total)
    return fullest.free, fullest.total


def days_left(free: int, total: int, at: float, earlier: list[dict]) -> float | None:
    """Days until the disk is full at the pace of the last two weeks. None
    when it isn't filling, or was not measured for long enough to say.
    *earlier*: this machine's rows; one of another disk size is another disk."""
    since = [r for r in earlier if r["total_bytes"] == total
             and PACE_MIN_S <= at - r["measured_at"] <= PACE_WINDOW_S]
    if not since:
        return None
    first = min(since, key=lambda r: r["measured_at"])
    used = first["free_bytes"] - free
    if used <= 0:
        return None
    return free / (used / (at - first["measured_at"])) / _DAY_S


def is_low(free: int, total: int, left: float | None, was_low: bool) -> bool:
    """Under a tenth free, or under 100 GB that fills within 30 days. Once
    low, it takes a margin to be fine again, so the line doesn't come and go."""
    share, gib, soon = (0.12, 120, 45) if was_low else (0.10, 100, 30)
    return free < share * total or (free < gib * _GIB and left is not None and left < soon)


def _own_rows(machine: str) -> list:
    from tools.graph import settings_ops
    return [m for m in settings_ops.read_set(SET_ID, org=STORE, peers=[]).members
            if m.key.partition(":")[2] == machine]


def record(now: float | None = None) -> dict | None:
    """Measure, and keep it as today's row. None before this machine has an id."""
    from tools.dashboard.tokens_rollup import machine_identity
    from tools.graph import ops, settings_ops

    machine = machine_identity()
    if not machine:
        return None
    at = time.time() if now is None else now
    free, total = measure()
    # Its own rows only, each by its id: with a wrong clock a machine would
    # otherwise take the other machines' history with it, on all of them. A
    # row it wrote itself while its clock was ahead would stay its newest.
    earlier, gone = [], []
    for m in _own_rows(machine):
        age = at - m.payload["measured_at"]
        (earlier if -INTERVAL_S <= age <= KEEP_DAYS * _DAY_S else gone).append(m)
    rows = [dict(m.payload) for m in earlier]
    newest = max(rows, key=lambda r: r["measured_at"], default=None)
    row = {"free_bytes": free, "total_bytes": total, "measured_at": at,
           "low": is_low(free, total, days_left(free, total, at, rows),
                         bool(newest and newest["low"] and newest["total_bytes"] == total))}
    today = datetime.fromtimestamp(at, timezone.utc)
    key = f"{today:%Y-%m-%d}:{machine}"
    ops.upsert_by_key(SET_ID, SCHEMA_REVISION, key, row, org=STORE)
    for m in gone:
        if m.key != key:                    # updated in place, just now
            settings_ops.remove_setting(m.id, org=STORE)
    return row


def tick() -> None:
    """:func:`record` for the poller: a failure is one log line, said again
    only when it changes, and never an exception."""
    global _last_failure
    try:
        record()
        _last_failure = None
    except Exception as exc:  # noqa: BLE001 — a full disk fails in many ways
        said = f"{type(exc).__name__}: {exc}"
        if said != _last_failure:
            logger.warning("machine_disk: free disk not recorded: %s", said)
        _last_failure = said
