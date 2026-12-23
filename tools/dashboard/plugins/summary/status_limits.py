"""When the project status job may run: the limits, enforced in code.

The operator wants the statuses kept current, so the writer slows down and
never goes dark (2026-12-23; before, it stopped after 8 runs a day):

* the time between two runs of a project grows with its runs of the last 24
  hours: 15 minutes for the first 8, 30 for the next 8, then 60. One the
  operator asks for needs 15 minutes, always;
* against a runaway only: 40 runs per project and 400 per organization in any
  24 hours. Nothing counts by the calendar day, so nothing jumps at midnight;
* no change since the last status, no run: the caller passes a fingerprint of
  the project's inputs (landed commits, bead changes, ask changes, overview
  revisions of its member sessions). The job's own POST, transcript and
  Activity entry are not inputs, so a run never marks its own project dirty;
* 3 failures in a row stop that project's job until someone resets it;
* one switch stops it all;
* every run is counted BEFORE it starts, and a count that cannot be read
  means no run (fails closed);
* a tripped 24-hour limit is reported once per project (or organization) per
  day, not once per refused attempt.

The ledger is part of each project's record (``runs``, ``failures``,
``stopped``), so it survives a restart and is the same on every reader.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

FLOOR_S = 15 * 60
GAPS_S = ((8, FLOOR_S), (16, 30 * 60))     # (runs in the last 24 hours below this, time since the last one)
LONGEST_GAP_S = 60 * 60
DAY_S = 24 * 3600
PER_PROJECT_PER_DAY = 40
PER_ORG_PER_DAY = 400                       # more than ten projects reach by themselves
FAILURES_TO_STOP = 3
RUNS_KEPT = 60                              # more than PER_PROJECT_PER_DAY: they are what is counted


@dataclass
class Decision:
    run: bool
    reason: str
    report: str = ""          # non-empty: a limit tripped and should be shown once today
    until: float = 0.0        # non-zero: it may run from then on


def gap(runs: int) -> int:
    """Seconds between two runs of a project that had *runs* in the last 24 hours."""
    return next((s for below, s in GAPS_S if runs < below), LONGEST_GAP_S)


def _day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


class StatusLimits:
    """``load(org)`` returns {project: record}; raises if unreadable.
    ``save(org, project, record)`` writes one record. ``enabled()`` is the
    switch."""

    def __init__(self, *, load: Callable[[str], dict], save: Callable[[str, str, dict], None],
                 enabled: Callable[[], bool], clock: Callable[[], float] = time.time) -> None:
        self.load, self.save, self.enabled, self.clock = load, save, enabled, clock

    def decide_and_reserve(self, org: str, project: str, fingerprint: str, *, asked: bool = False) -> Decision:
        """Decide whether a status run may start now; if so, count it (before
        the launch) in the project's record and return run=True."""
        if not self.enabled():
            return Decision(False, "switched off")
        now = self.clock()
        try:
            records = self.load(org)
        except Exception as exc:  # noqa: BLE001 — unreadable: no run
            return Decision(False, f"run count could not be read ({type(exc).__name__}); not running")
        rec = dict(records.get(project) or {})
        d = self.check(records, project, fingerprint, asked=asked)
        if not d.run:
            return self._tripped(org, project, rec, d) if d.report else d
        rec["runs"] = (list(rec.get("runs") or [])
                       + [{"at": now, "fingerprint": fingerprint, "outcome": "started"}])[-RUNS_KEPT:]
        rec["fingerprint_pending"] = fingerprint
        try:
            self.save(org, project, rec)
        except Exception as exc:  # noqa: BLE001 — not counted: no run
            return Decision(False, f"run could not be counted ({type(exc).__name__}); not running")
        return Decision(True, "change since the last status")

    def check(self, records: dict, project: str, fingerprint: str, *, asked: bool = False) -> Decision:
        """Whether a run may start now, from *records* alone; changes nothing.
        ``asked``: the operator asks for it. ``report`` names a 24-hour limit
        that is reached."""
        now = self.clock()
        rec = records.get(project) or {}
        if rec.get("stopped"):
            return Decision(False, f"stopped: {rec['stopped'].get('reason', '')}")
        if fingerprint and fingerprint == rec.get("fingerprint"):
            return Decision(False, "no change since the last status")
        def recent(r: dict) -> list[float]:
            return [at for at in (float(x.get("at") or 0) for x in r.get("runs") or []) if at > now - DAY_S]
        mine, last = recent(rec), max((float(x.get("at") or 0) for x in rec.get("runs") or []), default=0.0)
        wait = FLOOR_S if asked else gap(len(mine))
        if last and now - last < wait:
            return Decision(False, f"less than {wait // 60} minutes since the last run", until=last + wait)
        if len(mine) >= PER_PROJECT_PER_DAY:
            what = f"{PER_PROJECT_PER_DAY} runs in 24 hours for this project"
            return Decision(False, f"24-hour limit reached: {what}", report=what, until=min(mine) + DAY_S)
        everyone = [at for r in records.values() for at in recent(r)]
        if len(everyone) >= PER_ORG_PER_DAY:
            what = f"{PER_ORG_PER_DAY} runs in 24 hours for all projects"
            return Decision(False, f"24-hour limit reached: {what}", report=what, until=min(everyone) + DAY_S)
        return Decision(True, "change since the last status")

    def _tripped(self, org: str, project: str, rec: dict, d: Decision) -> Decision:
        today = _day(self.clock())
        reported = rec.get("limit_reported") == today
        if not reported:
            rec["limit_reported"] = today
            try:
                self.save(org, project, rec)
            except Exception:  # noqa: BLE001
                pass
        return Decision(False, d.reason, report="" if reported else d.report, until=d.until)

    def finished(self, org: str, project: str, *, ok: bool, reason: str = "") -> dict:
        """Record how the last started run ended. Success clears the failure
        count and adopts the fingerprint it ran for; three failures in a row
        stop the project's job."""
        records = self.load(org)
        rec = dict(records.get(project) or {})
        runs = list(rec.get("runs") or [])
        if runs:
            runs[-1] = {**runs[-1], "outcome": "ok" if ok else "failed", "reason": reason[:200]}
        rec["runs"] = runs
        if ok:
            rec["failures"] = 0
            rec["fingerprint"] = rec.pop("fingerprint_pending", rec.get("fingerprint", ""))
        else:
            rec["failures"] = int(rec.get("failures") or 0) + 1
            if rec["failures"] >= FAILURES_TO_STOP:
                rec["stopped"] = {"at": self.clock(), "reason": f"{FAILURES_TO_STOP} failed runs in a row"}
        self.save(org, project, rec)
        return rec

    def reset(self, org: str, project: str) -> None:
        records = self.load(org)
        rec = dict(records.get(project) or {})
        rec.pop("stopped", None)
        rec["failures"] = 0
        self.save(org, project, rec)
