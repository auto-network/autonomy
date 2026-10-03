"""The one peer session: requests to the operator's machines and to co-members.

Connector-side half (graph://7eb29bc8-31a §9.1, bead auto-99ioi). A peer
connection is a relay-brokered directed pair of its scope's capability with
that scope's handshake inside it (:class:`Scope`, graph://9642ab99-bae T3):

* the personal scope (:data:`PERSONAL`): ``session-control/1`` pairs on the
  personal tunnel, the fleet handshake with a ``session:control`` delegation
  (FleetAuthenticator(scope="session:control"));
* an organization's scope (member_message.OrgScope): ``member-message/1``
  pairs on that organization's tunnel, the org hello, confirmed membership.

Either way the pair is the ONE peer connection to that machine in that
scope (graph://9642ab99-bae): every request on it
is an id-tagged record, any number in flight, and its reply is one or more
id-tagged chunks, the last carrying the ``end`` flag (relaykit connector
REQUEST_ID_PREFIX and the STREAM_FINAL flag); ``cancel {id}`` stops one::

    request  {"v": 1, "op": "<op>", "body": {...}}
    reply    {"v": 1, "ok": true, "result": {...}}
           | {"v": 1, "ok": false, "refusal": "<typed reason>", "detail": "..."}

Until stage 2 of the plan moves them, tail and output still use a transfer
pair of their own (``request(stream=True)``) and live events a subscription
channel of their own; the chunked replies on the peer connection are read by
:meth:`_PeerConnection.stream`.

The channel lives in this connector process, but the operations belong to the
dashboard (its lifecycle worker, its session store). The two processes talk
over the one local stream the dashboard holds to this connector
(relaykit.local_stream, graph://9642ab99-bae T8), in both directions:

* OUTBOUND: the dashboard calls ``session-control-request``; this process
  resolves the peer's slot, opens the pair, authenticates, sends the request
  and returns the reply (:func:`request`).
* INBOUND: an accepted pair's request is handed to the dashboard at once, as
  this process's own request on the stream, and the dashboard's answer is the
  reply (:class:`InboundBroker`, :class:`DashboardLink`).

The destination is resolved from the ROSTER by durable machine_pub, never
from a presence row or a display name.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import time
from typing import Any, Awaitable, Callable, Optional

from tools.network.fleet_process_scope import SESSION_CONTROL_SCOPE, scope_problem
from tools.network.fleet_sync_channel import (
    HANDSHAKE_REFUSALS,
    FleetAuthenticator,
    FleetHandshakeRefused,
    HandshakeError,
    authenticate_fleet_transport,
    serve_fleet_transport,
)
from tools.network.relaykit.frames import VIEWER_KIND_RECORD, tag_viewer_message
from tools.network.relaykit.message_session import (
    CLOSED_AT_SEND,
    REPLY_LOST,
    REPLY_MALFORMED,
    REPLY_TIMEOUT,
    MessageSessionError,
    Reply,
    ReplyRouter,
)
from tools.network.relaykit.viewer import read_viewer_record
from tools.network.relaykit.fleet_stream import (
    FleetStreamClosed,
    FleetStreamEndpoint,
    FleetStreamRefused,
)

logger = logging.getLogger("fleet.session_control")

SESSION_CONTROL_VERSION = 1
#: The personal scope's pool key: the operator's own fleet. An organization's
#: connections are keyed by its genesis (member_message.OrgScope).
SCOPE_PERSONAL = "personal"
#: Largest request or reply body, JSON-encoded.
MAX_RECORD_BYTES = 256 * 1024
#: How long an inbound request waits for the dashboard to answer it.
INBOUND_REPLY_TIMEOUT_S = 30.0
#: Bound on requests handed to the dashboard and not yet answered; beyond it
#: a request is refused.
INBOUND_QUEUE_LIMIT = 64

#: A reply may stream one local file after its JSON header
#: (graph://7eb29bc8-31a §9.2 ``output``): records cap at
#: MAX_RECORD_BYTES, so the dashboard names a file and this process streams
#: it in chunks. Bounded per transfer.
STREAM_CHUNK_BYTES = 192 * 1024
MAX_STREAM_BYTES = 64 * 1024 * 1024
#: Ceiling on one whole transfer, whatever its size.
TRANSFER_DEADLINE_CAP_S = 600
#: Seconds an incoming transfer file may sit before a later transfer sweeps it.
TRANSFER_RETENTION_S = 3600

# Typed refusals (graph://7eb29bc8-31a §9.2). One code per failure path, so
# a refusal names the check that failed. Relay admission reasons arrive
# verbatim from the relay; handshake checks carry FleetHandshakeRefused's
# own-*/peer-* codes. Every refusal record also says WHERE it was decided:
# ``at: "local"`` (the requesting machine) or ``at: "peer"`` (the target).
#
# This machine, before any pair is opened:
NOT_NEGOTIATED = "session-control-not-negotiated"   # relay offered no session-control/1
UNARMED = "session-control-unarmed"                 # no fleet runtime armed here
NOT_GRANTED = "session-control-not-granted"         # our delegation lacks session:control
NOT_IN_ROSTER = "peer-not-in-roster"
SLOT_ABSENT = "destination-slot-absent"
SLOT_LOOKUP_FAILED = "slot-lookup-failed"           # the relay's slot list could not be read
REQUEST_TOO_LARGE = "request-too-large"
# The pair, after the relay admitted it:
PEER_CLOSED_AT_OPEN = "peer-closed-at-open"         # peer connector declined the pair
PEER_CLOSED_IN_HANDSHAKE = "peer-closed-in-handshake"  # closed with no typed refusal
HANDSHAKE_TIMEOUT = "handshake-timeout"
# REPLY_TIMEOUT, REPLY_LOST, CLOSED_AT_SEND and REPLY_MALFORMED are the
# message session's own (relaykit.message_session), imported above.
REPLY_NOT_JSON = "reply-not-json"
STREAM_CHUNK_TIMEOUT = "stream-chunk-timeout"
TRANSFER_DEADLINE = "transfer-deadline-exceeded"
STREAM_TOO_LARGE = "stream-too-large"
STREAM_SHORT = "stream-ended-short"
FAILED = "session-control-failed"                   # an exception no path above names
# The target, answering:
DASHBOARD_UNAVAILABLE = "session-control-dashboard-unavailable"
BUSY = "session-control-busy"
INCOMING_TOO_LARGE = "incoming-request-too-large"
REQUEST_NOT_JSON = "request-not-json"
REQUEST_MALFORMED = "request-malformed"
REPLY_TOO_LARGE = "reply-too-large"
FILE_NOT_STREAMABLE = "file-not-streamable"
CTL_REQUEST_MALFORMED = "ctl-request-malformed"     # dashboard -> connector, local stream
#: A pre-handshake refusal record whose code is not one a target can send.
PEER_REFUSED = "peer-refused"
#: What a target may say in place of its hello: its own not-armed/not-granted
#: state, or a handshake check it ran on our hello. The record is
#: unauthenticated, so nothing else is believed (it could steer the UI).
PEER_REFUSAL_CODES = frozenset({UNARMED, NOT_GRANTED}) | HANDSHAKE_REFUSALS
#: Kept for callers that size their own payloads (send text, output files).
OP_TOO_LARGE = "op-too-large"


class SessionControlError(MessageSessionError):
    """A request that did not produce a reply, with its typed reason."""


def encode(record: dict, *, too_large: str = REPLY_TOO_LARGE) -> bytes:
    data = json.dumps(record, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(data) > MAX_RECORD_BYTES:
        raise SessionControlError(too_large, f"{len(data)} bytes")
    return data


def refusal(reason: str, detail: str = "", *, at: str | None = None) -> dict:
    out = {"v": SESSION_CONTROL_VERSION, "ok": False, "refusal": reason}
    if detail:
        out["detail"] = detail[:300]
    if at is not None:
        out["at"] = at
    return out


def _is_refusal_record(data: object) -> bool:
    """A pre-handshake refusal the target sends in place of its hello."""
    return (isinstance(data, dict) and data.get("v") == SESSION_CONTROL_VERSION
            and data.get("ok") is False and isinstance(data.get("refusal"), str)
            and set(data) <= {"v", "ok", "refusal", "detail"})


def parse_request(raw: bytes) -> dict:
    if len(raw) > MAX_RECORD_BYTES:
        raise SessionControlError(INCOMING_TOO_LARGE, f"{len(raw)} bytes")
    try:
        request = json.loads(raw)
    except ValueError as exc:
        raise SessionControlError(REQUEST_NOT_JSON, "not JSON") from exc
    if (
        not isinstance(request, dict)
        or request.get("v") != SESSION_CONTROL_VERSION
        or not isinstance(request.get("op"), str)
        or not isinstance(request.get("body", {}), dict)
    ):
        raise SessionControlError(REQUEST_MALFORMED, "not a session-control request")
    return {"op": request["op"], "body": request.get("body") or {}}


def _data_root():
    from pathlib import Path

    from tools.data_paths import DATA_ROOT

    return Path(DATA_ROOT)


def transfer_dir():
    """Where streamed transfers land and where the dashboard stages the
    files it asks this process to stream."""
    path = _data_root() / "session-transfer"
    path.mkdir(parents=True, exist_ok=True)
    return path


def stream_path_allowed(path) -> bool:  # a check only; streaming uses open_streamable
    """A file the dashboard may ask this process to stream: a regular file
    under data/agent-runs or data/host-uploads (session output) or
    data/session-transfer (staged transfers)."""
    from pathlib import Path

    try:
        resolved = Path(path).resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    if not resolved.is_file():
        return False
    root = _data_root().resolve()
    for allowed in (root / "agent-runs", root / "host-uploads",
                    root / "session-transfer"):
        try:
            resolved.relative_to(allowed)
            return True
        except ValueError:
            continue
    return False


def _sweep_transfers(now: float | None = None) -> None:
    now = time.time() if now is None else now
    with contextlib.suppress(OSError):
        for entry in transfer_dir().iterdir():
            with contextlib.suppress(OSError):
                if entry.is_file() and now - entry.stat().st_mtime > TRANSFER_RETENTION_S:
                    entry.unlink()


def _within_roots(path) -> bool:
    from pathlib import Path

    root = _data_root().resolve()
    for allowed in (root / "agent-runs", root / "host-uploads",
                    root / "session-transfer"):
        try:
            Path(path).relative_to(allowed)
            return True
        except ValueError:
            continue
    return False


def open_streamable(path) -> tuple[int, int] | None:
    """Open *path* ONCE for streaming and prove what was opened.

    The session controls its own output tree, so a check on a path followed
    by an open of that path is a race it can win by swapping in a symlink.
    Instead: resolve, refuse a final-component symlink (O_NOFOLLOW), then
    check the OPEN descriptor -- its real path (/proc/self/fd) must lie under
    an allowed root, it must be a regular file no larger than
    MAX_STREAM_BYTES. Returns ``(fd, size)``, the size read from the fd, or
    None; the caller owns closing the fd.
    """
    import stat
    from pathlib import Path

    try:
        resolved = Path(path).resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not _within_roots(resolved):
        return None
    try:
        # O_NONBLOCK: a FIFO planted in a session's output would otherwise
        # block this open (and the event loop) until someone writes to it;
        # non-blocking it returns at once and S_ISREG below refuses it.
        fd = os.open(resolved, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                     | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        real = Path(os.readlink(f"/proc/self/fd/{fd}"))
        if (not stat.S_ISREG(info.st_mode) or info.st_size > MAX_STREAM_BYTES
                or not _within_roots(real)):
            os.close(fd)
            return None
    except OSError:
        os.close(fd)
        return None
    return fd, info.st_size


async def _stream_reply(header: dict, fd: int, size: int, path, delete: bool):
    """The streamed reply: the JSON header, then exactly *size* bytes read
    from the already-verified descriptor *fd*."""
    try:
        yield encode(header)
        remaining = size
        while remaining > 0:
            chunk = await asyncio.to_thread(
                os.read, fd, min(STREAM_CHUNK_BYTES, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        os.close(fd)
        if delete:
            with contextlib.suppress(OSError):
                os.unlink(path)


def session_authenticator(runtime) -> FleetAuthenticator:
    """The session:control authenticator for an ARMED connector runtime.

    Same process key, root, roster and delegation as the sync authenticator:
    one delegation carries both scopes (fleet_process_scope). Only the scope
    this authenticator verifies differs.
    """
    scheduler = getattr(runtime, "scheduler", None)
    if scheduler is None:
        raise SessionControlError(UNARMED, "this process is not armed")
    sync = scheduler.authenticator
    cert = sync.delegation_cert
    if cert is None or scope_problem(cert.scope, SESSION_CONTROL_SCOPE) is not None:
        held = list(cert.scope) if cert is not None else []
        raise SessionControlError(
            NOT_GRANTED,
            f"this runtime's delegation scope {held} does not include "
            f"{SESSION_CONTROL_SCOPE!r}; it was armed before the scope existed "
            f"or without it")
    return FleetAuthenticator(
        sync.machine_key,
        root_pub=sync.root_pub,
        roster_entries=sync._roster_entries,
        roster_machine_pub=sync.machine_pub,
        delegation_cert=cert,
        require_delegation=True,
        scope=SESSION_CONTROL_SCOPE,
    )


# ── scopes ───────────────────────────────────────────────────────────────────


class Scope:
    """What differs between the scopes one peer session serves
    (graph://9642ab99-bae T3): the relay capability its pairs ride, the
    authenticator its handshake runs, how a target's slot is found, and what
    the serving side admits on each request. Everything else -- the pool,
    the connection, ids, chunked replies, the broker, revocation -- is one
    code path.

    This is the personal scope: the operator's own machines, admitted by the
    fleet handshake with a ``session:control`` delegation. The organization
    scope (member_message.OrgScope) is the other: co-members, admitted by
    the org hello with confirmed membership.
    """

    #: The pool key's scope part.
    name = SCOPE_PERSONAL
    #: The connector attribute holding this capability's pair adapter.
    adapter = "session_streams"
    #: The dashboard handler that answers this scope's inbound requests.
    inbound = "session-control"
    not_negotiated = NOT_NEGOTIATED
    #: What a target may say in place of its hello.
    peer_refusal_codes = PEER_REFUSAL_CODES
    #: The code for an exception no other path names.
    failed = FAILED
    #: The code a non-typed handshake failure is reported with; None: the
    #: pair closes without one.
    hello_refused: Optional[str] = None

    def authenticator(self, runtime):
        return session_authenticator(runtime)

    async def slot(self, connector, runtime, machine_pub: str, persona_pub: Optional[str],
                   timeout: float, resolve_slot=None) -> tuple[str, str]:
        """``(persona_pub, slot machine)`` to open the pair to."""
        if resolve_slot is None:
            from tools.network.fleet_relay_carrier import resolve_peer_slot as resolve_slot
        try:
            slot, _source = await resolve_slot(connector, runtime, machine_pub, timeout=timeout)
        except ConnectionError as exc:
            # PeerSlotError names its reason; any other ConnectionError is
            # the relay's slot list failing to load.
            raise SessionControlError(
                getattr(exc, "reason", None) or SLOT_LOOKUP_FAILED, str(exc)) from exc
        return slot

    def reached(self, authenticator, machine_pub: str) -> Optional[str]:
        """Whom the handshake proved beyond the machine (an org persona)."""
        return None

    def check_target(self, reached: Optional[str], persona_pub: Optional[str]) -> None:
        """Refuse a request addressed to someone other than the connection
        reached. The personal scope addresses machines only."""

    # The serving side.

    def serving(self, runtime) -> dict:
        """What serve_fleet_transport admits a hello with, for an offer that
        arrives now; raises SessionControlError to refuse the pair."""
        return {"authenticator": session_authenticator(runtime)}

    def admit(self, runtime, client_pub: str, extra: dict) -> dict:
        """Check, on each request, that the sender is still admitted: this
        machine's own grant and the sender's roster membership, from the live
        runtime. Returns what the handshake proved beyond the machine, for
        the dashboard; raises a typed refusal."""
        session_authenticator(runtime).authorize(client_pub)
        return {}


PERSONAL = Scope()


# ── inbound: pairs another machine opened to this one ─────────────────────────


class StreamedReply:
    """A reply whose first message is the reply *record* and whose remaining
    chunks are still arriving (*rest*: a message_session.Reply). Each hop of
    the peer session relays it onward as a live reply (:meth:`relay`): the
    record, then every chunk as it arrives, so a body of any size or a
    stream with no end (server-sent events) passes through without being
    held (graph://9642ab99-bae T2, T4). Cancelling the relay cancels *rest*,
    so the source stops."""

    def __init__(self, record: dict, rest):
        self.record = record
        self.rest = rest

    def get(self, key, default=None):
        return self.record.get(key, default)

    def relay(self, first: bytes):
        """A live handler response: *first*, then the remaining chunks."""
        return _Relay(first, self.rest)


class _Relay:
    live = True

    def __init__(self, first: bytes, rest):
        self._first, self._rest = first, rest

    def __aiter__(self):
        return self._messages()

    async def _messages(self):
        try:
            yield self._first
            async for chunk, _end in self._rest:
                if chunk:
                    yield chunk
        finally:
            await self._rest.cancel()


class DashboardLink:
    """This connector's end of the local stream to its dashboard
    (relaykit.local_stream, graph://9642ab99-bae T8): the one way a request
    a peer sent here reaches the dashboard, which executes it.

    It holds one stream at a time: a dashboard that connects (a reload's
    successor) replaces the stream before it. With no dashboard attached
    (stopped, crashed, or the moment of a worker hand-off) a request is
    refused at once with DASHBOARD_UNAVAILABLE; nothing is held for later.
    INBOUND_REPLY_TIMEOUT_S bounds a request the dashboard has taken."""

    def __init__(self) -> None:
        self.stream = None

    def attach(self, stream) -> None:
        """Hold *stream* (None: hold nothing). The stream it replaces is
        closed, failing what was in flight on it."""
        previous, self.stream = self.stream, stream
        if previous is not None and previous is not stream:
            asyncio.get_running_loop().create_task(previous.close())

    async def hold(self, stream) -> None:
        """Hold *stream* and run it until it ends."""
        self.attach(stream)
        try:
            await stream.run()
        finally:
            if self.stream is stream:
                self.stream = None

    async def call(self, capability: str, item: dict, timeout: float,
                   timing: Optional[dict] = None) -> "dict | StreamedReply":
        """Hand *item* to the dashboard's *capability* handler and return its
        reply record, or a StreamedReply when the dashboard streams it; a
        typed refusal when the dashboard cannot answer. *timeout* bounds the
        reply record only.
        *timing*, when given, receives ``wait_ms`` (until the request was
        written to the stream) and ``run_ms`` (written until answered)."""
        started = time.monotonic()
        stream = self.stream
        if stream is None or stream.closed.is_set():
            if timing is not None:
                timing["wait_ms"] = timing["run_ms"] = None
            return refusal(DASHBOARD_UNAVAILABLE, "no dashboard is attached to this connector")
        record = json.dumps({"capability": capability, "request": item}).encode("utf-8")
        written = None
        try:
            reply = await stream.stream(record)
            written = time.monotonic()
            raw, final = await reply.next(timeout)
        except MessageSessionError as exc:
            if exc.refusal == REPLY_TIMEOUT:
                return refusal(DASHBOARD_UNAVAILABLE, "the dashboard did not answer in time")
            return refusal(DASHBOARD_UNAVAILABLE, exc.detail or exc.refusal)
        finally:
            if timing is not None:
                done = time.monotonic()
                timing["wait_ms"] = (None if written is None
                                     else round((written - started) * 1000))
                timing["run_ms"] = (None if written is None
                                    else round((done - written) * 1000))
        try:
            decoded = json.loads(raw)
        except ValueError:
            decoded = None
        if not isinstance(decoded, dict):
            if not final:
                await reply.cancel()
            return refusal(DASHBOARD_UNAVAILABLE, "the dashboard's reply is not a record")
        # A chunked reply (a streamed api response): the record now, the
        # rest relayed as it arrives.
        return decoded if final else StreamedReply(decoded, reply)


#: This connector process's link to its dashboard.
dashboard = DashboardLink()


class InboundBroker:
    """Requests from peers, handed to the dashboard over the local stream
    as they arrive, each answered on its own id."""

    def __init__(self, capability: str = "session-control", *,
                 link: DashboardLink | None = None,
                 limit: int = INBOUND_QUEUE_LIMIT,
                 reply_timeout: float = INBOUND_REPLY_TIMEOUT_S):
        self.capability = capability
        self._link = link
        self._in_flight = 0
        self._limit = limit
        self._reply_timeout = reply_timeout

    async def submit(self, op: str, body: dict, *, peer_machine_pub: str,
                     timing: Optional[dict] = None, capability: Optional[str] = None,
                     **proved) -> dict:
        """Hand one request to the dashboard and wait for its reply. *proved*
        carries what the pair's hello proved beyond the machine (a
        member-message pair adds ``org`` and ``persona_pub``). *timing*, when
        given, receives ``wait_ms`` (until the request was written to the
        local stream) and ``run_ms`` (written until answered)."""
        if self._in_flight >= self._limit:
            return refusal(BUSY, "too many requests waiting for the dashboard")
        self._in_flight += 1
        try:
            return await (self._link or dashboard).call(capability or self.capability, {
                "id": secrets.token_hex(16), "op": op, "body": body,
                "peer_machine_pub": peer_machine_pub, "received_at": time.time(),
                **proved,
            }, self._reply_timeout, timing)
        finally:
            self._in_flight -= 1


#: This connector process's session-control broker.
inbound = InboundBroker("session-control")


def session_control_offer_handler(
    runtime, broker: InboundBroker = inbound, scope: Scope = PERSONAL,
) -> Callable[[FleetStreamEndpoint], Awaitable[bool]]:
    """A connector's offer handler for *scope*'s pairs: accept an inbound
    pair only while this process can admit the scope's hello, then serve the
    handshake and every request on the connection."""
    tasks: set = set()

    async def on_offer(endpoint: FleetStreamEndpoint) -> bool:
        try:
            serving = scope.serving(runtime)
        except SessionControlError as exc:
            # Accept the pair only to say why, in place of a hello: a bare
            # decline reaches the requester as a reset with no reason.
            logger.info("%s offer refused: %s", scope.inbound, exc.refusal)
            task = asyncio.create_task(
                _refuse_pair(endpoint, exc.refusal, exc.detail))
        else:
            task = asyncio.create_task(_serve(endpoint, scope, serving, broker, runtime))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return True

    return on_offer


#: How long a refused pair waits for the requester to read the refusal.
REFUSAL_LINGER_S = 5.0


async def _send_refusal(endpoint: FleetStreamEndpoint, code: str, detail: str) -> None:
    """Send the pre-handshake refusal record, then half-close and linger so
    the requester reads it before the pair resets. Unauthenticated by
    nature (no channel exists yet): it can only report a refusal, never
    grant anything, and the requester marks it ``at: "peer"``."""
    record = encode(refusal(code, detail))
    with contextlib.suppress(Exception):
        await endpoint.send(tag_viewer_message(VIEWER_KIND_RECORD, record))
        await endpoint.half_close()
        await asyncio.wait_for(endpoint.closed.wait(), REFUSAL_LINGER_S)


async def _refuse_pair(endpoint: FleetStreamEndpoint, code: str, detail: str) -> None:
    try:
        await endpoint.ready.wait()
        if not endpoint.closed.is_set():
            await _send_refusal(endpoint, code, detail)
    finally:
        with contextlib.suppress(Exception):
            await endpoint.close()


#: Served connections: endpoint -> (the peer machine its requests proved,
#: its scope, what its handshake proved beyond the machine).
_served: dict[FleetStreamEndpoint, tuple] = {}
_revocation_task: Optional[asyncio.Task] = None
#: How often the serving side re-checks that each connected peer is still
#: admitted (lifecycle rule 8). The runtime's roster has no change event; a
#: re-check this often closes a removed peer's connection within it.
REVOCATION_CHECK_S = 5.0


async def _close_revoked(runtime) -> int:
    """Close every served connection whose peer is no longer admitted."""
    closed = 0
    for endpoint, (client_pub, scope, extra) in list(_served.items()):
        try:
            scope.admit(runtime, client_pub, extra)
        except (SessionControlError, FleetHandshakeRefused) as exc:
            logger.info("%s connection from %s closed: no longer admitted (%s)",
                        scope.inbound, client_pub[:12], getattr(exc, "refusal", exc))
            _served.pop(endpoint, None)
            with contextlib.suppress(Exception):
                await endpoint.close()
            closed += 1
    return closed


def _watch_revocations(runtime) -> None:
    global _revocation_task
    if runtime is None or (_revocation_task is not None and not _revocation_task.done()):
        return

    async def loop():
        while _served:
            await asyncio.sleep(REVOCATION_CHECK_S)
            with contextlib.suppress(Exception):
                await _close_revoked(runtime)

    _revocation_task = asyncio.get_running_loop().create_task(loop())


async def _serve(endpoint: FleetStreamEndpoint, scope: Scope, serving: dict,
                 broker: InboundBroker, runtime=None) -> None:
    await endpoint.ready.wait()
    if endpoint.closed.is_set():
        return
    hello_sent = False

    async def send(message: bytes) -> None:
        # The first message out is the server hello; once it is sent a
        # handshake refusal can no longer be reported in its place.
        nonlocal hello_sent
        hello_sent = True
        await endpoint.send(message)

    async def handler(_token, message, client_pub, **extra):
        # The sender is who the handshake proved, never a field of the
        # request.
        try:
            request = parse_request(message)
            # A channel stays open across requests: the sender's admission is
            # checked on each one, not only at the handshake, from the live
            # runtime, and a failure is answered by its code.
            proved = scope.admit(runtime, client_pub, extra)
        except (SessionControlError, FleetHandshakeRefused) as exc:
            return encode(refusal(exc.refusal, exc.detail))
        if endpoint not in _served:
            _served[endpoint] = (client_pub, scope, extra)
            _watch_revocations(runtime)
        if request["op"] == "subscribe" and scope is PERSONAL:
            return await _accept_subscription(request, client_pub, broker, endpoint)
        submitted = time.monotonic()
        timing: dict = {}
        reply = await broker.submit(
            request["op"], request["body"], peer_machine_pub=client_pub,
            timing=timing, capability=scope.inbound, **proved)
        # wait_ms: until the request was written to the dashboard's stream
        # (None: no dashboard took it); run_ms: written until answered.
        logger.info("%s served op=%s from=%s dashboard_ms=%.0f "
                    "wait_ms=%s run_ms=%s ok=%s", scope.inbound,
                    request["op"], (proved.get("persona_pub") or client_pub)[:12],
                    (time.monotonic() - submitted) * 1000,
                    timing.get("wait_ms"), timing.get("run_ms"), reply.get("ok"))
        if isinstance(reply, StreamedReply):
            try:
                return reply.relay(encode(reply.record))
            except SessionControlError as exc:
                await reply.rest.cancel()
                return encode(refusal(exc.refusal, exc.detail))
        result = reply.get("result") if reply.get("ok") else None
        if isinstance(result, dict) and "stream_file" in result:
            result = dict(result)
            path = result.pop("stream_file")
            delete = bool(result.pop("stream_delete", False))
            opened = open_streamable(path)
            if opened is None:
                if delete:
                    with contextlib.suppress(OSError):
                        os.unlink(path)
                return encode(refusal(FILE_NOT_STREAMABLE, "the file cannot be streamed"))
            fd, size = opened
            header = {**reply, "result": {**result, "stream": {"size": size}}}
            return _stream_reply(header, fd, size, path, delete)
        try:
            return encode(reply)
        except SessionControlError as exc:
            return encode(refusal(exc.refusal, exc.detail))

    async def close(**_kwargs):
        # A close with a code ends a connection whose peer is no longer
        # admitted, right after its request was refused. The refusal must
        # reach the peer first: a reset can overtake data at the relay, so
        # half-close (ordered after the data) and give the peer the linger
        # to read it and close its end, as a pre-handshake refusal does.
        with contextlib.suppress(Exception):
            await endpoint.half_close()
            await asyncio.wait_for(endpoint.closed.wait(), REFUSAL_LINGER_S)
        await endpoint.close()

    try:
        await serve_fleet_transport(
            token=endpoint.session, recv=endpoint.recv, send=send,
            handler=handler, close=close, **serving,
        )
    except HandshakeError as exc:
        # The requester's hello failed one of our checks: tell it which. A
        # typed fleet refusal keeps its code; an org-hello refusal (no
        # channel for the org, a persona not in the adopted member set, a
        # stale proof) is the scope's hello_refused, with the check's words.
        code = getattr(exc, "refusal", None) or scope.hello_refused
        if code is None:
            logger.warning("%s pair %s ended with an error", scope.inbound,
                           endpoint.pair_id[:8], exc_info=True)
        else:
            detail = getattr(exc, "detail", None) or str(exc)
            logger.info("%s hello refused: %s", scope.inbound, code)
            if not hello_sent and not endpoint.closed.is_set():
                await _send_refusal(endpoint, code, detail)
    except (FleetStreamClosed, ConnectionError):
        pass
    except Exception:
        logger.warning("%s pair %s ended with an error", scope.inbound,
                       endpoint.pair_id[:8], exc_info=True)
    finally:
        _served.pop(endpoint, None)
        with contextlib.suppress(Exception):
            await endpoint.close()


# ── outbound: this machine asks another ───────────────────────────────────────


async def _receive_stream(channel, timeout: float) -> dict:
    """Read a (possibly streamed) reply: the header, then any file chunks
    into a transfer file whose path is returned as ``result.file``."""
    import hashlib

    stream = channel.recv_message_stream()
    try:
        first, final = await asyncio.wait_for(stream.__anext__(), timeout)
    except asyncio.TimeoutError:
        raise SessionControlError(REPLY_TIMEOUT, f"no reply within {timeout}s") from None
    header = _decode_reply(first)
    result = header.get("result")
    if isinstance(result, dict):
        # ``file`` and ``sha256`` are set by THIS receiver, below, to name
        # the transfer it wrote. A peer's header may not name a local file:
        # the callers open ``result.file``, serve it, and delete it.
        result.pop("file", None)
        result.pop("sha256", None)
    announced = ((result or {}).get("stream") or {}).get("size")
    if final or not header.get("ok") or announced is None:
        return header
    _sweep_transfers()
    target = transfer_dir() / f"in-{secrets.token_hex(16)}"
    digest, size = hashlib.sha256(), 0
    # One deadline for the whole transfer, not only per chunk: a sender that
    # drips a chunk just inside the per-chunk timeout must not hold the pair
    # and its budget open indefinitely. timeout + 1 s per 64 KiB, capped.
    loop = asyncio.get_running_loop()
    deadline = loop.time() + min(
        timeout + int(announced) / (64 * 1024), TRANSFER_DEADLINE_CAP_S)
    try:
        with open(target, "wb") as fh:
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    raise SessionControlError(
                        TRANSFER_DEADLINE, "transfer exceeded its deadline")
                try:
                    chunk, final = await asyncio.wait_for(
                        stream.__anext__(), min(timeout, remaining))
                except asyncio.TimeoutError:
                    if loop.time() >= deadline:
                        raise SessionControlError(
                            TRANSFER_DEADLINE,
                            "transfer exceeded its deadline") from None
                    raise SessionControlError(
                        STREAM_CHUNK_TIMEOUT,
                        f"no stream chunk within {min(timeout, remaining):.0f}s") from None
                size += len(chunk)
                if size > MAX_STREAM_BYTES or size > int(announced):
                    raise SessionControlError(STREAM_TOO_LARGE, "stream exceeds its size")
                digest.update(chunk)
                await asyncio.to_thread(fh.write, chunk)
                if final:
                    break
        if size != int(announced):
            raise SessionControlError(STREAM_SHORT, "stream ended short")
    except BaseException:
        with contextlib.suppress(OSError):
            target.unlink()
        raise
    header["result"] = {**header["result"], "file": str(target),
                        "sha256": digest.hexdigest()}
    return header


def _decode_reply(raw: bytes) -> dict:
    try:
        reply = json.loads(raw)
    except ValueError as exc:
        raise SessionControlError(REPLY_NOT_JSON, str(exc)) from exc
    if not isinstance(reply, dict) or reply.get("v") != SESSION_CONTROL_VERSION:
        raise SessionControlError(REPLY_MALFORMED, "not a session-control reply")
    return reply


class _RefusalAwareTransport:
    """The pair as the handshake's transport, recognising the typed refusal
    a target sends in place of its hello (see ``_send_refusal``). *codes*
    are the peer refusals recognised as such (session control's by
    default); any other folds to peer-refused."""

    def __init__(self, endpoint: FleetStreamEndpoint, codes: frozenset | None = None):
        self._endpoint = endpoint
        self.session = endpoint.session
        self._first = True
        self._codes = PEER_REFUSAL_CODES if codes is None else (codes | HANDSHAKE_REFUSALS)

    async def send(self, message: bytes) -> None:
        await self._endpoint.send(message)

    async def recv(self):
        raw = await self._endpoint.recv()
        if self._first:
            # Only the message in the hello's place can be a refusal; every
            # later record is channel ciphertext.
            self._first = False
            data = None
            if isinstance(raw, (bytes, bytearray)):
                try:
                    data = json.loads(read_viewer_record(bytes(raw)))
                except Exception:
                    data = None
            if _is_refusal_record(data):
                code = data["refusal"]
                detail = str(data.get("detail", ""))[:300]
                if code not in self._codes:
                    detail = f"unrecognised peer refusal {code[:64]!r}"
                    code = PEER_REFUSED
                raise _PeerRefusal(code, detail)
        return raw

    async def close(self) -> None:
        await self._endpoint.close()


class _PeerRefusal(SessionControlError):
    """A refusal the target reported, rather than one decided here."""


@contextlib.asynccontextmanager
async def _open_channel(connector, runtime, machine_pub: str, timeout: float,
                        resolve_slot=None, timing: Optional[dict] = None, *,
                        scope: "Scope" = None, persona_pub: Optional[str] = None):
    """Open a directed stream to *machine_pub* through this connector's relay
    tunnel and run *scope*'s handshake on it (personal by default); yields
    ``(channel, endpoint, reached)`` and resets the stream on exit. Failures raise
    SessionControlError (decided here), _PeerRefusal (the target's refusal)
    or FleetHandshakeRefused (our check of the target's hello).

    *timing*, when given, receives each step's time as it completes:
    ``slot_ms`` (the relay's slot list), ``pair_ms`` (the relay pairs the
    stream with the peer's connector) and ``handshake_ms``. An open that
    fails logs the steps it reached, so a slow or failed open names its
    step (auto-5ovcb)."""
    timing = {} if timing is None else timing
    step, mark = "slot", time.monotonic()

    def done(name: str, next_step: str) -> None:
        nonlocal step, mark
        now = time.monotonic()
        timing[f"{name}_ms"] = round((now - mark) * 1000)
        step, mark = next_step, now

    scope = PERSONAL if scope is None else scope
    try:
        async with _open_channel_steps(connector, runtime, machine_pub, timeout,
                                       resolve_slot, done, scope, persona_pub) as opened:
            yield opened
    except BaseException as exc:
        if step != "open":
            logger.info("%s open to=%s failed at=%s after_ms=%.0f %s reason=%s",
                        scope.inbound, machine_pub[:12], step, (time.monotonic() - mark) * 1000,
                        _steps(timing),
                        getattr(exc, "refusal", None) or type(exc).__name__)
        raise


@contextlib.asynccontextmanager
async def _open_channel_steps(connector, runtime, machine_pub: str, timeout: float,
                              resolve_slot, done, scope: "Scope", persona_pub: Optional[str]):
    adapter = getattr(connector, scope.adapter, None)
    if adapter is None:
        # The relay did not negotiate the scope's capability on this tunnel,
        # which is what a relay that predates it looks like.
        raise SessionControlError(
            scope.not_negotiated, f"the relay did not negotiate {scope.inbound}/1")
    authenticator = scope.authenticator(runtime)
    slot_persona, slot_machine = await scope.slot(
        connector, runtime, machine_pub, persona_pub, timeout, resolve_slot)
    done("slot", "pair")
    try:
        endpoint = await adapter.open(
            slot_persona, slot_machine,
            claimed_machine_pub=authenticator.machine_pub, timeout=timeout)
    except FleetStreamRefused as exc:
        # The relay's own admission reason, verbatim: destination-slot-absent
        # (the peer is offline), the caps; a relay that predates the
        # capability says "unknown control op".
        raise SessionControlError(exc.reason) from exc
    except FleetStreamClosed as exc:
        # Admitted by the relay, then declined by the peer's connector
        # without a word: a target that predates typed refusals.
        raise SessionControlError(PEER_CLOSED_AT_OPEN, str(exc)) from exc
    done("pair", "handshake")
    try:
        try:
            channel = await asyncio.wait_for(authenticate_fleet_transport(
                _RefusalAwareTransport(endpoint, codes=scope.peer_refusal_codes),
                authenticator=authenticator,
                expected_machine_pub=machine_pub, session=endpoint.session,
            ), timeout)
        except asyncio.TimeoutError:
            raise SessionControlError(
                HANDSHAKE_TIMEOUT, f"no handshake within {timeout}s") from None
        except FleetStreamClosed as exc:
            raise SessionControlError(PEER_CLOSED_IN_HANDSHAKE, str(exc)) from exc
        done("handshake", "open")
        yield channel, endpoint, scope.reached(authenticator, machine_pub)
    finally:
        with contextlib.suppress(Exception):
            await endpoint.close()


# ── The peer connection pool (graph://9642ab99-bae, connection lifecycle) ────
#
# One peer connection per (peer machine, scope), opened by the first call to
# that peer. Requests on it are id-tagged (relaykit connector
# REQUEST_ID_PREFIX), so they run concurrently: one reader task routes each
# reply to the pending request with its id. A connection records
# last_activity; at the cap the least recently active IDLE connection is
# closed first, and if every connection is busy the call is refused
# pool-full. The caller closes a connection idle longer than the configured
# period. A connection ends Done (closed by this side) or Lost (the channel
# ended under it): in-flight requests then fail with reply-lost.

#: Peer connections in the pool, all scopes together (lifecycle rule 1).
POOL_CAP = 255
POOL_FULL = "pool-full"                            # every connection is busy at the cap
RELAY_PAIR_CAP = "relay-pair-cap"                  # the relay would refuse another pair in this scope
#: Default for the caller-side idle close (Settings: autonomy.network.peer-connections).
IDLE_CLOSE_S_DEFAULT = 900.0


class _PeerConnection:
    """One authenticated connection to one peer in one scope; its requests
    and their replies are the calling half of a message session
    (:class:`message_session.ReplyRouter`)."""

    def __init__(self, key: tuple[str, str]):
        self.key = key
        self.channel = None
        self.endpoint = None
        self._stack: Optional[contextlib.AsyncExitStack] = None
        self._reader: Optional[asyncio.Task] = None
        self._open_lock = asyncio.Lock()
        self.router = ReplyRouter(
            self._send, usable=self.usable,
            closed=(FleetStreamClosed, ConnectionError), error=SessionControlError)
        self.ending: Optional[str] = None          # "done" | "lost"
        #: Whom the handshake proved beyond the machine (an org persona).
        self.reached: Optional[str] = None

    @property
    def pending(self) -> dict:
        """Request id -> its reply in progress (lifecycle rules 4 and 6)."""
        return self.router.pending

    @property
    def last_activity(self) -> float:
        return self.router.last_activity

    @last_activity.setter
    def last_activity(self, value: float) -> None:
        self.router.last_activity = value

    async def _send(self, message: bytes) -> None:
        await self.channel.send_message(message)

    def usable(self) -> bool:
        return (self.channel is not None and not self.endpoint.closed.is_set()
                and self.ending is None)

    def busy(self) -> bool:
        return bool(self.pending)

    async def ensure_open(self, connector, runtime, machine_pub, timeout, resolve_slot,
                          timing: dict, scope: "Scope" = None,
                          persona_pub: Optional[str] = None) -> bool:
        """Open the connection if it is not; True when it was already open."""
        async with self._open_lock:
            if self.usable():
                return True
            await self._teardown()
            stack = contextlib.AsyncExitStack()
            try:
                self.channel, self.endpoint, self.reached = await stack.enter_async_context(
                    _open_channel(connector, runtime, machine_pub, timeout, resolve_slot,
                                  timing, scope=scope, persona_pub=persona_pub))
            except BaseException:
                await stack.aclose()
                raise
            self._stack, self.ending = stack, None
            self.last_activity = time.monotonic()
            self._reader = asyncio.get_running_loop().create_task(self._read())
            return False

    async def _read(self) -> None:
        try:
            while True:
                message, final = await self.channel.recv_message_with_final()
                self.router.route(message, final)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if self.ending is None:
                self.ending = "lost"
                logger.info("session-control connection to %s lost: %s",
                            self.key[0][:12], type(exc).__name__)
            self.router.fail(REPLY_LOST, f"the connection was lost: {exc}")
            # Lost (lifecycle rule 7): close this end now, so the pair is
            # released at once and the next call opens a new connection.
            await self._teardown()

    async def stream(self, record: bytes) -> Reply:
        """Send one request; its reply, chunk by chunk, read by id from this
        connection while every other reply interleaves with it."""
        return await self.router.stream(record)

    async def exchange(self, record: bytes, timeout: float) -> "dict | StreamedReply":
        """Send one request; its reply record decoded, or a StreamedReply
        when the peer streams the reply. *timeout* bounds the record only."""
        reply = await self.router.stream(record)
        raw, final = await reply.next(timeout)
        try:
            decoded = _decode_reply(raw)
        except SessionControlError:
            if not final:
                await reply.cancel()
            raise
        return decoded if final else StreamedReply(decoded, reply)

    async def close(self, ending: str = "done") -> None:
        if self.ending is None:
            self.ending = ending
        self.router.fail(REPLY_LOST, f"the connection was closed ({self.ending})")
        await self._teardown()

    async def _teardown(self) -> None:
        reader, self._reader = self._reader, None
        if reader is not None and reader is not asyncio.current_task():
            reader.cancel()
            with contextlib.suppress(BaseException):
                await reader
        stack, self._stack, self.channel, self.endpoint = self._stack, None, None, None
        if stack is not None:
            with contextlib.suppress(Exception):
                await stack.aclose()


#: (machine_pub, scope) -> its peer connection.
_pool: dict[tuple[str, str], _PeerConnection] = {}


def _scope_cap(scope: str) -> tuple[int, str]:
    """How many connections this scope may hold, and the refusal at it: the
    pool cap, or the relay's pair cap per tunnel when lower (lifecycle rule
    10: until that is decided, refuse where the relay would). *scope* is a
    pool key's scope part: ``personal``, or an organization's genesis."""
    from tools.network.relaykit.fleet_stream_wire import (
        MEMBER_PAIRS_PER_TUNNEL,
        SESSION_PAIRS_PER_TUNNEL,
    )

    pairs = SESSION_PAIRS_PER_TUNNEL if scope == SCOPE_PERSONAL else MEMBER_PAIRS_PER_TUNNEL
    if pairs < POOL_CAP:
        return pairs, RELAY_PAIR_CAP
    return POOL_CAP, POOL_FULL


async def _connection_for(machine_pub: str, scope: str = SCOPE_PERSONAL) -> _PeerConnection:
    """The pool entry for (*machine_pub*, *scope*), making room at the cap by
    closing the least recently active idle connection; refuses when every
    connection is busy."""
    key = (machine_pub, scope)
    existing = _pool.get(key)
    if existing is not None:
        return existing
    in_scope = [c for k, c in _pool.items() if k[1] == scope]
    cap, code = _scope_cap(scope)
    if len(_pool) >= POOL_CAP:
        candidates, code = list(_pool.values()), POOL_FULL
    elif len(in_scope) >= cap:
        candidates = in_scope
    else:
        candidates = None
    if candidates is not None:
        idle = [c for c in candidates if not c.busy()]
        if not idle:
            raise SessionControlError(code, f"{len(candidates)} connections, all busy")
        victim = min(idle, key=lambda c: c.last_activity)
        _pool.pop(victim.key, None)
        logger.info("session-control connection to %s evicted (idle %.0fs)",
                    victim.key[0][:12], time.monotonic() - victim.last_activity)
        await victim.close("done")
    entry = _PeerConnection(key)
    _pool[key] = entry
    _sweep_idle()
    return entry


_idle_task: Optional[asyncio.Task] = None
IDLE_SWEEP_S = 30.0


def _sweep_idle() -> None:
    """Run the caller-side idle close while the pool holds connections."""
    global _idle_task
    if _idle_task is not None and not _idle_task.done():
        return

    async def loop():
        while _pool:
            await asyncio.sleep(IDLE_SWEEP_S)
            with contextlib.suppress(Exception):
                await close_idle()

    _idle_task = asyncio.get_running_loop().create_task(loop())


def idle_close_s() -> float:
    """The caller-side idle close period (lifecycle rule 5), from the
    machine's autonomy.network.peer-connections Setting."""
    try:
        from tools.graph import settings_ops
        from tools.graph.schemas.peer_connections import PEER_CONNECTIONS_SET_ID

        row = settings_ops.read_set_key(PEER_CONNECTIONS_SET_ID, "default",
                                        org="machine", peers=[])
        value = ((row or {}).get("payload") or {}).get("idle_close_s")
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    except Exception:
        logger.debug("peer-connections Setting unreadable; default idle close",
                     exc_info=True)
    return IDLE_CLOSE_S_DEFAULT


async def close_idle(now: Optional[float] = None, period: Optional[float] = None) -> int:
    """Close every connection idle longer than the period (Done); returns
    how many closed."""
    now = time.monotonic() if now is None else now
    period = idle_close_s() if period is None else period
    closed = 0
    for key, entry in list(_pool.items()):
        if not entry.busy() and now - entry.last_activity > period:
            _pool.pop(key, None)
            await entry.close("done")
            closed += 1
    return closed


def _steps(timing: dict) -> str:
    """``slot_ms=… pair_ms=… handshake_ms=…`` for an open's log line; a
    reused channel opened nothing and says so."""
    return " ".join(f"{k}={v}" for k, v in timing.items()) or "steps=none"


class _NotSent(Exception):
    """The request never left: the channel was closed when it was sent."""


async def _exchange(channel, record: bytes, timeout: float) -> dict:
    try:
        await channel.send_message(record)
    except (FleetStreamClosed, ConnectionError) as exc:
        raise _NotSent() from exc
    try:
        raw = await asyncio.wait_for(channel.recv_message(), timeout)
    except asyncio.TimeoutError:
        raise SessionControlError(
            REPLY_TIMEOUT, f"no reply within {timeout}s") from None
    except (FleetStreamClosed, ConnectionError) as exc:
        # The host may already have carried it out: never sent again.
        raise SessionControlError(
            REPLY_LOST, f"the channel closed before the reply: {exc}") from exc
    return _decode_reply(raw)


async def request(connector, runtime, *, machine_pub: str, op: str,
                  body: dict, timeout: float = 15.0,
                  resolve_slot=None, stream: bool = False,
                  scope: Scope = PERSONAL, persona_pub: Optional[str] = None,
                  ) -> "dict | StreamedReply":
    """Send one request to the machine *machine_pub* in *scope* and return
    its reply record (a StreamedReply when the peer streams it): a fleet machine in the personal scope, or a
    co-member's serving machine (whose member is *persona_pub*) in an
    organization's. Every failure is a typed refusal record, never a raise,
    so an old relay ("unknown control op") or an unarmed peer reads the same
    way as any other refusal. A refusal carries ``at``: ``local`` when this
    machine decided it, ``peer`` when the target did.

    Requests share one peer connection per (peer, scope) and run
    concurrently on it (id-tagged), so the relay open and the handshake are
    paid once and no request waits for another."""
    try:
        record = encode({"v": SESSION_CONTROL_VERSION, "op": op, "body": body},
                        too_large=REQUEST_TOO_LARGE)
        if stream:
            # A transfer gets its own channel, so it never holds up the
            # small requests queued on the shared one.
            started = time.monotonic()
            steps: dict = {}
            async with _open_channel(connector, runtime, machine_pub, timeout,
                                     resolve_slot, steps) as (channel, _endpoint, _reached):
                opened = time.monotonic()
                await channel.send_message(record)
                reply = await _receive_stream(channel, timeout)
            logger.info("session-control request op=%s to=%s channel=transfer "
                        "open_ms=%.0f %s exchange_ms=%.0f", op, machine_pub[:12],
                        (opened - started) * 1000, _steps(steps),
                        (time.monotonic() - opened) * 1000)
        else:
            entry = await _connection_for(machine_pub, scope.name)
            started = time.monotonic()
            steps = {}
            reused = await entry.ensure_open(connector, runtime, machine_pub, timeout,
                                             resolve_slot, steps, scope, persona_pub)
            if reused:
                # Our own credential is checked on every request; opening a
                # connection checks it anyway.
                scope.authenticator(runtime)
            # The connection reached the member addressed, stated outright
            # rather than implied by the relay slot.
            scope.check_target(entry.reached, persona_pub)
            opened = time.monotonic()
            reply = await entry.exchange(record, timeout)
            logger.info(
                "%s request op=%s to=%s channel=%s in_flight=%d "
                "open_ms=%.0f %s exchange_ms=%.0f", scope.inbound, op, machine_pub[:12],
                "reused" if reused else "new", len(entry.pending),
                (opened - started) * 1000, _steps(steps),
                (time.monotonic() - opened) * 1000)
        if not isinstance(reply, StreamedReply) and reply.get("ok") is False \
                and "at" not in reply:
            reply = {**reply, "at": "peer"}
        return reply
    except _PeerRefusal as exc:
        return refusal(exc.refusal, exc.detail, at="peer")
    except SessionControlError as exc:
        return refusal(exc.refusal, exc.detail, at="local")
    except FleetHandshakeRefused as exc:
        # Our check of the target's hello failed; the code says which check.
        return refusal(exc.refusal, exc.detail, at="local")
    except Exception as exc:  # nothing above names it
        return refusal(scope.failed, f"{type(exc).__name__}: {exc}", at="local")


# ── subscriptions: one channel that stays open ────────────────────────────────
#
# A machine subscribes to another once, with its persona, and the channel
# stays open: the host's dashboard publishes each live session event on it as
# it happens (graph bead "Live remote session events"). The channel ends only
# when the subscriber closes it or it is lost; the subscriber then subscribes
# again, and stops on a refusal.

#: Bytes of events handed over by the host's dashboard for one subscription
#: and not yet written to its channel. A channel this far behind is ended,
#: and its subscriber reconnects.
SUBSCRIPTION_QUEUE_BYTES = 8 * 1024 * 1024
#: Bytes of received events waiting for this machine's dashboard to collect.
RECEIVED_QUEUE_BYTES = 8 * 1024 * 1024
#: Most received events handed to the dashboard per collect.
COLLECT_BATCH = 256
SUBSCRIPTION_NOT_FOUND = "subscription-not-found"  # publish to an ended subscription
SUBSCRIPTION_BEHIND = "subscription-behind"        # the channel fell SUBSCRIPTION_QUEUE_BYTES behind
SUBSCRIPTION_LOST = "subscription-lost"            # the channel ended under the subscriber
EVENT_TOO_LARGE = "event-too-large"                # one event exceeds MAX_RECORD_BYTES

#: sub_id -> queue of encoded records, for channels other machines opened here.
_published: dict[str, asyncio.Queue] = {}
#: sub_id -> bytes waiting in that queue.
_published_bytes: dict[str, int] = {}
#: machine_pub -> the task holding this machine's subscription to it.
_subscribed: dict[str, asyncio.Task] = {}
#: (item, size) received and not yet collected, and their total size.
_received: asyncio.Queue = asyncio.Queue()
_received_bytes = 0


class _Live:
    """A handler response that is a live sequence of messages: relaykit sends
    each as it is produced instead of holding one back to mark the last."""

    live = True

    def __init__(self, iterator):
        self._iterator = iterator

    def __aiter__(self):
        return self._iterator


async def _subscription(sub_id: str, queue: asyncio.Queue, first: bytes, endpoint):
    try:
        yield first
        while (record := await queue.get()) is not None:
            _published_bytes[sub_id] = _published_bytes.get(sub_id, 0) - len(record)
            yield record
    finally:
        _published.pop(sub_id, None)
        _published_bytes.pop(sub_id, None)
        # The subscription is the whole exchange: ending it ends the stream.
        with contextlib.suppress(Exception):
            asyncio.ensure_future(endpoint.close())


async def _accept_subscription(request: dict, client_pub: str,
                               broker: "InboundBroker", endpoint):
    sub_id = secrets.token_hex(16)
    queue: asyncio.Queue = asyncio.Queue()
    _published[sub_id] = queue
    # The dashboard learns the sub_id from this connector, never from the peer.
    reply = await broker.submit("subscribe", {**request["body"], "sub_id": sub_id},
                                peer_machine_pub=client_pub)
    if not reply.get("ok"):
        _published.pop(sub_id, None)
        return encode(reply)
    # The live response waits on the queue, not the stream, so it would see
    # a closed stream only at its next send: end it the moment the stream
    # closes (a subscriber whose connector restarted), not at the next event.
    asyncio.ensure_future(endpoint.closed.wait()).add_done_callback(
        lambda _done: _end_subscription(sub_id))
    return _Live(_subscription(sub_id, queue, encode(reply), endpoint))


def _end_subscription(sub_id: str) -> None:
    queue = _published.pop(sub_id, None)
    _published_bytes.pop(sub_id, None)
    if queue is None:
        return
    while not queue.empty():
        queue.get_nowait()
    queue.put_nowait(None)
    # The host dashboard's forwarder learns it from the events it already
    # collects, so it stops now and not at its next event.
    _deliver({"ended_sub_id": sub_id}, force=True)


def publish(sub_id: str, record: dict) -> dict:
    """The host dashboard hands one event to a subscription's channel."""
    queue = _published.get(sub_id)
    if queue is None:
        return {"ok": False, "error_kind": SUBSCRIPTION_NOT_FOUND,
                "error": "no such subscription"}
    try:
        data = encode(record, too_large=EVENT_TOO_LARGE)
    except SessionControlError as exc:
        return {"ok": False, "error_kind": exc.refusal, "error": exc.detail}
    waiting = _published_bytes.get(sub_id, 0) + len(data)
    if waiting > SUBSCRIPTION_QUEUE_BYTES:
        _end_subscription(sub_id)
        return {"ok": False, "error_kind": SUBSCRIPTION_BEHIND,
                "error": f"{waiting} bytes behind; ended"}
    _published_bytes[sub_id] = waiting
    queue.put_nowait(data)
    return {"ok": True}


def _deliver(item: dict, size: int = 0, *, force: bool = False) -> bool:
    """Queue *item* for the dashboard; False when that would exceed
    RECEIVED_QUEUE_BYTES (only an end or a notice is *force*d past it)."""
    global _received_bytes
    if not force and _received_bytes + size > RECEIVED_QUEUE_BYTES:
        return False
    _received_bytes += size
    _received.put_nowait((item, size))
    return True


async def _hold_subscription(connector, runtime, machine_pub: str, persona: str,
                             timeout: float) -> None:
    end = {"machine_pub": machine_pub, "end": SUBSCRIPTION_LOST, "at": "local",
           "refused": False}
    try:
        record = encode({"v": SESSION_CONTROL_VERSION, "op": "subscribe",
                         "body": {"persona": persona}})
        async with _open_channel(connector, runtime, machine_pub, timeout) as (channel, _endpoint, _reached):
            await channel.send_message(record)
            stream = channel.recv_message_stream()
            try:
                first, _final = await asyncio.wait_for(stream.__anext__(), timeout)
            except asyncio.TimeoutError:
                raise SessionControlError(
                    REPLY_TIMEOUT, f"no reply within {timeout}s") from None
            ack = _decode_reply(first)
            if not ack.get("ok"):
                end.update(end=ack.get("refusal") or PEER_REFUSED, at="peer",
                           detail=str(ack.get("detail", "")), refused=True)
                return
            _deliver({"machine_pub": machine_pub, "subscribed": True}, force=True)
            async for message, final in stream:
                if not _deliver({"machine_pub": machine_pub,
                                 "event": json.loads(message)}, len(message)):
                    # An event is never dropped: the subscription ends, and
                    # the dashboard knows to subscribe again.
                    raise SessionControlError(
                        SUBSCRIPTION_BEHIND,
                        f"the dashboard is {RECEIVED_QUEUE_BYTES} bytes behind")
                if final:
                    return
    except asyncio.CancelledError:
        end = None      # closed from this side: nothing to report
        raise
    except _PeerRefusal as exc:
        end.update(end=exc.refusal, at="peer", detail=exc.detail,
                   refused=exc.refusal in HANDSHAKE_REFUSALS)
    except FleetHandshakeRefused as exc:
        end.update(end=exc.refusal, detail=exc.detail, refused=True)
    except SessionControlError as exc:
        end.update(end=exc.refusal, detail=exc.detail)
    except Exception as exc:
        end.update(detail=f"{type(exc).__name__}: {exc}"[:300])
    finally:
        if end is not None:
            _deliver(end, force=True)


def subscribe(connector, runtime, machine_pub: str, persona: str,
              timeout: float = 15.0) -> None:
    """Hold one subscription to *machine_pub*, replacing any earlier one."""
    old = _subscribed.pop(machine_pub, None)
    if old is not None:
        old.cancel()
    task = asyncio.get_running_loop().create_task(
        _hold_subscription(connector, runtime, machine_pub, persona, timeout))
    _subscribed[machine_pub] = task

    def forget(done, key=machine_pub):
        if _subscribed.get(key) is done:
            _subscribed.pop(key, None)

    task.add_done_callback(forget)


def close_subscriptions() -> int:
    """End every subscription channel this connector holds, both ways."""
    closed = len(_published) + len(_subscribed)
    for sub_id in list(_published):
        _end_subscription(sub_id)
    for task in list(_subscribed.values()):
        task.cancel()
    _subscribed.clear()
    return closed


async def _collect(wait_s: float) -> list:
    global _received_bytes
    try:
        pending = [await asyncio.wait_for(_received.get(), max(0.0, wait_s))]
    except asyncio.TimeoutError:
        return []
    while not _received.empty() and len(pending) < COLLECT_BATCH:
        pending.append(_received.get_nowait())
    _received_bytes -= sum(size for _item, size in pending)
    return [item for item, _size in pending]


async def handle_dashboard(connector, runtime, op: str, args: Any):
    """The op the dashboard calls this module with over its local stream
    (relaykit.local_stream): an outbound request, to a fleet machine, or --
    when ``genesis`` and ``persona_pub`` name an organization member -- to a
    co-member's serving machine. Requests peers send here go the other way,
    as the connector's own calls on the same stream (:class:`DashboardLink`)."""
    args = args if isinstance(args, dict) else {}
    if op == "session-control-request":
        machine_pub, request_op = args.get("machine_pub"), args.get("op")
        genesis, persona_pub = args.get("genesis"), args.get("persona_pub")
        if (not isinstance(machine_pub, str) or not isinstance(request_op, str)
                or (genesis is not None and not (isinstance(genesis, str)
                                                 and isinstance(persona_pub, str)))):
            return {"ok": True, "reply": refusal(
                CTL_REQUEST_MALFORMED, "machine_pub and op are required, and an "
                "organization request names genesis and persona_pub", at="local")}
        if genesis is None:
            scope = PERSONAL
        else:
            from tools.network.member_message import OrgScope

            scope = OrgScope(genesis)
        reply = await request(
            connector, runtime, machine_pub=machine_pub, op=request_op,
            body=args.get("body") if isinstance(args.get("body"), dict) else {},
            timeout=float(args.get("timeout") or 15.0),
            stream=bool(args.get("stream")) and scope is PERSONAL,
            scope=scope, persona_pub=persona_pub,
        )
        if isinstance(reply, StreamedReply):
            # Relayed to the dashboard as it arrives: the envelope first.
            return reply.relay(json.dumps({"ok": True, "reply": reply.record}).encode("utf-8"))
        return {"ok": True, "reply": reply}
    return {"ok": False, "error": f"unknown session-control op {op!r}"}


async def handle_ctl(connector, runtime, op: str, args: Any) -> dict:
    """The live-event subscription's ops, which the dashboard still drives
    over the control socket until stage 2 replaces the subscription
    (graph://9642ab99-bae T5b)."""
    args = args if isinstance(args, dict) else {}
    if op == "session-control-subscribe":
        machine_pub, persona = args.get("machine_pub"), args.get("persona")
        if not isinstance(machine_pub, str) or not isinstance(persona, str):
            return {"ok": False, "error": "machine_pub and persona are required"}
        subscribe(connector, runtime, machine_pub, persona,
                  timeout=float(args.get("timeout") or 15.0))
        return {"ok": True}
    if op == "session-control-events":
        return {"ok": True, "items": await _collect(float(args.get("wait") or 20.0))}
    if op == "session-control-publish":
        sub_id, record = args.get("sub_id"), args.get("record")
        if not isinstance(sub_id, str) or not isinstance(record, dict):
            return {"ok": False, "error": "sub_id and record are required"}
        return publish(sub_id, record)
    if op == "session-control-end":
        _end_subscription(str(args.get("sub_id") or ""))
        return {"ok": True}
    if op == "session-control-close-subscriptions":
        return {"ok": True, "closed": close_subscriptions()}
    return {"ok": False, "error": f"unknown session-control op {op!r}"}
