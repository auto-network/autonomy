"""The token ledger's writer: every billed model call, read from the transcripts.

Each call is one ``token_usage`` row keyed by the call's own identity (see
``SessionHarness.extract_usage_event``), so reading a transcript again records
nothing new. That is what lets one sweeper be the only writer and also the
backfill: a session's transcripts are read from a remembered offset per file
(``token_usage_files``), and a file read from byte zero -- the first sweep on a
machine, a truncated file -- is simply counted again into the same rows.

The sweeper reads every transcript a session owns, not only the one the viewer
tails: Claude Code's subagents write their own files under
``<session-uuid>/subagents/``, and Codex forks write sibling rollouts, and both
bill the account the session runs on.

Each call is charged to the account of the session's launch before it
(``session_accounts``). A call from before the earliest launch on record is
left unattributed rather than guessed.

Each call also names its use, the kind of work it was for (agents/use_gate.py),
from what the launcher wrote for the session, and who pays: a ``plan``, a
priced ``api`` account, or nobody because the model is ``local``. The three are
never added together. Grok runs on an API key, so its calls are ``api``; those
recorded before calls named their payer stay ``plan``, because a day that has
closed keeps its figures. A direct call has no transcript; the code that makes it
records it with :func:`record_call`.
"""
from __future__ import annotations

import bisect
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import logging
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from tools.data_paths import open_session_file, read_session_file

logger = logging.getLogger(__name__)

#: Sessions active within this window are swept every tick.
ACTIVE_WINDOW_S = 6 * 3600

#: A row in ``token_usage_files`` under this path says every session on this
#: machine has been swept once, which is the backfill.
_BACKFILL_MARKER = "backfill:v1"

#: Bytes read and recorded per commit. The sweeper runs in a thread of the
#: dashboard's own process, and the first sweep on a machine reads every
#: transcript it has (11 GB on Home, 2026-11-05), so it yields between pieces.
_READ_CHUNK = 8 * 1024 * 1024
_YIELD_S = 0.02

#: A line holding none of these cannot carry a call, its model or a refusal,
#: and is not parsed: tool output is most of a transcript's bytes.
_NEEDLES = (b'"usage"', b"token_count", b"turn_completed", b"rate_limit",
            b"turn_context", b"session_meta", b"modelId")


def transcript_files(row: dict[str, Any]) -> list[Path]:
    """Every transcript file this session owns.

    A session launched into its own run directory (``agent-runs/<run>/
    sessions``) owns every transcript under it. A session whose transcripts
    share a directory with other sessions owns only its own stems and their
    subagent directories.
    """
    paths = [p for p in (row.get("jsonl_path"), row.get("curr_jsonl_file")) if p]
    res = row.get("resolution_dir")
    dirs = [Path(res)] if res else []
    dirs += [Path(p).parent for p in paths]
    for directory in dirs:
        parts = directory.parts
        if "agent-runs" in parts and "sessions" in parts:
            root = Path(*parts[:parts.index("sessions") + 1])
            return sorted(root.rglob("*.jsonl")) if root.is_dir() else []
    try:
        stems = set(json.loads(row.get("session_uuids") or "[]"))
    except (TypeError, ValueError):
        stems = set()
    stems |= {Path(p).stem for p in paths}
    files: set[Path] = set()
    for directory in {d for d in dirs}:
        for stem in stems:
            main = directory / f"{stem}.jsonl"
            if main.is_file():
                files.add(main)
            sub = directory / stem / "subagents"
            if sub.is_dir():
                files.update(sub.glob("*.jsonl"))
    return sorted(files)


def read_launch_meta(resolution_dir: Path) -> dict[str, Any]:
    """What the launcher wrote about this session's launch, or {}."""
    for path in (resolution_dir / ".session_meta.json",
                 resolution_dir.parent / ".session_meta.json"):
        try:
            doc = json.loads(read_session_file(path))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(doc, dict):
            return doc
    return {}


def use_of(meta: dict[str, Any], row: dict[str, Any]) -> str | None:
    """The kind of work a session was launched for: what its launch says, or
    for one launched before launches said so, what its type implies. None when
    neither tells."""
    from agents import use_gate

    def said(name: str) -> str | None:
        value = meta.get(name)
        return value if isinstance(value, str) and value else None

    if said("use"):
        return said("use")
    kind = said("type") or str(row.get("type") or "")
    if kind == "agentic":
        return said("member_key")
    if kind == "librarian":
        return use_gate.librarian_use(said("job_type")) if said("job_type") else None
    if kind == "dispatch":
        return use_gate.BEAD_USE
    if kind in ("terminal", "container", "host", "chatwith"):
        by_session = str(row.get("launched_by") or "").startswith("session:")
        return use_gate.CHILD_SESSION_USE if by_session else use_gate.SESSION_USE
    return None


def paid_by_of(harness: str) -> str:
    """Grok runs on an API key, its own or a gateway's, so its calls are
    priced. Claude and Codex sessions run on a plan's sign-in."""
    return "api" if harness == "grok" else "plan"


def read_launch_account(resolution_dir: Path) -> tuple[str, float] | None:
    """The account the launcher's meta file names and when it was chosen
    (epoch seconds), or None. The time is the selection's own, which a resume
    rewrites, else the original launch's."""
    doc = read_launch_meta(resolution_dir)
    token = doc.get("harness_token")
    if not isinstance(token, str) or not token.strip():
        return None
    return token.strip(), launch_time(doc.get("account_selection") or {}, doc.get("launched_at"))


def launch_time(selection: dict[str, Any], launched_at: Any = None) -> float:
    """When the account was chosen, else *launched_at*, else now."""
    for raw in (selection.get("at"), launched_at):
        try:
            return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
    return time.time()


def _account_history(conn: Any, row: dict[str, Any]) -> list[tuple[float, str]]:
    """(since, account) for each launch of the session, oldest first.

    A session registered before launches were recorded has none; its launch
    is recovered once from the launcher's meta file, or from the row itself
    when the row was created with its account (host and dispatched sessions).
    """
    name = row["tmux_name"]
    history = conn.execute(
        "SELECT since, account FROM session_accounts WHERE tmux_name = ? ORDER BY since",
        (name,),
    ).fetchall()
    if history:
        return [(float(s), a) for s, a in history]
    seeds = []
    res = row.get("resolution_dir")
    launch = read_launch_account(Path(res)) if res else None
    if launch is not None:
        seeds.append((launch[1], launch[0]))
    elif row.get("harness_token") and row.get("created_at"):
        seeds.append((float(row["created_at"]), row["harness_token"]))
    for since, account in seeds:
        conn.execute(
            "INSERT OR IGNORE INTO session_accounts (tmux_name, since, account) "
            "VALUES (?, ?, ?)", (name, since, account),
        )
    # Commit here, not with the session's first chunk: a session with no new
    # bytes has no chunk, and the open write would lock the database.
    conn.commit()
    return sorted(seeds)


def _account_at(history: list[tuple[float, str]], at: float) -> str | None:
    index = bisect.bisect_right([since for since, _ in history], at)
    return history[index - 1][1] if index else None


def _read_new_lines(path: Path, offset: int) -> tuple[bytes, int, int]:
    """(complete lines past *offset*, their start offset, the next offset).
    A file shorter than the offset was replaced; it is read from the start.

    A chunk holds at least one whole line: a line longer than the chunk is
    read to its end, or a file would stop at it for good (Home has Codex
    rollouts with 8.6 MB and 11.5 MB lines). A last line still being written
    waits for the next sweep."""
    size = path.stat().st_size
    if size < offset:
        offset = 0
    if size == offset:
        return b"", offset, offset
    with open_session_file(path, "rb") as fh:
        fh.seek(offset)
        data = fh.read(_READ_CHUNK)
        while b"\n" not in data:
            more = fh.read(_READ_CHUNK)
            if not more:
                return b"", offset, offset
            data += more
    end = data.rfind(b"\n")
    return data[:end + 1], offset, offset + end + 1


def sweep_session(conn: Any, row: dict[str, Any]) -> int:
    """Record the calls in this session's transcripts since the last sweep.
    Returns the number of calls read (repeats included)."""
    from tools.dashboard.org_identity import session_org_slug
    from tools.dashboard.session_harness import resolve_harness_for_path

    name = row["tmux_name"]
    org = session_org_slug(row)
    history = _account_history(conn, row)
    res = row.get("resolution_dir")
    meta = read_launch_meta(Path(res)) if res else {}
    use = use_of(meta, row)
    offsets = dict(conn.execute(
        "SELECT path, offset FROM token_usage_files WHERE tmux_name = ?", (name,),
    ))
    read = 0
    for path in transcript_files(row):
        harness = None
        model = row.get("model")
        offset = int(offsets.get(str(path), 0))
        while True:
            try:
                data, start, offset = _read_new_lines(path, offset)
            except OSError:
                break
            if not data:
                break
            harness = harness or resolve_harness_for_path(path).harness
            count, model = _record_lines(conn, path, data, start, offset, harness=harness,
                                         model=model, name=name, org=org, history=history, use=use)
            read += count
            time.sleep(_YIELD_S)
    return read


def _record_lines(conn: Any, path: Path, data: bytes, start: int, next_offset: int, *,
                  harness: Any, model: str | None, name: str, org: str,
                  history: list[tuple[float, str]], use: str | None) -> tuple[int, str | None]:
    """Record one chunk's calls and the file's new offset in one commit.
    Returns the calls read and the model in effect at the chunk's end."""
    from tools.dashboard.dao.dashboard_db import _insert_usage_events
    events: list[dict[str, Any]] = []
    line_offset = start
    for raw in data.splitlines(keepends=True):
        this_offset = line_offset
        line_offset += len(raw)
        if not any(needle in raw for needle in _NEEDLES):
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        model = harness.extract_model(entry, model)
        event = harness.extract_usage_event(entry)
        if not event:
            continue
        key = event.pop("key", None)
        local_key = event.pop("local_key", None) or f"line:{this_offset}"
        at = event.get("at") or path.stat().st_mtime
        events.append({
            **event,
            "event_key": key or f"{path.stem}:{local_key}",
            "tmux_name": name,
            "at": at,
            "harness": harness.name,
            "account": _account_at(history, at),
            "org": org,
            "model": event.get("model") or model,
            "use": use,
            "paid_by": paid_by_of(harness.name),
        })
    _insert_usage_events(conn, events)
    conn.execute(
        "INSERT INTO token_usage_files (path, tmux_name, offset) VALUES (?, ?, ?) "
        "ON CONFLICT(path) DO UPDATE SET offset = excluded.offset",
        (str(path), name, next_offset),
    )
    conn.commit()
    return len(events), model


#: A row under this path says the calls recorded before calls named their use
#: have been given one.
_USES_MARKER = "uses:v1"


def _name_earlier_calls(conn: Any) -> None:
    """Once per machine: give each session's earlier calls their use. Their
    payer stays as it was, so no figure of a day that has closed changes."""
    if conn.execute("SELECT 1 FROM token_usage_files WHERE path = ?", (_USES_MARKER,)).fetchone():
        return
    rows = conn.execute(
        "SELECT s.tmux_name, s.type, s.resolution_dir, s.launched_by FROM tmux_sessions s WHERE EXISTS "
        "(SELECT 1 FROM token_usage u WHERE u.tmux_name = s.tmux_name AND u.use IS NULL)").fetchall()
    for row in map(dict, rows):
        try:
            res = row.get("resolution_dir")
            meta = read_launch_meta(Path(res)) if res else {}
            conn.execute("UPDATE token_usage SET use = ? WHERE tmux_name = ? AND use IS NULL",
                         (use_of(meta, row), row["tmux_name"]))
            conn.commit()       # one session at a time: other writers get their turn
        except sqlite3.OperationalError:
            conn.rollback()     # the database is busy: the next sweep goes on from here
            logger.warning("token ledger: naming earlier calls waits for the next sweep", exc_info=True)
            return
        except Exception:
            conn.rollback()
            logger.exception("token ledger: the earlier calls of %s keep no use", row["tmux_name"])
        time.sleep(_YIELD_S)
    conn.execute("INSERT OR IGNORE INTO token_usage_files (path, tmux_name, offset) VALUES (?, '', 0)",
                 (_USES_MARKER,))
    conn.commit()
    logger.info("token ledger: named the earlier calls of %d sessions", len(rows))


def record_call(call: dict[str, Any], *, use: str, org: str = "", run_id: str = "", index: int = 0) -> bool:
    """Record one call that leaves no transcript, in the terms agreed for a
    run's ``calls`` (graph://660e51cc-9db §3). Its identity is the provider's
    own id, so recording it again counts it once. ``cost_usd`` is what the
    provider reported, and stays null when it reported nothing.

    Never raises: the work the call was for goes on without its record."""
    from tools.dashboard.dao import dashboard_db
    try:
        provider = str(call.get("provider") or "unknown")
        own = str(call.get("call_id") or "")
        cost = call.get("cost_usd")
        dashboard_db.record_usage_events([{
            "event_key": f"call:{provider}:{own}" if own else f"run:{run_id}:{index}",
            "tmux_name": "", "at": float(call.get("at") or time.time()),
            "account": call.get("account") or None, "org": org or None, "model": call.get("model") or None,
            **{name: max(0, int(call.get(name) or 0)) for name in dashboard_db.USAGE_COMPONENTS},
            "use": use, "paid_by": call.get("paid_by") or "api", "provider": provider, "run_id": run_id or None,
            "duration_ms": int(call.get("duration_ms") or 0), "cost_usd": None if cost is None else float(cost),
        }])
        return True
    except Exception:  # noqa: BLE001
        logger.exception("token ledger: a call for %s was not recorded", use)
        return False


#: Writes for work that must not wait for the database. One thread, in order.
_LATER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="token-ledger")


def record_call_later(call: dict[str, Any], *, use: str, org: str = "") -> None:
    """:func:`record_call` in the background, for a caller someone is
    listening to: a busy database must not delay what they hear."""
    if not call.get("call_id"):
        call = {**call, "call_id": uuid.uuid4().hex}
    try:
        _LATER.submit(record_call, call, use=use, org=org)
    except RuntimeError:        # the process is shutting down
        logger.warning("token ledger: a call for %s was not recorded; shutting down", use)


def sweep(*, now: float | None = None, conn: Any = None) -> dict[str, int]:
    """One pass: every session on the first pass on this machine, afterwards
    those active in the last :data:`ACTIVE_WINDOW_S`."""
    from tools.dashboard.dao import dashboard_db
    now = now or time.time()
    conn = conn or dashboard_db.get_conn()
    backfilled = conn.execute(
        "SELECT 1 FROM token_usage_files WHERE path = ?", (_BACKFILL_MARKER,),
    ).fetchone() is not None
    query = ("SELECT tmux_name, project, type, harness, harness_token, model, "
             "created_at, jsonl_path, curr_jsonl_file, resolution_dir, session_uuids, launched_by "
             "FROM tmux_sessions")
    args: tuple = ()
    if backfilled:
        query += " WHERE COALESCE(last_activity, created_at, 0) > ?"
        args = (now - ACTIVE_WINDOW_S,)
    sessions = calls = 0
    for row in conn.execute(query, args).fetchall():
        try:
            calls += sweep_session(conn, dict(row))
            sessions += 1
        except Exception:
            conn.rollback()
            logger.exception("token ledger: sweep failed for %s", row["tmux_name"])
    if not backfilled:
        conn.execute(
            "INSERT OR IGNORE INTO token_usage_files (path, tmux_name, offset) "
            "VALUES (?, '', 0)", (_BACKFILL_MARKER,),
        )
        conn.commit()
        logger.info("token ledger: backfill read %d calls from %d sessions", calls, sessions)
    _name_earlier_calls(conn)
    dashboard_db.prune_usage_sums(conn, now=now)
    return {"sessions": sessions, "calls": calls}
