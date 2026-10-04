"""The local stream: one held connection between a dashboard and its connector.

A serving connector outlives dashboard reloads: its tunnel carries published
services, share-link viewers and fleet streams, which must not stop when the
dashboard restarts. So the connector owns the listening end: a private
AF_UNIX socket in its owner-only working directory, named in its ``.ctl``
descriptor beside the control port and the auth secret. Each dashboard,
including the one a reload starts, connects to it and opens with a hello
carrying that secret. The connector holds ONE dashboard stream at a time: a
newly authenticated stream replaces the one before it, which a reload has
already closed. A reload fails only the requests in flight on the old stream;
the connector, its tunnel and its relay slot carry on (graph://9642ab99-bae
T8).

The stream carries one message session in each direction:

* the dashboard calls the connector (an outbound peer request, a member
  message) and the connector answers;
* the connector calls the dashboard (a request a peer sent to this machine)
  and the dashboard answers.

The messages are the peer connection's (``relaykit.message_session``):
id-tagged requests, replies of one or more id-tagged messages ending in
``end``, and ``cancel {id}``, any number in flight each way, chunks of every
reply interleaved. The socket is private to the two processes, so nothing is
sealed. Each message is one frame::

    length  u32 big-endian   bytes of message that follow the header
    flags   u8               FLAG_END: the last message of its reply, or of
                             its request (a request without it has a body
                             to follow, as chunks on its id)
    message length bytes

Which messages are replies follows the message session's id rule
(``message_session.is_reply``): the dashboard draws its request ids from the
low half of the id space and the connector from the high half, so a tagged
message whose id is in a side's own half answers that side's request, and
any other message is a request (or ``cancel``) for its serving half.

The first frame each way is the hello, before the session starts: the
dashboard sends ``{"hello": "local-stream/1", "auth": <secret>}`` and the
connector answers ``{"ok": true}`` or ``{"ok": false, "error": ...}`` and
closes.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import os
import struct
from typing import Optional

from .message_session import (
    ID_HALF_HIGH,
    ID_HALF_LOW,
    REPLY_LOST,
    MessageSessionError,
    Reply,
    ReplyRouter,
    TaggedRequests,
    is_reply,
)

logger = logging.getLogger(__name__)

_HEADER = struct.Struct(">IB")
FLAG_END = 0x01
#: The largest message one frame may carry. Peer records are bounded at
#: 256 KiB and reply chunks at 192 KiB; this is the backstop, the same as the
#: control listener's line limit.
MAX_FRAME_BYTES = 4 * 1024 * 1024
#: Requests each side serves at once. A dashboard answers at most this many
#: peer requests concurrently; beyond it the stream refuses with the
#: message session's typed at-cap reason.
MAX_IN_FLIGHT = 64

STREAM_CLOSED = "local-stream-closed"
FRAME_TOO_LARGE = "local-frame-too-large"
HELLO = "local-stream/1"
#: How long the connector waits for a connecting dashboard's hello, and the
#: dashboard for the connector's answer.
HELLO_TIMEOUT_S = 5.0


class LocalStreamClosed(ConnectionError):
    """The other process closed the stream, or it broke."""


class LocalStreamRefused(ConnectionError):
    """The connector refused the hello (wrong secret, malformed hello)."""


async def _read_frame(reader: asyncio.StreamReader, name: str) -> Optional[tuple[bytes, int]]:
    """One frame, or None at a clean end of stream."""
    try:
        header = await reader.readexactly(_HEADER.size)
    except asyncio.IncompleteReadError as exc:
        if exc.partial:
            raise LocalStreamClosed(f"{name}: torn frame header") from exc
        return None
    length, flags = _HEADER.unpack(header)
    if length > MAX_FRAME_BYTES:
        raise LocalStreamClosed(f"{name}: frame of {length} bytes refused")
    try:
        return await reader.readexactly(length), flags
    except asyncio.IncompleteReadError as exc:
        raise LocalStreamClosed(f"{name}: torn frame") from exc


def _frame(message: bytes, flags: int = 0) -> bytes:
    return _HEADER.pack(len(message), flags) + message


class LocalStream:
    """Both halves of a message session over one stream socket.

    *handler(token, body)* answers the other side's requests (bytes, or an
    async iterator of bytes for a chunked reply). *id_half* is the half of
    the id space this side's requests use (the dashboard's is
    ``ID_HALF_LOW``, the connector's ``ID_HALF_HIGH``). :meth:`run` reads
    until the other side closes; every reply still awaited then fails with
    ``reply-lost``.
    """

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
                 handler, *, id_half: bool, name: str = "local",
                 cap: int = MAX_IN_FLIGHT):
        self.name = name
        self.id_half = id_half
        self._reader = reader
        self._writer = writer
        self._write_lock = asyncio.Lock()
        self.closed = asyncio.Event()
        self.router = ReplyRouter(
            self._send_request, usable=lambda: not self.closed.is_set(),
            closed=(LocalStreamClosed,), id_half=id_half)
        self.serving = TaggedRequests(self._send_reply, handler, token=name, cap=cap)

    @classmethod
    async def connect(cls, path: str, auth: str, handler, *,
                      timeout: float = HELLO_TIMEOUT_S, **kwargs) -> "LocalStream":
        """The dashboard's end: connect to the connector's socket at *path*
        and authenticate with *auth*, the secret in its ``.ctl`` descriptor.
        Raises LocalStreamRefused on a refused hello, OSError when nothing
        listens there."""
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(path), timeout)
        try:
            writer.write(_frame(json.dumps({"hello": HELLO, "auth": auth}).encode()))
            await writer.drain()
            frame = await asyncio.wait_for(_read_frame(reader, "hello"), timeout)
            answer = json.loads(frame[0]) if frame is not None else None
            if not isinstance(answer, dict) or answer.get("ok") is not True:
                error = answer.get("error") if isinstance(answer, dict) else "closed"
                raise LocalStreamRefused(f"the connector refused the hello: {error}")
        except BaseException:
            writer.close()
            raise
        return cls(reader, writer, handler, id_half=ID_HALF_LOW, **kwargs)

    # ── frames ──

    async def _write(self, message: bytes, flags: int) -> None:
        if len(message) > MAX_FRAME_BYTES:
            raise MessageSessionError(FRAME_TOO_LARGE,
                                      f"{len(message)} bytes exceeds {MAX_FRAME_BYTES}")
        if self.closed.is_set():
            raise LocalStreamClosed(f"{self.name}: the local stream is closed")
        async with self._write_lock:
            try:
                self._writer.write(_frame(message, flags))
                await self._writer.drain()
            except (ConnectionError, OSError) as exc:
                self._mark_closed()
                raise LocalStreamClosed(f"{self.name}: {exc}") from exc

    async def _send_request(self, message: bytes, final: bool = True) -> None:
        await self._write(message, FLAG_END if final else 0)

    async def _send_reply(self, message: bytes, end: bool) -> None:
        await self._write(message, FLAG_END if end else 0)

    # ── the session ──

    async def run(self) -> None:
        """Read frames until the other side closes the stream."""
        reason = "closed by the other side"
        try:
            while True:
                frame = await _read_frame(self._reader, self.name)
                if frame is None:
                    return
                message, flags = frame
                if is_reply(message, self.id_half):
                    self.router.route(message, bool(flags & FLAG_END))
                elif not await self.serving.accept(message, bool(flags & FLAG_END)):
                    # Every request on this stream carries an id; an
                    # untagged one has no reply to route back.
                    logger.warning("%s: untagged message on the local stream dropped",
                                   self.name)
        except asyncio.CancelledError:
            reason = "closed by this side"
            raise
        except (ConnectionError, OSError) as exc:
            reason = f"broken: {exc}"
        finally:
            self._mark_closed()
            self.router.fail(REPLY_LOST, f"{self.name}: the local stream was {reason}")
            await self.serving.aclose()
            with contextlib.suppress(Exception):
                self._writer.close()

    def _mark_closed(self) -> None:
        self.closed.set()

    async def stream(self, record: bytes, body=None) -> Reply:
        """Send one request (with *body*, bytes or an async iterator of
        bytes, as chunks after it); its reply, chunk by chunk, by id."""
        return await self.router.stream(record, body)

    async def request(self, record: bytes, timeout: Optional[float]) -> bytes:
        """Send one request whose reply is one message, and return it."""
        return await self.router.exchange(record, timeout)

    async def close(self) -> None:
        self._mark_closed()
        with contextlib.suppress(Exception):
            self._writer.close()
            await self._writer.wait_closed()


async def serve(path: str, auth: str, handler, on_stream, *, name: str = "connector"):
    """The connector's end: listen on the AF_UNIX socket *path* (owner-only)
    and, for each dashboard whose hello carries *auth*, make a LocalStream
    serving *handler* and pass it to ``on_stream(stream)``, which holds it
    and runs it. Returns the asyncio server; the caller closes it and
    removes *path*."""

    async def accept(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            frame = await asyncio.wait_for(_read_frame(reader, name), HELLO_TIMEOUT_S)
            hello = json.loads(frame[0]) if frame is not None else None
        except (asyncio.TimeoutError, ValueError, ConnectionError, OSError):
            hello = None
        given = hello.get("auth") if isinstance(hello, dict) else None
        if (not isinstance(hello, dict) or hello.get("hello") != HELLO
                or not isinstance(given, str)
                or not hmac.compare_digest(given.encode(), auth.encode())):
            logger.warning("%s: local stream hello refused", name)
            with contextlib.suppress(Exception):
                writer.write(_frame(json.dumps(
                    {"ok": False, "error": "hello refused"}).encode()))
                await writer.drain()
                writer.close()
            return
        writer.write(_frame(json.dumps({"ok": True}).encode()))
        await writer.drain()
        await on_stream(LocalStream(reader, writer, handler, id_half=ID_HALF_HIGH,
                                    name=name))

    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
    # The directory is the connector's owner-only working directory (0700),
    # so no other user reaches the socket between bind and chmod; the hello
    # secret covers other processes of the same user.
    server = await asyncio.start_unix_server(accept, path)
    os.chmod(path, 0o600)
    return server
