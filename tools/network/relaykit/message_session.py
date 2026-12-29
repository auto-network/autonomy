"""The two halves of a message session: id-tagged requests and their replies.

A message session carries requests that each carry a request id, any number
in flight, and replies that are one or more messages tagged with the same id,
the last flagged ``end`` (graph://9642ab99-bae T1, T2). A request may carry
a body the same way: its first message (the request record) and every body
chunk after it share its id, and only the last carries ``end``; a request
that is one message carries ``end`` on it. The message format is
the connector's: ``tag_message`` / ``split_request_id`` for a request or a
reply chunk, ``tag_cancel`` / ``split_cancel_id`` for ``cancel {id}``.

Two carriers run these halves:

* the peer connection (``session_control._PeerConnection`` and the record
  loop ``connector._serve_channel_records``), where each message is sealed
  into channel records and ``end`` is the record layer's STREAM_FINAL flag;
* the local stream between a dashboard and its own connector
  (``relaykit.local_stream``), where each message is one frame.

:class:`TaggedRequests` is the serving half: it runs each tagged request as
its own task, up to a cap, and sends its reply messages whole, interleaved
with every other reply. :class:`ReplyRouter` is the calling half: it sends a
request, and routes each reply message the carrier's reader hands it to the
:class:`Reply` waiting on that id.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import inspect
import json
import logging
import secrets
import time
from typing import Awaitable, Callable, Optional

logger = logging.getLogger(__name__)

# The calling half's typed failures (the session-control refusal codes).
REPLY_TIMEOUT = "reply-timeout"
REPLY_LOST = "reply-lost"                     # sent, then the carrier closed: outcome unknown
CLOSED_AT_SEND = "channel-closed-at-send"     # the carrier closed before the request left
REPLY_MALFORMED = "reply-malformed"


class MessageSessionError(Exception):
    """A request that did not produce a reply, with its typed reason."""

    def __init__(self, refusal: str, detail: str = ""):
        super().__init__(f"{refusal}: {detail}" if detail else refusal)
        self.refusal = refusal
        self.detail = detail


# ── the serving half ─────────────────────────────────────────────────────────


def _channel_refusal(code: str, detail: str = "") -> bytes:
    """A typed refusal the loop itself answers a tagged request with (the
    session-control refusal shape)."""
    return json.dumps({"v": 1, "ok": False, "refusal": code, "detail": detail,
                       "at": "peer"}).encode("utf-8")


def _message_bytes(value) -> bytes:
    if not isinstance(value, (bytes, bytearray, memoryview)):
        raise TypeError("channel handler messages must be bytes-like")
    return bytes(value)


async def response_messages(response):
    """Yield ``(message, end)`` with one-message lookahead.

    The record format marks the last *real* message in an exchange, so an
    iterator needs one bounded item of lookahead rather than an artificial
    empty terminator. Peak send-side plaintext retained here is therefore
    approximately twice the largest yielded message; streaming handlers MUST
    yield bounded messages (attachment v1 yields one 1 MiB application chunk).
    Closing the iterator in ``finally`` releases an open file/generator when
    transport send is cancelled or fails.
    """
    if isinstance(response, (bytes, bytearray, memoryview)):
        yield _message_bytes(response), True
        return
    if not hasattr(response, "__aiter__"):
        raise TypeError(
            "channel handler response must be bytes-like or an async iterator"
        )

    iterator = aiter(response)
    if getattr(response, "live", False):
        # A live response (a subscription) has no last message of its own:
        # each one is sent as it is produced (lookahead would hold every
        # event until the next one arrived). Untagged, the exchange ends
        # with the channel, exactly as before ids; tagged, send_response
        # follows the last one with the explicit empty ``end``.
        try:
            async for message in iterator:
                yield _message_bytes(message), False
        finally:
            close = getattr(iterator, "aclose", None)
            if close is not None:
                await close()
        return
    try:
        try:
            current = _message_bytes(await anext(iterator))
        except StopAsyncIteration as exc:
            raise ValueError("channel handler stream must yield at least one message") from exc
        while True:
            try:
                following = _message_bytes(await anext(iterator))
            except StopAsyncIteration:
                yield current, True
                return
            yield current, False
            current = following
    finally:
        close = getattr(iterator, "aclose", None)
        if close is not None:
            await close()


async def uninterrupted(coro):
    """Run *coro* to completion even when the current task is cancelled
    meanwhile, then let the cancellation through. A message's sealed records
    take consecutive sequence numbers and must all be sent: a cancel that
    landed between two of them would tear the receiver's framing."""
    inner = asyncio.ensure_future(coro)
    try:
        return await asyncio.shield(inner)
    except asyncio.CancelledError:
        if not inner.done():
            with contextlib.suppress(BaseException):
                await inner
        raise


#: The largest body chunk one request message carries (below the peer
#: connection's 256 KiB record bound, as reply chunks are).
BODY_CHUNK_BYTES = 192 * 1024


class RequestBody:
    """The body of a request still arriving: its chunks in order, as the
    carrier's reader hands them over, until the one carrying ``end``. A
    request cancelled or a carrier lost before then ends it with an error."""

    def __init__(self):
        self._items: asyncio.Queue = asyncio.Queue()
        self.ended = False
        self._discarding = False

    def _put(self, chunk: bytes, final: bool) -> None:
        if self._discarding:
            return
        self._items.put_nowait((chunk, final))

    def discard(self) -> None:
        """Drop what arrived and whatever is still to arrive. For a body
        nothing reads any more -- its request was refused, or the route that
        would have read it is over -- holding the rest would only let a
        sender fill memory. The id stays known until the body's ``end`` so
        late chunks are routed here and dropped, never read as a new
        request."""
        self._discarding = True
        while not self._items.empty():
            self._items.get_nowait()

    def _fail(self, exc: Exception) -> None:
        self._items.put_nowait(exc)

    def __aiter__(self):
        return self._chunks()

    async def _chunks(self):
        while not self.ended:
            item = await self._items.get()
            if isinstance(item, Exception):
                self.ended = True
                raise item
            chunk, final = item
            self.ended = final
            if chunk:
                yield chunk


class Chunked(bytes):
    """A request's first message whose body is still arriving: it is the
    request record (bytes, so every handler reads it as before), and
    ``rest`` is the body (:class:`RequestBody`), which a relay hands on to
    its own request and an endpoint reads."""

    rest: RequestBody


async def body_chunks(body):
    """*body* (bytes, or an async iterator of bytes) as bounded chunks."""
    if isinstance(body, (bytes, bytearray, memoryview)):
        body = bytes(body)
        for at in range(0, len(body), BODY_CHUNK_BYTES):
            yield body[at:at + BODY_CHUNK_BYTES]
        return
    async for piece in body:
        for at in range(0, len(piece), BODY_CHUNK_BYTES):
            yield bytes(piece[at:at + BODY_CHUNK_BYTES])


class TaggedRequests:
    """The serving half of one message session.

    *send_message(message, end)* sends one whole message; the carrier makes
    it atomic (one message never interleaves inside another). *handler(token,
    body)* answers one request with bytes or an async iterator of bytes (a
    chunked reply; ``live`` when it has no last message of its own).
    """

    def __init__(self, send_message: Callable[[bytes, bool], Awaitable[None]],
                 handler, *, token: str, cap: int, refuse_ids: bool = False):
        self._send_message = send_message
        self._handler = handler
        self._token = token
        self._cap = cap
        # A channel with per-channel state (ICE signalling) keeps that state
        # single-threaded: it refuses ids.
        self._refuse_ids = refuse_ids
        self.in_flight: dict[bytes, asyncio.Task] = {}
        self._cap_logged: Optional[float] = None
        #: request id -> its body still arriving. Kept until the body's
        #: ``end`` (or a cancel), even when the reply already finished, so a
        #: late chunk is never read as a new request.
        self.incoming: dict[bytes, RequestBody] = {}
        #: Set when a handler raised an error that ends the channel.
        self._fatal: Optional[asyncio.Future] = None

    async def until_fatal(self, awaitable):
        """Await *awaitable* (the carrier's next receive) unless a request's
        handler ends the channel first, in which case its error is raised
        here, in the carrier's loop, which closes the channel by it."""
        if self._fatal is None:
            self._fatal = asyncio.get_running_loop().create_future()
        if self._fatal.done():
            if not isinstance(awaitable, asyncio.Future):
                with contextlib.suppress(Exception):
                    awaitable.close()
            raise self._fatal.exception()
        task = asyncio.ensure_future(awaitable)
        try:
            await asyncio.wait({task, self._fatal}, return_when=asyncio.FIRST_COMPLETED)
        except BaseException:
            task.cancel()
            raise
        if task.done():
            return task.result()
        task.cancel()
        with contextlib.suppress(BaseException):
            await task
        raise self._fatal.exception()

    async def send_response(self, response, request_id: bytes | None = None) -> None:
        from tools.network.relaykit.connector import tag_message

        live = bool(getattr(response, "live", False))
        messages = response_messages(response)
        try:
            async for message, end in messages:
                if request_id is None:
                    await self._send_message(message, end)
                else:
                    # A tagged reply can be cancelled by its requester: the
                    # message under way is still sent whole, and one still
                    # waiting for the channel is not sent at all. The carrier's
                    # send commits a message once it holds the send lock
                    # (channel.send_committed, auto-s12yf), one rule for both
                    # ends of a pair.
                    await self._send_message(tag_message(request_id, message), end)
        finally:
            await messages.aclose()
        if request_id is not None and live:
            # A tagged live reply has no last message of its own: its
            # requester reads by id and needs the explicit empty ``end``.
            # An untagged one is unchanged: it ends with the channel.
            await uninterrupted(self._send_message(tag_message(request_id, b""), True))

    async def _serve(self, request_id: bytes, body: bytes) -> None:
        from tools.network.relaykit.connector import (
            REFUSAL_PEER_NOT_ADMITTED,
            REFUSAL_REQUEST_FAILED,
            REFUSAL_REQUEST_UNANSWERED,
            tag_message,
        )

        try:
            try:
                response = self._handler(self._token, body)
                if inspect.isawaitable(response):
                    response = await response
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if getattr(exc, "close_code", None) is not None:
                    # The sender is no longer admitted (a removed member):
                    # refuse this request by name, then end the channel
                    # with the error's close code, as an untagged message
                    # always has.
                    await uninterrupted(self.send_response(_channel_refusal(
                        REFUSAL_PEER_NOT_ADMITTED, str(exc)[:200]), request_id))
                    if self._fatal is None:
                        self._fatal = asyncio.get_running_loop().create_future()
                    if not self._fatal.done():
                        self._fatal.set_exception(exc)
                    return
                logger.warning("channel request failed: %s", type(exc).__name__,
                               exc_info=True)
                response = _channel_refusal(REFUSAL_REQUEST_FAILED, type(exc).__name__)
            if response is None:
                response = _channel_refusal(REFUSAL_REQUEST_UNANSWERED)
            try:
                await self.send_response(response, request_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # The reply broke mid-stream (its source failed; the channel
                # itself may be gone). Its requester needs an ``end`` to
                # know it is over: an empty final message, which a reader
                # that announced a size sees as a short stream.
                logger.warning("channel reply %s ended with an error: %s",
                               request_id.hex(), type(exc).__name__, exc_info=True)
                with contextlib.suppress(Exception):
                    await uninterrupted(self._send_message(tag_message(request_id, b""), True))
        finally:
            self.in_flight.pop(request_id, None)

    def _ended(self, request_id: bytes, task: asyncio.Task) -> None:
        """Free the place of a request whose task is over, however it ended."""
        if self.in_flight.get(request_id) is task:
            del self.in_flight[request_id]

    def _log_at_cap(self) -> None:
        """Say, at most once a minute, that requests are being refused."""
        now = time.monotonic()
        if self._cap_logged is None or now - self._cap_logged >= 60.0:
            self._cap_logged = now
            logger.warning("a request was refused: all %d places are taken", self._cap)

    async def accept(self, message: bytes, final: bool = True) -> bool:
        """Take *message* if it is a tagged request, a chunk of one's body,
        or a ``cancel``; True when it was taken. *final* is whether it
        carried ``end``: a request without it has a body to follow. An
        untagged message is the carrier's to serve."""
        from tools.network.relaykit.connector import (
            REFUSAL_IDS_UNSUPPORTED,
            REFUSAL_REQUEST_ID_IN_USE,
            REFUSAL_REQUESTS_AT_CAP,
            split_cancel_id,
            split_request_id,
        )

        cancel_id = split_cancel_id(message)
        if cancel_id is not None:
            # ``cancel {id}``: stop that reply, and the body still arriving.
            # Nothing more is sent for the id; the requester dropped its
            # state when it asked.
            task = self.in_flight.get(cancel_id)
            if task is not None:
                task.cancel()
            incoming = self.incoming.pop(cancel_id, None)
            if incoming is not None:
                incoming._fail(asyncio.CancelledError())
            return True
        request_id, body = split_request_id(message)
        if request_id is None:
            return False
        incoming = self.incoming.get(request_id)
        if incoming is not None:
            # A chunk of a body still arriving.
            incoming._put(body, final)
            if final:
                self.incoming.pop(request_id, None)
            return True
        if not final and self._refuse_ids:
            # A visitor's request comes whole.
            from tools.network.relaykit.channel import RecordError

            raise RecordError("this channel takes no request in parts")
        if not final:
            # A request whose body follows: the handler reads it as it comes.
            incoming = self.incoming[request_id] = RequestBody()
            body = Chunked(body)
            body.rest = incoming
        if self._refuse_ids:
            await self.send_response(_channel_refusal(REFUSAL_IDS_UNSUPPORTED), request_id)
        elif len(self.in_flight) >= self._cap:
            self._log_at_cap()
            await self.send_response(_channel_refusal(
                REFUSAL_REQUESTS_AT_CAP,
                f"{self._cap} requests already in flight"), request_id)
        elif request_id in self.in_flight:
            await self.send_response(_channel_refusal(REFUSAL_REQUEST_ID_IN_USE), request_id)
        else:
            task = asyncio.get_running_loop().create_task(self._serve(request_id, body))
            self.in_flight[request_id] = task
            # A task cancelled before its first step never runs _serve's
            # ``finally``; its place is given back here.
            task.add_done_callback(functools.partial(self._ended, request_id))
            return True
        if incoming is not None:
            incoming.discard()      # refused: its body still arriving is dropped
        return True

    async def aclose(self) -> None:
        """Cancel every request still being served and wait for them."""
        incoming, self.incoming = self.incoming, {}
        for body in incoming.values():
            body._fail(ConnectionError("the carrier closed"))
        if self._fatal is not None and self._fatal.done():
            self._fatal.exception()     # retrieved: the carrier raised it
        tasks = list(self.in_flight.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


# ── the calling half ─────────────────────────────────────────────────────────


class Reply:
    """One reply in progress: its chunks in order, as the carrier's reader
    routes them by id, until the one carrying the ``end`` flag or a failure
    of the carrier."""

    def __init__(self, router: "ReplyRouter", request_id: bytes):
        self._router = router
        self.request_id = request_id
        self._items: asyncio.Queue = asyncio.Queue()
        self.ended = False
        #: The task sending this request's body, while it does.
        self._sending: Optional[asyncio.Task] = None

    def _put(self, body: bytes, final: bool) -> None:
        self._items.put_nowait((body, final))

    def _fail(self, exc: Exception) -> None:
        self._items.put_nowait(exc)

    async def next(self, timeout: Optional[float], *, code: str = REPLY_TIMEOUT,
                   detail: str = "") -> tuple[bytes, bool]:
        """The next ``(chunk, end)``; on *timeout* the reply is cancelled and
        *code* raised."""
        if self.ended:
            raise self._router.error(REPLY_MALFORMED, "the reply already ended")
        try:
            item = await asyncio.wait_for(self._items.get(), timeout)
        except asyncio.TimeoutError:
            await self.cancel()
            raise self._router.error(code, detail or f"no reply within {timeout}s") from None
        if isinstance(item, Exception):
            self.ended = True
            raise item
        body, final = item
        self.ended = final
        return body, final

    async def cancel(self) -> None:
        """Stop this reply: its state here is dropped at once, and the peer
        is told ``cancel {id}`` so it stops producing it and frees its own."""
        if self._sending is not None and not self._sending.done():
            self._sending.cancel()
        if self.ended:
            return
        self.ended = True
        await self._router.cancel(self.request_id)

    def __aiter__(self):
        return self

    async def __anext__(self) -> tuple[bytes, bool]:
        if self.ended:
            raise StopAsyncIteration
        return await self.next(None)


# ── whose request an id is ───────────────────────────────────────────────────
# On a session where both sides call (the local stream now, the two-way peer
# session of graph://9642ab99-bae T7 later), each side draws its request ids
# from its own half of the id space: the top bit of the first id byte is
# clear for one side (ID_HALF_LOW: the dashboard on the local stream, the
# initiator on a peer connection) and set for the other (ID_HALF_HIGH: the
# connector). A reader takes a tagged message whose id is in its own half as
# a reply to its own request, and one in the other half as a new request.
# ``cancel {id}`` names the canceller's own request and goes to the serving
# half of the side that received it.
ID_HALF_LOW = False
ID_HALF_HIGH = True


def new_request_id(high: bool) -> bytes:
    raw = bytearray(secrets.token_bytes(8))
    raw[0] = (raw[0] | 0x80) if high else (raw[0] & 0x7F)
    return bytes(raw)


def id_half(request_id: bytes) -> bool:
    return bool(request_id[0] & 0x80)


def is_reply(message: bytes, own_half: bool) -> bool:
    """Whether a tagged *message* answers a request of the side whose ids
    are in *own_half* (otherwise it is the other side's request, or a
    cancel, for the serving half)."""
    from tools.network.relaykit.connector import split_request_id

    request_id, _body = split_request_id(message)
    return request_id is not None and id_half(request_id) == own_half


class ReplyRouter:
    """The calling half of one message session.

    *send_message(message, final)* sends one whole request message (or a
    ``cancel``), *final* being whether it carries ``end``; it raises one of
    *closed* when the carrier is gone.
    *usable()* says whether the carrier can still send. Its request ids are
    drawn from *id_half*. The carrier's reader hands every reply message to
    :meth:`route`, and calls :meth:`fail` when the carrier is lost.
    """

    def __init__(self, send_message: Callable[[bytes], Awaitable[None]], *,
                 usable: Callable[[], bool] = lambda: True,
                 closed: tuple = (ConnectionError,),
                 error: type = MessageSessionError,
                 id_half: bool = ID_HALF_LOW):
        self._send_message = send_message
        self.id_half = id_half
        self._usable = usable
        self._closed = closed
        self.error = error
        #: request id -> the reply its chunks are routed to. A reply in
        #: progress, chunked or not, keeps the carrier busy (lifecycle
        #: rules 4 and 6).
        self.pending: dict[bytes, Reply] = {}
        #: Ids in send order: an untagged reply (a peer from before ids)
        #: answers the oldest.
        self._order: list[bytes] = []
        self.last_activity = time.monotonic()

    def route(self, message: bytes, final: bool) -> None:
        """Hand one reply message to the reply waiting on its id."""
        from tools.network.relaykit.connector import split_request_id

        self.last_activity = time.monotonic()
        request_id, body = split_request_id(message)
        if request_id is None:
            if not self._order:
                return
            request_id = self._order[0]
            final = True
        reply = self.pending.get(request_id)
        if reply is None:
            return          # cancelled, or ended: nothing waits for it
        if final:
            self._forget(request_id)
        reply._put(body, final)

    def _forget(self, request_id: bytes) -> None:
        self.pending.pop(request_id, None)
        if request_id in self._order:
            self._order.remove(request_id)

    def fail(self, code: str, detail: str) -> None:
        """Every reply in progress ends with *code*: the carrier is gone."""
        pending, self.pending, self._order = self.pending, {}, []
        for reply in pending.values():
            if reply is not None:
                reply._fail(self.error(code, detail))

    async def stream(self, record: bytes, body=None) -> Reply:
        """Send one request; its reply, chunk by chunk, read by id while
        every other reply interleaves with it. *body* (bytes, or an async
        iterator of bytes, such as a relayed :class:`RequestBody`) follows
        the record as bounded chunks on the same id, sent while the reply is
        awaited; cancelling the reply stops it."""
        from tools.network.relaykit.connector import tag_message

        request_id = new_request_id(self.id_half)
        reply = Reply(self, request_id)
        self.pending[request_id] = reply
        self._order.append(request_id)
        self.last_activity = time.monotonic()
        try:
            await self._send_message(tag_message(request_id, record), body is None)
        except self._closed as exc:
            self._forget(request_id)
            raise self.error(CLOSED_AT_SEND, f"the connection closed: {exc}") from exc
        except BaseException:
            self._forget(request_id)
            raise
        if body is not None:
            reply._sending = asyncio.get_running_loop().create_task(
                self._send_body(request_id, body))
        return reply

    async def _send_body(self, request_id: bytes, body) -> None:
        """Send *body* as chunks of request *request_id*, the last an empty
        ``end``. A source that fails, or a carrier that closes, stops it;
        the receiver then has a body without its end, and the requester a
        reply that fails or is cancelled."""
        from tools.network.relaykit.connector import tag_message

        try:
            async for chunk in body_chunks(body):
                await self._send_message(tag_message(request_id, chunk), False)
                self.last_activity = time.monotonic()
            await self._send_message(tag_message(request_id, b""), True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.info("request body %s not sent whole: %s", request_id.hex(),
                        type(exc).__name__)
            await self.cancel(request_id)

    async def cancel(self, request_id: bytes) -> None:
        from tools.network.relaykit.connector import tag_cancel

        if request_id not in self.pending:
            return
        self._forget(request_id)
        self.last_activity = time.monotonic()
        if self._usable():
            with contextlib.suppress(*self._closed):
                await self._send_message(tag_cancel(request_id), True)

    async def exchange(self, record: bytes, timeout: Optional[float]) -> bytes:
        """Send one request whose reply is one message, and return it. A
        reply that keeps going is not what this caller asked for: it is
        cancelled and reported."""
        reply = await self.stream(record)
        raw, final = await reply.next(timeout)
        if not final:
            await reply.cancel()
            raise self.error(REPLY_MALFORMED, "a chunked reply to a plain request")
        return raw
