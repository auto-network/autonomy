"""What each session on this machine is running right now, for a live display.

A run reports itself about once a second while it lasts. Only the newest
report of each run is kept, in memory: this is the present, not a record.
A run disappears when it says it ended, or when it has said nothing for
``SILENT_S`` (its process was killed, or it cannot reach the dashboard), so a
display never shows work that may have stopped.
"""
from __future__ import annotations

import threading
import time

SILENT_S = 15
_LOCK = threading.Lock()
_RUNS: dict[tuple[str, str], dict] = {}


def report(session: str, run_id: str, kind: str, *, done: int = 0, total: int = 0, now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    with _LOCK:
        for k in [k for k, r in _RUNS.items() if now - r["at"] > SILENT_S]:
            del _RUNS[k]
        started = _RUNS.get((session, run_id), {}).get("started", now)
        _RUNS[(session, run_id)] = {"kind": kind, "done": min(done, total), "total": total,
                                    "started": started, "at": now}


def ended(session: str, run_id: str) -> None:
    with _LOCK:
        _RUNS.pop((session, run_id), None)


def of(session: str, run_id: str | None = None, now: float | None = None) -> dict | None:
    """The session's newest run, or *run_id* of it: {kind, done, total, age}."""
    now = time.monotonic() if now is None else now
    with _LOCK:
        mine = [(r["started"], r) for (s, run), r in _RUNS.items() if s == session and run_id in (None, "", run)]
        if not mine:
            return None
        r = max(mine, key=lambda x: x[0])[1]
        return {"kind": r["kind"], "done": r["done"], "total": r["total"], "age": max(0.0, now - r["at"])}


def current(now: float | None = None) -> dict[str, dict]:
    """``{session: {kind, done, total}}``: the newest run of each session that
    is still reporting."""
    now = time.monotonic() if now is None else now
    out: dict[str, dict] = {}
    with _LOCK:
        for (session, _run), r in sorted(_RUNS.items(), key=lambda kv: kv[1]["started"]):
            if now - r["at"] <= SILENT_S:
                out[session] = {k: r[k] for k in ("kind", "done", "total")}
    return out
