"""The host service's runtime session routes (C2 and C3's host halves; design
graph://11b8d0f1-4b0 §10.1, §10.3): the dashboard's own paths and shapes,
answered by calling the session's guest agent over Contract V.

* ``POST /api/session/send`` ``{tmux_session, message, client_id?}`` ->
  ``term.send_text``; the viewer's ``client_id`` is the ``send_id``, so the
  guest's 10-minute duplicate drop makes a retried send safe (a send with no
  client_id gets a fresh one per call).
* ``POST /api/session/{s}/interrupt`` (Escape), ``/background`` (C-b) and
  ``POST /api/session/{s}/keys`` ``{keys}`` -> ``term.keys``.
* ``GET /api/session/{s}/screen`` -> ``term.capture`` as ``{text, rows,
  cols, captured_at}``.
* ``GET /api/terminal/{s}/stream?rows=&cols=&read_only=`` -> ``term.attach`` as
  server-sent events (``attached {id, read_only}``, ``data`` base64,
  ``exit``), and ``POST /api/terminal/{s}/input`` ``{id, seq?, data?, rows?,
  cols?}`` for that attachment, numbered input typed exactly once and in
  order (terminal_stream.write_numbered itself). A read-only attachment
  (an organization member's, as today) takes resizes only.
* ``GET /api/session/{s}/transcript?from=<JSON map file -> offset>`` ->
  ``transcript.follow`` as server-sent events, one ``data: {file, offset,
  data_b64}`` per record, following until the caller closes (note v5).
* ``GET /api/session/{s}/output/{path}`` -> ``files.get`` of the guest's
  ``/workspace/output/<path>``, as the dashboard's own output route serves
  the run directory: the bytes, streamed; 404 ``file not found``; over
  64 MiB 413 ``too-large`` with the ``size`` (§10.1), decided before any
  byte is sent (auto-hcddq).
* ``POST /api/session/{s}/upload`` (one or more ``file`` parts, the body
  the dashboard's own upload route takes) -> each file spooled here, then
  ``files.put`` with its size into the guest's
  ``/workspace/output/.uploads/<name>``; the dashboard's own upload
  answer, ``path`` the in-guest path and ``rel_path`` ``.uploads/<name>``.
* ``POST /api/session/{s}/secrets`` ``{records: [{name, sealed_b64, uid,
  mode} or {name, destroy: true}]}`` -> ``secrets.write`` /
  ``secrets.destroy``, in order; ``{ok, written}`` naming every record
  processed (an empty list is a no-op), or the
  guest's typed refusal (``guest-key-changed``). The host carries the sealed
  records as they came: it never opens one and never logs a body (P4).

* ``POST /api/worktrees/{s}/locate-tree`` (E2.2, design §3.2.3) -> the
  guest's ``git.locate_tree``: which of the session's repositories holds a
  commit's tree, and its change against the parent (the commit-sign
  planner's worktree_for_tree and diff for a VM session).

* ``/api/worktrees/{s}/{repo}/{bundle,status,diff,sync-base}`` (E2.2,
  graph://aaecb7c9-ab2 task 2) -> the guest's git ops on the session's clone
  of *repo* (its mount, base and session branch from the launch bundle's
  launch.json): ``GET bundle`` (``git.bundle``, base..session/<name>, the
  bytes; 409 ``{error, ahead: 0}`` when nothing is ahead, as the dashboard's
  own bundle route; ``?tree=<id>`` adds the tree of a commit awaiting its
  signature, for the commit-sign desk's diff, auto-5xjcf), ``GET status`` (``worktree.status``), ``GET diff``
  (``git.diff``, the changes route's ``{files, patch}``) and ``POST
  sync-base`` (the body a bundle of the base's newer commits: ``files.put``
  into the guest, then ``git.apply_bundle`` fast-forwards the base).

Every route first checks the session's grant and caller
(``SessionService.authorize``, P3).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import os
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from tools.dashboard import remote_api
from tools.dashboard.upload_names import unique_name, upload_name
from tools.fleet.hostsvc.guest_link import GUEST_TIMEOUT, GUEST_UNREACHABLE, GuestRefused
from tools.fleet.hostsvc.session_api import HOST_CALLERS
from tools.fleet.hostsvc.multipart import MultipartStream

#: Seconds between keepalive comments on a quiet stream (terminal_stream's).
KEEPALIVE_S = 15.0
MAX_INPUT_BYTES = 256 * 1024
MIN_DIM, MAX_DIM = 2, 1000

NO_SUCH_ATTACHMENT = "no-such-attachment"
#: The guest's output directory, the run directory a container shares.
GUEST_OUTPUT = "/workspace/output"
#: The output route's limit (§10.1: share tiles, decision.json; 64 MiB).
logger = logging.getLogger(__name__)
OUTPUT_MAX_BYTES = 64 * 1024 * 1024
#: The bundle route's one answer for a session branch with no commits ahead.
NOTHING_AHEAD = "nothing-ahead"
#: The most a stopped session's output archive may hold (auto-gpenb).
ARCHIVE_MAX_BYTES = 8 * 1024 ** 3
#: The fixed-length line output.tar ends with once the guest's archive arrived
#: whole: its size and sha256 as the guest counted them and the host checked.
#: A stream cut short (the guest failed, the host's limit, a lost link) ends
#: without it, so the reader never takes a shorter tar for the archive
#: (security review, auto-gpenb).
_TRAILER = b"\nAUTONOMY-ARCHIVE-END %020d %s\n"
ARCHIVE_TRAILER_LEN = len(_TRAILER % (0, b"0" * 64))


def archive_trailer(size: int, sha256: str) -> bytes:
    return _TRAILER % (size, sha256.encode())


def parse_archive_trailer(tail: bytes) -> tuple[int, str] | None:
    """``(size, sha256)`` of an output.tar's last ARCHIVE_TRAILER_LEN bytes, or
    None when they are not the trailer."""
    import re

    m = re.fullmatch(rb"\nAUTONOMY-ARCHIVE-END (\d{20}) ([0-9a-f]{64})\n", tail)
    return (int(m.group(1)), m.group(2).decode()) if m else None
TOO_LARGE = "too-large"
#: A guest stream record whose bytes are not base64.
GUEST_BAD_REPLY = "guest-bad-reply"
#: Raw bytes per files.put record (start_sequence's PUT_CHUNK).
PUT_CHUNK = 48 * 1024


def clamp(value, default: int) -> int:
    try:
        return max(MIN_DIM, min(MAX_DIM, int(value)))
    except (TypeError, ValueError):
        return default


class _TooLarge(Exception):
    pass


class _BadReply(Exception):
    pass


def _guest_bytes(data_b64: str, op: str) -> bytes:
    """A guest stream record's bytes; _BadReply when they are not base64."""
    import binascii

    try:
        return base64.b64decode(data_b64, validate=True)
    except (binascii.Error, ValueError):
        raise _BadReply(f"the guest's {op} record is not base64") from None


def _transfer_deadline(limit: int) -> float:
    """A guest stream's whole-transfer deadline, as the folder routes'
    (auto-z766l): a base plus *limit* at the slowest rate allowed."""
    from tools.fleet.hostsvc.folder_writer import transfer_deadline

    return transfer_deadline(limit, time.monotonic())


def _record_wait(deadline: float) -> float:
    """How long the next stream record may take: the per-record deadline,
    within what the transfer's own deadline leaves (folder_writer._wait)."""
    from tools.fleet.hostsvc.folder_writer import STREAM_RECORD_TIMEOUT_S

    left = deadline - time.monotonic()
    if left <= 0:
        raise GuestRefused(GUEST_TIMEOUT, "the transfer's deadline passed")
    return min(STREAM_RECORD_TIMEOUT_S, left)


def _unlink_quietly(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _guest_refusal(exc: GuestRefused) -> JSONResponse:
    status = {GUEST_UNREACHABLE: 503, GUEST_TIMEOUT: 504, "harness-not-running": 409,
              "bad-request": 400}.get(exc.code, 409)
    return JSONResponse({"error": exc.detail or exc.code, "refusal": exc.code},
                        status_code=status)


class TranscriptFlow:
    """What the transcript route has relayed, per session: how many streams
    are open and when one last carried a record (``time.monotonic()``), so
    a stop after the harness exits waits for the transcript to drain
    (auto-aqp3g, L5)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.open: dict[str, int] = {}
        self.last: dict[str, float] = {}

    def opened(self, session: str) -> None:
        with self.lock:
            self.open[session] = self.open.get(session, 0) + 1

    def closed(self, session: str) -> None:
        with self.lock:
            self.open[session] = max(0, self.open.get(session, 0) - 1)

    def carried(self, session: str) -> None:
        with self.lock:
            self.last[session] = time.monotonic()

    def state(self, session: str) -> tuple[int, float | None]:
        """``(open streams, when one last carried a record)``."""
        with self.lock:
            return self.open.get(session, 0), self.last.get(session)


@dataclass
class Attachment:
    """One viewer's term.attach stream."""

    id: str
    session: str
    stream: object
    read_only: bool
    #: Numbered input, kept as terminal_stream.Attachment keeps it.
    next_seq: int = 0
    early: dict = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class Runtime:
    """The runtime routes' state: the guest links and the open attachments."""

    def __init__(self, service, guests, flow: TranscriptFlow | None = None, *,
                 guest_output: str = GUEST_OUTPUT):
        self.service = service
        self.guests = guests
        self.attachments: dict[str, Attachment] = {}
        self.flow = flow or TranscriptFlow()
        self.guest_output = guest_output.rstrip("/")

    def call(self, name: str, op: str, body: dict) -> dict:
        return self.guests.request(name, op, body)

    # ---- files into and out of the guest (auto-hcddq) -----------------------
    def guest_exists(self, name: str, path: str) -> bool:
        """Whether *path* is a file in the guest's output directory."""
        try:
            stream = self.guests.stream(name, "files.get", {"path": path})
        except GuestRefused as exc:
            if exc.code in ("not-found", "path-refused"):
                return False
            raise
        stream.close()
        return True

    def put(self, name: str, local: str, path: str, deadline: float | None = None) -> int:
        """``files.put`` the file *local* at the guest's *path*, declaring
        its size; the size written. With *deadline* (a transfer deadline,
        time.monotonic()), the open, each send and the final answer wait at
        most the per-record deadline within it (GuestRefused guest-timeout)."""
        def wait():
            return None if deadline is None else _record_wait(deadline)

        size = os.path.getsize(local)
        stream = self.guests.stream(name, "files.put", {"path": path, "mode": 0o644,
                                                        "size": size}, wait())
        try:
            with open(local, "rb") as f:
                for chunk in iter(lambda: f.read(PUT_CHUNK), b""):
                    stream.send({"data_b64": base64.b64encode(chunk).decode("ascii")}, wait())
            stream.send({"end": True}, wait())
            done = stream.recv(wait())
        finally:
            stream.close()
        if not done or not done.get("ok"):
            raise GuestRefused(str((done or {}).get("refusal") or "put-failed"),
                               str((done or {}).get("detail") or ""))
        return int((done.get("result") or {}).get("size", size))


    # numbered terminal input ------------------------------------------------
    def _write(self, att: Attachment, data: bytes) -> None:
        att.stream.send({"data_b64": base64.b64encode(data).decode("ascii")})

    async def write_numbered(self, att: Attachment, seq: int, data: bytes) -> str:
        """The dashboard's own numbered-input rule (terminal_stream.
        write_numbered: typed, duplicate, held), writing to the guest's
        stream."""
        from tools.dashboard import terminal_stream

        return await terminal_stream.write_numbered(
            att, seq, data, write_fn=lambda chunk: asyncio.to_thread(self._write, att, chunk))

class UploadBody(MultipartStream):
    """The upload route's body: each ``file`` part spooled to a file under
    *spool* as it arrives (the guest's put declares its size); other parts
    are ignored, as the dashboard's route reads only ``file``."""

    def __init__(self, content_type: str, spool: str):
        super().__init__(content_type, "an upload")
        self.spool = spool
        self.files: list[tuple[str | None, str]] = []
        self._out = None

    def start_part(self, name, filename, headers) -> None:
        if name == "file":
            fd, path = tempfile.mkstemp(dir=self.spool, prefix="upload-")
            self._out = os.fdopen(fd, "wb")
            self.files.append((filename, path))

    def take(self, data: bytes) -> None:
        if self._out is not None:
            self._out.write(data)

    def end_part(self) -> None:
        if self._out is not None:
            self._out.close()
            self._out = None

    def discard(self) -> None:
        if self._out is not None:
            self._out.close()
        for _name, path in self.files:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass



def _read_only(request: Request) -> bool:
    """Whether this attachment is read-only (note v16 §10.1): the member's
    dashboard sends ``read_only=1`` for a read-only caller (today's route:
    an organization member's terminal is ``tmux attach -r``); without it the
    attach is writable."""
    return request.query_params.get("read_only") == "1"


def _sse(event: str | None, data: str) -> bytes:
    return (f"event: {event}\n" if event else "").encode() + f"data: {data}\n\n".encode()


async def _relay_stream(stream, render):
    """Server-sent events from a guest stream: ``render(rec)`` for each
    record (None skips it), a keepalive comment while it is quiet, and the
    stream closed when the caller goes away. Closed directly, here and in the
    routes below: a caller who leaves cancels every await, and a close handed
    to a thread that way may never run. The reader would then wait for ever
    and hold the line to the guest."""
    queue: asyncio.Queue = asyncio.Queue(maxsize=64)
    loop = asyncio.get_running_loop()

    def pump():
        while True:
            rec = stream.recv()
            fut = asyncio.run_coroutine_threadsafe(queue.put(rec), loop)
            try:
                fut.result()
            except Exception:
                return
            if rec is None or rec.get("end"):
                return

    threading.Thread(target=pump, name="guest-stream", daemon=True).start()
    try:
        while True:
            try:
                rec = await asyncio.wait_for(queue.get(), KEEPALIVE_S)
            except asyncio.TimeoutError:
                yield b": keepalive\n\n"
                continue
            out = render(rec)
            if out:
                yield out
            if rec is None or rec.get("end"):
                return
    finally:
        stream.close()


def routes(service, runtime: Runtime) -> list[Route]:
    def authorized(request: Request, name: str, *, quiet: bool = False):
        return asyncio.to_thread(service.authorize, name,
                                 request.scope.get(remote_api.SCOPE_KEY), quiet=quiet)

    async def guest(name: str, op: str, body: dict):
        try:
            return await asyncio.to_thread(runtime.call, name, op, body), None
        except GuestRefused as exc:
            return None, _guest_refusal(exc)

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="tmux_session")
    async def send(request: Request):
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "a JSON object is required"}, status_code=400)
        name = str(body.get("tmux_session") or "").strip()
        message = body.get("message") or ""
        client_id = str(body.get("client_id") or "").strip()
        if not name:
            return JSONResponse({"error": "tmux_session is required"}, status_code=400)
        if not message:
            return JSONResponse({"error": "message is required"}, status_code=400)
        _record, refused = await authorized(request, name)
        if refused is not None:
            return refused
        result, refused = await guest(name, "term.send_text", {
            "send_id": client_id or secrets.token_hex(16), "text": str(message)})
        if refused is not None:
            return refused
        resp = {"ok": True, "tmux_session": name, "last_input_at": time.time()}
        if client_id:
            resp["client_id"] = client_id
        if result.get("duplicate"):
            resp["status"] = "duplicate"
        return JSONResponse(resp)

    def keys_route(fixed: list[str] | None):
        @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
        async def handler(request: Request):
            name = request.path_params["session"]
            _record, refused = await authorized(request, name)
            if refused is not None:
                return refused
            if fixed is not None:
                keys = fixed
            else:
                try:
                    body = await request.json()
                except ValueError:
                    body = None
                keys = body.get("keys") if isinstance(body, dict) else None
                if not isinstance(keys, list) or not keys or not all(
                        isinstance(k, str) and k for k in keys):
                    return JSONResponse({"error": "keys is a non-empty list of tmux key names"},
                                        status_code=400)
            result, refused = await guest(name, "term.keys", {"keys": keys})
            if refused is not None:
                return refused
            return JSONResponse({"ok": True, **result})

        return handler

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def screen(request: Request):
        name = request.path_params["session"]
        _record, refused = await authorized(request, name)
        if refused is not None:
            return refused
        result, refused = await guest(name, "term.capture", {})
        if refused is not None:
            return refused
        return JSONResponse({"text": result.get("text", ""), "rows": result.get("rows"),
                             "cols": result.get("cols"), "captured_at": time.time()})

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def terminal_stream(request: Request):
        name = request.path_params["session"]
        _record, refused = await authorized(request, name)
        if refused is not None:
            return refused
        rows = clamp(request.query_params.get("rows"), 40)
        cols = clamp(request.query_params.get("cols"), 120)
        read_only = _read_only(request)
        try:
            stream = await asyncio.to_thread(runtime.guests.stream, name, "term.attach",
                                             {"rows": rows, "cols": cols, "read_only": read_only})
        except GuestRefused as exc:
            return _guest_refusal(exc)
        att = Attachment(id=secrets.token_hex(16), session=name, stream=stream,
                         read_only=read_only)
        runtime.attachments[att.id] = att

        def render(rec):
            if rec is None or rec.get("end"):
                return _sse("exit", json.dumps({"exit": (rec or {}).get("exit")}))
            if isinstance(rec.get("data_b64"), str):
                return _sse("data", rec["data_b64"])
            return None

        async def events():
            yield _sse("attached", json.dumps({"id": att.id, "read_only": att.read_only}))
            try:
                async for piece in _relay_stream(stream, render):
                    yield piece
            finally:
                runtime.attachments.pop(att.id, None)

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"cache-control": "no-store"})

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def terminal_input(request: Request):
        name = request.path_params["session"]
        _record, refused = await authorized(request, name)
        if refused is not None:
            return refused
        try:
            body = await request.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"error": "a JSON object is required"}, status_code=400)
        att = runtime.attachments.get(str(body.get("id") or ""))
        if att is None or att.session != name:
            return JSONResponse({"error": "no such terminal attachment",
                                 "refusal": NO_SUCH_ATTACHMENT}, status_code=404)
        try:
            if body.get("rows") is not None and body.get("cols") is not None:
                await asyncio.to_thread(att.stream.send, {"resize": {
                    "rows": clamp(body["rows"], 40), "cols": clamp(body["cols"], 120)}})
            data = body.get("data")
            if not data:
                return JSONResponse({"ok": True})
            if att.read_only:
                return JSONResponse({"error": "this terminal is read-only"}, status_code=403)
            raw = str(data).encode("utf-8")
            if len(raw) > MAX_INPUT_BYTES:
                return JSONResponse({"error": "input too large"}, status_code=413)
            if body.get("seq") is None:
                await asyncio.to_thread(runtime._write, att, raw)
                return JSONResponse({"ok": True})
            outcome = await runtime.write_numbered(att, int(body["seq"]), raw)
        except (TypeError, ValueError) as exc:
            return JSONResponse({"error": f"bad input batch: {exc}"}, status_code=400)
        except OSError as exc:
            return JSONResponse({"error": f"terminal input failed: {exc}"}, status_code=409)
        return JSONResponse({"ok": True, "input": outcome, "next_seq": att.next_seq})

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def transcript(request: Request):
        name = request.path_params["session"]
        _record, refused = await authorized(request, name)
        if refused is not None:
            return refused
        raw = request.query_params.get("from") or "{}"
        try:
            start = json.loads(raw)
        except ValueError:
            start = None
        if not isinstance(start, dict):
            return JSONResponse({"error": "from is a JSON map of file to byte offset"},
                                status_code=400)
        try:
            stream = await asyncio.to_thread(runtime.guests.stream, name,
                                             "transcript.follow", {"from": start})
        except GuestRefused as exc:
            return _guest_refusal(exc)

        def render(rec):
            if rec is None or rec.get("end") or "file" not in rec:
                return None
            runtime.flow.carried(name)
            return _sse(None, json.dumps({"file": rec["file"], "offset": rec["offset"],
                                          "data_b64": rec["data_b64"]}, sort_keys=True))

        async def follow():
            runtime.flow.opened(name)
            try:
                async for piece in _relay_stream(stream, render):
                    yield piece
            finally:
                runtime.flow.closed(name)

        return StreamingResponse(follow(), media_type="text/event-stream",
                                 headers={"cache-control": "no-store"})

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def output(request: Request):
        name, rel = request.path_params["session"], request.path_params["path"]
        _record, refused = await authorized(request, name)
        if refused is not None:
            return refused
        if not rel or rel.startswith("/") or ".." in PurePosixPath(rel).parts:
            return JSONResponse({"error": "invalid path"}, status_code=400)
        try:
            stream = await asyncio.to_thread(runtime.guests.stream, name, "files.get",
                                             {"path": f"{runtime.guest_output}/{rel}"})
        except GuestRefused as exc:
            if exc.code in ("not-found", "path-refused"):
                return JSONResponse({"error": "file not found"}, status_code=404)
            return _guest_refusal(exc)
        size = int(stream.result.get("size") or 0)
        if size > OUTPUT_MAX_BYTES:
            stream.close()
            return JSONResponse({"error": f"{rel} is {size} bytes, over the "
                                          f"{OUTPUT_MAX_BYTES}-byte output limit",
                                 "refusal": TOO_LARGE, "size": size}, status_code=413)

        async def body():
            try:
                while True:
                    rec = await asyncio.to_thread(stream.recv)
                    if rec is None or rec.get("end"):
                        return
                    if isinstance(rec.get("data_b64"), str):
                        yield base64.b64decode(rec["data_b64"])
            finally:
                stream.close()

        mime, _ = mimetypes.guess_type(PurePosixPath(rel).name)
        return StreamingResponse(body(), media_type=mime or "application/octet-stream",
                                 headers={"Cache-Control": "public, max-age=31536000, immutable",
                                          "content-length": str(size)})

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def output_tar(request: Request):
        """``GET /api/session/{s}/output.tar`` (auto-gpenb): the guest's whole
        output directory and its transcripts as one tar (files.tar), for the
        reclaim's archive of
        a stopped session booted only for it, ended by the archive trailer
        once the guest's size and sha256 match what arrived. At most
        ARCHIVE_MAX_BYTES; past that, or when the guest fails, the stream
        ends without the trailer and the reclaim keeps the disk."""
        name = request.path_params["session"]
        _record, refused = await authorized(request, name)
        if refused is not None:
            return refused
        try:
            stream = await asyncio.to_thread(runtime.guests.stream, name, "files.tar",
                                             {"transcripts": True})
        except GuestRefused as exc:
            return _guest_refusal(exc)

        async def body():
            import hashlib

            sent, digest = 0, hashlib.sha256()
            try:
                while True:
                    rec = await asyncio.to_thread(stream.recv)
                    if rec is None or rec.get("error"):
                        logger.warning("hostsvc %s: the output archive ended short: %s", name,
                                       (rec or {}).get("error") or "the guest's stream closed")
                        return
                    if rec.get("end"):
                        if rec.get("size") == sent and rec.get("sha256") == digest.hexdigest():
                            yield archive_trailer(sent, digest.hexdigest())
                        else:
                            logger.warning("hostsvc %s: the output archive does not match the "
                                           "guest's count (%s bytes, %s)", name, sent,
                                           digest.hexdigest()[:12])
                        return
                    if isinstance(rec.get("data_b64"), str):
                        data = base64.b64decode(rec["data_b64"])
                        sent += len(data)
                        if sent > ARCHIVE_MAX_BYTES:
                            logger.warning("hostsvc %s: output archive over %d bytes; cut short",
                                           name, ARCHIVE_MAX_BYTES)
                            return
                        digest.update(data)
                        yield data
            finally:
                stream.close()

        return StreamingResponse(body(), media_type="application/x-tar")

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session", max_body=None)
    async def upload(request: Request):
        name = request.path_params["session"]
        _record, refused = await authorized(request, name)
        if refused is not None:
            return refused
        spool = os.path.join(service.state_dir, "upload-spool")
        os.makedirs(spool, exist_ok=True)
        try:
            body = UploadBody(request.headers.get("content-type", ""), spool)
        except ValueError:
            return JSONResponse({"error": "invalid multipart form"}, status_code=400)
        try:
            try:
                async for chunk in request.stream():
                    await asyncio.to_thread(body.feed, chunk)
                    if body.finished:
                        break
                if not body.finished:
                    raise ValueError("the body ended before its closing delimiter")
            except ValueError:
                return JSONResponse({"error": "invalid multipart form"}, status_code=400)
            if not body.files:
                return JSONResponse({"error": "file field is required"}, status_code=400)
            results = []
            for filename, local in body.files:
                # The dashboard's own naming rule (tools/dashboard/upload_names),
                # a name already in the guest's .uploads getting _1, _2, ...
                candidate = await asyncio.to_thread(
                    unique_name, upload_name(filename),
                    lambda n: runtime.guest_exists(
                        name, f"{runtime.guest_output}/.uploads/{n}"))
                guest_path = f"{runtime.guest_output}/.uploads/{candidate}"
                try:
                    size = await asyncio.to_thread(runtime.put, name, local, guest_path)
                except GuestRefused as exc:
                    return _guest_refusal(exc)
                results.append({"path": guest_path, "host_path": guest_path,
                                "filename": candidate, "rel_path": f".uploads/{candidate}",
                                "mime": mimetypes.guess_type(candidate)[0]
                                or "application/octet-stream", "size": size})
        finally:
            body.discard()
        first = results[0]
        return JSONResponse({"ok": True, "files": results, "path": first["path"],
                             "host_path": first["host_path"], "filename": first["filename"]})

    # ---- worktrees (E2.2) -------------------------------------------------------
    async def session_repos(request: Request):
        """``(the session's launch.json repo entries, None)``, or ``(None,
        refusal)``; a repo is named by its git bundle's stem
        (``<repo>.bundle``)."""
        from tools.fleet.hostsvc.start_sequence import launch_doc

        name = request.path_params["session"]
        record, refused = await authorized(request, name)
        if refused is not None:
            return None, refused
        repos = (await asyncio.to_thread(launch_doc, record.get("bundle") or "")).get("repos") or []
        return [r for r in repos if isinstance(r, dict) and r.get("mount")], None

    def repo_name(entry: dict) -> str:
        return PurePosixPath(str(entry.get("path") or "")).stem

    async def worktree(request: Request):
        """``(repo entry, None)`` for the session's launch.json repo named in
        the path, or ``(None, refusal)``."""
        name, repo = request.path_params["session"], request.path_params["repo"]
        repos, refused = await session_repos(request)
        if refused is not None:
            return None, refused
        # Only a writable repository, checked out on a session branch, has
        # worktree routes; a read-only one has none, as a container's has no
        # worktree (security review of auto-smc8m).
        entry = next((r for r in repos if repo_name(r) == repo and r.get("session_branch")), None)
        if entry is None:
            return None, JSONResponse({"error": f"{name} has no writable repository {repo!r}"},
                                      status_code=404)
        return entry, None

    def git_refs(entry: dict) -> dict:
        """The clone's mount, its base (origin's copy of the bundled ref, as
        a clone from the bundle names it) and its session branch."""
        branch = str(entry["ref"]).removeprefix("refs/heads/")
        return {"path": entry["mount"], "base": f"refs/remotes/origin/{branch}",
                "branch": entry["session_branch"]}

    async def stream_all(name: str, op: str, body: dict) -> bytes:
        """The whole of a guest stream's bytes, at most OUTPUT_MAX_BYTES of
        them (_TooLarge beyond), each record and the whole within their
        deadlines (GuestRefused guest-timeout)."""
        limit = OUTPUT_MAX_BYTES
        deadline = _transfer_deadline(limit)
        stream = await asyncio.to_thread(runtime.guests.stream, name, op, body,
                                         _record_wait(deadline))
        data = bytearray()
        try:
            while True:
                rec = await asyncio.to_thread(stream.recv, _record_wait(deadline))
                if rec is None or rec.get("end"):
                    return bytes(data)
                if isinstance(rec.get("data_b64"), str):
                    data += _guest_bytes(rec["data_b64"], op)
                    if len(data) > limit:
                        raise _TooLarge(f"{op} answered more than {limit} bytes")
        finally:
            stream.close()

    async def stream_json(name: str, op: str, body: dict):
        """``(the guest's JSON object, None)`` from :func:`stream_all`, or
        ``(None, refusal)``: too large, timed out, refused, or not base64."""
        try:
            data = await stream_all(name, op, body)
        except GuestRefused as exc:
            return None, _guest_refusal(exc)
        except _TooLarge as exc:
            return None, JSONResponse({"error": str(exc), "refusal": TOO_LARGE},
                                      status_code=413)
        except _BadReply as exc:
            return None, JSONResponse({"error": str(exc), "refusal": GUEST_BAD_REPLY},
                                      status_code=502)
        return json.loads(data), None

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def worktree_bundle(request: Request):
        entry, refused = await worktree(request)
        if refused is not None:
            return refused
        name = request.path_params["session"]
        refs = git_refs(entry)
        if request.query_params.get("tree"):
            # Only after the grant and caller checks (worktree -> authorized).
            refs["tree"] = request.query_params["tree"]
        deadline = _transfer_deadline(OUTPUT_MAX_BYTES)
        try:
            stream = await asyncio.to_thread(runtime.guests.stream, name, "git.bundle",
                                             refs, _record_wait(deadline))
        except GuestRefused as exc:
            if exc.code == "nothing-ahead":
                return JSONResponse({"error": exc.detail, "ahead": 0, "refusal": NOTHING_AHEAD},
                                    status_code=409)
            # Any other refusal is a failed export, never "nothing ahead": a
            # reclaim would discard the disk on it (security review, auto-gpenb).
            return JSONResponse({"error": exc.detail or exc.code, "refusal": exc.code},
                                status_code=502)
        try:
            size = int(stream.result.get("size") or 0)
        except (TypeError, ValueError):
            size = -1
        if not 0 <= size <= OUTPUT_MAX_BYTES:
            stream.close()
            return JSONResponse({"error": f"the bundle is {size} bytes, outside the "
                                          f"{OUTPUT_MAX_BYTES}-byte limit",
                                 "refusal": TOO_LARGE, "size": size}, status_code=413)

        async def body():
            # At most the declared length, the reply's content-length: what
            # the guest sends past it is never relayed. No record or the
            # whole transfer waits past its deadline.
            sent = 0
            try:
                while True:
                    rec = await asyncio.to_thread(stream.recv, _record_wait(deadline))
                    if rec is None or rec.get("end"):
                        return
                    if isinstance(rec.get("data_b64"), str):
                        try:
                            piece = _guest_bytes(rec["data_b64"], "git.bundle")[:size - sent]
                        except _BadReply:
                            return          # nothing past the last good record is relayed
                        sent += len(piece)
                        if piece:
                            yield piece
                        if sent >= size:
                            return
            finally:
                stream.close()

        return StreamingResponse(body(), media_type="application/octet-stream",
                                 headers={"content-length": str(size)})

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def worktree_status(request: Request):
        entry, refused = await worktree(request)
        if refused is not None:
            return refused
        result, refusal = await guest(request.path_params["session"], "worktree.status",
                                      git_refs(entry))
        return refusal if refusal is not None else JSONResponse(result)

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def worktree_diff(request: Request):
        entry, refused = await worktree(request)
        if refused is not None:
            return refused
        result, refusal = await stream_json(request.path_params["session"], "git.diff",
                                            {"path": entry["mount"]})
        return refusal if refusal is not None else JSONResponse(result)

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def worktree_locate_tree(request: Request):
        """For the commit-sign planner (design §3.2.3, table row 17): which of
        the session's repositories holds the tree ``{tree, parent?}`` names,
        and that tree's change against *parent*, from the guest's clones
        (``git.locate_tree``). ``{repo, tree, files, patch}``; 404 ``{repo:
        null}`` unless exactly one holds it."""
        repos, refused = await session_repos(request)
        if refused is not None:
            return refused
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "the body is not JSON"}, status_code=400)
        if not isinstance(body, dict):
            return JSONResponse({"error": "the body is not a JSON object"}, status_code=400)
        name = request.path_params["session"]
        if not repos:
            return JSONResponse({"error": f"{name} has no repository", "repo": None},
                                status_code=404)
        result, refusal = await stream_json(name, "git.locate_tree", {
            "paths": [r["mount"] for r in repos], "tree": body.get("tree"),
            "parent": body.get("parent")})
        if refusal is not None:
            return refusal
        entry = next((r for r in repos if r["mount"] == result.pop("path", None)), None)
        if entry is None:
            return JSONResponse({"error": f"no single repository of {name} holds tree "
                                          f"{result.get('tree')}", "repo": None},
                                status_code=404)
        # The host's repository name, never one the guest's answer carries.
        return JSONResponse({**result, "repo": repo_name(entry)})

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session", max_body=None)
    async def worktree_sync_base(request: Request):
        entry, refused = await worktree(request)
        if refused is not None:
            return refused
        name = request.path_params["session"]
        spool = os.path.join(service.state_dir, "upload-spool")
        os.makedirs(spool, exist_ok=True)
        fd, local = tempfile.mkstemp(prefix="sync-base-", suffix=".bundle", dir=spool)
        try:
            with os.fdopen(fd, "wb") as out:
                received = 0
                async for chunk in request.stream():
                    received += len(chunk)
                    if received > OUTPUT_MAX_BYTES:
                        return JSONResponse({"error": f"the bundle is over the "
                                                      f"{OUTPUT_MAX_BYTES}-byte limit",
                                             "refusal": TOO_LARGE}, status_code=413)
                    await asyncio.to_thread(out.write, chunk)
            refs = git_refs(entry)
            guest_path = f"{runtime.guest_output}/.uploads/sync-base-{secrets.token_hex(6)}.bundle"
            try:
                await asyncio.to_thread(runtime.put, name, local, guest_path,
                                        _transfer_deadline(received))
            except GuestRefused as exc:
                return _guest_refusal(exc)
            result, refusal = await guest(name, "git.apply_bundle", {
                "path": refs["path"], "bundle": guest_path, "ref": entry["ref"],
                "into": refs["base"]})
            if refusal is not None:
                return refusal
            return JSONResponse({"ok": True, **result})
        finally:
            _unlink_quietly(local)

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True)
    async def worktrees_list(request: Request):
        """``GET /api/worktrees`` (E2.3, graph://aaecb7c9-ab2 task 3): the
        status of every session clone the caller may act on here, so its
        dashboard's Worktrees list costs one call per host. One entry per
        writable repository of each session not stopped: ``{session, repo,
        base, mount, ...worktree.status}``, ``{session, repo, error}`` when its
        guest did not answer, or ``{..., absent: true}`` for an archive boot's
        clone its kept disk does not hold."""
        from tools.fleet.hostsvc.start_sequence import launch_doc

        out = []
        for name in await asyncio.to_thread(service.sessions):
            record, refused = await authorized(request, name, quiet=True)
            if refused is not None or record.get("stopped"):
                continue
            try:
                repos = (await asyncio.to_thread(launch_doc, record.get("bundle") or "")).get("repos") or []
            except (OSError, ValueError, KeyError):
                continue
            for entry in repos:
                if not isinstance(entry, dict) or not entry.get("session_branch"):
                    continue
                refs = git_refs(entry)
                row = {"session": name, "repo": PurePosixPath(str(entry.get("path") or "")).stem,
                       "base": refs["base"], "mount": refs["path"]}
                if refs["path"] in (record.get("archive_absent") or ()):
                    # An archive boot's clone the kept disk never held: absent,
                    # confirmed by the guest's apply, not a status that failed.
                    row["absent"] = True
                    out.append(row)
                    continue
                try:
                    row.update(await asyncio.to_thread(runtime.call, name, "worktree.status", refs))
                except GuestRefused as exc:
                    row["error"] = exc.code
                out.append(row)
        return JSONResponse(out)

    @remote_api.remote(*HOST_CALLERS, self_authorizing=True, session_field="session")
    async def secrets_route(request: Request):
        name = request.path_params["session"]
        _record, refused = await authorized(request, name)
        if refused is not None:
            return refused
        try:
            body = await request.json()
        except ValueError:
            body = None
        records = body.get("records") if isinstance(body, dict) else None
        if not isinstance(records, list) or not all(
                isinstance(r, dict) and isinstance(r.get("name"), str) for r in records):
            return JSONResponse({"error": "records is a list of {name, ...}",
                                 "refusal": "bad-request"}, status_code=400)
        written = []
        for rec in records:
            # Carried as ciphertext: never opened, never logged (§11 P4).
            if rec.get("destroy") is True:
                op, fields = "secrets.destroy", {"name": rec["name"]}
            else:
                op = "secrets.write"
                fields = {k: rec[k] for k in ("name", "sealed_b64", "uid", "mode") if k in rec}
            _result, refused = await guest(name, op, fields)
            if refused is not None:
                return refused
            written.append(rec["name"])
        return JSONResponse({"ok": True, "written": written})

    return [
        Route("/api/session/send", send, methods=["POST"]),
        Route("/api/session/{session}/interrupt", keys_route(["Escape"]), methods=["POST"]),
        Route("/api/session/{session}/background", keys_route(["C-b"]), methods=["POST"]),
        Route("/api/session/{session}/keys", keys_route(None), methods=["POST"]),
        Route("/api/session/{session}/screen", screen, methods=["GET"]),
        Route("/api/terminal/{session}/stream", terminal_stream, methods=["GET"]),
        Route("/api/terminal/{session}/input", terminal_input, methods=["POST"]),
        Route("/api/session/{session}/transcript", transcript, methods=["GET"]),
        Route("/api/session/{session}/secrets", secrets_route, methods=["POST"]),
        Route("/api/session/{session}/output.tar", output_tar, methods=["GET"]),
        Route("/api/session/{session}/output/{path:path}", output, methods=["GET"]),
        Route("/api/session/{session}/upload", upload, methods=["POST"]),
        Route("/api/worktrees/{session}/locate-tree", worktree_locate_tree, methods=["POST"]),
        Route("/api/worktrees", worktrees_list, methods=["GET"]),
        Route("/api/worktrees/{session}/{repo}/bundle", worktree_bundle, methods=["GET"]),
        Route("/api/worktrees/{session}/{repo}/status", worktree_status, methods=["GET"]),
        Route("/api/worktrees/{session}/{repo}/diff", worktree_diff, methods=["GET"]),
        Route("/api/worktrees/{session}/{repo}/sync-base", worktree_sync_base, methods=["POST"]),
    ]
