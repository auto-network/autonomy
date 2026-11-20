"""The dashboard's end of each connector's local stream (graph://9642ab99-bae T8).

The dashboard holds one stream to each connector whose messaging it serves:
the personal connector (session-control/1) and each organization connector
(member-message/1). The connector listens on a private AF_UNIX socket named
in its ``.ctl`` descriptor (relaykit.local_stream); this module connects to
it, authenticates with the descriptor's secret, and then:

* :func:`call` sends one op to the connector (``session-control-request``,
  to a fleet machine or a co-member) and returns its reply record. Any
  number are in flight at once on the one stream.
* every request the connector sends (a request a peer sent this machine) is
  answered by the handler registered for its capability (:func:`register`),
  each as its own task, so a slow one delays nothing else.

The connector outlives a dashboard reload. :class:`Holder` keeps a stream
attached to each connector: it reconnects when a stream ends, and the next
dashboard's holder attaches to the same running connector, which drops the
stream of the dashboard before it.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Awaitable, Callable, Optional

from tools.network.relaykit.local_stream import (
    LocalStream,
    LocalStreamRefused,
)
from tools.network.relaykit.message_session import MessageSessionError

logger = logging.getLogger(__name__)

#: How often the holder checks that each connector has a stream attached,
#: and so the longest a reattach waits after the stream ends.
REATTACH_S = 2.0
#: The longest a scope with no connector waits between attempts. Finding a
#: connector that is not there resolves its serve-cert state (about 10-20 ms
#: of CPU), so the wait doubles from REATTACH_S up to this.
REATTACH_MAX_S = 30.0

#: capability -> async handler(request) -> reply record.
InboundHandler = Callable[[dict], Awaitable[dict]]
_handlers: dict[str, InboundHandler] = {}


class LinkUnavailable(ConnectionError):
    """No local stream to that connector: it is not running, or refused."""


def register(capability: str, handler: InboundHandler) -> None:
    """Answer the connector's *capability* requests with *handler*."""
    _handlers[capability] = handler


def _one_message(rest, reply: dict) -> bytes:
    """A reply in one message (a refusal, an op that read its body whole or
    not at all): nothing reads the body any more, so what is still arriving
    is dropped at the stream rather than held."""
    if rest is not None:
        rest.discard()
    return json.dumps(reply).encode("utf-8")


async def _answer(scope: str, _token: str, body: bytes) -> bytes:
    """One request the connector sent on *scope*'s stream."""
    rest = getattr(body, "rest", None)
    try:
        message = json.loads(body)
        capability, request = message["capability"], message["request"]
        if not isinstance(request, dict):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        return _one_message(rest, {"v": 1, "ok": False, "refusal": "request-malformed",
                                   "detail": "not a local-stream request"})
    handler = _handlers.get(capability)
    if handler is None:
        return _one_message(rest, {"v": 1, "ok": False, "refusal": "not-served",
                                   "detail": f"this dashboard does not serve {capability!r}"})
    # A request whose body is still arriving hands the body on as it comes.
    reply = await (handler(request) if rest is None else handler(request, request_body=rest))
    if isinstance(reply, dict):
        return _one_message(rest, reply)
    # A streamed reply (remote_api's ASGI response): its messages go out as
    # one chunked reply, the first a reply record, as they are produced.
    return reply


class _Link:
    """The stream to one scope's connector, opened on demand."""

    def __init__(self, scope: str):
        self.scope = scope
        self.stream: Optional[LocalStream] = None
        self._lock = asyncio.Lock()
        self._task: Optional[asyncio.Task] = None

    def attached(self) -> bool:
        return self.stream is not None and not self.stream.closed.is_set()

    async def ensure(self) -> LocalStream:
        async with self._lock:
            if self.attached():
                return self.stream
            from tools.dashboard import link_serving_supervisor as sup

            try:
                path, auth = await asyncio.to_thread(sup.local_stream_endpoint, self.scope)
                stream = await LocalStream.connect(
                    path, auth, lambda token, body: _answer(self.scope, token, body),
                    name=f"dashboard:{self.scope}")
            except sup.TunnelUnavailable as exc:
                raise LinkUnavailable(str(exc)) from exc
            except (OSError, LocalStreamRefused, asyncio.TimeoutError) as exc:
                raise LinkUnavailable(
                    f"could not attach to the {self.scope} connector: {exc}") from exc
            self.stream = stream
            self._task = asyncio.get_running_loop().create_task(self._run(stream))
            logger.info("attached to the %s connector's local stream", self.scope)
            return stream

    async def _run(self, stream: LocalStream) -> None:
        try:
            await stream.run()
        finally:
            logger.info("the %s connector's local stream ended", self.scope)

    async def close(self) -> None:
        stream, task = self.stream, self._task
        self.stream = self._task = None
        if stream is not None:
            await stream.close()
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


_links: dict[str, _Link] = {}


def _link(scope: str) -> _Link:
    link = _links.get(scope)
    if link is None:
        link = _links[scope] = _Link(scope)
    return link


async def call(scope: str, op: str, args: dict, *, timeout: float) -> dict:
    """Send *op* to *scope*'s connector over its local stream and return the
    connector's reply record. Raises :class:`LinkUnavailable` when there is
    no stream, and MessageSessionError when the reply did not come (its
    ``refusal`` names why: reply-timeout, reply-lost)."""
    stream = await _link(scope).ensure()
    record = json.dumps({"op": op, "args": args}).encode("utf-8")
    raw = await stream.request(record, timeout)
    try:
        reply = json.loads(raw)
    except ValueError as exc:
        raise MessageSessionError("reply-not-json", str(exc)) from exc
    if not isinstance(reply, dict):
        raise MessageSessionError("reply-malformed", "not a record")
    return reply


async def stream(scope: str, op: str, args: dict, *, timeout: float, request_body=None):
    """Like :func:`call`, for a reply that may be chunked: ``(record, rest)``
    where *record* is the connector's first message decoded and *rest* the
    rest of the reply (``message_session.Reply``: ``(chunk, end)`` in order,
    ``cancel()`` to stop it), or None when the reply was that one message.
    *timeout* bounds the first message only: a streamed reply lasts as long
    as its source. *request_body* (an async iterator of bytes) follows the
    request as chunks on its id."""
    stream_ = await _link(scope).ensure()
    reply = await stream_.stream(json.dumps({"op": op, "args": args}).encode("utf-8"),
                                 request_body)
    try:
        first, end = await reply.next(timeout)
    except asyncio.CancelledError:
        # The caller gave up (auto-rmwim): stop the request at the connector
        # too, or it runs on (a create's upload) with nobody waiting for it.
        await reply.cancel()
        raise
    try:
        record = json.loads(first)
    except ValueError as exc:
        await reply.cancel()
        raise MessageSessionError("reply-not-json", str(exc)) from exc
    if not isinstance(record, dict):
        await reply.cancel()
        raise MessageSessionError("reply-malformed", "not a record")
    return record, (None if end else reply)


class Holder:
    """Keeps a stream attached to each connector this dashboard serves
    messaging for, so requests peers send reach it without the dashboard
    calling first. *scopes()* is re-read every pass, so an organization
    joined after activation is attached without a restart."""

    def __init__(self, scopes: Callable[[], list[str]], *, interval: float = REATTACH_S,
                 max_interval: float = REATTACH_MAX_S):
        self._scopes = scopes
        self._interval = interval
        self._max_interval = max_interval
        #: scope -> (loop time of the next attempt, current wait)
        self._backoff: dict[str, tuple[float, float]] = {}
        self._task: Optional[asyncio.Task] = None

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self.run())

    async def once(self) -> list[str]:
        """Attach every scope not attached; the scopes attached."""
        try:
            wanted = list(self._scopes())
        except Exception:
            logger.debug("connector link: scopes unreadable", exc_info=True)
            wanted = []
        now = asyncio.get_running_loop().time()
        for scope in wanted:
            if _link(scope).attached():
                continue
            due, wait = self._backoff.get(scope, (now, 0.0))
            if now < due:
                continue
            try:
                await _link(scope).ensure()
                self._backoff.pop(scope, None)
            except LinkUnavailable as exc:
                # No connector for this scope yet (before sign-on, or while
                # it starts): try again, less often the longer it is absent.
                wait = min(self._max_interval, max(self._interval, wait * 2))
                self._backoff[scope] = (now + wait, wait)
                logger.debug("connector link: %s", exc)
        return [scope for scope in wanted if _link(scope).attached()]

    async def run(self) -> None:
        while True:
            await self.once()
            await asyncio.sleep(self._interval)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None
        for link in list(_links.values()):
            await link.close()
        _links.clear()


def messaging_scopes() -> list[str]:
    """The connectors this dashboard serves messaging for: the personal one
    (session control) and one per organization it holds a member channel
    for (member messages)."""
    from tools.dashboard import session_presence

    return ["personal", *sorted({sink.org for sink in session_presence.org_sinks()})]
