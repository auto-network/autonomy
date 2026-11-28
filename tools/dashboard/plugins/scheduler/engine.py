"""The scheduler engine: fires due slots, starts pipelines on events and
settles finished runs. One instance runs in each dashboard (the plugin's
background task); it acts only for tasks whose enabled host is its own
machine, so a task runs on exactly one machine of the organization.

Exactly once (plan of record graph://8ecaf8ed-131 §6, fire path):

1. the task's enable row exists, is enabled, and names THIS host;
2. the slot is newer than the host's ``last_slot`` (or the event id is not
   among the host's ``seen_events``);
3. the previous run of the task is not still running (else ``missed``,
   reason ``overlap``);
4. ``last_slot`` / ``seen_events`` are written BEFORE the run is created;
5. the run row is written, then the target is started from the PINNED
   definition (the one a human enabled), never the current draft.

Storage and launching are injected (:class:`Store`, :class:`Launcher`), so
the simulator and the tests drive this exact code with a fake clock.
"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Protocol

from tools.dashboard.plugins.scheduler import model

logger = logging.getLogger(__name__)

SEEN_EVENTS_KEPT = 200
#: ``dispatched_by_session`` of every dispatch the scheduler makes.
SCHEDULER_ORIGIN = "scheduler:"
DEFAULT_MAX_RUNS_PER_HOUR = model.DEFAULT_MAX_RUNS_PER_HOUR
#: A run with no started target yet is left alone this long (its start
#: may still be in flight on another thread).
STARTING_GRACE = timedelta(minutes=10)


def iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(value: str) -> datetime | None:
    try:
        out = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return out if out.tzinfo else out.replace(tzinfo=timezone.utc)


class Store(Protocol):
    """Where tasks, enablement, fire state and runs live."""

    def orgs(self) -> list[str]: ...
    def tasks(self, org: str) -> dict[str, dict]: ...
    def enables(self, org: str) -> dict[str, dict]:
        """Only the enable rows whose signature verifies to THIS dashboard's
        operator: the set is org-homed and replicates from every member, so
        a row another member wrote naming this machine never runs here."""
        ...
    def fire_state(self, org: str, task: str) -> dict: ...
    def put_fire_state(self, org: str, task: str, payload: dict) -> None: ...
    def runs(self, org: str, task: str) -> dict[str, dict]: ...
    def running(self, org: str) -> dict[str, dict]: ...
    def all_runs(self, org: str) -> dict[str, dict]: ...
    def put_run(self, org: str, key: str, payload: dict) -> None: ...


@dataclass
class Started:
    """What a target start returned."""
    ok: bool
    reason: str = ""
    dispatch_run_id: str = ""
    job_run: str = ""
    job_holder: str = ""
    account: dict = field(default_factory=dict)


class Launcher(Protocol):
    """Starts a target and reports how a started one ended."""

    def start(self, org: str, task: str, pinned: dict, run_id: str,
              context: dict) -> Started: ...

    def outcome(self, org: str, run: dict) -> tuple[str, str] | None:
        """``(status, reason)`` once the run's target has ended, else None."""
        ...


def _render_input(pinned: dict, task: str, run_id: str, trigger: str,
                  event: dict | None) -> str:
    """What an agent action receives as ``custom_input``: the task's own
    text, then the scheduler's context as JSON. Event fields are data the
    event carried, marked untrusted (plan §3: collected items travel only
    as untrusted)."""
    text = str((pinned.get("target") or {}).get("input") or "").strip()
    ctx: dict = {"scheduler": {"task": task, "run_id": run_id, "trigger": trigger}}
    if event is not None:
        ctx["untrusted_event"] = event
    return (text + "\n\n---\n" if text else "") + json.dumps(ctx, sort_keys=True)


class Engine:
    def __init__(self, store: Store, launcher: Launcher, *, machine: str) -> None:
        self.store = store
        self.launcher = launcher
        self.machine = machine
        # One act at a time: events, slots and settling run on different
        # worker threads, and a run row is read-modified-written.
        self._lock = threading.RLock()

    # ── what is mine ───────────────────────────────────────────────────

    def _mine(self, org: str) -> list[tuple[str, dict]]:
        """``[(task id, enable row)]`` enabled on this host in *org*."""
        out = []
        for task, row in sorted(self.store.enables(org).items()):
            if row.get("enabled") and row.get("host") == self.machine and row.get("pinned"):
                out.append((task, row))
        return out

    # ── schedules ──────────────────────────────────────────────────────

    def tick(self, now: datetime) -> list[str]:
        """Fire every due slot of this host's scheduled tasks. Returns the
        run keys written (fired or missed)."""
        with self._lock:
            return self._tick(now)

    def _tick(self, now: datetime) -> list[str]:
        written: list[str] = []
        for org in self.store.orgs():
            for task, row in self._mine(org):
                pinned = row["pinned"]
                trigger = pinned.get("trigger") or {}
                if trigger.get("kind") != "schedule":
                    continue
                try:
                    written += self._tick_task(org, task, row, trigger, now)
                except Exception:
                    logger.exception("scheduler: %s/%s tick failed", org, task)
        return written

    def _tick_task(self, org: str, task: str, row: dict, trigger: dict,
                   now: datetime) -> list[str]:
        state = dict(self.store.fire_state(org, task) or {})
        enabled_at = parse_iso(row.get("fire_after") or row.get("enabled_at")) or now
        slot, missed = model.due(trigger, now, last_slot=state.get("last_slot") or None,
                                 enabled_at=enabled_at)
        if slot is None and not missed:
            return []
        newest = slot or missed[-1]
        # Step 4: the slot is recorded before anything runs.
        state["last_slot"] = model.slot_id(newest)
        if slot is not None:
            state["last_fired_at"] = iso(now)
        self.store.put_fire_state(org, task, state)
        written = []
        for m in missed:
            written.append(self._record(org, task, row, now, run_id=model.run_id_for_slot(task, m),
                                        trigger=f"slot {model.slot_id(m)}", status="missed",
                                        reason="past its grace period (the host was down or busy)"))
        if slot is not None:
            written.append(self._fire(org, task, row, now, run_id=model.run_id_for_slot(task, slot),
                                      trigger=f"slot {model.slot_id(slot)}", event=None,
                                      state=state))
        return written

    # ── events ─────────────────────────────────────────────────────────

    def on_event(self, event: str, fields: dict, *, org: str | None,
                 now: datetime) -> list[str]:
        """Start every pipeline of *org* on this host that *event* matches.
        An event with no organization starts nothing: a pipeline sees only
        its own organization's events."""
        if not org or event not in model.EVENTS:
            return []
        ident = model.event_id(event, fields)
        if ident is None:
            return []
        with self._lock:
            return self._on_event(event, fields, org, ident, now)

    def _on_event(self, event: str, fields: dict, org: str, ident: str,
                  now: datetime) -> list[str]:
        written = []
        chain = None
        for task, row in self._mine(org):
            trigger = row["pinned"].get("trigger") or {}
            if not model.event_matches(trigger, event, fields):
                continue
            if chain is None:
                chain = self._chain_tasks(org, fields.get("lineage") or [])
            if task in chain:
                # The event was caused by this task's own work (a run it
                # dispatched, or anything launched from one, however deep):
                # it never triggers the task again.
                continue
            state = dict(self.store.fire_state(org, task) or {})
            seen = list(state.get("seen_events") or [])
            token = f"{event}:{ident}"
            if token in seen:
                continue
            state["seen_events"] = (seen + [token])[-SEEN_EVENTS_KEPT:]
            state["last_fired_at"] = iso(now)
            self.store.put_fire_state(org, task, state)
            written.append(self._fire(org, task, row, now,
                                      run_id=model.run_id_for_event(task, event, ident),
                                      trigger=f"event {event} {ident}", event=dict(fields),
                                      state=state, caused_by=sorted(chain)))
        return written

    def _chain_tasks(self, org: str, lineage: list) -> set[str]:
        """The tasks whose runs caused an event, given its *lineage*: the
        run, session or job holder it came from, then whoever launched that,
        and so on (background.lineage). A ``scheduler:<task>`` origin names a
        task; a dispatch run or job holder one of our runs started names its
        task, and that run's own ``caused_by`` carries the chain further."""
        index: dict[str, tuple[str, list]] = {}
        for key, run in self.store.all_runs(org).items():
            task = key.split(":", 1)[0]
            for ref in (run.get("dispatch_run_id"), run.get("job_holder")):
                if ref:
                    index[ref] = (task, list(run.get("caused_by") or []))
        found: set[str] = set()
        for ref in lineage:
            ref = str(ref)
            if ref.startswith(SCHEDULER_ORIGIN):
                found.add(ref[len(SCHEDULER_ORIGIN):].split(":", 1)[0])
            elif ref in index:
                task, caused = index[ref]
                found.add(task)
                found.update(caused)
        return found

    # ── firing ─────────────────────────────────────────────────────────

    def _record(self, org: str, task: str, row: dict, now: datetime, *, run_id: str,
                trigger: str, status: str, reason: str = "", **extra) -> str:
        pinned = row.get("pinned") or {}
        key = self._free_key(org, task, now)
        payload = {
            "run_id": run_id, "status": status, "trigger": trigger, "host": self.machine,
            "task_sha256": row.get("task_sha256", ""),
            "target": model.describe_target(pinned.get("target") or {}, pinned.get("account")),
            "enabled_by": _enabled_by(row),
            "reason": reason,
            "log": [{"at": iso(now), "text": reason or status}],
            **extra,
        }
        if status in model.TERMINAL:
            payload["ended_at"] = iso(now)
        self.store.put_run(org, key, payload)
        return key

    def _started_in_last_hour(self, org: str, task: str, now: datetime) -> int:
        """Runs of *task* that actually started (not missed or refused) in
        the hour before *now*."""
        count = 0
        for run in self.store.runs(org, task).values():
            if run.get("status") in ("missed", "refused"):
                continue
            at = parse_iso(((run.get("log") or [{}])[0]).get("at"))
            if at is not None and now - at < timedelta(hours=1):
                count += 1
        return count

    def _free_key(self, org: str, task: str, now: datetime) -> str:
        """A run key not yet used (two runs in one second get +1s)."""
        existing = self.store.runs(org, task)
        at = now
        while model.run_key(task, at) in existing:
            at = at + timedelta(seconds=1)
        return model.run_key(task, at)

    def _fire(self, org: str, task: str, row: dict, now: datetime, *, run_id: str,
              trigger: str, event: dict | None, state: dict,
              caused_by: list | None = None) -> str:
        pinned = row["pinned"]
        limit = int(pinned.get("max_runs_per_hour") or DEFAULT_MAX_RUNS_PER_HOUR)
        started = self._started_in_last_hour(org, task, now)
        if started >= limit:
            return self._record(org, task, row, now, run_id=run_id, trigger=trigger,
                                status="missed", caused_by=list(caused_by or []),
                                reason=f"rate limit: {started} runs started in the last hour "
                                       f"(the task allows {limit})")
        # A slot whose previous run is still going is skipped (plan §1 row
        # 12: overlap is fixed at skip). An event is never skipped: each
        # event is its own piece of work (a finished run to review).
        running = [k for k, r in self.store.runs(org, task).items()
                   if r.get("status") == "running"] if event is None else []
        if running:
            return self._record(org, task, row, now, run_id=run_id, trigger=trigger,
                                status="missed",
                                reason=f"overlap: the previous run {running[-1]} is still running")
        key = self._record(org, task, row, now, run_id=run_id, trigger=trigger,
                           status="running", reason="started", caused_by=list(caused_by or []))
        context = {"custom_input": _render_input(pinned, task, run_id, trigger, event),
                   "run_key": key, "action_pin": row.get("action_pin") or {}}
        try:
            started = self.launcher.start(org, task, pinned, run_id, context)
        except Exception as exc:
            logger.exception("scheduler: %s/%s start failed", org, task)
            started = Started(ok=False, reason=f"start failed: {type(exc).__name__}: {exc}")
        run = dict(self.store.runs(org, task).get(key) or {})
        log = list(run.get("log") or [])
        if started.ok:
            what = started.dispatch_run_id or started.job_run
            log.append({"at": iso(now), "text": f"target started: {what}"})
            run.update(dispatch_run_id=started.dispatch_run_id, job_run=started.job_run,
                       job_holder=started.job_holder, account=started.account, log=log)
        else:
            log.append({"at": iso(now), "text": f"refused: {started.reason}"})
            run.update(status="refused", reason=started.reason, ended_at=iso(now),
                       account=started.account, log=log)
        self.store.put_run(org, key, run)
        state["last_run"] = key
        self.store.put_fire_state(org, task, state)
        return key

    # ── settling ───────────────────────────────────────────────────────

    def settle(self, now: datetime) -> list[str]:
        """Close every running run this host started whose target ended."""
        with self._lock:
            return self._settle(now)

    def _settle(self, now: datetime) -> list[str]:
        closed = []
        for org in self.store.orgs():
            for key, run in sorted(self.store.running(org).items()):
                if run.get("host") != self.machine or run.get("status") != "running":
                    continue
                if not run.get("dispatch_run_id") and not run.get("job_run"):
                    started = parse_iso(((run.get("log") or [{}])[0]).get("at"))
                    if started is not None and now - started < STARTING_GRACE:
                        continue          # still being started
                    outcome = ("failed", "its target never started")
                else:
                    outcome = None
                try:
                    outcome = outcome or self.launcher.outcome(org, run)
                except Exception:
                    logger.exception("scheduler: outcome of %s/%s failed", org, key)
                    continue
                if outcome is None:
                    continue
                status, reason = outcome
                log = list(run.get("log") or [])
                log.append({"at": iso(now), "text": f"{status}: {reason}" if reason else status})
                run.update(status=status, reason=reason, ended_at=iso(now), log=log)
                self.store.put_run(org, key, run)
                closed.append(key)
        return closed

    # ── pacing ─────────────────────────────────────────────────────────

    def next_wake(self, now: datetime) -> datetime | None:
        """The earliest next slot among this host's scheduled tasks."""
        best = None
        for org in self.store.orgs():
            for _task, row in self._mine(org):
                nxt = model.next_slot(row["pinned"].get("trigger") or {}, now)
                if nxt is not None and (best is None or nxt < best):
                    best = nxt
        return best


def _enabled_by(row: dict) -> str:
    for entry in reversed(row.get("history") or []):
        if entry.get("act") == "enabled":
            return str(entry.get("by") or "")
    return ""
