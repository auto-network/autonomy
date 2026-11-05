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
"""
from __future__ import annotations

import bisect
from datetime import datetime
import json
import logging
import time
from pathlib import Path
from typing import Any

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


def read_launch_account(resolution_dir: Path) -> tuple[str, float] | None:
    """The account the launcher's meta file names and when it was chosen
    (epoch seconds), or None. The time is the selection's own, which a resume
    rewrites, else the original launch's."""
    for path in (resolution_dir / ".session_meta.json",
                 resolution_dir.parent / ".session_meta.json"):
        try:
            doc = json.loads(path.read_text())
        except (OSError, ValueError, TypeError):
            continue
        if not isinstance(doc, dict):
            continue
        token = doc.get("harness_token")
        if not isinstance(token, str) or not token.strip():
            return None
        selection = doc.get("account_selection") or {}
        for raw in (selection.get("at"), doc.get("launched_at")):
            try:
                return token.strip(), datetime.fromisoformat(
                    str(raw).replace("Z", "+00:00")).timestamp()
            except ValueError:
                continue
        return token.strip(), time.time()
    return None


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
    with open(path, "rb") as fh:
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
                                         model=model, name=name, org=org, history=history)
            read += count
            time.sleep(_YIELD_S)
    return read


def _record_lines(conn: Any, path: Path, data: bytes, start: int, next_offset: int, *,
                  harness: Any, model: str | None, name: str, org: str,
                  history: list[tuple[float, str]]) -> tuple[int, str | None]:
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
        })
    _insert_usage_events(conn, events)
    conn.execute(
        "INSERT INTO token_usage_files (path, tmux_name, offset) VALUES (?, ?, ?) "
        "ON CONFLICT(path) DO UPDATE SET offset = excluded.offset",
        (str(path), name, next_offset),
    )
    conn.commit()
    return len(events), model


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
             "created_at, jsonl_path, curr_jsonl_file, resolution_dir, session_uuids "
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
            logger.exception("token ledger: sweep failed for %s", row["tmux_name"])
    if not backfilled:
        conn.execute(
            "INSERT OR IGNORE INTO token_usage_files (path, tmux_name, offset) "
            "VALUES (?, '', 0)", (_BACKFILL_MARKER,),
        )
        conn.commit()
        logger.info("token ledger: backfill read %d calls from %d sessions", calls, sessions)
    return {"sessions": sessions, "calls": calls}
