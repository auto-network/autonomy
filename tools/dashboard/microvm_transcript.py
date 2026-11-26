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
import re
import json
import logging
import os
from pathlib import Path, PurePosixPath
from urllib.parse import urlencode

logger = logging.getLogger(__name__)

#: How often the set of live microvm sessions is read again.
POLL_S = 2.0


def run_dir_for(name: str, agent_runs: Path) -> Path | None:
    """*name*'s run directory, made at launch (microvm_launch), by the one
    rule (session_monitor.current_run_dir); None when there is none --
    never a second one."""
    from tools.dashboard.session_monitor import current_run_dir

    return current_run_dir(agent_runs, name)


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


#: The files each harness writes under its transcript root, as the guest
#: names them (relative to that root, as a container's run directory
#: ``sessions/`` holds them; agreed with the guest's transcript.follow,
#: auto-2uxol.5). No segment may start with a dot, so a ``.session_meta.json``
#: (which graph ingest reads) is refused at any depth (auto-2uxol.10, §11 P18).
#: Claude: ``<project dir>/<session>.jsonl``, and its subagents'
#: ``<project dir>/<session>/subagents/<agent>.jsonl`` with their
#: ``.meta.json``. Codex: ``YYYY/MM/DD/rollout-<ts>-<uuid>.jsonl`` (a forked
#: subagent is a sibling rollout). Grok: ``<url-encoded cwd>/<session>/
#: updates.jsonl`` and the ``summary.json`` beside it, which the reader needs
#: to tell a main session from a subagent; its other sidecars and
#: ``prompt_history.jsonl`` are not read here and are not written.
TRANSCRIPT_LAYOUTS = {
    "claude": (
        re.compile(r"[^/.][^/]*/[^/.][^/]*\.jsonl"),
        re.compile(r"[^/.][^/]*/[^/.][^/]*/subagents/[^/.][^/]*\.(?:jsonl|meta\.json)"),
    ),
    "codex": (
        re.compile(r"\d{4}/\d{2}/\d{2}/rollout-[^/]+\.jsonl"),
    ),
    "grok": (
        re.compile(r"[^/.][^/]*/[^/.][^/]*/(?:updates\.jsonl|summary\.json)"),
    ),
}


def in_layout(file: str, harness: str | None) -> bool:
    """Whether *file* is one the session's *harness* writes."""
    return any(p.fullmatch(file) for p in TRANSCRIPT_LAYOUTS.get(harness or "claude", ()))


class Gap(Exception):
    """A record starts past the local length: reopen from the local length."""


class TooLarge(Exception):
    """The copy would pass the session disk's size: the guest cannot have
    written it, so the copy stops and the card says why."""

    code = "transcript-copy-too-large"


class Malformed(Exception):
    """A record the contract does not allow (undecodable bytes, a bad
    offset, an event that does not parse): nothing is written, and the
    stream is reopened from the local lengths, as for a gap."""


def write_record(root: Path, record: dict, *, harness: str | None = "claude",
                 room: int | None = None) -> int:
    """Write one ``{file, offset, data_b64}`` record at its offset; returns
    the bytes written (0 for a refused path: not a plain relative path, or
    not one the session's *harness* writes). A record at offset 0 for a file
    held longer means the file started over in the guest (truncated or
    replaced; the guest follows it from 0 again, auto-mz8k8): the copy is
    truncated, then written. Otherwise the guest's files only grow, so a
    record that rewrites bytes already held is :class:`Malformed`; a record
    past the local length raises :class:`Gap`; one that would take the copy
    past *room* more bytes raises :class:`TooLarge`."""
    path = safe_path(root, record.get("file"))
    if path is None or not in_layout(record["file"], harness):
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
    held = path.stat().st_size if path.exists() else 0
    if offset > held:
        raise Gap(f"{path.name}: offset {offset} past {held}")
    if 0 < offset < held:
        raise Malformed(f"{path.name}: offset {offset} rewrites bytes held to {held}")
    if room is not None and len(data) > room:
        raise TooLarge(f"{path.name}: {len(data)} more bytes, {room} left of the session disk")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if offset == 0 else 0), 0o644)
    try:
        os.pwrite(fd, data, offset)
    finally:
        os.close(fd)
    return len(data)


def _records(sse, chunk: bytes) -> list[dict]:
    """The complete ``data`` events in *chunk*, parsed by the SSE reader
    RemoteEvents uses (remote_sessions._Sse); an event that does not parse,
    or is not an object, is :class:`Malformed`."""
    records = []
    for _event, raw in sse.feed(chunk):
        try:
            record = json.loads(raw)
        except ValueError as exc:
            raise Malformed("an event does not parse") from exc
        if not isinstance(record, dict):
            raise Malformed("an event is not an object")
        records.append(record)
    return records


async def follow_once(name: str, host: str, root: Path, connected=None, *,
                      harness: str | None = "claude", limit: int | None = None) -> str:
    """One stream: ask *host* for *name*'s transcript from the local lengths
    and write what arrives until it ends. Returns why it ended; calls
    *connected()* once the stream is open. *limit* bounds the whole copy
    (the session disk's size): passing it raises :class:`TooLarge`."""
    from tools.dashboard import remote_api

    lengths = await asyncio.to_thread(local_lengths, root)
    record, pieces = await remote_api.call(
        await remote_api.host_target(host, name), "GET", f"/api/session/{name}/transcript",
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
    from tools.dashboard.remote_sessions import _Sse

    if connected is not None:
        connected()
    sse = _Sse()
    try:
        async for chunk, _end in pieces:
            for rec in _records(sse, chunk):
                rel = rec.get("file")
                if rec.get("offset") == 0 and rel in lengths:
                    lengths[rel] = 0               # the file starts over (auto-mz8k8)
                room = None if limit is None else limit - sum(lengths.values())
                wrote = await asyncio.to_thread(write_record, root, rec, harness=harness,
                                                room=room)
                if wrote:
                    lengths[rel] = lengths.get(rel, 0) + wrote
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
    """One follower task per live microvm session whose record is here
    (keyed_supervisor.KeyedTasks), each reopening with the shared backoff."""

    def __init__(self, agent_runs: Path, register=None, *, finish=None,
                 poll_s: float = POLL_S):
        #: ``register(name, sessions_dir, row)``: the session monitor's tail
        #: of the copy, set up once per session, as a container launch does.
        #: ``finish(name, row)``: what a container's death runs once its
        #: transcript is complete (final graph catch-up, watch removal),
        #: awaited when an ended session's stream has drained.
        from tools.dashboard.keyed_supervisor import KeyedTasks

        self._agent_runs = agent_runs
        self._register = register
        self._finish = finish
        #: The host of each session being followed, so an ended one keeps
        #: its stream until the host closes it (auto-aqp3g L5).
        self._hosts: dict[str, str] = {}
        #: Ended sessions whose stream drained: followed no more.
        self._drained: set[str] = set()
        #: Sessions with no run directory: reported once, never followed.
        self._no_run_dir: set[str] = set()
        self._keyed = KeyedTasks(self._wanted, self._follow, interval=poll_s,
                                 what="microvm transcript")

    @property
    def _tasks(self) -> dict:
        return self._keyed.tasks

    def start(self) -> None:
        self._keyed.start()

    async def stop(self) -> None:
        await self._keyed.stop()

    async def once(self) -> set[str]:
        return await self._keyed.once()

    def live(self) -> dict[str, str]:
        """``{session: host}`` for every live microvm session this machine
        holds the record of, wherever it runs: even a VM on this machine
        shares no disk with the dashboard (§1.3, §10.1)."""
        from tools.dashboard.dao import dashboard_db

        return {name: host for host in dashboard_db.live_microvm_hosts()
                for name in dashboard_db.live_microvm_sessions(host)}

    def _wanted(self) -> dict[str, str]:
        live = self.live()
        self._no_run_dir &= set(live)
        wanted = {name: host for name, host in live.items() if name not in self._no_run_dir}
        # A session that ended while followed keeps its stream until the host
        # closes it: the last bytes are written after the harness exits, and
        # the host stops the VM only once they drained (L5).
        for name, task in list(self._keyed.tasks.items()):
            if name not in wanted and name not in self._drained and not task.done() \
                    and name in self._hosts:
                wanted[name] = self._hosts[name]
        self._drained -= set(live)
        return wanted

    async def _follow(self, name: str, host: str) -> None:
        from tools.dashboard.dao import dashboard_db
        from tools.dashboard.keyed_supervisor import DONE, reconnecting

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

        self._hosts[name] = host
        from tools.dashboard.microvm_launch import SESSION_GIB

        harness = ((await asyncio.to_thread(dashboard_db.get_session, name)) or {}).get(
            "harness") or "claude"
        # The copy can never be larger than the session disk the grant gave
        # the VM (§11 P18).
        limit = SESSION_GIB * 1024 ** 3

        async def attempt():
            opened = []
            try:
                why = await follow_once(name, host, root, connected=lambda: opened.append(1),
                                        harness=harness, limit=limit)
            except asyncio.CancelledError:
                raise
            except TooLarge as exc:
                logger.error("microvm transcript: %s: %s; the copy stops", name, exc)
                await asyncio.to_thread(_fail_too_large, name, str(exc))
                await self._finished(name, await asyncio.to_thread(
                    dashboard_db.get_session, name) or {})
                return DONE
            except Exception as exc:
                why = f"lost: {getattr(exc, 'refusal', None) or type(exc).__name__}"
            row = await asyncio.to_thread(dashboard_db.get_session, name)
            if (row or {}).get("state") in ("ENDED", "FAILED") and _drained(why):
                # The host closed the ended session's stream, or has no such
                # session: the copy is complete.
                logger.info("microvm transcript: %s ended and its stream %s; the copy is "
                            "complete", name, why)
                await self._finished(name, row or {})
                return DONE
            logger.info("microvm transcript: %s stream %s; resuming from local lengths",
                        name, why)
            return bool(opened)

        await reconnecting(attempt)

    async def _finished(self, name: str, row: dict) -> None:
        self._drained.add(name)
        self._hosts.pop(name, None)
        if self._finish is not None:
            try:
                await self._finish(name, row)
            except Exception:
                logger.warning("microvm transcript: %s end steps failed", name, exc_info=True)


def _fail_too_large(name: str, detail: str) -> None:
    """The card's typed failure for a copy that passed the session disk."""
    from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY

    STATE_AUTHORITY.transition(
        name, "FAILED", cause="microvm-transcript",
        reason=f"{TooLarge.code}: the transcript copy would pass the session disk ({detail})",
        failed_phase="transcript", retryable=False)


def _drained(why: str) -> bool:
    """Whether a stream that ended with *why* left nothing more to copy: the
    host closed it, or answered 404 (the session is gone). Any other status,
    a transport refusal or a lost connection is reopened from the local
    lengths with the shared backoff (P11)."""
    return why in ("ended", "status 404")
