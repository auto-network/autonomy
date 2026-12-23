"""How much agent work is running, has run and is lined up.

Each machine answers for itself with spans of time, (start, end), and the
fleet's answer is worked out from all of them together: the most at once in an
hour is not the sum of each machine's own most.

A span is a run of ``dispatch_runs`` from start to end, or a stretch in which
a session made model calls no more than :data:`PAUSE_S` apart. A dispatched
run is in both tables under one name and counts once, as the run. A model call
made by the dashboard itself, such as a question review, is not agent work.

What has happened and what is running are facts. The coming hours are a guess:
the median of the same weekday and hour over the last four weeks.
"""
from __future__ import annotations

import logging
import math
import statistics
import time
from typing import Any, Callable, Iterable

logger = logging.getLogger(__name__)

HOUR = 3600
WEEK = 7 * 86400
#: Hours told before and after the present one.
HOURS_BACK = HOURS_AHEAD = 12
WEEKS = 4
#: An hour is guessed from no less than this much history.
MIN_HISTORY_S = 14 * 86400
#: Model calls of a session this close together are one stretch of work.
PAUSE_S = 10 * 60
#: A call is recorded when its reply is complete; it began before that.
CALL_S = 60

RUNNING_STATES = ("RUNNING", "CANCELLING")

Span = tuple[float, float]


# ── work that waits out a delay ─────────────────────────────────

_DELAYS: dict[str, Callable[[], list[dict[str, Any]]]] = {}


def report_delays(name: str, waiting: Callable[[], list[dict[str, Any]]]) -> None:
    """A component that holds work back for a while says here what will start:
    *waiting* returns ``[{"use": ..., "at": epoch seconds}]``."""
    _DELAYS[name] = waiting


def _delayed(now: float) -> list[dict[str, Any]]:
    out = []
    for name, waiting in list(_DELAYS.items()):
        try:
            out += [{"use": str(w["use"]), "at": float(w["at"])} for w in waiting() if float(w["at"]) > now]
        except Exception:  # noqa: BLE001 — one component's fault hides only its own work
            logger.warning("running: %s did not say what it holds back", name, exc_info=True)
    return out


# ── one machine ─────────────────────────────────────────────────

def windows(now: float) -> list[Span]:
    """The stretches of time an answer is worked out from: the last hours, and
    the coming hours as they were in each of the past weeks."""
    this_hour = now // HOUR * HOUR
    ahead = [(this_hour + HOUR - k * WEEK, this_hour + (HOURS_AHEAD + 1) * HOUR - k * WEEK)
             for k in range(1, WEEKS + 1)]
    return [(this_hour - HOURS_BACK * HOUR, now), *ahead]


def _run_rows(conn: Any, since: float) -> list[tuple[str, str, float, float | None]]:
    """(id, status, start, end) of the agent runs still going after *since*.

    A run without a container is a decision written down as one, not agent
    work. An agent action's row begins when it was asked for; it starts when
    it is let through (``use_starts``)."""
    started = {}
    if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'use_starts'").fetchone():
        started = dict(conn.execute(
            "SELECT run_id, MAX(started_at) FROM use_starts WHERE run_id IS NOT NULL AND started_at >= ? GROUP BY 1",
            (since - 86400,)))
    out = []
    for run, status, start, end in conn.execute(
            "SELECT id, status, CAST(strftime('%s', started_at) AS REAL), CAST(strftime('%s', completed_at) AS REAL) "
            "FROM dispatch_runs WHERE started_at IS NOT NULL AND COALESCE(container_name, '') != '' "
            "AND (completed_at IS NULL OR completed_at >= datetime(?, 'unixepoch'))", (since,)):
        start = max(start, float(started.get(run) or 0))
        out.append((run, status or "", start if end is None else min(start, end), end))
    return out


def _session_spans(conn: Any, window: Span, runs: set[str]) -> Iterable[Span]:
    name = begin = end = None
    for session, at in conn.execute(
            "SELECT tmux_name, at FROM token_usage WHERE kind = 'usage' AND tmux_name != '' AND at >= ? AND at < ? "
            "ORDER BY tmux_name, at", (window[0] - PAUSE_S, window[1] + PAUSE_S)):
        if session in runs:
            continue
        if session == name and at - end <= PAUSE_S:
            end = at
            continue
        if name is not None:
            yield begin, end
        name, begin, end = session, at - CALL_S, at
    if name is not None:
        yield begin, end


def _clip(span: Span, window: Span) -> Span | None:
    start, end = max(span[0], window[0]), min(max(span[1], span[0] + 1), window[1])
    return (start, end) if end > start else None


def spans(runs: list[tuple[str, str, float, float | None]], ledger: Any, now: float) -> tuple[list[Span], list[Span]]:
    """This machine's work inside :func:`windows`: background runs, sessions."""
    names, out = {r[0] for r in runs}, ([], [])
    work = [(start, now if end is None else end) for _id, status, start, end in runs
            if end is not None or status in RUNNING_STATES]
    for window in windows(now):
        for into, found in zip(out, (work, _session_spans(ledger, window, names))):
            for span in found:
                clipped = _clip(span, window)
                if clipped:
                    into.append((round(clipped[0]), math.ceil(clipped[1])))
    return out


def _since(dispatch: Any, ledger: Any) -> float | None:
    """When this machine's record begins."""
    found = [ledger.execute("SELECT MIN(at) FROM token_usage WHERE kind = 'usage' AND tmux_name != ''").fetchone()[0],
             dispatch.execute("SELECT CAST(strftime('%s', MIN(started_at)) AS REAL) FROM dispatch_runs "
                              "WHERE COALESCE(container_name, '') != ''").fetchone()[0]]
    return min((float(f) for f in found if f), default=None)


def _queued(dispatch: Any) -> list[dict[str, Any]]:
    """Agent actions and librarian jobs that wait for a free slot, by use."""
    from agents import use_gate
    out = []
    for source, org in dispatch.execute(
            "SELECT agentic_source_id, org FROM dispatch_runs WHERE status = 'QUEUED'").fetchall():
        use, label = _action(source)
        held = bool(use and org and use_gate.is_stopped(use, org=org))
        out.append({"use": use, "label": label, "why": "stopped" if held else "slot"})
    for (job_type,) in dispatch.execute("SELECT job_type FROM librarian_jobs WHERE status = 'pending'").fetchall():
        use = use_gate.librarian_use(job_type)
        out.append({"use": use, "label": use_gate.label_for(use), "why": "slot"})
    return out


def _action(source_id: str | None) -> tuple[str | None, str]:
    """(use, label) of the agent action a queued run is for."""
    import json

    from tools.graph import ops as graph_ops
    try:
        source = graph_ops.get_source(source_id) if source_id else None
        meta = (source or {}).get("metadata") or {}
        meta = json.loads(meta) if isinstance(meta, str) else meta
        return meta.get("member_key") or None, str((source or {}).get("title") or meta.get("member_key") or "Agent work")
    except Exception:  # noqa: BLE001 — it still waits, whatever it is called
        logger.warning("running: queued run without a readable action", exc_info=True)
        return None, "Agent work"


def _started_today(dispatch: Any, now: float) -> dict[str, int]:
    if not dispatch.execute("SELECT 1 FROM sqlite_master WHERE name = 'use_starts'").fetchone():
        return {}
    return dict(dispatch.execute("SELECT use, COUNT(*) FROM use_starts WHERE started_at >= ? GROUP BY use",
                                 (now // 86400 * 86400,)))


def working_sessions(rows: list[dict[str, Any]], runs: set[str]) -> int:
    """Live sessions in the middle of a turn, besides the dispatched runs."""
    return sum(1 for r in rows if (r.get("attention") or "idle") != "idle" and r["tmux_name"] not in runs)


def local(now: float, *, ledger: Any = None, sessions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """This machine's part of the answer, apart from the approved tasks."""
    from agents import dispatch_db
    from tools.dashboard.dao import dashboard_db
    ledger = ledger or dashboard_db.get_conn()
    sessions = dashboard_db.get_live_sessions() if sessions is None else sessions
    dispatch = dispatch_db._get_conn()
    try:
        runs = _run_rows(dispatch, windows(now)[-1][0])
        going = {r[0] for r in runs if r[3] is None and r[1] in RUNNING_STATES}
        background, at_work = spans(runs, ledger, now)
        return {"running": len(going) + working_sessions(sessions, {r[0] for r in runs}), "background": len(going),
                "spans": background + at_work, "background_spans": background, "session_spans": at_work, "since": _since(dispatch, ledger),
                "queued": _queued(dispatch), "delayed": _delayed(now), "started": _started_today(dispatch, now)}
    finally:
        dispatch.close()


# ── the fleet ───────────────────────────────────────────────────

def most_at_once(work: Iterable[Span], start: float, end: float) -> int:
    """The most spans that overlap at any moment of [start, end). One that
    ends as another begins does not overlap it."""
    edges = []
    for a, b in work:
        if a < end and b > start:
            edges += [(max(a, start), 1), (min(b, end), -1)]
    most = level = 0
    for _at, step in sorted(edges):
        level += step
        most = max(most, level)
    return most


def hours(work: list[Span], *, now: float, since: float | None, running: int) -> list[dict[str, Any]]:
    """The last hours, this one and the coming ones, oldest first."""
    this_hour = now // HOUR * HOUR
    out = []
    for i in range(-HOURS_BACK, HOURS_AHEAD + 1):
        t = this_hour + i * HOUR
        if i < 0:
            out.append({"t": int(t), "n": most_at_once(work, t, t + HOUR)})
        elif i == 0:
            out.append({"t": int(t), "n": max(running, most_at_once(work, t, t + HOUR))})
        else:
            known = [t - k * WEEK for k in range(1, WEEKS + 1) if since is not None and t - k * WEEK >= since]
            enough = since is not None and now - since >= MIN_HISTORY_S
            out.append({"t": int(t), "estimated": True, "n": statistics.median(
                most_at_once(work, h, h + HOUR) for h in known) if enough and known else None})
    return out


def by_kind(answers: list[dict[str, Any]], *, now: float, since: float | None) -> dict[str, Any]:
    """What runs, split into sessions and background work. The most of each at
    once in an hour: their sum can be more than the most at once of both."""
    kinds = {}
    for name, field in (("sessions", "session_spans"), ("background", "background_spans")):
        n = sum(m["data"].get("background", 0) if name == "background" else m["data"]["running"] - m["data"].get("background", 0) for m in answers)
        kinds[name] = (n, hours([(a, b) for m in answers for a, b in m["data"].get(field) or ()], now=now, since=since, running=n))
    return {**{name: n for name, (n, _hours) in kinds.items()},
            "hours": [{"t": s["t"], "sessions": s["n"], "background": b["n"], "guess": bool(s.get("estimated"))}
                      for s, b in zip(kinds["sessions"][1], kinds["background"][1])]}


def _lined_up(machines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Work that has not started, by use and by what it waits for: a free slot
    (``queued``), the operator (``stopped``), the time ``at`` (``delayed``), or
    the dispatcher (``approved``)."""
    from agents import use_gate
    groups: dict[tuple, dict[str, Any]] = {}

    def add(state: str, use: str | None, label: str, at: float | None = None) -> None:
        into = groups.setdefault((state, use or label), {"state": state, "use": use, "label": label, "n": 0, "at": at})
        into["n"] += 1
        if at is not None:
            into["at"] = min(into["at"], at)
    for m in machines:
        for q in m["data"]["queued"]:
            add("stopped" if q["why"] == "stopped" else "queued", q["use"], q["label"])
        for d in m["data"]["delayed"]:
            add("delayed", d["use"], use_gate.label_for(d["use"]), d["at"])
    # Machines can read the same tracker, so a task is told apart by its id.
    for _bead in sorted({b for m in machines for b in m["data"].get("approved") or ()}):
        add("approved", use_gate.BEAD_USE, use_gate.label_for(use_gate.BEAD_USE))
    return list(groups.values())


def merge(machines: list[dict[str, Any]], *, now: float) -> dict[str, Any]:
    """The fleet's answer. ``complete`` is False when a machine did not answer
    or a source could not be read: every number is then at least that much."""
    from agents import use_gate
    answers = [m for m in machines if m.get("data")]
    work = [(a, b) for m in answers for a, b in m["data"]["spans"]]
    since = min((m["data"]["since"] for m in answers if m["data"]["since"]), default=None)
    running = sum(m["data"]["running"] for m in answers)
    started: dict[str, int] = {}
    for m in answers:
        for use, n in m["data"]["started"].items():
            started[use] = started.get(use, 0) + n
    return {
        "at": now, "running": running,
        "hours": hours(work, now=now, since=since, running=running), "history_since": since,
        "by_kind": by_kind(answers, now=now, since=since),
        "lined": _lined_up(answers),
        "top": [{"use": use, "label": use_gate.label_for(use), "n": n}
                for use, n in sorted(started.items(), key=lambda kv: (-kv[1], kv[0]))],
        "complete": len(answers) == len(machines) and not any(m["data"].get("approved") is None for m in answers),
        "machines": [{"label": m["label"], "machine_pub": m["machine_pub"], "local": m["local"],
                      "reachable": m.get("data") is not None, "error": m.get("error"),
                      "running": (m.get("data") or {}).get("running")} for m in machines],
    }


# ── approved tasks ──────────────────────────────────────────────

APPROVED_KEPT_S = 60.0
_APPROVED: tuple[float, list[str] | None] = (float("-inf"), None)


async def approved() -> list[str] | None:
    """The approved tasks nothing blocks, in every tracker of this machine;
    None when one could not be read. Kept a minute: each is a command."""
    global _APPROVED
    if time.monotonic() - _APPROVED[0] < APPROVED_KEPT_S:
        return _APPROVED[1]
    from tools.dashboard import server
    from tools.data_paths import DATA_ROOT
    root = DATA_ROOT / ".beads" / "orgs"
    trackers = [None, *(sorted(d for d in root.iterdir() if (d / "metadata.json").is_file()) if root.is_dir() else ())]
    found: set[str] | None = set()
    for tracker in trackers:
        rows = await server.run_cli_json(["bd", "ready", "--label", "readiness:approved", "-n", "0", "--json"],
                                         empty=[], beads_dir=tracker)
        if tracker is None and "no beads database found" in str(rows):
            continue                    # this machine has no shared tracker: another one holds the tasks
        if not isinstance(rows, list):
            logger.warning("running: a task tracker could not be read: %s", str(rows)[:200])
            found = None
            break
        found |= {r["id"] for r in rows if isinstance(r, dict) and r.get("id")}
    _APPROVED = (time.monotonic(), None if found is None else sorted(found))
    return _APPROVED[1]
