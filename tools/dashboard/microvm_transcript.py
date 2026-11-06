"""The transcript of a microvm session, copied into its run directory here
(graph://11b8d0f1-4b0 §2 row 8, §3.1, §10.1 transcript, §11 P11; auto-aqp3g,
C3 Home side).

The transcript is not forwarded. For each live microvm session this machine
holds ``GET /api/session/{s}/transcript`` on its host, asking ``from`` the
lengths of its local copies, and writes each ``{file, offset, data_b64}``
record at its offset under ``<run dir>/sessions/`` -- the path a container
session's harness writes through its mount -- so the session monitor's
inotify tail, the viewer, ``graph tail`` and ingestion read it unchanged.
``file`` is relative to the guest's transcript root (``~/.claude/projects``,
the Codex sessions directory), which a container mounts at the same place.

This receiver is the only writer of that copy: one task per session. After
any drop it asks again from the local lengths, so the copy ends
byte-identical to the guest's files (P11: the guest's files are the buffer).
A record that would leave a hole (an offset past the local length) is not
written; the stream is reopened from the local length instead.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from pathlib import Path, PurePosixPath
from urllib.parse import urlencode

logger = logging.getLogger(__name__)

#: How often the set of live microvm sessions is read again.
POLL_S = 2.0
RECONNECT_INITIAL_S = 1.0
RECONNECT_MAX_S = 30.0


def run_dir_for(name: str, agent_runs: Path) -> Path | None:
    """*name*'s run directory: the newest ``<name>-*``, made at launch
    (microvm_launch). None when there is none; never a second one."""
    existing = sorted(p for p in agent_runs.glob(f"{name}-*") if p.is_dir())
    return existing[-1] if existing else None


def safe_path(root: Path, file) -> Path | None:
    """Where *file* (a guest-named path relative to the transcript root)
    lands under *root*, or None when it is not a plain relative path inside
    it. The guest names the file, so nothing it names may leave *root*."""
    if not isinstance(file, str) or not file or "\x00" in file or "\\" in file:
        return None
    rel = PurePosixPath(file)
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        return None
    return root.joinpath(*rel.parts)


def local_lengths(root: Path) -> dict[str, int]:
    """``{relative path: size}`` of every file the guest wrote here; the
    top-level dotfiles (the launch's own ``.session_meta.json``) are this
    machine's, not the guest's."""
    out: dict[str, int] = {}
    if not root.is_dir():
        return out
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(root)
        if len(rel.parts) == 1 and rel.name.startswith("."):
            continue
        out[rel.as_posix()] = path.stat().st_size
    return out


class Gap(Exception):
    """A record starts past the local length: reopen from the local length."""


class Malformed(Exception):
    """A record the contract does not allow (undecodable bytes, a bad
    offset, an event that does not parse): nothing is written, and the
    stream is reopened from the local lengths, as for a gap."""


def write_record(root: Path, record: dict) -> int:
    """Write one ``{file, offset, data_b64}`` record at its offset; returns
    the bytes written (0 for a refused path). Rewriting bytes already held
    is harmless (the guest's files only grow); a record past the local
    length raises :class:`Gap`."""
    path = safe_path(root, record.get("file"))
    if path is None:
        logger.warning("microvm transcript: refused a record for %r", record.get("file"))
        return 0
    offset = record.get("offset")
    try:
        data = base64.b64decode(record.get("data_b64") or "", validate=True)
    except (ValueError, TypeError) as exc:
        raise Malformed(f"{path.name}: undecodable bytes") from exc
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise Malformed(f"{path.name}: offset {offset!r}")
    if offset > 0 and not path.exists():
        raise Gap(f"{path.name}: offset {offset} of a file not held here")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT, 0o644)
    try:
        if offset > os.fstat(fd).st_size:
            raise Gap(f"{path.name}: offset {offset} past {os.fstat(fd).st_size}")
        os.pwrite(fd, data, offset)
    finally:
        os.close(fd)
    return len(data)


def _sse_records(buffer: str):
    """Complete ``data:`` events in *buffer*: ``(records, rest)``."""
    records = []
    while "\n\n" in buffer:
        block, buffer = buffer.split("\n\n", 1)
        data = [line[5:].strip() for line in block.splitlines() if line.startswith("data:")]
        if not data:
            continue
        try:
            record = json.loads("\n".join(data))
        except ValueError as exc:
            raise Malformed("an event does not parse") from exc
        if not isinstance(record, dict):
            raise Malformed("an event is not an object")
        records.append(record)
    return records, buffer


async def follow_once(name: str, host: str, root: Path, connected=None) -> str:
    """One stream: ask *host* for *name*'s transcript from the local lengths
    and write what arrives until it ends. Returns why it ended; calls
    *connected()* once the stream is open."""
    from tools.dashboard import remote_api

    lengths = await asyncio.to_thread(local_lengths, root)
    record, pieces = await remote_api.call(
        (remote_api.FLEET, host), "GET", f"/api/session/{name}/transcript",
        query=urlencode({"from": json.dumps(lengths, sort_keys=True)}),
        headers={"accept": "text/event-stream"})
    if not record.get("ok") or pieces is None:
        if pieces is not None:
            await pieces.cancel()
        return f"refused: {record.get('refusal') or (record.get('result') or {}).get('status')}"
    status = int((record.get("result") or {}).get("status") or 0)
    if status != 200:
        await pieces.cancel()
        return f"status {status}"
    if connected is not None:
        connected()
    buffer = ""
    try:
        async for chunk, _end in pieces:
            buffer += chunk.decode("utf-8", "replace")
            records, buffer = _sse_records(buffer)
            for rec in records:
                await asyncio.to_thread(write_record, root, rec)
    except Gap as exc:
        return f"gap: {exc}"
    except Malformed as exc:
        logger.error("microvm transcript: %s sent a malformed record (%s); nothing "
                     "written, reopening from the local lengths", name, exc)
        return f"malformed: {exc}"
    finally:
        await pieces.cancel()
    return "ended"


class TranscriptReceiver:
    """One follower task per live microvm session whose record is here."""

    def __init__(self, agent_runs: Path, register=None, *, poll_s: float = POLL_S):
        #: ``register(name, sessions_dir, row)``: the session monitor's tail
        #: of the copy, set up once per session, as a container launch does.
        self._agent_runs = agent_runs
        self._register = register
        self._poll_s = poll_s
        self._tasks: dict[str, asyncio.Task] = {}
        self._loop_task: asyncio.Task | None = None
        #: Sessions with no run directory: reported once, never followed.
        self._no_run_dir: set[str] = set()

    def start(self) -> None:
        if self._loop_task is None:
            self._loop_task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        for task in [self._loop_task, *self._tasks.values()]:
            if task is not None:
                task.cancel()
        self._tasks.clear()
        self._loop_task = None

    def live(self) -> dict[str, str]:
        """``{session: host}`` for every live microvm session this machine
        holds the record of, wherever it runs: even a VM on this machine
        shares no disk with the dashboard (§1.3, §10.1)."""
        from tools.dashboard.dao import dashboard_db

        return {name: host for host in dashboard_db.live_microvm_hosts()
                for name in dashboard_db.live_microvm_sessions(host)}

    async def once(self) -> set[str]:
        try:
            live = await asyncio.to_thread(self.live)
        except Exception:
            logger.debug("microvm transcript: live sessions unreadable", exc_info=True)
            return set(self._tasks)
        for name, host in live.items():
            if name in self._no_run_dir:
                continue
            task = self._tasks.get(name)
            if task is None or task.done():
                self._tasks[name] = asyncio.get_running_loop().create_task(
                    self._follow(name, host))
        for name in set(self._tasks) - set(live):
            self._tasks.pop(name).cancel()
        self._no_run_dir &= set(live)
        return set(live)

    async def _run(self) -> None:
        while True:
            await self.once()
            await asyncio.sleep(self._poll_s)

    async def _follow(self, name: str, host: str) -> None:
        from tools.dashboard.dao import dashboard_db

        run_dir = await asyncio.to_thread(run_dir_for, name, self._agent_runs)
        if run_dir is None:
            self._no_run_dir.add(name)
            logger.error("microvm transcript: %s has no run directory under %s; its "
                         "transcript is not followed", name, self._agent_runs)
            return
        root = run_dir / "sessions"
        root.mkdir(parents=True, exist_ok=True)
        if self._register is not None:
            row = await asyncio.to_thread(dashboard_db.get_session, name)
            try:
                await self._register(name, root, row or {})
            except Exception:
                logger.warning("microvm transcript: %s not registered for tailing", name,
                               exc_info=True)
        delay = RECONNECT_INITIAL_S
        while True:
            opened = []
            try:
                why = await follow_once(name, host, root, connected=lambda: opened.append(1))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                why = f"lost: {getattr(exc, 'refusal', None) or type(exc).__name__}"
            logger.info("microvm transcript: %s stream %s; resuming from local lengths",
                        name, why)
            if opened:
                delay = RECONNECT_INITIAL_S     # it was up: come back at once
            await asyncio.sleep(delay)
            if not opened:
                delay = min(delay * 2, RECONNECT_MAX_S)
