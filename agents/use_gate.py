"""The limit on how often unattended work starts (auto-mxvol).

Every unattended start of a model names its *use* -- the kind of work it is,
such as ``summary.question-review`` -- and the organization it works for, and
asks :func:`admit` first. A use that starts more often than its limit in the
last hour or day stops: nothing new starts under that name in that
organization until the operator lets it run again. Work already running
finishes, and other uses, and the same use in another organization, are
untouched. Design: graph://660e51cc-9db.

The check is made at the moment of starting, in the process that starts the
work, so it needs no monitor and works when nobody is looking.

Counts and stops live in ``dispatch.db``, which the dashboard and the
dispatcher on one machine both open. They are this machine's telemetry. A
stop also reaches the operator's other machines, through the
``autonomy.use.stop`` Setting the dashboard publishes
(tools/dashboard/use_control.py); whichever of the two rows is newer holds.
The local row alone is enough to refuse a start.

A use's name can say what an organization is doing, so it stays in this
machine's ``dispatch.db`` and the operator's own store. Anything written where
an organization's sessions can read it carries only a random ``ref``.

Fails closed: when the counts cannot be read or written, the start is refused.
"""
from __future__ import annotations

from dataclasses import dataclass
import logging
import re
import secrets
import sqlite3
import time
from typing import Any

logger = logging.getLogger(__name__)

HOUR_S = 3600.0
DAY_S = 86400.0
#: Starts older than this are dropped when a new one is recorded.
KEEP_S = 40 * DAY_S

#: Limits for a use the operator has not set: kind -> (per hour, per day).
#: The busiest recorded day for all agent actions together was 117 runs.
DEFAULT_LIMITS = {
    "run": (30, 150),            # an agent run, a librarian, a bead
    "child_session": (30, 100),  # a session started by a session
    "call": (60, 200),           # a direct model call
}

BEAD_USE = "bead.build"
CHILD_SESSION_USE = "session.child"
SESSION_USE = "session.work"
QUESTION_REVIEW_USE = "summary.question-review"
SUMMARY_PAGE_USE = "summary.page"

#: Names a person reads, for uses the code starts itself. An agent action
#: brings its own label.
LABELS = {
    BEAD_USE: "Building tasks",
    CHILD_SESSION_USE: "Sessions started by sessions",
    QUESTION_REVIEW_USE: "Question reviews",
    SUMMARY_PAGE_USE: "Session summaries",
    SESSION_USE: "Sessions",
    "summary.project-status": "Project status",
    "document.review": "Document reviews",
    "librarian.secrets": "Password librarian",
    "voice.answers": "Spoken answers",
    "voice.dictation": "Dictation",
    "librarian.review_report": "Experience reviews",
    "librarian.mission_curate": "Mission upkeep",
    "librarian.disclosure_scan": "Checks for private information",
}

#: An agent action's key is used as given, so this only keeps a use fit for a
#: URL path and a Settings key.
USE_RE = re.compile(r"[^\s/?#]{1,200}")

#: Launch types that run unattended, so must name their use.
UNATTENDED_SESSION_TYPES = ("agentic", "librarian", "dispatch")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS use_starts (
    org        TEXT NOT NULL,
    use        TEXT NOT NULL,
    kind       TEXT NOT NULL,
    started_at REAL NOT NULL,
    run_id     TEXT,
    trigger    TEXT
);
CREATE INDEX IF NOT EXISTS idx_use_starts ON use_starts(org, use, started_at);
CREATE TABLE IF NOT EXISTS use_stops (
    org          TEXT NOT NULL,
    use          TEXT NOT NULL,
    refs         TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'run',
    label        TEXT NOT NULL DEFAULT '',
    stopped      INTEGER NOT NULL,
    at           REAL NOT NULL,
    by           TEXT NOT NULL,
    reason       TEXT NOT NULL DEFAULT '',
    counted_from REAL NOT NULL DEFAULT 0,
    published    INTEGER NOT NULL DEFAULT 0,
    carded       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (org, use)
);
CREATE TABLE IF NOT EXISTS use_lines (
    org TEXT NOT NULL,
    use TEXT NOT NULL,
    at  REAL NOT NULL,
    n   INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS use_hits (
    org TEXT NOT NULL,
    use TEXT NOT NULL,
    at  REAL NOT NULL
);
"""


class UseNotNamed(ValueError):
    """An unattended launch that does not say what kind of work it is."""


@dataclass(frozen=True)
class Admission:
    allowed: bool
    reason: str = ""
    #: This very call stopped the use (it was running until now).
    newly_stopped: bool = False
    #: Refused only for now: the limit is reached, and the use goes on later.
    waits: bool = False


def librarian_use(job_type: str) -> str:
    return f"librarian.{job_type}"


def label_for(use: str, label: str = "") -> str:
    return label or LABELS.get(use) or use


def require_use(session_type: str, metadata: dict | None) -> None:
    """Refuse an unattended launch whose metadata names no use."""
    if session_type in UNATTENDED_SESSION_TYPES and not (metadata or {}).get("use"):
        raise UseNotNamed(
            f"a {session_type!r} launch must name its use in metadata['use'] "
            "(agents/use_gate.py)")


# ---------------------------------------------------------------------------
# Stores

def _connect() -> sqlite3.Connection:
    from agents import dispatch_db
    conn = dispatch_db._get_conn()
    try:
        conn.row_factory = sqlite3.Row
        conn.isolation_level = None
        conn.executescript(_SCHEMA)
    except BaseException:
        conn.close()
        raise
    return conn


def setting_key(org: str, use: str) -> str:
    return f"{org}:{use}"


def _setting(set_id: str, org: str, use: str) -> dict | None:
    """The operator's row for *use* in *org*, or None. An unreadable Settings store
    reads as no row: this machine's own counts and stops still hold."""
    try:
        from tools.graph import settings_ops
        row = settings_ops.read_set_key(set_id, setting_key(org, use), org="personal", peers=[])
    except Exception:  # noqa: BLE001
        logger.warning("use gate: %s for %s is unreadable; using this machine's own record",
                       set_id, use, exc_info=True)
        return None
    payload = (row or {}).get("payload")
    return dict(payload) if isinstance(payload, dict) else None


def limits(org: str, use: str, kind: str) -> tuple[int, int]:
    """(per hour, per day) for *use*: the operator's, else the default."""
    from tools.graph.schemas.use_control import USE_LIMIT_SET_ID
    hour, day = DEFAULT_LIMITS[kind]
    row = _setting(USE_LIMIT_SET_ID, org, use) or {}
    return int(row.get("per_hour") or hour), int(row.get("per_day") or day)


def _newest(local: Any, remote: dict | None) -> dict | None:
    rows = [dict(r) for r in (local, remote) if r]
    return max(rows, key=lambda r: float(r.get("at") or 0)) if rows else None


def _effective(conn: sqlite3.Connection, org: str, use: str, remote: dict | None) -> dict | None:
    return _newest(conn.execute(
        "SELECT * FROM use_stops WHERE org = ? AND use = ?", (org, use)).fetchone(), remote)


def _remote_stop(org: str, use: str) -> dict | None:
    from tools.graph.schemas.use_control import USE_STOP_SET_ID
    return _setting(USE_STOP_SET_ID, org, use)


def _write_stop(conn: sqlite3.Connection, org: str, use: str, *, kind: str, label: str, stopped: bool,
                at: float, by: str, reason: str, counted_from: float, remote: dict | None) -> None:
    # A card names its use only by a ref, so a ref once given out is kept:
    # each machine that named the use before the others heard of it adds one.
    local = conn.execute("SELECT refs FROM use_stops WHERE org = ? AND use = ?", (org, use)).fetchone()
    refs = list(dict.fromkeys(((local["refs"] if local else "") + " " + str((remote or {}).get("refs") or "")).split()))
    conn.execute(
        "INSERT INTO use_stops (org, use, refs, kind, label, stopped, at, by, reason, counted_from, published, carded) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0) ON CONFLICT(org, use) DO UPDATE SET "
        "refs=excluded.refs, kind=excluded.kind, label=COALESCE(NULLIF(excluded.label, ''), label), stopped=excluded.stopped, "
        "at=excluded.at, by=excluded.by, reason=excluded.reason, counted_from=excluded.counted_from, "
        "published=0, carded=0",
        (org, use, " ".join(refs) or secrets.token_hex(8), kind, label, int(stopped), at, by, reason, counted_from))
    if by == "limit":
        _note_hit(conn, org, use, at)


def _note_hit(conn: sqlite3.Connection, org: str, use: str, at: float) -> None:
    """For the Tokens page alone. Nothing reads it to decide what may start,
    and when it can't be written the stop it stands beside holds all the same."""
    try:
        conn.execute("INSERT INTO use_hits (org, use, at) VALUES (?, ?, ?)", (org, use, at))
        conn.execute("DELETE FROM use_hits WHERE at < ?", (at - KEEP_S,))
    except sqlite3.Error:
        logger.warning("use gate: that %s reached its limit was not remembered", use, exc_info=True)


def hits(*, since: float) -> dict[str, list[float]]:
    """When each use reached a limit on this machine. The stop itself is one
    row that the next resume overwrites."""
    conn = _connect()
    try:
        out: dict[str, list[float]] = {}
        for row in conn.execute("SELECT use, at FROM use_hits WHERE at >= ? ORDER BY at", (since,)):
            out.setdefault(row["use"], []).append(row["at"])
        return out
    finally:
        conn.close()


def starts_since(use: str, *, org: str, since: float) -> int:
    """How often *use* started for *org* on this machine. Raises when it can't
    be read: whoever limits by it must not take that for none. A database that
    is gone counts as that: it is made anew when opened, without its runs."""
    conn = _connect()
    try:
        conn.execute("SELECT 1 FROM dispatch_runs LIMIT 1")
        return int(conn.execute("SELECT COUNT(*) FROM use_starts WHERE org = ? AND use = ? AND started_at >= ?",
                                (org, use, since)).fetchone()[0])
    finally:
        conn.close()


def starts_of(use: str, *, since: float, until: float) -> list[tuple[str, float, str]]:
    """(organization, when, what it was for) of each start on this machine;
    the last is '' when the work didn't say."""
    conn = _connect()
    try:
        return [(r["org"], float(r["started_at"]), str(r["trigger"] or "")) for r in conn.execute(
            "SELECT org, started_at, trigger FROM use_starts WHERE use = ? AND started_at >= ? AND started_at < ? ORDER BY started_at",
            (use, since, until))]
    finally:
        conn.close()


def starts_by_hour(bounds: list[float]) -> dict[str, list[list[int]]]:
    """How often each use started on this machine: for each day between two of
    *bounds* its 24 hours. The hour a clock change adds counts with the last."""
    conn = _connect()
    try:
        out: dict[str, list[list[int]]] = {}
        for day, (since, until) in enumerate(zip(bounds, bounds[1:])):
            for use, hour, n in conn.execute(
                    "SELECT use, MIN(23, CAST((started_at - ?) / 3600 AS INTEGER)), COUNT(*) FROM use_starts "
                    "WHERE started_at >= ? AND started_at < ? GROUP BY 1, 2", (since, since, until)):
                out.setdefault(use, [[0] * 24 for _ in bounds[1:]])[day][hour] = n
        return out
    finally:
        conn.close()


def _span(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    if minutes < 120:
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    return f"{round(minutes / 60)} hours"


# ---------------------------------------------------------------------------
# The gate

def admit(use: str, *, org: str, kind: str = "run", run_id: str = "", trigger: str = "",
          label: str = "", wait: bool = False, now: float | None = None) -> Admission:
    """Ask to start one piece of work of this *use*; records it when allowed.

    The start that would pass the limit is refused and stops the use. Later
    starts are refused without being recorded, so a loop cannot flood the
    record of itself. With *wait* it is refused and nothing stops: for work
    that is kept and tried again. Whoever waits reports its line (:func:`line`)."""
    if not USE_RE.fullmatch(use or ""):
        raise UseNotNamed(f"not a use name: {use!r}")
    if not org:
        raise UseNotNamed(f"a start of {use!r} must name its organization")
    now = time.time() if now is None else now
    try:
        per_hour, per_day = limits(org, use, kind)
        remote = _remote_stop(org, use)
        conn = _connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            state = _effective(conn, org, use, remote)
            if state and state.get("stopped"):
                conn.execute("ROLLBACK")
                return Admission(False, str(state.get("reason") or "stopped"))
            since = float((state or {}).get("counted_from") or 0)
            for window, limit, name in ((HOUR_S, per_hour, "an hour"), (DAY_S, per_day, "a day")):
                count, first = conn.execute(
                    "SELECT COUNT(*), MIN(started_at) FROM use_starts WHERE org = ? AND use = ? "
                    "AND started_at > ?", (org, use, max(now - window, since))).fetchone()
                if count >= limit:
                    if wait:
                        conn.execute("ROLLBACK")
                        return Admission(False, f"its limit of {limit} {name} is reached", waits=True)
                    reason = (f"It started {count} time{'' if count == 1 else 's'} in {_span(now - first)}. "
                              f"Its limit is {limit} {name}.")
                    _write_stop(conn, org, use, kind=kind, label=label, stopped=True, at=now, by="limit",
                                reason=reason, counted_from=since, remote=remote)
                    conn.execute("COMMIT")
                    logger.warning("use gate: %s stopped in %s: %s", use, org, reason)
                    return Admission(False, reason, newly_stopped=True)
            conn.execute(
                "INSERT INTO use_starts (org, use, kind, started_at, run_id, trigger) "
                "VALUES (?, ?, ?, ?, ?, ?)", (org, use, kind, now, run_id, trigger))
            conn.execute("DELETE FROM use_starts WHERE started_at < ?", (now - KEEP_S,))
            conn.execute("COMMIT")
            return Admission(True)
        finally:
            conn.close()        # rolls back whatever was not committed
    except Exception:  # noqa: BLE001 -- unreadable means no start, never a free start
        logger.exception("use gate: starts of %s cannot be counted; refusing", use)
        return Admission(False, "Its starts could not be counted.")


def is_stopped(use: str, *, org: str) -> bool:
    """Whether new starts are refused now. Unreadable counts as stopped."""
    try:
        remote = _remote_stop(org, use)
        conn = _connect()
        try:
            state = _effective(conn, org, use, remote)
        finally:
            conn.close()
        return bool(state and state.get("stopped"))
    except Exception:  # noqa: BLE001
        logger.exception("use gate: the state of %s cannot be read; treating it as stopped", use)
        return True


def too_many_waiting(use: str, waiting: int, *, org: str, kind: str = "run", label: str = "") -> None:
    """Stop *use* when more of it waits than it may start in an hour: a loop
    of slow runs grows its queue without ever starting too often."""
    per_hour, _per_day = limits(org, use, kind)
    if waiting > per_hour and not is_stopped(use, org=org):
        stop(use, org=org, by="limit", kind=kind, label=label,
             reason=f"{waiting} are waiting to start. Its limit is {per_hour} an hour.")


#: A line that is longer at each of so many hourly looks in a row is work
#: that comes in faster than it may start.
GROWS_H = 3


def line(use: str, waiting: int, *, org: str, kind: str = "call", label: str = "", now: float | None = None) -> bool:
    """*waiting* pieces of work of *use* are kept until they may start
    (``admit(wait=True)``). Stops the use, which asks the operator, when that
    line has grown for GROWS_H hours in a row; returns whether it did. A long
    line that gets shorter, as after a stop, is no reason."""
    now = time.time() if now is None else now
    grown = False
    if is_stopped(use, org=org):
        waiting = 0
    conn = _connect()
    try:
        if waiting <= 0:
            conn.execute("DELETE FROM use_lines WHERE org = ? AND use = ?", (org, use))
            return False
        seen = conn.execute("SELECT at, n FROM use_lines WHERE org = ? AND use = ? ORDER BY at DESC LIMIT ?", (org, use, GROWS_H)).fetchall()
        if seen and now - seen[0]["at"] < HOUR_S:
            return False
        lengths = [waiting, *(r["n"] for r in seen)]
        grown = len(lengths) > GROWS_H and all(a > b for a, b in zip(lengths, lengths[1:]))
        if grown:
            conn.execute("DELETE FROM use_lines WHERE org = ? AND use = ?", (org, use))
        else:
            conn.execute("INSERT INTO use_lines (org, use, at, n) VALUES (?, ?, ?, ?)", (org, use, now, waiting))
            conn.execute("DELETE FROM use_lines WHERE org = ? AND use = ? AND at < ?", (org, use, now - DAY_S))
    finally:
        conn.close()
    if grown:
        per_hour, per_day = limits(org, use, kind)
        stop(use, org=org, by="limit", kind=kind, label=label, now=now,
             reason=f"{waiting} wait, more each hour for {GROWS_H} hours. It may start {per_hour} an hour, {per_day} a day.")
    return grown


def _set(org: str, use: str, *, stopped: bool, by: str, reason: str, kind: str | None, label: str,
         now: float | None) -> dict:
    now = time.time() if now is None else now
    remote = _remote_stop(org, use)
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        state = _effective(conn, org, use, remote) or {}
        # Newer than what it replaces, even when another machine's clock is ahead.
        at = max(now, float(state.get("at") or 0) + 0.001)
        known = conn.execute("SELECT kind FROM use_starts WHERE org = ? AND use = ? "
                             "ORDER BY started_at DESC LIMIT 1", (org, use)).fetchone()
        _write_stop(conn, org, use, kind=kind or state.get("kind") or (known["kind"] if known else "run"),
                    label=label or str(state.get("label") or ""), stopped=stopped, at=at, by=by, reason=reason,
                    counted_from=float(state.get("counted_from") or 0) if stopped else at, remote=remote)
        conn.execute("COMMIT")
        return dict(conn.execute("SELECT * FROM use_stops WHERE org = ? AND use = ?", (org, use)).fetchone())
    finally:
        conn.close()


def stop(use: str, *, org: str, by: str, reason: str = "", kind: str | None = None, label: str = "",
         now: float | None = None) -> dict:
    """Refuse new starts of *use* from now on."""
    return _set(org, use, stopped=True, by=by, reason=reason, kind=kind, label=label, now=now)


def resume(use: str, *, org: str, by: str, now: float | None = None) -> dict:
    """Let *use* start again. Its count begins from this moment."""
    return _set(org, use, stopped=False, by=by, reason="", kind=None, label="", now=now)


# ---------------------------------------------------------------------------
# What the dashboard reads

def pending() -> list[dict]:
    """Local stops and resumes the dashboard has not yet published, or not
    yet told the operator about."""
    conn = _connect()
    try:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM use_stops WHERE published = 0 OR (carded = 0 AND stopped = 1 AND by = 'limit')")]
    finally:
        conn.close()


def card_ref(row: dict) -> str:
    return row["refs"].split()[0]


def by_ref(ref: str) -> dict | None:
    """The use a card names, known to this machine or published by another of
    the operator's. None when neither knows it."""
    conn = _connect()
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM use_stops")]
    finally:
        conn.close()
    for row in rows:
        if ref in row["refs"].split():
            return row
    from tools.graph import settings_ops
    from tools.graph.schemas.use_control import USE_STOP_SET_ID
    for member in settings_ops.read_set(USE_STOP_SET_ID, org="personal", peers=[]):
        if ref in str(member.payload.get("refs") or "").split():
            org, _, use = member.key.partition(":")
            return {**member.payload, "org": org, "use": use}
    return None


def mark(row: dict, column: str) -> None:
    """Record that this stop or resume was published or carded. A newer state
    of the same use keeps its own flags."""
    if column not in ("published", "carded"):
        raise ValueError(column)
    conn = _connect()
    try:
        conn.execute(f"UPDATE use_stops SET {column} = 1 WHERE org = ? AND use = ? AND at = ?",
                     (row["org"], row["use"], row["at"]))
    finally:
        conn.close()


def organizations(use: str) -> list[str]:
    """The organizations that have started or stopped *use* on this machine."""
    conn = _connect()
    try:
        return [r["org"] for r in conn.execute(
            "SELECT org FROM use_starts WHERE use = ? UNION SELECT org FROM use_stops WHERE use = ? ORDER BY org",
            (use, use))]
    finally:
        conn.close()


def overview(now: float | None = None) -> list[dict]:
    """Every use this machine has started or stopped, in every organization,
    with its counts, its limits and whether it is stopped."""
    now = time.time() if now is None else now
    conn = _connect()
    try:
        starts = {(r["org"], r["use"]): dict(r) for r in conn.execute(
            "SELECT org, use, MAX(kind) AS kind, SUM(started_at > ?) AS last_hour, "
            "SUM(started_at > ?) AS last_day, MAX(started_at) AS last_at FROM use_starts GROUP BY org, use",
            (now - HOUR_S, now - DAY_S))}
        stops = {(r["org"], r["use"]): dict(r) for r in conn.execute("SELECT * FROM use_stops")}
    finally:
        conn.close()
    out = []
    for org, use in sorted({*starts, *stops}):
        seen = starts.get((org, use)) or {}
        state = _newest(stops.get((org, use)), _remote_stop(org, use)) or {}
        kind = seen.get("kind") or state.get("kind") or "run"
        per_hour, per_day = limits(org, use, kind)
        out.append({"org": org, "use": use, "label": label_for(use, str(state.get("label") or "")), "kind": kind,
                    "last_hour": int(seen.get("last_hour") or 0), "last_day": int(seen.get("last_day") or 0),
                    "last_at": seen.get("last_at"), "per_hour": per_hour, "per_day": per_day,
                    "stopped": bool(state.get("stopped")), "reason": state.get("reason") or "",
                    "by": state.get("by") or "", "at": state.get("at")})
    return out
