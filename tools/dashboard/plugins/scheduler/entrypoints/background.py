"""The scheduler's one background task, run by the plugin supervisor in
every dashboard while the plugin is enabled.

Each pass (in a worker thread, never on the event loop): fire due slots,
start pipelines for new finished dispatch runs, settle finished runs. The
pass then sleeps until the earliest next slot of this host's tasks, at
most :data:`SETTLE_S`, and wakes early when a scheduler Setting changes.
Dashboard events (``session:ended``, ``setting.changed``) start pipelines
as they arrive.

Cost: a pass reads the enable rows of each org (tens of rows), the
running runs (an indexed ``status`` read: only in-flight runs) and the
``dispatch_runs`` rows completed since the last pass.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from datetime import datetime, timezone

from tools.dashboard.plugins.scheduler import machines
from tools.dashboard.plugins.scheduler.engine import SCHEDULER_ORIGIN, Engine
from tools.dashboard.plugins.scheduler.store import SettingsStore
from tools.dashboard.plugins.scheduler.targets import DashboardLauncher

logger = logging.getLogger(__name__)

SETTLE_S = 30.0
IDENTITY_RETRY_S = 60.0
MIN_SLEEP_S = 1.0


def _now() -> datetime:
    return datetime.now(timezone.utc)


class FinishedRuns:
    """``run_finished`` events: dispatch runs that reached a terminal
    status since the cursor (which starts at the task's start, so a
    restart never replays old runs as new)."""

    # >= with the ids already seen at the cursor's second: completed_at has
    # one-second resolution, so a run committed after a poll in the same
    # second as the cursor would otherwise never be seen.
    TERMINAL_SQL = ("SELECT id, status, kind, librarian_type, agentic_source_id, bead_id, "
                    "completed_at FROM dispatch_runs WHERE completed_at IS NOT NULL "
                    "AND completed_at >= ? AND status NOT IN "
                    "('QUEUED','PREPARING','RUNNING','CANCELLING') ORDER BY completed_at")

    def __init__(self) -> None:
        self.cursor = _now().strftime("%Y-%m-%d %H:%M:%S")
        self._at_cursor: set[str] = set()

    def poll(self) -> list[tuple[str | None, dict]]:
        from agents import dispatch_db
        try:
            conn = dispatch_db._get_conn()
        except Exception:
            return []
        conn.row_factory = sqlite3.Row
        try:
            rows = [dict(r) for r in conn.execute(self.TERMINAL_SQL, (self.cursor,)).fetchall()]
        except sqlite3.Error:
            return []
        finally:
            conn.close()
        out = []
        for row in rows:
            at, ident = str(row["completed_at"]), str(row["id"])
            if at == self.cursor and ident in self._at_cursor:
                continue
            if at > self.cursor:
                self.cursor, self._at_cursor = at, set()
            self._at_cursor.add(ident)
            out.append(describe_finished(row))
        return out


def describe_finished(row: dict) -> tuple[str | None, dict]:
    """``(org, fields)`` of one finished dispatch run. *action* is the
    agent action's member key, ``librarian:<type>``, or ``bead``;
    *lineage* is where the run came from (:func:`lineage`)."""
    org = None
    action = "bead"
    if row.get("kind") == "agentic" and row.get("agentic_source_id"):
        ident = _agentic_identity(row["agentic_source_id"])
        action = str(ident.get("member_key") or "agentic")
        org = ident.get("target_org") or ident.get("org")
    elif row.get("librarian_type"):
        action = f"librarian:{row['librarian_type']}"
    if org is None and row.get("bead_id"):
        org = _bead_org(str(row["bead_id"]))
    run_id = str(row["id"])
    return org, {"run_id": run_id, "status": str(row.get("status") or ""),
                 "action": action, "org": org or "", "bead_id": str(row.get("bead_id") or ""),
                 "lineage": lineage(run_id)}


def _agentic_identity(source_id: str) -> dict:
    try:
        from tools.dashboard.server import _resolve_agentic_identity
        return _resolve_agentic_identity(source_id) or {}
    except Exception:
        return {}


LINEAGE_DEPTH = 8


def lineage(start: str) -> list[str]:
    """Where *start* (a dispatch run, a session, a job holder) came from:
    itself, then the session that dispatched it, then the one that
    dispatched that, ... ending at a ``scheduler:<task>`` origin, a human
    (``dashboard``) or a name with no dispatch row. The engine reads this
    to keep a task's own chain of work from triggering it again (security
    review, 2026-11-28)."""
    from agents import dispatch_db

    chain: list[str] = []
    current = str(start or "")
    for _ in range(LINEAGE_DEPTH):
        if not current or current in chain:
            break
        chain.append(current)
        if current.startswith(SCHEDULER_ORIGIN) or current == "dashboard":
            break
        try:
            row = dispatch_db.get_run(current) or {}
        except Exception:
            break
        source = row.get("agentic_source_id")
        if not source:
            break
        current = str(_agentic_identity(source).get("dispatched_by_session") or "")
    return chain


def _bead_org(bead_id: str) -> str | None:
    try:
        from tools.dashboard.dao import beads as dao_beads
        bead = dao_beads.get_bead(bead_id) or {}
    except Exception:
        return None
    for label in bead.get("labels") or []:
        if isinstance(label, str) and label.startswith("org:"):
            return label[4:]
    return None


def _epoch() -> int:
    try:
        from tools.dashboard.event_bus import current_server_epoch
        return current_server_epoch()
    except Exception:
        return 0


def event_from_bus(topic: str, data, sequence) -> tuple[str, str | None, dict] | None:
    """``(event, org, fields)`` for a bus message a pipeline can start on.
    Sequence 0 is the bus replaying its cached state to a new subscriber,
    not a live event: it starts nothing."""
    if not isinstance(data, dict) or not sequence:
        return None
    if topic == "session:ended":
        project = str(data.get("project") or "").strip("[]")
        session = str(data.get("tmux_session") or "")
        return "session_ended", data.get("org"), {
            "session": session, "project": project,
            "session_type": str(data.get("session_type") or ""),
            "lineage": lineage(session)}
    if topic == "setting.changed":
        set_id = str(data.get("set_id") or "")
        if set_id.startswith("scheduler."):
            return None
        return "setting_changed", data.get("org"), {
            "set_id": set_id, "key": str(data.get("key") or ""),
            "operation": str(data.get("operation") or ""),
            "change_id": f"{set_id}:{data.get('key')}:{data.get('operation')}:"
                         f"{_epoch()}:{sequence}"}
    return None


async def run_scheduler() -> None:
    from tools.dashboard.event_bus import event_bus

    machine = await asyncio.to_thread(machines.local_pub)
    while not machine:
        logger.warning("scheduler: this machine has no fleet identity yet; nothing fires "
                       "here (checking again in %ds)", int(IDENTITY_RETRY_S))
        await asyncio.sleep(IDENTITY_RETRY_S)
        machine = await asyncio.to_thread(machines.local_pub)
    engine = Engine(SettingsStore(), DashboardLauncher(asyncio.get_running_loop()),
                    machine=machine)
    finished = FinishedRuns()
    wake = asyncio.Event()
    queue = event_bus.subscribe(client_id="scheduler")

    async def listen() -> None:
        while True:
            topic, data, sequence = await queue.get()
            if topic == "setting.changed" and isinstance(data, dict) \
                    and str(data.get("set_id") or "").startswith("scheduler."):
                wake.set()
                continue
            if topic not in ("session:ended", "setting.changed"):
                continue
            # Off the event loop: recognising the scheduler's own sessions
            # reads the dispatch database.
            found = await asyncio.to_thread(event_from_bus, topic, data, sequence)
            if found is None:
                continue
            event, org, fields = found
            try:
                await asyncio.to_thread(engine.on_event, event, fields, org=org, now=_now())
            except Exception:
                logger.exception("scheduler: event %s failed", event)

    def one_pass() -> datetime | None:
        now = _now()
        engine.tick(now)
        for org, fields in finished.poll():
            engine.on_event("run_finished", fields, org=org, now=now)
        engine.settle(now)
        return engine.next_wake(now)

    listener = asyncio.create_task(listen(), name="scheduler-events")
    try:
        while True:
            try:
                nxt = await asyncio.to_thread(one_pass)
            except Exception:
                logger.exception("scheduler: pass failed")
                nxt = None
            sleep = SETTLE_S
            if nxt is not None:
                sleep = max(MIN_SLEEP_S, min(SETTLE_S, (nxt - _now()).total_seconds()))
            wake.clear()
            try:
                await asyncio.wait_for(wake.wait(), timeout=sleep)
            except asyncio.TimeoutError:
                pass
    finally:
        listener.cancel()
        event_bus.unsubscribe(queue)


def tasks():
    return [run_scheduler]
