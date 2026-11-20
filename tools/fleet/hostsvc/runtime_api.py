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
* ``POST /api/session/{s}/secrets`` ``{records: [{name, sealed_b64, uid,
  mode} or {name, destroy: true}]}`` -> ``secrets.write`` /
  ``secrets.destroy``, in order; ``{ok, written}`` naming every record
  processed (an empty list is a no-op), or the
  guest's typed refusal (``guest-key-changed``). The host carries the sealed
  records as they came: it never opens one and never logs a body (P4).

Every route first checks the session's grant and caller
(``SessionService.authorize``, P3).
"""

from __future__ import annotations

import asyncio
import base64
import json
import secrets
import threading
import time
from dataclasses import dataclass, field

from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

from tools.dashboard import remote_api
from tools.fleet.hostsvc.guest_link import GUEST_TIMEOUT, GUEST_UNREACHABLE, GuestRefused

#: Seconds between keepalive comments on a quiet stream (terminal_stream's).
KEEPALIVE_S = 15.0
MAX_INPUT_BYTES = 256 * 1024
MIN_DIM, MAX_DIM = 2, 1000

NO_SUCH_ATTACHMENT = "no-such-attachment"


def clamp(value, default: int) -> int:
    try:
        return max(MIN_DIM, min(MAX_DIM, int(value)))
    except (TypeError, ValueError):
        return default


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

    def __init__(self, service, guests, flow: TranscriptFlow | None = None):
        self.service = service
        self.guests = guests
        self.attachments: dict[str, Attachment] = {}
        self.flow = flow or TranscriptFlow()

    def call(self, name: str, op: str, body: dict) -> dict:
        return self.guests.request(name, op, body)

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
    stream closed when the caller goes away."""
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
        await asyncio.to_thread(stream.close)


def routes(service, runtime: Runtime) -> list[Route]:
    def authorized(request: Request, name: str):
        return asyncio.to_thread(service.authorize, name,
                                 request.scope.get(remote_api.SCOPE_KEY))

    async def guest(name: str, op: str, body: dict):
        try:
            return await asyncio.to_thread(runtime.call, name, op, body), None
        except GuestRefused as exc:
            return None, _guest_refusal(exc)

    @remote_api.remote("fleet", session_field="tmux_session")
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
        @remote_api.remote("fleet", session_field="session")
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

    @remote_api.remote("fleet", session_field="session")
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

    @remote_api.remote("fleet", session_field="session")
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

    @remote_api.remote("fleet", session_field="session")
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

    @remote_api.remote("fleet", session_field="session")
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

    @remote_api.remote("fleet", session_field="session")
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
    ]
