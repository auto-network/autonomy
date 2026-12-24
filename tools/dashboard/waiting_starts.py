"""Starts that wait for the image they start from (auto-glk3l).

On a new computer the session images take a while. A start that needs one
occupies nothing meanwhile: its row says ``waiting_image``, and here is looked
every few seconds whether the image is there (image_build_worker.look). Then
the start goes on; when the image can't be made, it ends with that reason.

The row is the memory. A dashboard that is started anew finds it, and what was
chosen for the start is kept beside it (dashboard_db.set_launch_choices); only
a start whose secrets were carried along by another member can't be gone on
with, since those are never written down. Going on, or ending, is one change
of the row that only one process can make: neither an old and a new dashboard
beside each other nor somebody who ended the session start it twice or late.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable

from tools.dashboard import api_auth, launch_failures
from tools.dashboard.session_lifecycle_worker import LifecycleJob, SessionLifecycleStateWriter

logger = logging.getLogger(__name__)

PHASE = "waiting_image"
LOOK_S = 3.0


class WaitingStarts:
    """*rebuild* makes a row's job anew, or says why it can't: ``(config,
    error)``. *look* says whether a job's image is there: True, False while it
    is being made, or raises. *enqueue* takes the job up again."""

    def __init__(self, *, writer: SessionLifecycleStateWriter, rows: Callable[[], list[dict]],
                 rebuild: Callable[[dict], tuple[dict | None, str | None]],
                 look: Callable[[dict], bool], enqueue: Callable[[LifecycleJob], bool]):
        self._writer, self._rows = writer, rows
        self._rebuild, self._look, self._enqueue = rebuild, look, enqueue
        self._jobs: dict[str, LifecycleJob] = {}
        #: A job is kept and its row changed, and rows and jobs are compared,
        #: each as one thing.
        self._both = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def wait(self, job: LifecycleJob) -> None:
        """*job*'s image isn't there yet: it is taken up again when it is. One
        that was ended meanwhile stays so: only a start under way can wait."""
        name = job.tmux_name
        with self._both:
            # A retry or a restart has done its first part: what is left is a start.
            self._jobs[name] = LifecycleJob("start", name, job.config)
            if not self._writer.transition(name, "LAUNCHING", phase=PHASE, cause="worker:" + PHASE,
                                           only_from=("LAUNCHING",)):
                self._jobs.pop(name, None)

    def look(self) -> None:
        """One look at every start that waits."""
        with self._both:
            rows = {row["tmux_name"]: row for row in self._rows()}
            for name in set(self._jobs) - set(rows):
                self._jobs.pop(name, None)  # ended, or gone on
        for name, row in rows.items():
            try:
                self._look_at(name, row)
            except Exception:  # noqa: BLE001 — the next look, and the other starts
                logger.exception("waiting_starts: looking at %s failed", name)

    def _look_at(self, name: str, row: dict) -> None:
        job = self._jobs.get(name)
        if job is None:
            try:
                config, error = self._rebuild(row)
            except api_auth.WorkspaceUnread:
                return  # the next look
            if config is None:
                self._end(name, reason=error or "", kind="wait-not-kept")
                return
            job = self._jobs[name] = LifecycleJob("start", name, config)
        try:
            there = self._look(job.config)
        except Exception as exc:  # noqa: BLE001 — it can't be made, or its workspace is gone
            self._end(name, reason=launch_failures.raw_reason(exc), **launch_failures.told(exc))
            return
        if not there or not self._writer.claim(name, PHASE, "requesting"):
            return
        self._jobs.pop(name, None)
        # Looked at just now: a renewal that waits must not make it wait again.
        job.config["image_looked_at"] = True
        if not self._enqueue(job):
            self.wait(job)

    def _end(self, name: str, **why) -> None:
        self._jobs.pop(name, None)
        if self._writer.claim(name, PHASE, "requesting"):
            self._writer.fail(name, phase="building_image", **why)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="waiting-starts", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(LOOK_S):
            try:
                self.look()
            except Exception:  # noqa: BLE001
                logger.exception("waiting_starts: the look failed")

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout)
