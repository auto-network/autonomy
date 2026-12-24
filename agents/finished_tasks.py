"""Tasks that ended and must not be started again by themselves.

The tracker says which tasks are approved. When it couldn't be told that one is
done, it goes on saying so, and every round would start the task anew, with
somebody's money. So a task that ended stands here until its tracker was seen to
know it: closed, or no longer approved. Kept in a file, for a restart.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from tools.data_paths import DATA_ROOT

PATH = DATA_ROOT / "dispatch-finished.json"
#: A tracker is asked about one of them, and told again, this often.
AGAIN_S = 300.0
#: The same in this process: a full disk must not cost a second run. While what
#: stands here couldn't be written down, nothing is started.
_here: dict[str, dict] = {}
_unwritten = False


def held() -> dict[str, dict]:
    """``{bead: {status, reason, looked_at}}``. A file that can't be read is no
    empty one: OSError or ValueError, and nothing may be started."""
    try:
        found = json.loads(PATH.read_text())
    except FileNotFoundError:
        found = {}
    if not isinstance(found, dict):
        raise ValueError(f"{PATH} holds no tasks")
    return {**found, **_here}


def _keep(rows: dict) -> None:
    global _unwritten
    _unwritten = True
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_name(PATH.name + ".tmp")
    tmp.write_text(json.dumps(rows, indent=1, sort_keys=True))
    os.replace(tmp, PATH)
    _here.clear()
    _here.update(rows)
    _unwritten = False


def hold(bead_id: str, status: str, reason: str) -> None:
    """*bead_id* ended with *status*; it isn't started until its tracker knows."""
    global _unwritten
    _here[bead_id] = {"status": status, "reason": reason[:2000], "looked_at": 0.0}
    _unwritten = True
    try:
        _keep(held())
    except (OSError, ValueError) as exc:
        print(f"  WARNING: that {bead_id} ended couldn't be written down; nothing is started until it is: {exc}", file=sys.stderr)


def without_finished(ready: list[dict], *, still_waits, tell_again) -> list[dict]:
    """*ready* without the tasks that ended. ``still_waits(bead)``: whether the
    tracker still has it open and approved, None when it can't be asked. One
    that it knows about is forgotten here, so a person can approve it anew."""
    rows, now, looked = held(), time.time(), False
    for bead_id, row in list(rows.items()):
        if now - float(row.get("looked_at") or 0) < AGAIN_S:
            continue
        looked, waits = True, still_waits(bead_id)
        if waits is False:
            del rows[bead_id]
            _here.pop(bead_id, None)
            continue
        rows[bead_id] = {**row, "looked_at": now}
        if waits:
            print(f"  {bead_id} is done, but couldn't be closed. It won't be started again.", file=sys.stderr)
            tell_again(bead_id, row.get("status") or "DONE", row.get("reason") or "")
            rows[bead_id] = {**row, "looked_at": now}
    if looked or _unwritten:
        _keep(rows)
    return [b for b in ready if b.get("id") not in rows]
