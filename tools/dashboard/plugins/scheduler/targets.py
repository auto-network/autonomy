"""The live :class:`~engine.Launcher`: starts a task's target through the
dashboard's existing paths and reads how it ended.

* ``agent_action`` → ``server.dispatch_scheduled_agent_action`` (the same
  member lookup and queue as ``POST /api/agent-actions/dispatch``); ended
  when its ``dispatch_runs`` row is terminal.
* ``job`` → ``jobs.start_run`` with the server's own launch, wait, cleanup
  and liveness functions (exactly ``POST /api/jobs/run``); a definition
  not signed by this dashboard's operator is refused there. Ended when its
  ``autonomy.job.run`` row says so.

The engine runs in a worker thread; an agent dispatch is a coroutine on
the dashboard's event loop, so it is submitted there and awaited.
"""
from __future__ import annotations

import asyncio
import logging

from tools.dashboard.plugins.scheduler.engine import Started

logger = logging.getLogger(__name__)

DISPATCH_TIMEOUT_S = 120
#: ``dispatched_by_session`` of every dispatch the scheduler makes: how a
#: finished run is recognised as the scheduler's own (no pipeline loops).
SCHEDULER_ORIGIN = "scheduler:"
#: dispatch_runs statuses that are still in flight.
IN_FLIGHT = frozenset({"QUEUED", "PREPARING", "RUNNING", "CANCELLING"})


class DashboardLauncher:
    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def start(self, org: str, task: str, pinned: dict, run_id: str, context: dict) -> Started:
        target = pinned.get("target") or {}
        if target.get("type") == "agent_action":
            return self._start_action(org, task, pinned, context)
        if target.get("type") == "job":
            return self._start_job(org, target["job"])
        return Started(ok=False, reason=f"unknown target type {target.get('type')!r}")

    def _start_action(self, org: str, task: str, pinned: dict, context: dict) -> Started:
        from tools.dashboard import server

        pin = context.get("action_pin")
        if not pin:
            return Started(ok=False, reason="the enabled definition carries no pinned agent "
                                            "action; enable the task again")
        coro = server.dispatch_scheduled_agent_action(
            target_org=org,
            member_key=pinned["target"]["action"],
            custom_input=context["custom_input"],
            dispatched_by_session=f"{SCHEDULER_ORIGIN}{task}",
            account=pinned.get("account") or "pool",
            action=pin,
        )
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            status, body = future.result(timeout=DISPATCH_TIMEOUT_S)
        except TimeoutError:
            # Cancelled, so no dispatch can appear later unlinked from this run.
            future.cancel()
            return Started(ok=False, reason=f"the dispatch did not answer in "
                                            f"{DISPATCH_TIMEOUT_S}s and was cancelled")
        account = body.get("account") if isinstance(body.get("account"), dict) else {}
        if status != 202:
            return Started(ok=False, reason=str(body.get("error") or f"HTTP {status}"),
                           account=account)
        return Started(ok=True, dispatch_run_id=str(body.get("run_id") or ""), account=account)

    def _start_job(self, org: str, job: str) -> Started:
        from tools.dashboard import jobs, server

        try:
            started = jobs.start_run(job, org, launch=server._launch_job, wait=jobs.docker_wait,
                                     cleanup=server._cleanup_job, alive=jobs.docker_alive)
        except jobs.JobRefused as exc:
            return Started(ok=False, reason=str(exc))
        return Started(ok=True, job_run=str(started.get("run") or ""))

    def outcome(self, org: str, run: dict) -> tuple[str, str] | None:
        if run.get("dispatch_run_id"):
            return dispatch_outcome(run["dispatch_run_id"])
        if run.get("job_run"):
            return job_outcome(org, run["job_run"])
        return ("failed", "the run names no started target")


def dispatch_outcome(run_id: str) -> tuple[str, str] | None:
    from agents import dispatch_db

    row = dispatch_db.get_run(run_id)
    if row is None:
        return ("failed", f"dispatch run {run_id} is gone")
    status = str(row.get("status") or "")
    if status in IN_FLIGHT:
        return None
    reason = str(row.get("reason") or "")
    return ("succeeded", reason) if status == "DONE" else ("failed", f"{status}: {reason}".strip())


def job_outcome(org: str, job_run: str) -> tuple[str, str] | None:
    from tools.dashboard import jobs

    row = jobs._stored_run(org, job_run)
    if row is None:
        return ("failed", f"job run {job_run} is not recorded")
    state = row.get("state")
    if state == "running":
        return None
    code = row.get("exit_code")
    return (("succeeded" if state == "succeeded" else "failed"),
            f"exit {code}" if code is not None else "")
