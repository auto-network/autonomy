"""Registry-side relay — spec §5.1: viewer channels muxed down org tunnels.

Two WebSocket surfaces:

- ``/t/{org}`` — ONE persistent outbound connection per org, dialed by
  the org's dashboard. Authenticated by a ``tunnel:serve``-scoped idkit
  hello verified against the org binding's root key (the same I4
  discipline as every registry mutation). A newly authenticated tunnel
  REPLACES a previous one — that is what makes reconnect after a
  half-dead TCP session work.
- ``/v1/links/{token}/channel`` — where the bootloader connects. The
  token resolves exactly like the envelope endpoint; unknown, expired,
  revoked, dead-binding, and dashboard-offline all close with the same
  code (4404). The bootloader already learns token liveness from the envelope
  HTTP status, so after a valid envelope this close honestly means no serving
  tunnel is available; the UI reports the dashboard as disconnected.

The relay routes opaque frames (``relaykit.frames``) between the two.
It never parses channel payloads, holds no channel keys, and cannot
read or forge channel plaintext (I5) — what it can observe is exactly
the accepted metadata set: token, org, timing, volume.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import logging
import re
import uuid as _uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Callable, Coroutine, Dict, List, NamedTuple, Optional, Tuple

from starlette.websockets import WebSocket, WebSocketDisconnect

from tools.network.idkit import (
    ChainVerifyError,
    DelegationCert,
    MalformedError,
    canonical_json,
    generate_token,
    verify_chain,
    verify_signature,
)
from tools.network.relaykit.frames import (
    CTRL_CHANNEL_ID,
    FRAME_CLOSE,
    FRAME_CTRL,
    FRAME_DATA,
    FRAME_OPEN,
    FRAME_STREAM_CTRL,
    FrameError,
    decode_frame,
    encode_frame,
    new_channel_id,
    VIEWER_KIND_FEED,
    tag_viewer_message,
)
from tools.network.relaykit.stream_wire import (
    CAP_STREAM_SOURCE,
    CAP_TLS_STREAM,
    RESET_ROUTE_RELEASED,
)
from tools.network.relaykit.fleet_stream_wire import (
    CAP_FLEET_DIRECTED_STREAM,
    CAP_MEMBER_MESSAGE,
    CAP_SERVES_NO_LINKS,
    CAP_FLEET_GRANTS,
    CAP_SESSION_CONTROL,
)
from tools.network.relaykit.hello import (
    HELLO_FIELDS_V2,
    HELLO_FIELDS_V3,
    HELLO_VERSION_2,
    HELLO_VERSION_3,
    SERVING_MACHINE_HELLO_DOMAIN,
    TUNNEL_HELLO_DOMAIN_V2,
    TUNNEL_HELLO_DOMAIN_V3,
    HelloError,
    hello_core,
    hello_signing_input,
    parse_tunnel_hello,
    validate_membership_proof,
)
from tools.network.ledger.membership_commitment import (
    MembershipCommitmentError,
    verify_inclusion,
)

from .abuse import ChannelLease, RelayAbuseLimiter
from .signing import MAX_CLOCK_SKEW
from .store import LinkGrant, RegistryStore

# WS close codes (4000-4999 = application-defined). One value per reason:
# the publisher's own dashboard dials its link as a viewer after every
# publish, and the code it gets back is what the operator reads. The single
# table (with meaning and remedy per code) is tools/network/relaykit/close_codes.
from tools.network.relaykit.close_codes import (  # noqa: E402
    CLOSE_BYTE_RATE_EXHAUSTED, CLOSE_CHANNEL_NOT_SERVED, CLOSE_LEASE_DENIED,
    CLOSE_LIMITED_LINK, CLOSE_LIMITED_SOURCE, CLOSE_LINK_EXPIRED,
    CLOSE_LINK_REVOKED, CLOSE_NO_TUNNEL, CLOSE_OPEN_FAILED,
    CLOSE_ORG_BINDING_DEAD, CLOSE_PUBLISHER_OFFLINE, CLOSE_RELAY_WRITER_FAILED,
    CLOSE_NO_COVERING_MEMBER,
    CLOSE_ORG_BLOCKED,
    CLOSE_SERVING_MACHINE_OFFLINE, CLOSE_TUNNEL_TORN_DOWN, CLOSE_VIEWER_CAP,
    CLOSE_CONNECTOR_UNARMED, CLOSE_KEY_RESOLUTION_REFUSED,
    CLOSE_AUTHORIZATION_UNAVAILABLE, CLOSE_CONNECTOR_ERROR,
    CLOSE_FOLLOW_NO_FRONTIER, CLOSE_FOLLOW_BEHIND,
)

#: A freshly published link routes ONLY to the machine that published it for
#: this long. Its grant lives in that machine's grant cache until org sync
#: replicates it; a viewer routed to any other tunnel in the org's pool got
#: "link unavailable" from a connector that could not know the link yet
#: (2026-09-15: the publish probe landed on the fleet machine's
#: tunnel). Five minutes comfortably covers a sync round.
FRESH_LINK_PIN_S = 300.0
#: An invitation (org:join) keeps that order as long as it lives, this at most:
#: only whoever invited may be able to approve the newcomer, and a viewer is
#: offered to FAILOVER_MAX_CANDIDATES computers, not to all.
INVITATION_PIN_MAX_S = 90 * 86400.0
#: Bound on the persona map a link may require and a member may advertise
#: (auto-xs9hz): one entry per member persona of the organization.
PERSONA_MAP_MAX = 256
#: The fresh-link pins are volatile, in-memory state; expired entries are
#: dropped on lookup, and the whole map is swept this often on the create
#: path in case links are published and never viewed.
FRESH_LINK_SWEEP_S = 3600.0
#: Viewer failover across the org pool (graph://d9153c5a-76e O-B, bead
#: auto-s81lo). A refusal that is about THIS member -- unarmed, no key, no
#: authority, closed before serving, at its cap, or its tunnel torn down --
#: before the viewer received a byte moves the viewer to the next candidate
#: instead of ending it. 2026-09-17: a member 35 h behind refused half of an
#: org's viewer loads with 4502 while a healthy sibling sat idle.
#: A follow (org:follow) dial adds two member-local refusals to the set: a
#: member with no covered persona write floor for the org (no frontier to
#: claim) and a member whose org frontier is below the follower's cursor.
#: Either means "this member cannot serve THIS follower" -- exactly the
#: member-local shape failover exists for -- so the dial moves to the next
#: candidate (design of record graph://5f2f5a49-00d §10.1, §10.3).
FAILOVER_CODES = frozenset({
    CLOSE_CONNECTOR_UNARMED, CLOSE_KEY_RESOLUTION_REFUSED,
    CLOSE_AUTHORIZATION_UNAVAILABLE, CLOSE_CHANNEL_NOT_SERVED,
    CLOSE_VIEWER_CAP, CLOSE_TUNNEL_TORN_DOWN, CLOSE_CONNECTOR_ERROR,
    CLOSE_FOLLOW_NO_FRONTIER, CLOSE_FOLLOW_BEHIND,
})
#: The code the viewer finally receives when every candidate failed: the
#: most actionable one wins, so a first member's "re-arm me" is never
#: overwritten by a later member's timeout.
FAILOVER_PRECEDENCE = (
    CLOSE_CONNECTOR_UNARMED, CLOSE_AUTHORIZATION_UNAVAILABLE,
    CLOSE_KEY_RESOLUTION_REFUSED, CLOSE_CHANNEL_NOT_SERVED,
    CLOSE_VIEWER_CAP, CLOSE_TUNNEL_TORN_DOWN, CLOSE_CONNECTOR_ERROR,
    CLOSE_FOLLOW_NO_FRONTIER, CLOSE_FOLLOW_BEHIND,
    CLOSE_OPEN_FAILED,
)
#: Candidates tried per dial, and the budget each gets to produce its first
#: byte AFTER the viewer's first frame was forwarded. The channel is
#: viewer-first (the connector says nothing until the client hello arrives),
#: so the clock starts only then; 8 s sits above the connector's 5 s key
#: resolver timeout so a slow healthy member still produces its own code.
FAILOVER_MAX_CANDIDATES = 3
FAILOVER_OPEN_BUDGET_S = 8.0
#: Viewer frames received before the first served byte are kept and replayed
#: to each subsequent candidate (the client hello is the stateless first
#: record). Bounded so a viewer cannot make the relay hold a payload.
FAILOVER_REPLAY_MAX_BYTES = 8 * 1024
CLOSE_UNAUTHENTICATED = 4403
CLOSE_UNKNOWN_LINK = 4404  # the token itself is unknown
CLOSE_PROTOCOL_MISMATCH = 4406
CLOSE_REPLACED = 4409
CLOSE_VIEWER_QUEUE_OVERFLOW = 4413
# Resumable, not an error: this listener fell behind a stream's retention
# window. The viewer reconnects and requests its own offset through history
# (auto-albp6.7) -- distinct from every other close code above, none of
# which are true for it.
CLOSE_LISTENER_FELL_BEHIND = 4416
#: The tunnel's membership proof went stale past the re-prove grace window
#: (auto-3bhy3): the org's verified checkpoint advanced and no fresh proof
#: arrived. The connector reconnects with a fresh v3 hello.
CLOSE_MEMBERSHIP_STALE = 4417

#: After the registry adopts a newer checkpoint it PUSHES a reprove-required
#: control message down each affected tunnel; a current member answers with a
#: fresh proof in milliseconds and is re-stamped without interruption. This is
#: only the silence budget: a tunnel that has not re-proven to the new set
#: within it is closed. It bounds how long a removed member can keep serving,
#: not how long an honest member may take. The tunnel keeps serving data for
#: the whole budget; nothing blocks.
MEMBERSHIP_REPROVE_DEADLINE_S = 5

# Stream (auto-albp6.7) retention, in precedence order -- the order is
# load-bearing, see Stream._apply_retention.
# Owned by tools.network.clock (an expiry sweep); re-exported here.
from tools.network.clock import STREAM_EXPIRY_SECONDS

logger = logging.getLogger(__name__)

STREAM_BUFFER_CAP_BYTES = 1024 * 1024
STREAM_MIN_RETAINED_FRAMES = 10

# A single org tunnel may carry at most this many concurrent viewer channels.
# Each channel is independently bounded to VIEWER_QUEUE_MAX_BYTES of relay
# buffer (per-channel writer queue), so this caps total relay memory per org
# at MAX * VIEWER_QUEUE_MAX_BYTES and stops any bearer-link holder from
# opening unbounded attachment-streaming channels on the shared tunnel.
# Accounting is per authenticated tunnel/org, never global. A one-line
# operator policy knob.
MAX_VIEWER_CHANNELS_PER_TUNNEL = 128

# A viewer never gets to make the org tunnel retain an attachment-sized
# window.  The channel record layer currently emits 128 KiB records, so this
# is a small cushion for ordinary scheduler/network jitter while remaining
# far below the attachment protocol's 8 MiB pull window.
VIEWER_QUEUE_MAX_BYTES = 2 * 1024 * 1024


class _ViewerRelayChannel:
    """One viewer's bounded dashboard→viewer writer.

    ``try_enqueue`` is deliberately synchronous: the shared tunnel receive
    loop must never wait for a viewer socket.  Bytes remain charged while a
    send is in flight, not merely while they sit in ``asyncio.Queue``, so a
    wedged socket cannot hide one unbounded payload outside the accounting.
    """

    def __init__(
        self,
        ws: WebSocket,
        *,
        on_writer_failure: Callable[["_ViewerRelayChannel"], None],
        max_queued_bytes: int = VIEWER_QUEUE_MAX_BYTES,
        abuse_lease: ChannelLease | None = None,
    ):
        self.ws = ws
        self.max_queued_bytes = max_queued_bytes
        #: token of the Stream (auto-albp6.7) this channel is a listener
        #: of, if any -- set by viewer_endpoint after attaching, read by
        #: Tunnel to detach the listener wherever this channel is torn
        #: down. None for every ordinary (non-session) channel.
        self.stream_token: Optional[str] = None
        #: Set by Tunnel.add_viewer: whose bytes these are, and who counts them.
        self.org, self.metrics = "", None
        self._on_writer_failure = on_writer_failure
        self._abuse_lease = abuse_lease
        self._queue: asyncio.Queue[bytes] = asyncio.Queue()
        self._queued_bytes = 0
        self.served = False  # a byte from the connector reached this viewer
        self._closing = False
        self._close_task: Optional[asyncio.Task] = None
        #: Resolved with (code, reason) when the member ended this channel
        #: BEFORE serving a byte; the viewer endpoint awaits it to fail over
        #: rather than the tunnel loop closing the viewer socket.
        self.refusal: asyncio.Future = asyncio.get_running_loop().create_future()
        self._writer_task = asyncio.create_task(self._writer())
        self._writer_task.add_done_callback(self._writer_done)

    def refuse(self, code: int, reason: str = "") -> bool:
        """Record a pre-first-byte end of this channel for the endpoint to act
        on. False once a byte was served or a refusal is already recorded:
        the caller then closes the viewer as before."""
        if self.served or self.refusal.done():
            return False
        self.refusal.set_result((int(code), reason))
        return True

    def abandon(self) -> None:
        """Stop this channel WITHOUT closing the viewer socket: the endpoint
        is moving the same viewer to another candidate tunnel."""
        if self._closing:
            return
        self._closing = True
        self._release_abuse_lease()
        self._release_pending()
        self._writer_task.cancel()

    @property
    def queued_bytes(self) -> int:
        """Bytes queued or currently blocked in ``send_bytes``."""
        return self._queued_bytes

    def try_enqueue(self, payload: bytes) -> bool:
        """Queue *payload* without waiting; false means the byte cap hit."""
        if self._closing:
            return False
        payload = bytes(payload)
        if len(payload) > self.max_queued_bytes - self._queued_bytes:
            return False
        if self._abuse_lease is not None \
                and not self._abuse_lease.charge_bytes(len(payload)):
            # The public close remains deliberately uniform. Starting the
            # close here also makes stream fan-out drop the listener through
            # its existing failed-enqueue cleanup path.
            logger.warning(
                "relay dial closed mid-stream (4404): byte-rate lease exhausted, "
                "link=%s payload_size=%d queued_bytes=%d",
                link_ref(self.stream_token), len(payload), self._queued_bytes,
            )
            self.start_close(CLOSE_BYTE_RATE_EXHAUSTED, "byte-rate lease exhausted")
            return False
        self._queued_bytes += len(payload)
        if self.metrics is not None:
            if not self.served:
                self.metrics.link_opened()
            self.metrics.moved(self.org, "link", "out", len(payload))
        self.served = True
        self._queue.put_nowait(payload)
        return True

    def start_close(self, code: int, reason: str = "") -> asyncio.Task:
        """Cancel the writer, release queued bytes, and close asynchronously."""
        if self._close_task is not None:
            return self._close_task
        self._closing = True
        self._release_abuse_lease()
        self._release_pending()
        self._writer_task.cancel()
        self._close_task = asyncio.create_task(self._finish_close(code, reason))
        return self._close_task

    async def close(self, code: int, reason: str = "") -> None:
        await self.start_close(code, reason)

    async def wait_closed(self) -> None:
        if self._close_task is not None:
            await self._close_task
        else:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._writer_task

    async def _writer(self) -> None:
        while True:
            payload = await self._queue.get()
            try:
                await self.ws.send_bytes(payload)
            finally:
                self._queued_bytes -= len(payload)
                self._queue.task_done()

    def _writer_done(self, task: asyncio.Task) -> None:
        # Always retrieve the exception so a failed socket send does not
        # become an unhandled-task warning.
        with contextlib.suppress(asyncio.CancelledError):
            task.exception()
        if self._closing:
            return
        self._closing = True
        self._release_abuse_lease()
        self._release_pending()
        self._on_writer_failure(self)
        self._close_task = asyncio.create_task(
            _close_quietly(self.ws, CLOSE_RELAY_WRITER_FAILED, "relay could not write to the viewer")
        )

    def _release_pending(self) -> None:
        while True:
            try:
                payload = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            self._queued_bytes -= len(payload)
            self._queue.task_done()

    def _release_abuse_lease(self) -> None:
        if self._abuse_lease is not None:
            self._abuse_lease.release()

    async def _finish_close(self, code: int, reason: str = "") -> None:
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self._writer_task
        await _close_quietly(self.ws, code, reason)


class _StreamFrame(NamedTuple):
    """One buffered fan-out frame (auto-albp6.7). ``seq`` is a buffer-
    position index internal to the relay -- never shown to a viewer, not
    part of any wire protocol, and carries no ordering meaning to the
    viewer, whose ordering comes from the byte ranges the connector puts
    in the content."""
    seq: int
    written_at: float
    payload: bytes


class Listener:
    """One channel's membership in a Stream's audience (auto-albp6.7).

    Delivery reuses the channel's own already-existing bounded writer
    (``_ViewerRelayChannel.try_enqueue``) instead of a second queue and
    writer task on the same socket: two independent writers racing to
    call ``send_bytes`` on one WebSocket could interleave and corrupt
    frames, and there is already exactly one writer per socket, which is
    the invariant worth keeping. ``cursor`` is the next buffer seq this
    listener still needs; it only advances when a hand-off actually
    succeeds, so a listener whose own queue is currently full falls
    behind rather than silently losing frames.
    """

    def __init__(self, channel_id: bytes, viewer_channel: _ViewerRelayChannel, cursor: int):
        self.channel_id = channel_id
        self.viewer_channel = viewer_channel
        self.cursor = cursor


class Stream:
    """One link's shared live buffer, fanned out to every attached
    listener so publisher cost does not scale with audience size
    (auto-albp6.7, drivers D1 and D6). Created when its first listener
    attaches and destroyed when its last detaches -- publishing to a
    token with no stream discards the frame rather than creating one;
    streams are demand-driven by viewers, never by publishers.
    """

    def __init__(self, token: str):
        self.token = token
        self.buffer: "deque[_StreamFrame]" = deque()
        self.listeners: Dict[bytes, Listener] = {}
        self.retained_bytes = 0
        self._next_seq = 0

    def attach(self, channel_id: bytes, viewer_channel: _ViewerRelayChannel) -> None:
        self.listeners[channel_id] = Listener(channel_id, viewer_channel, cursor=self._next_seq)

    def detach(self, channel_id: bytes) -> None:
        self.listeners.pop(channel_id, None)

    def publish(self, payload: bytes, now: float) -> List[Tuple[bytes, _ViewerRelayChannel]]:
        """Fan *payload* out to every attached listener. Returns the
        ``(channel_id, viewer_channel)`` pairs evicted for falling
        behind retention, for the caller (Tunnel) to close and account
        for the same way any other channel closure is handled -- this
        class only manages its own buffer/listener state, never touches
        Tunnel.channels directly."""
        frame = _StreamFrame(self._next_seq, now, bytes(payload))
        self._next_seq += 1
        self.buffer.append(frame)
        self.retained_bytes += len(frame.payload)
        for listener in list(self.listeners.values()):
            if listener.viewer_channel.try_enqueue(frame.payload):
                listener.cursor = frame.seq + 1
        return self._apply_retention(now)

    def _apply_retention(self, now: float) -> List[Tuple[bytes, _ViewerRelayChannel]]:
        # Rule 1 (outermost, applied first): nothing older than the expiry
        # window survives, regardless of consumption -- without this a
        # listener that attaches and never advances would pin retention
        # indefinitely at no ongoing cost.
        while self.buffer and now - self.buffer[0].written_at > STREAM_EXPIRY_SECONDS:
            dropped = self.buffer.popleft()
            self.retained_bytes -= len(dropped.payload)
        # Rule 2: once every current listener's cursor is past a frame, it
        # is fully delivered -- discard it immediately, not just eventually.
        if self.listeners:
            min_cursor = min(listener.cursor for listener in self.listeners.values())
            while self.buffer and self.buffer[0].seq < min_cursor:
                dropped = self.buffer.popleft()
                self.retained_bytes -= len(dropped.payload)
        # Rule 3: size cap, but never below the floor -- one oversized turn
        # must not evict the whole audience. This is the only rule that can
        # drop a frame a listener still needs, so it is the only one that
        # produces fallen-behind evictions.
        fallen_behind: List[Tuple[bytes, _ViewerRelayChannel]] = []
        while (
            self.retained_bytes > STREAM_BUFFER_CAP_BYTES
            and len(self.buffer) > STREAM_MIN_RETAINED_FRAMES
        ):
            dropped = self.buffer.popleft()
            self.retained_bytes -= len(dropped.payload)
            for channel_id, listener in list(self.listeners.items()):
                if listener.cursor <= dropped.seq:
                    del self.listeners[channel_id]
                    fallen_behind.append((channel_id, listener.viewer_channel))
        return fallen_behind


_PERSONA_PUB_RE = re.compile(r"^[0-9a-f]{64}$")


class Tunnel:
    """A live dashboard connection plus its open viewer channels."""

    def __init__(
        self,
        ws: WebSocket,
        org: str,
        *,
        persona_pub: str | None = None,
        signer_pub: str | None = None,
        machine: str = "",
        caps: tuple = (),
        version: int = HELLO_VERSION_2,
        proven_seq: "int | None" = None,
    ):
        self.ws = ws
        self.org = org
        #: RelayMetrics, attached by the tunnel handler at admission; None in
        #: unit tests. Records relay-initiated viewer closes by code.
        self.metrics = None
        #: Hello version this connection authenticated with (operator readout).
        self.version = version
        #: Last control-op outcome for the operator readout (auto-7df7o);
        #: {op, result, reason} or None. Operational, never a token/payload.
        self.last_control: Optional[dict] = None
        # Connection-memory routing facts only. None of these values is
        # written to link_sessions, node_hints, logs, metrics, or a
        # history table.
        self.persona_pub = persona_pub
        self.signer_pub = signer_pub
        #: Enrolled machine pub for v2 hellos; "" is the legacy v1 slot.
        self.machine = machine
        #: Accepted capability intersection for this connection.
        self.caps = caps
        #: Membership checkpoint seq this connection proved (v3); None = v1/v2.
        self.proven_seq = proven_seq
        #: {persona pub: frontier timestamp_ns} this member last advertised
        #: (ctrl op sync-frontier, auto-xs9hz): the newest persona cut of each
        #: persona whose listed machine positions this member's cursors all
        #: dominate. Routing dials only members covering a link's requires.
        self.frontiers: Dict[str, int] = {}
        #: Relay-minted per-connection identity: lease generations and
        #: channel ids are fenced on it and never survive a reconnect.
        self.connection_id = new_channel_id().hex()
        self.channels: Dict[bytes, _ViewerRelayChannel] = {}
        #: tls-stream/1 raw streams (auto-9z1xh), channel_id-keyed.
        #: Registered by the ingress, dispatched by the receive loop,
        #: reset by lease removal, torn down with the tunnel.
        self.raw_streams: Dict[bytes, object] = {}
        self.streams: Dict[str, Stream] = {}
        #: How often this connection asked for a name of its own (names.py).
        self.name_asks = None
        self.zone_asks = None
        self.zone_lookups: set = set()  # zone claims still being looked up
        self._send_lock = asyncio.Lock()
        self._background_tasks: set[asyncio.Task] = set()

    async def send_frame(self, frame_type: int, channel_id: bytes, payload: bytes = b"") -> None:
        async with self._send_lock:
            await self.ws.send_bytes(encode_frame(frame_type, channel_id, payload))

    def add_viewer(
        self,
        channel_id: bytes,
        ws: WebSocket,
        *,
        abuse_lease: ChannelLease | None = None,
    ) -> _ViewerRelayChannel:
        channel = _ViewerRelayChannel(
            ws,
            on_writer_failure=lambda failed: self._writer_failed(
                channel_id, failed
            ),
            abuse_lease=abuse_lease,
        )
        channel.org, channel.metrics = self.org, getattr(self, "metrics", None)
        self.channels[channel_id] = channel
        return channel

    def enqueue_viewer(self, channel_id: bytes, payload: bytes) -> None:
        """Enqueue only; a slow viewer never blocks the tunnel read loop."""
        channel = self.channels.get(channel_id)
        if channel is None:
            return
        if channel.try_enqueue(payload):
            return
        if self.channels.get(channel_id) is channel:
            del self.channels[channel_id]
        # This close was silent (no log, no counter) — a multi-GB fleet
        # checkpoint died here on 2026-09-06 and could only be inferred.
        # One line per kill: who, how far behind, and how big the frame that
        # tipped it, so a runtime failure is provable from the journal.
        logger.warning(
            "relay viewer channel closed (%d slow-viewer queue overflow): "
            "org=%s channel=%s queued_bytes=%d payload_bytes=%d cap=%d",
            CLOSE_VIEWER_QUEUE_OVERFLOW, self.org, channel_id.hex()[:16],
            channel.queued_bytes, len(payload), channel.max_queued_bytes,
        )
        metrics = getattr(self, "metrics", None)
        if metrics is not None:
            metrics.viewer_close(self.org, CLOSE_VIEWER_QUEUE_OVERFLOW)
        channel.start_close(CLOSE_VIEWER_QUEUE_OVERFLOW)
        self._notify_dashboard_closed(channel_id)

    def close_viewer(self, channel_id: bytes, code: int, reason: str = "") -> None:
        channel = self.channels.pop(channel_id, None)
        if channel is not None:
            channel.start_close(code, reason)

    def end_viewer(self, channel_id: bytes, code: int, reason: str = "") -> None:
        """The member (its close frame) or this tunnel ended the viewer's
        channel. Before the first served byte the endpoint may fail over to
        another candidate, so the channel is only detached and its refusal
        recorded; after it, the viewer is closed with the code as before."""
        channel = self.channels.pop(channel_id, None)
        if channel is None:
            return
        if channel.stream_token is not None:
            self.detach_listener(channel.stream_token, channel_id)
        if channel.refuse(code, reason):
            return
        channel.start_close(code, reason)

    def detach_viewer(
        self, channel_id: bytes, channel: _ViewerRelayChannel
    ) -> bool:
        if self.channels.get(channel_id) is not channel:
            return False
        del self.channels[channel_id]
        return True

    def attach_listener(
        self, token: str, channel_id: bytes, channel: _ViewerRelayChannel
    ) -> None:
        """*channel* becomes a listener of *token*'s stream, creating it
        if this is the first listener (auto-albp6.7)."""
        self.streams.setdefault(token, Stream(token)).attach(channel_id, channel)

    def detach_listener(self, token: str, channel_id: bytes) -> None:
        """Remove *channel_id* from *token*'s stream, destroying the
        stream once its last listener is gone."""
        stream = self.streams.get(token)
        if stream is None:
            return
        stream.detach(channel_id)
        if not stream.listeners:
            del self.streams[token]

    def publish_stream(self, token: str, payload: bytes, now: float) -> bool:
        """Fan *payload* out to every listener of *token*'s stream.
        Returns False (frame discarded) if no stream exists -- publishing
        never creates one; only a listener attaching does."""
        stream = self.streams.get(token)
        if stream is None:
            return False
        # Marked once, here, so the retained buffer holds exactly the bytes
        # a replaying listener will be sent.
        fallen_behind = stream.publish(
            tag_viewer_message(VIEWER_KIND_FEED, payload), now
        )
        for channel_id, channel in fallen_behind:
            if self.channels.get(channel_id) is channel:
                del self.channels[channel_id]
            logger.warning(
                "relay viewer channel closed (%d listener fell behind): "
                "org=%s channel=%s link=%s",
                CLOSE_LISTENER_FELL_BEHIND, self.org, channel_id.hex()[:16],
                link_ref(token),
            )
            metrics = getattr(self, "metrics", None)
            if metrics is not None:
                metrics.viewer_close(self.org, CLOSE_LISTENER_FELL_BEHIND)
            channel.start_close(CLOSE_LISTENER_FELL_BEHIND)
            self._notify_dashboard_closed(channel_id)
        if not stream.listeners:
            del self.streams[token]
        return True

    def reset_raw_streams(self, reservation: str | None, code: int) -> None:
        """Signal a relay-side reset to raw streams (all, or one
        reservation's) — used by lease removal (code 5). Synchronous:
        each stream's own pump performs the teardown."""
        for stream in list(self.raw_streams.values()):
            if reservation is None or stream.reservation == reservation:
                stream.signal_reset(code)

    async def close_all_viewers(self, code: int, reason: str = "") -> None:
        channels = list(self.channels.values())
        self.channels.clear()
        self.streams.clear()
        raw_streams = list(self.raw_streams.values())
        self.raw_streams.clear()
        for stream in raw_streams:
            with contextlib.suppress(Exception):
                await stream.teardown()
        # A viewer that has not received a byte yet is handed back to its
        # endpoint to fail over (graph://d9153c5a-76e O-B); one that has is
        # closed with the code as before.
        closing = [channel for channel in channels if not channel.refuse(code, reason)]
        if closing:
            await asyncio.gather(
                *(channel.close(code, reason) for channel in closing),
                return_exceptions=True,
            )
        tasks = list(self._background_tasks)
        self._background_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _writer_failed(
        self, channel_id: bytes, failed: _ViewerRelayChannel
    ) -> None:
        if self.channels.get(channel_id) is not failed:
            return
        del self.channels[channel_id]
        if failed.stream_token is not None:
            self.detach_listener(failed.stream_token, channel_id)
        self._notify_dashboard_closed(channel_id)

    def _notify_dashboard_closed(self, channel_id: bytes) -> None:
        self._spawn_background(self.send_frame(FRAME_CLOSE, channel_id))

    def _spawn_background(self, coro: Coroutine) -> None:
        task = asyncio.create_task(coro)
        self._background_tasks.add(task)

        def done(completed: asyncio.Task) -> None:
            self._background_tasks.discard(completed)
            with contextlib.suppress(asyncio.CancelledError, Exception):
                completed.result()

        task.add_done_callback(done)


class TunnelHub:
    """org → (persona, machine) → live tunnel. All state is in-memory:
    tunnels are ephemeral by nature and re-dialed by connectors after any
    restart.

    Reconnect replaces only the same (persona, machine) slot — distinct
    machines and personas of one org coexist (auto-0zdky). Every tunnel
    names its machine, so there is no shared empty-machine slot for two
    machines to collide on. Org-level viewer selection is the
    TLA-verified pool rule: least-loaded live tunnel, pinned by the
    caller for the connection's lifetime.
    """

    def __init__(self):
        self._tunnels: Dict[str, Dict[tuple, Tunnel]] = {}
        #: token -> (publishing machine, expires_at, the inviter's persona for
        #: an invitation); see FRESH_LINK_PIN_S and INVITATION_PIN_MAX_S.
        self._fresh_links: Dict[str, tuple] = {}
        self._fresh_links_swept_at = 0.0

    def pin_fresh_link(self, token: str, machine: Optional[str], now: float, *,
                       invitation: Optional[tuple] = None) -> None:
        """Remember who published *token*, for FRESH_LINK_PIN_S. *invitation*
        is (persona, expires_at) of whoever invited: then until it ends."""
        if not machine:
            return
        persona, until = None, now + FRESH_LINK_PIN_S
        if invitation is not None:
            persona, ends = invitation
            until = max(until, min(ends, now + INVITATION_PIN_MAX_S))
        self._fresh_links[token] = (machine, until, persona)
        if now - self._fresh_links_swept_at >= FRESH_LINK_SWEEP_S:
            self.sweep_fresh_links(now)

    def fresh_link_machine(self, token: str, now: float) -> Optional[str]:
        """The machine a fresh link is pinned to, or None once the window
        has passed (the entry is dropped on that lookup)."""
        entry = self._fresh_links.get(token)
        if entry is None:
            return None
        machine, expires_at, _persona = entry
        if expires_at <= now:
            self._fresh_links.pop(token, None)
            return None
        return machine

    def inviter(self, token: str, now: float) -> Optional[str]:
        """The persona whose invitation *token* is, while it lives."""
        if self.fresh_link_machine(token, now) is None:
            return None
        return self._fresh_links[token][2]

    def sweep_fresh_links(self, now: float) -> int:
        expired = [t for t, (_m, exp, _p) in self._fresh_links.items() if exp <= now]
        for token in expired:
            del self._fresh_links[token]
        self._fresh_links_swept_at = now
        return len(expired)

    @staticmethod
    def _slot(tunnel: Tunnel) -> tuple:
        return (tunnel.persona_pub, tunnel.machine)

    def get(self, org: str) -> Optional[Tunnel]:
        """Org compatibility selector: the least-loaded live tunnel.
        Callers pin the returned tunnel for the connection lifetime."""
        slots = self._tunnels.get(org)
        if not slots:
            return None
        return min(slots.values(), key=lambda t: len(t.channels))

    def get_slot(
        self, org: str, persona_pub: str, machine: str
    ) -> Optional[Tunnel]:
        return self._tunnels.get(org, {}).get((persona_pub, machine))

    def tunnels_for(self, org: str) -> List[Tunnel]:
        return list(self._tunnels.get(org, {}).values())

    def register(self, tunnel: Tunnel) -> Optional[Tunnel]:
        """Install *tunnel*; returns the same-slot tunnel it replaced, if
        any. Never touches a different persona/machine's slot."""
        slots = self._tunnels.setdefault(tunnel.org, {})
        previous = slots.get(self._slot(tunnel))
        slots[self._slot(tunnel)] = tunnel
        tunnel.hub = self  # so a create-link over this tunnel can pin its link
        _ops("tunnel.register", org=tunnel.org[:8],
             persona=(tunnel.persona_pub or "")[:16],
             machine=(tunnel.machine or "")[:16],
             version=tunnel.version, pool=len(slots),
             replaced=1 if previous is not None else 0)
        return previous

    def unregister(self, tunnel: Tunnel) -> None:
        slots = self._tunnels.get(tunnel.org)
        if slots is None:
            return
        if slots.get(self._slot(tunnel)) is tunnel:
            del slots[self._slot(tunnel)]
        _ops("tunnel.unregister", org=tunnel.org[:8],
             persona=(tunnel.persona_pub or "")[:16],
             machine=(tunnel.machine or "")[:16],
             pool=len(slots))
        if not slots:
            del self._tunnels[tunnel.org]

    async def close_revoked(
        self, org: str, signer_pub: str,
        host_routes: "HostRoutes | None" = None,
    ) -> bool:
        """Close every live tunnel authenticated by a newly revoked signer.

        Removing each from admission — hub slot AND hostname leases —
        before the socket close prevents a viewer or routed open racing
        onto an already-revoked tunnel.
        """
        matches = [
            tunnel
            for tunnel in self._tunnels.get(org, {}).values()
            if tunnel.signer_pub == signer_pub
        ]
        for tunnel in matches:
            self.unregister(tunnel)
            if host_routes is not None:
                host_routes.drop_connection(tunnel)
            await _close_quietly(tunnel.ws, CLOSE_UNAUTHENTICATED, "signer key revoked")
            await tunnel.close_all_viewers(CLOSE_UNAUTHENTICATED, "signer key revoked")
        return bool(matches)


class _ProtocolVersionMismatch(HelloError):
    def __init__(self, connector_version: int):
        self.connector_version = connector_version
        super().__init__(
            "tunnel protocol version mismatch: "
            f"connector={connector_version} registry={HELLO_VERSION_2}"
        )


@dataclass(frozen=True)
class VerifiedTunnelHello:
    """The authenticated routing identity a hello establishes."""

    persona_pub: str
    signer_pub: str
    #: Enrolled machine pub (64 hex) for v2 hellos; "" for v1 — the
    #: legacy org-slot identity.
    machine: str
    #: Capabilities the connector offered (v2), before intersection with
    #: what this registry supports.
    caps: tuple
    version: int
    #: The membership checkpoint seq this hello proved its persona under
    #: (v3); None for v1/v2 hellos, which are exempt from freshness during
    #: the migration window (auto-tmers owns the cutoff).
    proven_seq: "int | None" = None


def _verify_tunnel_hello(
    raw, org: str, store: RegistryStore, now: int
) -> VerifiedTunnelHello:
    """The tunnel's I4 gate: hello signature + tunnel:serve chain to the
    org's bound root. Raises HelloError on any failure."""
    # Parse an integer version without accepting it yet.  We authenticate the
    # signed hello first, then return a typed mismatch naming both strict
    # versions.  A bit-flipped version therefore fails signature verification
    # rather than eliciting a trusted-looking compatibility response.
    data = parse_tunnel_hello(raw, allow_version_mismatch=True)
    if data["org"] != org:
        raise HelloError("hello org does not match tunnel path")
    if abs(now - data["ts"]) > MAX_CLOCK_SKEW:
        raise HelloError(f"hello ts outside ±{MAX_CLOCK_SKEW}s freshness window")

    binding = store.get_org(org)
    if binding is None or binding.expires_at < now:
        raise HelloError("no live binding for org")

    # VERSION FIRST, before any signature work. A hello whose version we do
    # not speak gets a typed protocol_version_mismatch naming both sides —
    # that is what tells the operator of an old connector what to do. Trying
    # to verify a signature whose scheme we do not know first would answer a
    # version problem with a signature error, which explains nothing.
    is_v2 = data["v"] == HELLO_VERSION_2 and set(data) == HELLO_FIELDS_V2
    is_v3 = data["v"] == HELLO_VERSION_3 and set(data) == HELLO_FIELDS_V3
    # AN UNSUPPORTED VERSION AND A TAMPERED ONE ARE DIFFERENT, and the FIELD
    # SHAPE tells them apart: it is what the sender actually built, while `v`
    # is only what they claim.
    #
    # Shape we do not recognise -> a genuinely different protocol version, so
    # answer with a typed protocol_version_mismatch naming both sides. That is
    # what tells the operator of an old connector what to do, and answering it
    # with a signature or field error tells them nothing.
    #
    # Shape we DO recognise but a version that contradicts it -> the version
    # was altered after signing. Fall through: the signature covers the
    # version, so verification fails and it is reported as tampering rather
    # than as benign negotiation.
    if (
        data["v"] not in (HELLO_VERSION_2, HELLO_VERSION_3)
        and set(data) not in (HELLO_FIELDS_V2, HELLO_FIELDS_V3)
    ):
        raise _ProtocolVersionMismatch(data["v"])
    try:
        if is_v2 or is_v3:
            core = hello_core(
                org=org,
                signer=data["signer"],
                machine=data["machine"],
                caps=data["caps"],
                ts=data["ts"],
                version=data["v"],
                membership_proof=data["membership_proof"] if is_v3 else None,
            )
            verify_signature(
                data["signer"], data["sig"],
                (TUNNEL_HELLO_DOMAIN_V3 if is_v3 else TUNNEL_HELLO_DOMAIN_V2)
                + core,
            )
            try:
                verify_signature(
                    data["machine"],
                    data["machine_sig"],
                    SERVING_MACHINE_HELLO_DOMAIN + core,
                )
            except Exception as exc:
                raise HelloError(
                    "machine co-signature does not verify against the "
                    "claimed serving machine key"
                ) from exc
        else:
            # A v2/v3 SHAPE whose version does not match it: the version was
            # altered after signing. Verify against the claimed version so the
            # failure is reported as a signature failure, which is what it is.
            verify_signature(
                data["signer"], data["sig"],
                TUNNEL_HELLO_DOMAIN_V2 + hello_core(
                    org=org, signer=data["signer"], machine=data["machine"],
                    caps=data["caps"], ts=data["ts"], version=data["v"],
                ),
            )
            raise HelloError(
                f"hello v{data['v']} did not match its own field set"
            )
        cert = DelegationCert.from_json(data["cert"])
        if cert.child_pub != data["signer"]:
            raise HelloError("cert does not delegate to the hello signer")
        store.purge_expired_revocations(now=now)
        # Anchor selection (auto-55vwi, graph://da0dd9fb-e75): a v3 hello's
        # serve cert is PERSONA-signed — the chain anchors at the persona the
        # cert names, and the persona's standing comes from the membership
        # rider verified below. v1/v2 hellos keep the root anchor until the
        # migration cutoff (auto-tmers). Same scope and depth-1 law either way.
        if is_v3:
            anchor = cert.subject.id
            if not isinstance(anchor, str) or _PERSONA_PUB_RE.fullmatch(anchor) is None:
                raise HelloError(
                    "serve cert subject must be a canonical organization persona")
        else:
            anchor = binding.root_pub
        verified = verify_chain(
            cert,
            anchor,
            org=org,
            now=now,
            revocations=store.revocation_set(org),
            required_scope="tunnel:serve",
        )
        if tuple(verified.scope) != ("tunnel:serve",):
            raise HelloError("serve cert scope must be exactly tunnel:serve")
        if verified.depth != 1:
            raise HelloError(
                "serve cert must be issued directly by its anchor "
                "(persona for v3, org root before)")
        if (
            verified.subject_kind != "persona"
            or _PERSONA_PUB_RE.fullmatch(verified.subject_id) is None
        ):
            raise HelloError(
                "serve cert subject must be a canonical organization persona"
            )
    except (ChainVerifyError, MalformedError) as exc:
        raise HelloError(f"{type(exc).__name__}: {exc}") from exc
    if is_v2 or is_v3:
        # auto-e2ufw Option B (crypto ruling graph://a374b260-e4a): the
        # serving-domain machine_sig above is verified UNCONDITIONALLY. The
        # allow-set is the secondary registration binding —
        # hard-enforced once the org has registered any serving key, and a
        # bounded transitional ACCEPT (logged, counted) for a not-yet-
        # backfilled org, whose persona is already authenticated by the
        # root-issued tunnel:serve cert above.
        allowed = store.registered_serving_keys(org)
        if allowed:
            if data["machine"] not in allowed:
                # AUDIT THE REFUSAL, not only the permissive branch. A
                # HelloError is sent to the client and the socket closed; the
                # registry logged NOTHING, so the moment this gate started
                # refusing it was invisible here and read as an identity fault
                # in the rejected connector's own log. The permissive side
                # below has always been logged and counted; the side we
                # actually turn on had no record at all.
                #
                # Serving keys demonstrably drift: home served its org tunnels
                # under its durable roster key until 76d61b5b gave every org
                # connector its own, and all four serve-cert delegates rotated
                # again when the certs were re-minted persona-signed (both
                # 2026-09-10, measured from this registry's own log by
                # host-0906-222509). So an allow-set registered before a
                # derivation change hard-gates every connector it covers, and
                # this line is how that is noticed. Counts are included so
                # "wrong key" and "stale allow-set" are distinguishable at a
                # glance rather than by grepping for what is absent.
                _AUDIT_LOGGER.warning(
                    "serving-key REFUSED org=%s machine=%s "
                    "(%d key(s) registered for this org; the presented key is "
                    "not one of them — a rotated or re-derived serving key "
                    "needs re-registering, see auto-wku6r)",
                    org[:8], data["machine"][:16], len(allowed),
                )
                raise HelloError(
                    "serving machine key not registered for this org"
                )
        else:
            _AUDIT_LOGGER.warning(
                "serving-key transitional-accept org=%s machine=%s "
                "(no registered serving-key set yet; backfill pending)",
                org[:8], data["machine"][:16],
            )
    proven_seq = None
    if is_v3:
        # The rider proves the serve cert's subject persona under the
        # registry's OWN verified members_root (auto-3bhy3): the prover
        # supplies only the path; the root it must land on was adopted by
        # checkpoint induction, never taken from the prover.
        proof = data["membership_proof"]
        state = store.get_membership_state(org)
        if state is None:
            raise HelloError(
                "no membership state for this org — publish the root-signed "
                "seed checkpoint before a v3 hello")
        if proof["checkpoint_seq"] != state.seq:
            raise HelloError(
                f"membership proof is stale: proven at seq "
                f"{proof['checkpoint_seq']}, registry at seq {state.seq}")
        try:
            verify_inclusion(state.members_root, verified.subject_id,
                             proof["index"], proof["path"])
        except MembershipCommitmentError as exc:
            raise HelloError(f"membership proof does not verify: {exc}")
        proven_seq = state.seq
    return VerifiedTunnelHello(
        persona_pub=verified.subject_id,
        signer_pub=data["signer"],
        machine=data["machine"],
        caps=tuple(data["caps"]),
        version=data["v"],
        proven_seq=proven_seq,
    )


def link_ref(token: Optional[str]) -> str:
    """How a log line names a link. The token itself opens the link, so no
    line carries it or a part of it; whoever holds the link can compute the
    same twelve characters and find its lines."""
    if not token:
        return "-"
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).hexdigest()[:12]


async def _close_quietly(ws: WebSocket, code: int, reason: str = "") -> None:
    with contextlib.suppress(Exception):
        if reason:
            await ws.close(code=code, reason=reason)
        else:
            await ws.close(code=code)


#: Longer than a connector takes for its proof before it says hello
#: (relaykit/connector.py HANDSHAKE_TIMEOUT_S).
TUNNEL_HELLO_TIMEOUT_S = 60.0
#: How long the goodbye to a line may take.
CLOSE_TIMEOUT_S = 10.0
_closing: set = set()


async def _close_within(ws: WebSocket, code: int, reason: str = "") -> None:
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(_close_quietly(ws, code, reason), CLOSE_TIMEOUT_S)


# -- auto-0zdky: serving hostname ownership + live leases ------------------

#: The delegated serving zone every registered hostname must live under.
SERVE_BASE_DOMAIN = "serve.auto.network"
#: NamespaceReservation UUIDv5 namespace (design c880c5e6 §3.2).
RESERVATION_NAMESPACE = _uuid.UUID("6cf440db-c8b4-566c-99db-e7be17109bdc")
#: Live lease lifetime; one tunnel-wide ``host-renew-all`` keepalive at
#: roughly half-life keeps every lease alive (auto-ja0rf). The TTL is a
#: dead-man's switch for a wedged-but-connected tunnel only — teardown on
#: disconnect/release is immediate, never TTL-bound.
HOST_LEASE_TTL = 600
CAP_HOST_LEASE = "host-lease/1"
CAP_DNS01 = "dns-01/1"
#: What this registry supports; the hello ack advertises the
#: intersection with what the connector offered.
REGISTRY_CAPS = frozenset({
    CAP_HOST_LEASE, CAP_TLS_STREAM, CAP_DNS01, CAP_FLEET_DIRECTED_STREAM,
    CAP_SESSION_CONTROL, CAP_MEMBER_MESSAGE, CAP_SERVES_NO_LINKS,
    CAP_FLEET_GRANTS, CAP_STREAM_SOURCE,
})

#: serve:dns-01 op signature domain (auto-bhs3c).
DNS01_DOMAIN = b"autonomy.network.serve.dns01.v1\n"

# -- organization-owned delegated zones (custom domains) ---------------------
#: The registry's own name servers: a delegated zone must name them.
ZONE_NS_NAMES = frozenset({"ns1.auto.network", "ns2.auto.network"})
#: Per-org name-server shape for the ns-token binding: the delegation's NS
#: names carry the organization id as their first label, under one of the
#: token hosts (<org-uuid>.ns1.auto.network / .ns2.auto.network; the older
#: single-name .ns.auto.network form is still accepted). One set of records
#: at the parent both delegates the zone and binds it to the org — no
#: separate TXT — and it works the same at a registrar for a bare domain.
ZONE_NS_TOKEN_SUFFIX = ".ns.auto.network"
ZONE_NS_TOKEN_HOSTS = ("ns1.auto.network", "ns2.auto.network", "ns.auto.network")


def zone_token_names(org: str) -> tuple[str, str]:
    """The two name servers an organization delegates a token-bound zone to."""
    return (f"{org}.ns1.auto.network", f"{org}.ns2.auto.network")


def _token_org(name: str) -> str | None:
    """The org id a token name-server name carries, or None."""
    name = name.rstrip(".").lower()
    for host in ZONE_NS_TOKEN_HOSTS:
        if name.endswith("." + host):
            head = name[: -len(host) - 1]
            if head and "." not in head:
                return head
    return None
#: Parent-zone TXT binding: _autonomy.<parent> holds autonomy-org=<org-uuid>.
ZONE_BINDING_LABEL = "_autonomy"
ZONE_BINDING_KINDS = frozenset({"parent-txt", "ns-token"})
_ZONE_OP_ARGS = {
    "serve.zone.claim": frozenset({"zone", "binding_kind"}),
    "serve.zone.release": frozenset({"zone"}),
}
#: A removal in the organization's own name carries both of these too.
_BY_ROOT = frozenset({"ts", "root_sig"})
ZONE_RELEASE_DOMAIN = b"autonomy.network.serve.zone.release.v1\n"
_NAME_OPS = ("serve.name.check", "serve.name.claim", "serve.name.give-back")
_ZONE_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")


class ZoneValidationError(Exception):
    """A zone claim that fails closed."""


class ZoneUnknown(ZoneValidationError):
    """Its records couldn't be read just now, so they prove nothing either way."""


class _NotCertain(Exception):
    """An active zone would be lost on answers that weren't made certain."""


def validate_org_zone(zone: str, *, allow_managed: bool = False) -> str:
    """Normalize and bound an org zone name: lowercase FQDN without a
    trailing dot, at least three labels, never the base zone, never under
    auto.network at all (those are ours)."""
    if not isinstance(zone, str):
        raise ZoneValidationError("zone must be a string")
    zone = zone.strip().rstrip(".").lower()
    if allow_managed:
        from .domains import is_managed_domain
        if is_managed_domain(zone):
            return zone
    if not zone or len(zone) > 253:
        raise ZoneValidationError("zone is not a valid FQDN")
    labels = zone.split(".")
    if len(labels) < 3:
        raise ZoneValidationError("a delegated zone needs at least three labels")
    if any(_ZONE_LABEL_RE.match(label) is None for label in labels):
        raise ZoneValidationError("zone carries a malformed label")
    from .domains import is_platform_name
    if is_platform_name(zone):
        raise ZoneValidationError("zone must be outside the network's own domains")
    return zone


def verify_zone_binding(zone: str, org: str, binding_kind: str, *,
                        lookup=None) -> str:
    """Prove the PARENT zone delegates ``zone`` to us and binds it to ``org``.

    Returns the binding value observed. ``lookup(kind, name)`` is injectable
    for tests; the default reads real DNS through dns_lookup (delegation from
    the parent's own servers, TXT through public resolvers).
    """
    if binding_kind not in ZONE_BINDING_KINDS:
        raise ZoneValidationError("unknown binding kind")
    if lookup is None:
        from tools.network.registry import dns_lookup as _dl

        def lookup(kind: str, name: str) -> list:
            if kind == "delegation":
                return _dl.delegation_ns(name)
            return _dl.query(name, "TXT")
    try:
        delegated = {str(n).rstrip(".").lower() for n in lookup("delegation", zone)}
    except Exception as exc:
        raise ZoneUnknown(f"delegation lookup failed: {exc}") from exc
    if binding_kind == "ns-token":
        # Every name server in the delegation must carry THIS org's id: a
        # foreign server in the set would mean the zone is not ours alone.
        if not delegated:
            raise ZoneValidationError(f"parent does not delegate {zone}")
        carried = {_token_org(n) for n in delegated}
        if carried != {org}:
            expected = ", ".join(zone_token_names(org))
            raise ZoneValidationError(
                f"parent does not delegate {zone} to {expected}")
        return ",".join(sorted(delegated))
    if not ZONE_NS_NAMES <= delegated:
        raise ZoneValidationError(
            f"parent does not delegate {zone} to {', '.join(sorted(ZONE_NS_NAMES))}")
    parent = zone.split(".", 1)[1]
    binding_name = f"{ZONE_BINDING_LABEL}.{parent}"
    try:
        strings = [str(s) for s in lookup("txt", binding_name)]
    except Exception as exc:
        raise ZoneUnknown(f"binding lookup failed: {exc}") from exc
    wanted = f"autonomy-org={org}"
    if not any(s.strip().strip('"') == wanted for s in strings):
        raise ZoneValidationError(
            f"no TXT at {binding_name} with {wanted}")
    return wanted


def _may_remove(tunnel: "Tunnel", row: dict, store: RegistryStore) -> bool:
    """The member who added a domain removes it again. Where nobody is written
    down, anybody may as long as no page stands under it. In a person's own
    area there is nobody else."""
    from .names import is_person

    if is_person(tunnel.org):
        return True
    if row["added_by"] is None:
        return store.pages_under(row["zone"]) == 0
    return row["added_by"] == tunnel.persona_pub


def _root_removes(tunnel: "Tunnel", args: dict, zone: str, store: RegistryStore, now: int) -> bool:
    """The organization's own key says so, whichever member brings it."""
    binding = store.get_org(tunnel.org)
    if binding is None or type(args["ts"]) is not int or abs(now - args["ts"]) > MAX_CLOCK_SKEW \
            or not isinstance(args["root_sig"], str):
        return False
    try:
        verify_signature(binding.root_pub, args["root_sig"], ZONE_RELEASE_DOMAIN + canonical_json(
            {"org": tunnel.org, "zone": zone, "ts": args["ts"]}))
    except Exception:  # noqa: BLE001 -- not signed by it, in whatever way
        return False
    return True


def _ctrl_zone_op(tunnel: "Tunnel", op: str, args: dict,
                  store: RegistryStore, now: int, *, lookup=None,
                  host_routes: "HostRoutes | None" = None, certain: bool = True) -> dict:
    """serve.zone.claim / serve.zone.release on the authenticated org tunnel.
    Identity is the tunnel's org; the body never names one. An active zone is
    lost only on *certain* answers (dns_lookup); _NotCertain asks for them."""
    if CAP_HOST_LEASE not in tunnel.caps:
        raise _CtrlError("not-authorized")
    by_root = isinstance(args, dict) and op == "serve.zone.release" and _BY_ROOT <= set(args)
    if not isinstance(args, dict) or set(args) - (_BY_ROOT if by_root else set()) != _ZONE_OP_ARGS[op]:
        raise _CtrlError("bad-request")
    try:
        zone = validate_org_zone(args["zone"], allow_managed=True)
    except ZoneValidationError as exc:
        raise _CtrlError(f"zone-invalid: {exc}") from exc
    from .domains import is_managed_domain
    if is_managed_domain(zone) and op == "serve.zone.claim":
        # Import a preassigned domain only. DNS delegation can never mint an
        # allocation in the platform's namespace.
        if args.get("binding_kind") != "registry":
            raise _CtrlError("not-authorized")
        row = store.get_serve_zone(zone)
        if (row is None or row["org_uuid"] != tunnel.org
                or row["binding_kind"] != "registry" or row["state"] != "active"):
            raise _CtrlError("not-authorized")
        return {"zone": zone, "state": "active", "verified_at": row["verified_at"]}
    if op == "serve.zone.release":
        row = store.get_serve_zone(zone)
        if row is None or row["org_uuid"] != tunnel.org:
            raise _CtrlError("zone-not-owned")
        if not (_root_removes(tunnel, args, zone, store, now) if by_root
                else _may_remove(tunnel, row, store)):
            raise _CtrlError("not-authorized")
        store.set_serve_zone_state(zone, "revoked", now=now)
        return {"zone": zone, "state": "revoked"}
    binding_kind = args["binding_kind"]
    row = store.get_serve_zone(zone)
    mine = row is not None and row["org_uuid"] == tunnel.org
    try:
        value = verify_zone_binding(zone, tunnel.org, binding_kind, lookup=lookup)
    except ZoneValidationError as exc:
        # Nothing is kept for a claim without proof. An organization's own
        # active zone waits again once its records are really gone, and stays
        # when they only couldn't be read.
        if isinstance(exc, ZoneUnknown):
            raise _CtrlError(f"zone-unknown: {exc}") from exc
        if mine and row["state"] == "active" and row["binding_kind"] == binding_kind:
            if not certain:
                raise _NotCertain from exc
            store.set_serve_zone_state(zone, "pending", now=now)
        raise _CtrlError(f"zone-unverified: {exc}") from exc
    # The proof decides. Another organization keeps the zone only while its
    # own records still stand, or while nobody can tell.
    if row is not None and not mine and row["state"] == "active":
        try:
            verify_zone_binding(zone, row["org_uuid"], row["binding_kind"], lookup=lookup)
        except ZoneUnknown as exc:
            raise _CtrlError("zone-owned-elsewhere") from exc
        except ZoneValidationError as exc:
            if not certain:
                raise _NotCertain from exc
        else:
            raise _CtrlError("zone-owned-elsewhere")
    try:
        row, ended = store.prove_serve_zone(
            zone, org=tunnel.org, instead_of=None if row is None else row["org_uuid"],
            binding_kind=binding_kind, binding_value=value, now=now,
            added_by=tunnel.persona_pub)
    except ValueError as exc:
        raise _CtrlError("zone-owned-elsewhere") from exc
    for reservation in ended if host_routes is not None else ():
        host_routes.forget(reservation)
    return {"zone": zone, "state": row["state"], "verified_at": row["verified_at"]}


#: Zone claims ask servers that other people run, which may answer slowly or
#: never. They are asked beside the relay's own loop, by these few threads.
_ZONE_LOOKUPS = ThreadPoolExecutor(max_workers=8, thread_name_prefix="zone-lookup")
ZONE_ASKS_AT_ONCE = 2
ZONE_ASKS_PER_SECOND, ZONE_ASKS_BURST = 0.2, 20


def _zone_questions(tunnel: "Tunnel", op: object, args: object,
                    store: RegistryStore) -> list:
    """The records a zone claim has to be held against: none for a request
    that is refused, or answered, without them."""
    from .domains import is_managed_domain

    if op != "serve.zone.claim" or CAP_HOST_LEASE not in tunnel.caps \
            or not isinstance(args, dict) or set(args) != _ZONE_OP_ARGS[op] \
            or args["binding_kind"] not in ZONE_BINDING_KINDS:
        return []
    try:
        zone = validate_org_zone(args["zone"], allow_managed=True)
    except ZoneValidationError:
        return []
    if is_managed_domain(zone):
        return []
    row = store.get_serve_zone(zone)
    asked = [("delegation", zone)]
    if "parent-txt" in (args["binding_kind"], row and row["binding_kind"]):
        asked.append(("txt", f"{ZONE_BINDING_LABEL}.{zone.split('.', 1)[1]}"))
    return asked


async def _look_up(questions: list, *, certain: bool, until: float):
    """Ask them all, and return the ``lookup`` that hands out the answers."""
    from tools.network.registry import dns_lookup

    loop = asyncio.get_running_loop()
    answers = dict(zip(questions, await asyncio.gather(
        *(loop.run_in_executor(_ZONE_LOOKUPS, functools.partial(
            dns_lookup.look, *question, certain=certain, until=until))
          for question in questions),
        return_exceptions=True)))

    def lookup(kind: str, name: str) -> list:
        answer = answers.get((kind, name), LookupError("not asked"))
        if isinstance(answer, BaseException):
            raise answer
        return answer

    return lookup


async def _zone_claim(tunnel: "Tunnel", args: dict, store: RegistryStore, now: int,
                      questions: list, host_routes: "HostRoutes | None") -> dict:
    """A claim, looked up once, and once more with certainty before an active
    zone is lost on it. One limit holds for both."""
    from time import monotonic

    from .dns_lookup import LOOK_SECONDS

    until = monotonic() + LOOK_SECONDS
    for certain in (False, True):
        lookup = await _look_up(questions, certain=certain, until=until)
        try:
            return _ctrl_zone_op(tunnel, "serve.zone.claim", args, store, now,
                                 lookup=lookup, host_routes=host_routes, certain=certain)
        except _NotCertain:
            continue
    raise _CtrlError("zone-unknown")


def zone_reservation_id(zone: str, app_label: str) -> str:
    """The reservation id for a service directly under an org zone; the
    dashboard mints the identical value."""
    return str(_uuid.uuid5(RESERVATION_NAMESPACE, f"zone:{zone}\0{app_label}"))


def validate_zone_host_registration(
    host: str, reservation: str, org: str, active_zones: dict
) -> tuple[str, str] | None:
    """If ``host`` is directly under an ACTIVE org zone, validate it and
    return ``(app_label, zone)``; return None when it is not under any org
    zone (the base-zone rules apply then). Raises on a bad claim."""
    if not isinstance(host, str) or not isinstance(reservation, str):
        raise HostValidationError("host and reservation must be strings")
    zone = None
    for candidate in active_zones:
        if host.endswith("." + candidate) and (zone is None or len(candidate) > len(zone)):
            zone = candidate
    if zone is None:
        return None
    if active_zones[zone] != org:
        raise HostValidationError("zone is owned by another organization")
    app_label = host[: -len(zone) - 1]
    if "." in app_label or _APP_LABEL_RE.match(app_label) is None \
            or app_label in _RESERVED_APP_LABELS:
        raise HostValidationError("app label is reserved or malformed")
    if reservation != zone_reservation_id(zone, app_label):
        raise HostValidationError(
            "reservation id does not derive from zone and app label")
    return app_label, zone

# Not an RFC 5891 tagged label (`xn--`): Punycode would render as another
# script's name past every ASCII look-alike check (auto-3q4qn F6).
_APP_LABEL_RE = re.compile(r"^(?![a-z0-9]{2}--)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_RESERVED_APP_LABELS = frozenset(
    {"_autonomy", "www", "api", "relay", "registry", "auto", "serve"}
)
_PERSONA_LABEL_RE = re.compile(
    r"^(?![a-z0-9]{2}--)[a-z0-9](?:[a-z0-9-]{0,40}[a-z0-9])?-[0-9a-f]{20}\Z"
)


class HostValidationError(Exception):
    """A hostname registration that fails closed as label-invalid."""


def persona_label_suffix(persona_pub: str) -> str:
    """The cryptographic binding between a serving label and its persona:
    the first 20 lowercase hex characters of SHA-256(persona key bytes)."""
    return hashlib.sha256(bytes.fromhex(persona_pub)).hexdigest()[:20]


def validate_host_registration(
    host: str, reservation: str, persona_pub: str
) -> tuple[str, str]:
    """Validate a host-register request against the authenticated persona.

    Returns ``(app_label, persona_label)``. The reservation UUID must be
    the deterministic UUIDv5 over ``<persona_pub>\\0<app_label>`` — a
    mismatched id can never claim a host, and the label suffix must be
    the persona's own key digest, so a host under another persona's
    label fails closed here regardless of ownership state.
    """
    if not isinstance(host, str) or not isinstance(reservation, str):
        raise HostValidationError("host and reservation must be strings")
    if len(host) > 253 or host != host.strip("."):
        raise HostValidationError("host is not a valid FQDN")
    suffix = "." + SERVE_BASE_DOMAIN
    if not host.endswith(suffix):
        raise HostValidationError(f"host must end with {suffix}")
    labels = host[: -len(suffix)].split(".")
    if len(labels) != 2:
        raise HostValidationError(
            "host must be <app>.<persona-label>" + suffix
        )
    app_label, persona_label = labels
    if (
        _APP_LABEL_RE.match(app_label) is None
        or app_label in _RESERVED_APP_LABELS
    ):
        raise HostValidationError("app label is reserved or malformed")
    if _PERSONA_LABEL_RE.match(persona_label) is None:
        raise HostValidationError("persona label is malformed")
    if not persona_label.endswith("-" + persona_label_suffix(persona_pub)):
        raise HostValidationError(
            "persona label does not bind to the authenticated persona"
        )
    expected = str(
        _uuid.uuid5(RESERVATION_NAMESPACE, f"{persona_pub}\0{app_label}")
    )
    if reservation != expected:
        raise HostValidationError(
            "reservation id does not derive from persona and app label"
        )
    return app_label, persona_label


class _HostLease(NamedTuple):
    tunnel: "Tunnel"
    generation: int
    expires_at: int
    host: str


class HostRoutes:
    """Live hostname → tunnel routing state.

    Durable *ownership* (persona-bound reservation rows, monotonic
    generation counters) lives in the store; the *lease* binding a
    reservation to one authenticated connection is memory-only and dies
    with the connection — reconnects re-register under a fresh
    generation, so stale routes can never survive a tunnel loss.
    """

    def __init__(self, store: RegistryStore, now_fn, metrics=None):
        self._store = store
        self._now_fn = now_fn
        self._metrics = metrics
        self._leases: Dict[str, _HostLease] = {}
        self._by_host: Dict[str, str] = {}

    def active_count(self, now: int) -> int:
        return sum(lease.expires_at >= now for lease in self._leases.values())

    def _live(self, reservation: str) -> Optional[_HostLease]:
        lease = self._leases.get(reservation)
        if lease is None:
            return None
        if lease.expires_at < int(self._now_fn()):
            if self._metrics is not None:
                self._metrics.lease_event(
                    getattr(lease.tunnel, "org", "other"), "expire")
            self._drop(reservation)
            return None
        return lease

    def _drop(self, reservation: str) -> None:
        lease = self._leases.pop(reservation, None)
        if lease is not None and self._by_host.get(lease.host) == reservation:
            del self._by_host[lease.host]
        if lease is not None:
            # Route removal resets any live raw streams on this
            # reservation (seam §4.3 code 5) in the same act — never left
            # to the lease TTL or endpoint teardown.
            lease.tunnel.reset_raw_streams(reservation, RESET_ROUTE_RELEASED)

    #: Is this organization not to be reached from outside now (switches.py)?
    closed_to_outside = staticmethod(lambda org: False)

    def forget(self, reservation: str) -> None:
        """End the lease of a host that is nobody's any more."""
        self._drop(reservation)

    def route(self, host: str) -> Optional["Tunnel"]:
        """Resolve a serving hostname to its leased live tunnel, or None.
        Every miss (unknown, unleased, expired) is indistinguishable."""
        reservation = self._by_host.get(host)
        if reservation is None:
            return None
        lease = self._live(reservation)
        return lease.tunnel if lease is not None else None

    def reservation_for(self, host: str) -> str:
        """The reservation id behind a live-routed host ("" when unrouted)."""
        reservation = self._by_host.get(host)
        if reservation is None or self._live(reservation) is None:
            return ""
        return reservation

    def register(self, tunnel: "Tunnel", reservation: str, host: str,
                 machine: "str | None" = None) -> dict:
        """host-register: the authenticated desired-state advertisement.

        ``machine`` (auto-nh1po) is the publisher's DECLARED serving
        machine for this host. It must be the machine this very tunnel
        authenticated in its hello — a connector cannot declare a machine
        it is not — and once recorded on the ownership row, a register from
        any other machine of the same persona is refused until an explicit
        host-release clears it. A serve link points at a live port on ONE
        machine; the relay must never let a sibling connector that does not
        run the service take the lease (two connectors split viewers on
        2026-09-10, graph://96a4aa40-1c9)."""
        try:
            zoned = validate_zone_host_registration(
                host, reservation, tunnel.org, self._store.active_serve_zones()
            )
            if zoned is not None:
                app_label, persona_label = zoned[0], None
            else:
                app_label, persona_label = validate_host_registration(
                    host, reservation, tunnel.persona_pub
                )
        except HostValidationError as exc:
            raise _CtrlError("label-invalid") from exc
        if machine is not None and machine != tunnel.machine:
            # The declaration names a machine that is not the one this
            # tunnel proved: a wrong-machine connector reading the
            # replicated publication — or a lie. Either way, not this host.
            raise _CtrlError("host-owned-elsewhere")
        owner = self._store.get_host_ownership(reservation)
        if owner is not None and owner.persona_pub != tunnel.persona_pub:
            raise _CtrlError("host-owned-elsewhere")
        if (
            owner is not None
            and owner.machine is not None
            and owner.machine != tunnel.machine
        ):
            # Same persona, different machine: the host is pinned to the
            # machine that declared it. Sticky regardless of lease liveness
            # (a lapsed lease on the declared machine is not an invitation)
            # — only host-release moves it.
            raise _CtrlError("host-owned-elsewhere")
        if owner is not None and owner.host != host:
            # One immutable serving label per persona: a different slug
            # (or app spelling) for an existing reservation fails closed.
            raise _CtrlError("label-invalid")
        other = self._store.get_host_ownership_by_host(host)
        if other is not None and other.reservation_id != reservation:
            raise _CtrlError("host-owned-elsewhere")
        # One immutable serving label per persona: the first registration
        # binds it; a different slug for the same persona fails closed, and
        # a label already bound to a different persona key is refused
        # rather than silently renamed (design §3.2).
        if persona_label is not None:  # base zone: immutable persona label
            bound = self._store.get_persona_label(tunnel.persona_pub)
            if bound is None:
                if not self._store.bind_persona_label(
                    tunnel.persona_pub, persona_label,
                    now=int(self._now_fn()),
                ):
                    raise _CtrlError("host-owned-elsewhere")
            elif bound != persona_label:
                raise _CtrlError("label-invalid")
        current = self._live(reservation)
        if current is not None and current.tunnel is not tunnel:
            raise _CtrlError("lease-held")
        generation = self._store.upsert_host_ownership(
            reservation_id=reservation,
            org=tunnel.org,
            persona_pub=tunnel.persona_pub,
            host=host,
            now=int(self._now_fn()),
            machine=machine,
        )
        expires_at = int(self._now_fn()) + HOST_LEASE_TTL
        self._leases[reservation] = _HostLease(
            tunnel, generation, expires_at, host
        )
        self._by_host[host] = reservation
        if self._metrics is not None:
            self._metrics.lease_event(tunnel.org, "register")
        return {"lease": {"generation": generation, "expires_at": expires_at}}

    def renew(self, tunnel: "Tunnel", reservation: str, generation) -> dict:
        lease = self._live(reservation)
        if (
            lease is None
            or lease.tunnel is not tunnel
            or type(generation) is not int
            or generation != lease.generation
        ):
            raise _CtrlError("stale-generation")
        expires_at = int(self._now_fn()) + HOST_LEASE_TTL
        self._leases[reservation] = lease._replace(expires_at=expires_at)
        if self._metrics is not None:
            self._metrics.lease_event(tunnel.org, "renew")
        return {"lease": {"generation": lease.generation,
                          "expires_at": expires_at}}

    def renew_all(self, tunnel: "Tunnel") -> dict:
        """host-renew-all: one tunnel-wide keepalive extending every live
        lease this exact connection holds (auto-ja0rf). Liveness is a
        property of the connection, so renewal carries no reservation or
        generation — the authenticated tunnel identity selects exactly
        the leases that ``drop_connection`` would tear down."""
        expires_at = int(self._now_fn()) + HOST_LEASE_TTL
        renewed = 0
        for reservation in [
            r for r, lease in self._leases.items() if lease.tunnel is tunnel
        ]:
            lease = self._live(reservation)
            if lease is None or lease.tunnel is not tunnel:
                continue
            self._leases[reservation] = lease._replace(expires_at=expires_at)
            renewed += 1
        if self._metrics is not None and renewed:
            self._metrics.lease_event(tunnel.org, "renew_all")
        return {"renewed": renewed, "expires_at": expires_at}

    def release(self, tunnel: "Tunnel", reservation: str) -> dict:
        owner = self._store.get_host_ownership(reservation)
        if owner is None or owner.persona_pub != tunnel.persona_pub:
            raise _CtrlError("not-authorized")
        lease = self._live(reservation)
        if lease is not None and lease.tunnel is not tunnel:
            raise _CtrlError("lease-held")
        if self._metrics is not None:
            self._metrics.lease_event(tunnel.org, "release")
        self._drop(reservation)
        # An explicit release is the one act that un-pins the host from its
        # declared machine (auto-nh1po): the persona may now declare it from
        # another machine (the service moved). A dead lease never does this.
        self._store.clear_host_ownership_machine(reservation)
        return {}

    def drop_connection(self, tunnel: "Tunnel") -> None:
        """Immediate fail-closed teardown of every lease this exact
        connection holds — called on disconnect and 4409 replacement."""
        for reservation in [
            r for r, lease in self._leases.items() if lease.tunnel is tunnel
        ]:
            self._drop(reservation)


# -- §D19 tunnel control frames --------------------------------------------

import json as _json  # noqa: E402  (local to the control-frame handling)
import re as _re  # noqa: E402

_CORRELATION_RE = _re.compile(r"^[0-9a-f]{32}\Z")
_UUID_RE = _re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
    r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)
#: The meta fields a NON-org:join tunnel create-link accepts. org:join now
#: rides this path too (auto-qol1v) but carries invite_ref / expires_at as
#: top-level args and restricts meta to {label} — see _ctrl_create_link.
_CTRL_LINK_META_FIELDS = frozenset({"ttl", "label", "require_auth"})
#: An org:follow link's envelope names the followed org's slug, so a follower
#: names its mirror the way the join path does (graph://5f2f5a49-00d §10.1,
#: §10.4; auto-iyxik). Its uuid is the grant's target_uuid already.
_CTRL_FOLLOW_META_FIELDS = frozenset({"label", "org"})
_ORG_SLUG_RE = _re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
#: Names no organization can carry, refused (case-insensitively) so a
#: published envelope never names one: the operator's local stores and the
#: stringified-absence names (the orgs/None.db incident). The registry ships
#: without tools.graph, so this is a copy; test_tunnel_control pins it to
#: tools.data_paths.LOCAL_STORE_KEYS and tools.graph.db._STRINGIFIED_ABSENCE.
_RESERVED_ORG_SLUGS = frozenset({"personal", "machine", "none", "null", "nil", "undefined"})


def _parse_persona_map(value, what: str) -> "dict[str, int] | None":
    """{64-hex persona: non-negative int} or None; _CtrlError otherwise."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise _CtrlError(f"{what} must be a JSON object")
    if len(value) > PERSONA_MAP_MAX:
        raise _CtrlError(f"{what} exceeds {PERSONA_MAP_MAX} personas")
    out: dict[str, int] = {}
    for persona, stamp in value.items():
        if not isinstance(persona, str) or not _MACHINE_HEX_RE.match(persona):
            raise _CtrlError(f"{what} keys must be 64 lowercase hex persona keys")
        if type(stamp) is not int or stamp < 0:
            raise _CtrlError(f"{what} values must be non-negative integers")
        out[persona] = stamp
    return out


def _covers(tunnel: "Tunnel", requires: dict) -> bool:
    frontiers = getattr(tunnel, "frontiers", None) or {}
    return all(int(frontiers.get(persona, -1)) >= int(stamp) for persona, stamp in requires.items())


def _ctrl_sync_frontier(tunnel: "Tunnel", args: dict) -> dict:
    """A member's per-persona frontier advert (auto-xs9hz). Replaces the
    tunnel's map whole. An oversized map is a protocol violation and closes
    the tunnel with 4406, like any malformed frame."""
    if not isinstance(args, dict) or set(args) != {"org_uuid", "frontiers"}:
        raise _CtrlError("sync-frontier takes exactly org_uuid and frontiers")
    if args["org_uuid"] != tunnel.org:
        raise _CtrlError("sync-frontier org_uuid is not this tunnel's organization")
    frontiers = args["frontiers"]
    if isinstance(frontiers, dict) and len(frontiers) > PERSONA_MAP_MAX:
        raise FrameError(f"sync-frontier advert exceeds {PERSONA_MAP_MAX} personas")
    parsed = _parse_persona_map(frontiers, "frontiers")
    tunnel.frontiers = dict(parsed or {})
    return {"personas": len(tunnel.frontiers)}


class _CtrlError(Exception):
    """A control op that fails cleanly — replied as {ok: false}, tunnel
    stays up. (Distinct from a malformed FRAME payload, which drops it.)"""


def _tunnel_behind(tunnel: "Tunnel", store: RegistryStore) -> bool:
    """Whether *tunnel* has not yet proven its membership under the org's
    currently adopted checkpoint. v1/v2 tunnels (``proven_seq`` None) are
    exempt during the migration window (auto-tmers owns the cutoff)."""
    if tunnel.proven_seq is None:
        return False
    state = store.get_membership_state(tunnel.org)
    return state is not None and state.seq > tunnel.proven_seq


async def push_reprove_and_enforce(hub: "TunnelHub", store: RegistryStore,
                                   org: str, seq: int) -> None:
    """Called when the registry adopts checkpoint *seq* for *org*.

    Pushes a ``reprove-required`` control message down every live tunnel of
    the org that has not yet proven under the new set, then, after the
    silence budget, closes any that still have not. A current member answers
    the push in milliseconds and is re-stamped by ``_ctrl_reprove_membership``
    without interruption; a removed member cannot produce a valid proof, so
    it is closed at the deadline. Data transfer is never blocked or paused —
    the tunnel serves throughout the budget.
    """
    behind = [t for t in hub.tunnels_for(org) if _tunnel_behind(t, store)]
    if not behind:
        return
    frame = canonical_json({"op": "reprove-required", "args": {"seq": seq}})
    for tunnel in behind:
        with contextlib.suppress(Exception):
            await tunnel.send_frame(FRAME_CTRL, CTRL_CHANNEL_ID, frame)
    await asyncio.sleep(MEMBERSHIP_REPROVE_DEADLINE_S)
    for tunnel in behind:
        # Re-read at fire time: an honest tunnel has re-proven and is no
        # longer behind; only a tunnel still behind the adopted set is closed.
        if _tunnel_behind(tunnel, store):
            hub.unregister(tunnel)
            await _close_quietly(tunnel.ws, CLOSE_MEMBERSHIP_STALE)
            await tunnel.close_all_viewers(CLOSE_MEMBERSHIP_STALE)


def _ctrl_reprove_membership(tunnel: "Tunnel", args: dict,
                             store: RegistryStore, now: int) -> dict:
    """Re-stamp a live tunnel's membership proof at the current checkpoint
    (auto-3bhy3) — the no-reconnect freshness path. The proof must land the
    tunnel's OWN persona under the currently adopted members_root."""
    from tools.network.relaykit.hello import HelloError as _HE
    if not isinstance(args, dict):
        raise _CtrlError("args must be a JSON object")
    try:
        proof = validate_membership_proof(args)
    except _HE as exc:
        raise _CtrlError(str(exc))
    if tunnel.persona_pub is None:
        raise _CtrlError("this tunnel carries no persona to re-prove")
    state = store.get_membership_state(tunnel.org)
    if state is None:
        raise _CtrlError("no membership state for this org")
    if proof["checkpoint_seq"] != state.seq:
        raise _CtrlError(
            f"re-prove is stale: proof at seq {proof['checkpoint_seq']}, "
            f"registry at seq {state.seq}")
    try:
        verify_inclusion(state.members_root, tunnel.persona_pub,
                         proof["index"], proof["path"])
    except MembershipCommitmentError as exc:
        raise _CtrlError(f"membership proof does not verify: {exc}")
    tunnel.proven_seq = state.seq
    return {"seq": state.seq}


def _ctrl_create_link(tunnel: "Tunnel", args: dict, store: RegistryStore,
                      base_url: str, now: int) -> dict:
    if not isinstance(args, dict):
        raise _CtrlError("args must be a JSON object")
    target_uuid = args.get("target_uuid")
    if not isinstance(target_uuid, str) or not _UUID_RE.match(target_uuid):
        raise _CtrlError("target_uuid must be a UUID")
    target_type = args.get("target_type")
    if not isinstance(target_type, str) or not target_type:
        raise _CtrlError("target_type must be a non-empty string")
    # org:join rides the control channel now (auto-qol1v). The org:join branch
    # of the registry HTTP create_link is ported here VERBATIM so both
    # transports mint identical grants; invite_ref/expires_at are top-level and
    # valid ONLY for org:join.
    invite_ref = args.get("invite_ref")
    absolute_expires_at = args.get("expires_at")
    if target_type == "org:join":
        if (
            not isinstance(invite_ref, str)
            or _re.fullmatch(r"[0-9a-f]{64}", invite_ref) is None
        ):
            raise _CtrlError(
                "org:join invite_ref must be a 64-char lowercase hex event id"
            )
        if target_uuid != tunnel.org:
            raise _CtrlError("org:join target_uuid must equal the organization UUID")
        # expires_at is REQUIRED for org:join (host deploy-gate): an org:join
        # grant must never carry a None expiry. Resolution is fold-authoritative
        # (_serve_join), but the grant-level guard is closed here too.
        if (
            type(absolute_expires_at) is not int
            or absolute_expires_at < 0
            or absolute_expires_at > 9_007_199_254_740_991
        ):
            raise _CtrlError(
                "org:join requires expires_at as a non-negative safe unix-ms integer"
            )
    elif invite_ref is not None or absolute_expires_at is not None:
        raise _CtrlError(
            "invite_ref and expires_at are only valid for target_type org:join"
        )
    meta = args.get("meta", {})
    if not isinstance(meta, dict):
        raise _CtrlError("meta must be a JSON object")
    if target_type == "org:join":
        # An org:join grant's lifetime is the invitation's; meta admits only label.
        if not set(meta).issubset({"label"}):
            raise _CtrlError("org:join meta admits only label")
    elif target_type == "org:follow":
        # A follow link is the org's standing public surface: no ttl, no
        # viewer authn; it names the org slug for the follower's mirror.
        if not set(meta).issubset(_CTRL_FOLLOW_META_FIELDS):
            raise _CtrlError("org:follow meta admits only label and org")
        org_slug = meta.get("org")
        if org_slug is not None and (
            not isinstance(org_slug, str) or _ORG_SLUG_RE.fullmatch(org_slug) is None
        ):
            raise _CtrlError(
                "org:follow meta.org must be an org slug "
                "(1-64 of A-Z a-z 0-9 _ -, not starting with -)"
            )
        if org_slug is not None and org_slug.lower() in _RESERVED_ORG_SLUGS:
            raise _CtrlError(f"org:follow meta.org {org_slug!r} is a reserved name")
    elif not set(meta).issubset(_CTRL_LINK_META_FIELDS):
        raise _CtrlError("meta carries unsupported fields")
    if meta.get("require_auth"):
        raise _CtrlError("require_auth grants need viewer authn (Track E + ledger)")
    link_ttl = meta.get("ttl")
    if link_ttl is not None and (type(link_ttl) is not int or link_ttl <= 0):
        raise _CtrlError("meta.ttl must be a positive integer of seconds")
    if absolute_expires_at is not None and link_ttl is not None:
        raise _CtrlError("org:join expires_at and meta.ttl are mutually exclusive")
    # auto-nh1po: a link to a MACHINE-LOCAL target store is pinned to the
    # one machine that holds the content. The publisher declares it, and it
    # must be the machine THIS tunnel authenticated — the publish frame rides
    # the publisher's own connector, so any other value is a wrong-machine
    # connector or a lie, and the relay refuses rather than mis-route.
    serving_machine = args.get("serving_machine")
    if serving_machine is not None:
        if (
            not isinstance(serving_machine, str)
            or not _MACHINE_HEX_RE.match(serving_machine)
        ):
            raise _CtrlError("serving_machine must be 64 lowercase hex")
        if serving_machine != tunnel.machine:
            raise _CtrlError(
                "serving_machine is not the machine this tunnel authenticated"
            )
    requires = _parse_persona_map(args.get("requires"), "requires")
    # O-C (2026-09-20): the publisher's grant row and channel key row are
    # keyed by a 32-hex id it minted BEFORE this request, so R can name them.
    # Stored on the link and handed to the serving member at every viewer
    # open; a link without one is resolved by its token.
    grant_id = args.get("grant_id")
    if grant_id is not None and (
        not isinstance(grant_id, str) or _re.fullmatch(r"[0-9a-f]{32}", grant_id) is None
    ):
        raise _CtrlError("grant_id must be 32 lowercase hex")

    token = generate_token()
    store.create_link(
        LinkGrant(
            token=token,
            org_uuid=tunnel.org,
            target_uuid=target_uuid,
            target_type=target_type,
            invite_ref=invite_ref,
            meta=meta,
            created_at=now,
            expires_at=now + link_ttl if link_ttl is not None else None,
            expires_at_ms=absolute_expires_at,
            revoked_at=None,
            # D19: no persona ever crosses the tunnel — the grant is an act
            # of the org, attributed to the tunnel and nothing finer.
            signer_pub=None,
            subject_kind="org-tunnel",
            subject_id=None,
            serving_machine=serving_machine,
            requires=requires,
            grant_id=grant_id,
        )
    )
    _pin_fresh_link(tunnel, token, serving_machine, now, invitation=(
        (tunnel.persona_pub, absolute_expires_at / 1000)
        if target_type == "org:join" and absolute_expires_at is not None else None))
    result = {"token": token, "url": f"{base_url}/l/{token}"}
    if absolute_expires_at is not None:
        result["expires_at"] = absolute_expires_at
    return result


def _pin_fresh_link(tunnel: "Tunnel", token: str, serving_machine, now, *,
                    invitation=None) -> None:
    """Rank the publishing tunnel first for FRESH_LINK_PIN_S. Every
    create-link pins: from 2026-09-15 to its fix this lived only in a
    receipt-gated branch no production publisher used, so no
    dashboard-published link was ever pinned and a fresh link with
    requirements was refused 4431."""
    hub = getattr(tunnel, "hub", None)
    if hub is not None and serving_machine is None:
        hub.pin_fresh_link(token, tunnel.machine, float(now), invitation=invitation)


def _ctrl_revoke_link(tunnel: "Tunnel", args: dict, store: RegistryStore,
                      now: int) -> dict:
    if not isinstance(args, dict):
        raise _CtrlError("args must be a JSON object")
    token = args.get("token")
    if not isinstance(token, str) or not token:
        raise _CtrlError("token must be a non-empty string")
    link = store.get_link(token)
    if link is None:
        raise _CtrlError("unknown link")
    # The one org-ownership check the registry retains: a tunnel may only
    # revoke its own org's grants — no cross-org revoke, no enumeration.
    if link.org_uuid != tunnel.org:
        raise _CtrlError("link belongs to another org")
    revoked_at = store.revoke_link(token, now=now)
    return {"token": token, "revoked_at": revoked_at}


def _ctrl_issue_turn(tunnel: "Tunnel", args: dict, turn_issuer) -> dict:
    """Issue one opaque coupon to an already-authenticated org tunnel."""
    if args != {}:
        raise _CtrlError("issue-turn takes no arguments")
    if turn_issuer is None:
        raise _CtrlError("TURN credential issuance is unavailable")
    configuration = turn_issuer.issue(tunnel.org)
    return {
        "ice_servers": list(configuration.ice_servers),
        "expires_at": configuration.expires_at,
    }


_HOST_OP_ARGS = {
    "host-register": frozenset({"reservation", "host"}),
    "host-renew": frozenset({"reservation", "generation"}),
    "host-renew-all": frozenset(),
    "host-release": frozenset({"reservation"}),
}
#: Optional args per host op. ``machine`` on host-register is the declared
#: serving machine (auto-nh1po); a connector that predates it sends the
#: exact required set and registers undeclared.
_HOST_OP_OPTIONAL_ARGS = {
    "host-register": frozenset({"machine"}),
}
_MACHINE_HEX_RE = _re.compile(r"^[0-9a-f]{64}\Z")

# -- auto-bhs3c: serve.dns01.* ops -----------------------------------------

_DNS01_ORDER_RE = _re.compile(r"^[A-Za-z0-9._-]{1,64}\Z")
_DNS01_ARGS = {
    "serve.dns01.present": frozenset(
        {"order", "value", "ttl", "expiry", "ts", "cert", "sig"}),
    "serve.dns01.cleanup": frozenset(
        {"order", "value", "ts", "cert", "sig"}),
}
DNS01_TTL_FLOOR, DNS01_TTL_CEILING = 30, 300
#: expiry is an ABSOLUTE signed deadline: 60..900 s after the signed ts.
#: A replayed request can only re-assert its own deadline — never extend
#: it — so the 15-minute bound holds against the full skew window.
DNS01_DEADLINE_MIN, DNS01_DEADLINE_MAX = 60, 900


#: Security-audit sink (auto-dn6bo). The production service runs uvicorn at
#: log_level="warning", which leaves the root logger with no INFO-passing
#: handler — DNS-01 audit events logged through the module logger were
#: silently dropped in production (pitfall cac2fc7a). Audits must not
#: depend on the service's noise threshold, so this logger owns its own
#: stderr handler (journald picks it up) and never propagates: it emits at
#: default configuration no matter what the root is set to.
_AUDIT_LOGGER = logging.getLogger("autonomy.registry.audit")
_AUDIT_LOGGER.setLevel(logging.INFO)
_AUDIT_LOGGER.propagate = False
if not _AUDIT_LOGGER.handlers:
    _audit_handler = logging.StreamHandler()
    _audit_handler.setFormatter(
        logging.Formatter("%(asctime)s audit %(message)s")
    )
    _AUDIT_LOGGER.addHandler(_audit_handler)


#: Structured operational-events sink (auto-7df7o). Same reasoning as the
#: audit sink: operational lifecycle/control events must be visible in
#: production regardless of the service's WARNING threshold, so this owns its
#: own handler and never propagates. It carries ONLY non-secret fields — org,
#: public persona/machine ids, op names, results, counts — never a link
#: token, source address, payload, or credential.
_OPS_LOGGER = logging.getLogger("autonomy.registry.ops")
_OPS_LOGGER.setLevel(logging.INFO)
_OPS_LOGGER.propagate = False
if not _OPS_LOGGER.handlers:
    _ops_handler = logging.StreamHandler()
    _ops_handler.setFormatter(logging.Formatter("%(asctime)s ops %(message)s"))
    _OPS_LOGGER.addHandler(_ops_handler)


def _ops(event: str, **fields) -> None:
    """One structured operational line: ``event k=v k=v``. Callers pass only
    non-secret fields (the sink carries no token/address/payload)."""
    rendered = " ".join(f"{k}={v}" for k, v in fields.items() if v is not None)
    _OPS_LOGGER.info("%s %s", event, rendered)


def _dns01_audit(op: str, persona: str, args: dict, result: str,
                 label: str | None = None) -> None:
    """One audit line per op: hashed order/value, never raw values, never
    key material. The uniform wire error keeps detail server-side. The
    serving label the record was published under IS logged: it is public
    DNS, and a label mismatch (2026-09-07) was invisible without it."""
    def _h(field):
        raw = args.get(field)
        return hashlib.sha256(
            raw.encode() if isinstance(raw, str) else b"?").hexdigest()[:16]
    _AUDIT_LOGGER.info(
        "dns01 op=%s persona=%s label=%s order=%s value=%s ttl=%s expiry=%s "
        "result=%s",
        op, (persona or "")[:8], label or "-", _h("order"), _h("value"),
        args.get("ttl"), args.get("expiry"), result,
    )


def _dns01_verify(tunnel: "Tunnel", op: str, args: dict,
                  store: RegistryStore, now: int) -> None:
    """Everything short of the store write; raises on ANY defect. The
    caller collapses every failure to the uniform refusal."""
    if CAP_DNS01 not in tunnel.caps:
        raise _CtrlError("capability not negotiated")
    if not isinstance(args, dict) or set(args) - {"zone"} != _DNS01_ARGS[op]:
        raise _CtrlError("bad arg set")
    if "zone" in args and not isinstance(args["zone"], str):
        raise _CtrlError("bad zone")
    if not isinstance(args["order"], str) or \
            _DNS01_ORDER_RE.match(args["order"]) is None:
        raise _CtrlError("bad order")
    from tools.network.registry.dns_challenges import validate_value

    validate_value(args["value"])
    if type(args["ts"]) is not int or abs(now - args["ts"]) > MAX_CLOCK_SKEW:
        raise _CtrlError("ts outside skew")
    for field in ("ttl", "expiry"):
        if field in args and type(args[field]) is not int:
            raise _CtrlError("bad numeric field")
    if op == "serve.dns01.present":
        deadline_in = args["expiry"] - args["ts"]
        if not DNS01_DEADLINE_MIN <= deadline_in <= DNS01_DEADLINE_MAX:
            raise _CtrlError("expiry deadline outside 60..900s of ts")
    core_fields = {"op": op, "order": args["order"], "value": args["value"],
                   "ts": args["ts"]}
    if op == "serve.dns01.present":
        core_fields["ttl"] = args["ttl"]
        core_fields["expiry"] = args["expiry"]
    if "zone" in args:
        core_fields["zone"] = args["zone"]  # signed: the zone is part of the request
    binding = store.get_org(tunnel.org)
    if binding is None or binding.expires_at < now:
        raise _CtrlError("no live binding")
    cert = DelegationCert.from_json(args["cert"])
    store.purge_expired_revocations(now=now)
    # Same anchor rule as the hello (auto-55vwi): a v3-admitted tunnel's
    # dns01 cert is persona-signed and anchors at the tunnel's own verified
    # persona; earlier tunnels keep the root anchor until the cutoff.
    dns_anchor = (tunnel.persona_pub
                  if tunnel.version == HELLO_VERSION_3 and tunnel.persona_pub
                  else binding.root_pub)
    verified = verify_chain(
        cert, dns_anchor, org=tunnel.org, now=now,
        revocations=store.revocation_set(tunnel.org),
        required_scope="serve:dns-01",
    )
    if tuple(verified.scope) != ("serve:dns-01",):
        raise _CtrlError("scope must be exactly serve:dns-01")
    if verified.depth != 1:
        raise _CtrlError("dns01 cert must be issued directly by its anchor")
    if verified.subject_kind != "persona" \
            or verified.subject_id != tunnel.persona_pub:
        raise _CtrlError("dns01 cert subject must be the tunnel persona")
    verify_signature(
        cert.child_pub, args["sig"],
        DNS01_DOMAIN + canonical_json(core_fields),
    )


def _ctrl_dns01(tunnel: "Tunnel", op: str, args: dict,
                store: RegistryStore, now: int, metrics=None) -> dict:
    """serve.dns01.present / .cleanup — the record name is DERIVED from
    the tunnel persona's serving-label binding, never body-supplied.
    Every negative collapses to the uniform {"error": "refused"}."""
    label = None
    try:
        _dns01_verify(tunnel, op, args, store, now)
        if "zone" in args:
            # An org-owned zone: the challenge sits DIRECTLY at the zone
            # (one wildcard per zone), and only the owning org may write it.
            try:
                zone = validate_org_zone(args["zone"], allow_managed=True)
            except ZoneValidationError as exc:
                raise _CtrlError("zone-invalid") from exc
            if store.active_serve_zones().get(zone) != tunnel.org:
                raise _CtrlError("zone-not-owned")
            label = zone
            name = f"_acme-challenge.{zone}"
        else:
            label = store.get_persona_label(tunnel.persona_pub)
            if label is None:
                raise _CtrlError("no serving-label binding")
            name = f"_acme-challenge.{label}.{SERVE_BASE_DOMAIN}"
        if op == "serve.dns01.present":
            ttl = max(DNS01_TTL_FLOOR,
                      min(DNS01_TTL_CEILING, args["ttl"]))
            # The SIGNED absolute deadline, verbatim: a replay re-asserts
            # it; only a freshly signed request can move it.
            expires_at = args["expiry"]
            store.upsert_serve_challenge(
                name + ".", args["value"], expires_at=expires_at,
                now=now, ttl=ttl, order_ref=args["order"],
            )
            result = {"name": name, "expires_at": expires_at}
        else:
            store.delete_serve_challenge(
                name + ".", args["value"], order_ref=args["order"])
            result = {}
    except Exception as exc:
        _dns01_audit(op, tunnel.persona_pub or "", args
                     if isinstance(args, dict) else {},
                     f"refused:{type(exc).__name__}", label=label)
        if metrics is not None:
            metrics.dns01_op("refused")
        raise _CtrlError("refused") from exc
    _dns01_audit(op, tunnel.persona_pub or "", args, "ok", label=label)
    if metrics is not None:
        metrics.dns01_op("ok")
    return result


def _ctrl_host_op(tunnel: "Tunnel", op: str, args: dict,
                  host_routes: "HostRoutes | None") -> dict:
    """Dispatch one hostname-lease op. Identity is always the tunnel's —
    any identity-shaped field in the body is an exact-arg-set violation
    and fails closed before dispatch."""
    if host_routes is None:
        raise _CtrlError("not-authorized")
    if CAP_HOST_LEASE not in tunnel.caps:
        raise _CtrlError("not-authorized")
    required = _HOST_OP_ARGS[op]
    optional = _HOST_OP_OPTIONAL_ARGS.get(op, frozenset())
    if (
        not isinstance(args, dict)
        or not required <= set(args) <= (required | optional)
    ):
        raise _CtrlError("bad-request")
    if op == "host-register":
        machine = args.get("machine")
        if machine is not None and (
            not isinstance(machine, str) or not _MACHINE_HEX_RE.match(machine)
        ):
            raise _CtrlError("bad-request")
        return host_routes.register(
            tunnel, args["reservation"], args["host"], machine=machine
        )
    if op == "host-renew":
        return host_routes.renew(
            tunnel, args["reservation"], args["generation"]
        )
    if op == "host-renew-all":
        return host_routes.renew_all(tunnel)
    return host_routes.release(tunnel, args["reservation"])


def _adds_a_row(tunnel: "Tunnel", op: object, args: object, store: RegistryStore) -> bool:
    """Would this control op add a lasting row? Asked before the net refuses
    it on a full disk (disk.py). A connector registers every public name it
    holds again on each new connection, and may claim a known zone again:
    those are the organization's already, so they add nothing and go on."""
    if op == "create-link":
        return True
    if not isinstance(args, dict):
        return False        # refused as malformed further down
    if op == "host-register":
        owner = (store.get_host_ownership(args["reservation"])
                 if isinstance(args.get("reservation"), str) else None)
        return owner is None or owner.org != tunnel.org
    if op == "serve.zone.claim":
        row = store.get_serve_zone(args["zone"]) if isinstance(args.get("zone"), str) else None
        return row is None or row["org_uuid"] != tunnel.org
    if op == "serve.name.claim":
        from .names import BASE_DOMAIN, domain_of
        asked = domain_of(args.get("name"), args.get("under", BASE_DOMAIN))
        return all((domain, owner) != (asked, tunnel.org)
                   for domain, owner, _state in store.names_given())
    return False


def _may_ask(tunnel: "Tunnel", bucket: str, per_second: float, burst: int) -> bool:
    from time import monotonic

    from .abuse import ByteLimit, _TokenBucket

    limit, now = ByteLimit(per_second, burst), monotonic()
    if getattr(tunnel, bucket) is None:
        setattr(tunnel, bucket, _TokenBucket(limit, now))
    left = getattr(tunnel, bucket)
    left.refill(limit, now)
    if left.tokens < 1:
        return False
    left.tokens -= 1
    return True


def _asked(task: "asyncio.Task") -> None:
    """A connection that ended before its answer is nothing to report."""
    if not task.cancelled() and task.exception() is not None:
        logger.info("a zone claim's answer found no connection: %s", task.exception())


def _ctrl_name_op(tunnel: "Tunnel", op: str, args: dict,
                  store: RegistryStore, now: int,
                  host_routes: "HostRoutes | None" = None) -> dict:
    """serve.name.check / serve.name.claim: a person asks for a name of their
    own (names.py), *under* one of the endings we give names under; without
    that it's the first. serve.name.give-back: the name of a set-up that was never
    finished; without a ticket it's only asked. Whose a name is or becomes is
    the connection's own organization, which the request can't name. For people only: an organization has many
    members, and any of them could use up its one name."""
    from . import names
    from .endings import given_out

    if CAP_HOST_LEASE not in tunnel.caps or not names.is_person(tunnel.org):
        raise _CtrlError("not-authorized")
    if not isinstance(args, dict) or not {"name"} <= set(args) <= {"name", "ticket", "under"}:
        raise _CtrlError("bad-request")
    under = args.get("under", names.BASE_DOMAIN)
    if under not in names.NAME_DOMAINS:
        raise _CtrlError("bad-request")
    ticket = names.ticket_mark(args["ticket"]) if "ticket" in args else None
    if "ticket" in args and ticket is None:
        raise _CtrlError("bad-request")
    if not _may_ask(tunnel, "name_asks", names.ASKS_PER_SECOND, names.ASKS_BURST):
        raise _CtrlError("too-fast")
    name = args["name"]
    asked = names.domain_of(name, under) if isinstance(name, str) else ""
    if op == "serve.name.give-back":
        # Without a ticket it only says whether it could be.
        why, ended = store.give_name_back(
            asked, org=tunnel.org, ticket=ticket, claimed_after=now - names.GIVE_BACK_S, now=now)
        for reservation in ended if host_routes is not None else ():
            host_routes.forget(reservation)
        return {"name": name, "can": why is None, "why": why,
                "given_back": why is None and ticket is not None}
    kept, endings = {"ticket": ticket, "kept_since": now - names.KEPT_S}, given_out(store)
    given = store.names_given(asked=asked, **kept)
    mine = names.held(tunnel.org, given, under)
    label, _, ending = (mine or "").partition(".")
    if under not in endings and ending != under:
        raise _CtrlError("bad-request")     # as from a network that hasn't got it
    if op == "serve.name.check":
        why = names.refusal(name, tunnel.org, given, under)
    else:
        why = names.own_rule(name, under) if asked != mine else None
        if why is None:
            why = store.claim_name(
                asked, org=tunnel.org, now=now, **kept,
                refusal=lambda current: names.refusal(name, tunnel.org, current, under))
            mine = asked if why is None else mine
    label, _, ending = (mine or "").partition(".")
    return {"name": name, "free": why is None, "why": why, "mine": label or None,
            "mine_under": ending or None, "zone": asked if why is None else None,
            # Their own stays among them when it's switched off for others.
            "endings": [e for e in names.NAME_DOMAINS if e in endings or e == ending]}


async def _handle_ctrl_frame(tunnel: "Tunnel", payload: bytes,
                             store: RegistryStore, base_url: str,
                             now: int, turn_issuer=None,
                             host_routes: "HostRoutes | None" = None,
                             directed_streams=None, looking: bool = False) -> None:
    """Parse one control request and reply on the control channel. A
    malformed payload raises FrameError (drops the tunnel); a clean op
    failure replies {ok: false} and leaves the tunnel up."""
    try:
        msg = _json.loads(payload.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise FrameError(f"control payload is not JSON: {exc}") from exc
    if not isinstance(msg, dict):
        raise FrameError("control payload must be a JSON object")
    correlation = msg.get("id")
    if not isinstance(correlation, str) or not _CORRELATION_RE.match(correlation):
        raise FrameError("control id must be a 32-hex correlation id")
    op = msg.get("op")
    args = msg.get("args", {})
    # No freshness gate here: a checkpoint advance does not block a tunnel's
    # operations. Enforcement is push-then-deadline in push_reprove_and_enforce
    # — the tunnel keeps serving until it is either re-proven or closed.
    try:
        if _adds_a_row(tunnel, op, args, store) and store.refuses_new(tunnel.org):
            from .disk import NO_ROOM
            raise _CtrlError(NO_ROOM)
        if op == "create-link":
            result = _ctrl_create_link(tunnel, args, store, base_url, now)
        elif op == "revoke-link":
            result = _ctrl_revoke_link(tunnel, args, store, now)
        elif op == "re-prove-membership":
            result = _ctrl_reprove_membership(tunnel, args, store, now)
        elif op == "sync-frontier":
            result = _ctrl_sync_frontier(tunnel, args)
        elif op == "issue-turn":
            result = _ctrl_issue_turn(tunnel, args, turn_issuer)
        elif op in _HOST_OP_ARGS:
            result = _ctrl_host_op(tunnel, op, args, host_routes)
        elif op in _ZONE_OP_ARGS:
            questions = _zone_questions(tunnel, op, args, store)
            if questions and not looking:
                # The answer follows on its own; this organization's other
                # traffic and everybody else's go on meanwhile.
                if len(tunnel.zone_lookups) >= ZONE_ASKS_AT_ONCE or not _may_ask(
                        tunnel, "zone_asks", ZONE_ASKS_PER_SECOND, ZONE_ASKS_BURST):
                    raise _CtrlError("too-fast")

                async def answer_later() -> None:
                    await _handle_ctrl_frame(
                        tunnel, payload, store, base_url, now,
                        host_routes=host_routes, looking=True)

                asking = asyncio.create_task(answer_later())
                tunnel.zone_lookups.add(asking)
                asking.add_done_callback(tunnel.zone_lookups.discard)
                asking.add_done_callback(_asked)
                return
            result = (await _zone_claim(tunnel, args, store, now, questions, host_routes)
                      if questions else _ctrl_zone_op(tunnel, op, args, store, now))
        elif op in _NAME_OPS:
            result = _ctrl_name_op(tunnel, op, args, store, now, host_routes)
        elif op in _DNS01_ARGS:
            result = _ctrl_dns01(
                tunnel, op, args, store, now,
                metrics=getattr(host_routes, "_metrics", None),
            )
        elif op == "fleet-slots":
            # The org's live serving slots, for an authenticated member of
            # that org: what a directed pair can name. Routing facts only —
            # the same tuple the hello registered — never a durable fleet
            # key, never another org.
            if args != {}:
                raise _CtrlError("fleet-slots takes no arguments")
            hub_for_slots = getattr(directed_streams, "hub", None)
            if hub_for_slots is None:
                raise _CtrlError("directed streams are not enabled on this relay")
            result = {"slots": [
                {"persona_pub": t.persona_pub, "machine": t.machine,
                 "caps": list(t.caps), "version": t.version}
                for t in hub_for_slots.tunnels_for(tunnel.org)
                if t.persona_pub and t.machine
            ]}
        elif op == "fleet-pairs":
            # Custody readout for this org's directed pairs (auto-z49ee):
            # counts and retained bytes/slots, never payload or peers' keys.
            if args != {}:
                raise _CtrlError("fleet-pairs takes no arguments")
            if directed_streams is None:
                raise _CtrlError("directed streams are not enabled on this relay")
            result = directed_streams.snapshot(tunnel.org)
        elif op == "fleet-open":
            # fleet-directed-stream/1 (auto-fh2nv): pair this tunnel with
            # the exact destination slot it names. The broker answers with a
            # typed refusal or the pair identity; readiness follows on the
            # stream channel, never in this reply.
            if directed_streams is None:
                raise _CtrlError("directed streams are not enabled on this relay")
            if CAP_FLEET_DIRECTED_STREAM not in tunnel.caps:
                raise _CtrlError("fleet-directed-stream/1 was not negotiated")
            from .directed_stream import DirectedStreamError
            try:
                result = await directed_streams.open(tunnel, args)
            except DirectedStreamError as exc:
                raise _CtrlError(str(exc)) from exc
        elif op == "session-open":
            # session-control/1 (graph://7eb29bc8-31a §9.1): the same broker
            # and credit contract as fleet-open, under its own capability,
            # FRAME_OPEN kind and caps. The relay forwards ciphertext; the
            # session:control handshake inside the pair decides who.
            if directed_streams is None:
                raise _CtrlError("directed streams are not enabled on this relay")
            if CAP_SESSION_CONTROL not in tunnel.caps:
                raise _CtrlError("session-control/1 was not negotiated")
            from .directed_stream import DirectedStreamError
            try:
                result = await directed_streams.open(
                    tunnel, args, capability=CAP_SESSION_CONTROL)
            except DirectedStreamError as exc:
                raise _CtrlError(str(exc)) from exc
        elif op == "member-open":
            # member-message/1 (graph://bace7454-c77, auto-qrmlg.9): one
            # member's sealed message to a co-member's session, the same
            # broker and credit contract, under its own capability, FRAME_OPEN
            # kind and caps. The relay forwards ciphertext; the ORG hello
            # inside the pair decides who.
            if directed_streams is None:
                raise _CtrlError("directed streams are not enabled on this relay")
            if CAP_MEMBER_MESSAGE not in tunnel.caps:
                raise _CtrlError("member-message/1 was not negotiated")
            from .directed_stream import DirectedStreamError
            try:
                result = await directed_streams.open(
                    tunnel, args, capability=CAP_MEMBER_MESSAGE)
            except DirectedStreamError as exc:
                raise _CtrlError(str(exc)) from exc
        else:
            raise _CtrlError(f"unknown control op: {op!r}")
        reply = {"id": correlation, "ok": True, **result}
    except FrameError:
        # A protocol violation inside an op (an oversized advert) drops the
        # tunnel like any malformed frame; it is not an op-level refusal.
        raise
    except _CtrlError as exc:
        reply = {"id": correlation, "ok": False, "error": str(exc)}
    except Exception:
        # An unexpected fault on ONE control op must not tear down the
        # tunnel (and every live viewer on it). Reply a generic error —
        # no internals leak — and keep serving.
        reply = {"id": correlation, "ok": False,
                 "error": "control op failed unexpectedly"}
    # Structured control-result line + last-outcome for the operator readout
    # (auto-7df7o). The op name and its result/reason are operational, not
    # secret; the correlation id is the connector's own request id, never a
    # link token. An unknown op is typed here as its literal op string.
    outcome = "ok" if reply.get("ok") else "error"
    reason = None if reply.get("ok") else reply.get("error")
    _ops("control", org=tunnel.org[:8],
         op=(op if isinstance(op, str) else "?"),
         id=correlation, result=outcome, reason=reason)
    tunnel.last_control = {"op": op if isinstance(op, str) else "?",
                           "result": outcome, "reason": reason}
    await tunnel.send_frame(FRAME_CTRL, CTRL_CHANNEL_ID, canonical_json(reply))


async def tunnel_endpoint(websocket: WebSocket, org: str, hub: TunnelHub,
                          store: RegistryStore, now_fn,
                          base_url: str = "", turn_issuer=None,
                          host_routes: "HostRoutes | None" = None,
                          directed_streams=None) -> None:
    """Handle one dashboard tunnel connection for its whole lifetime."""
    await websocket.accept()
    try:
        raw_hello = await asyncio.wait_for(websocket.receive_text(), TUNNEL_HELLO_TIMEOUT_S)
    except TimeoutError:
        await _close_within(websocket, CLOSE_UNAUTHENTICATED, "no hello")
        return
    except (WebSocketDisconnect, KeyError, RuntimeError):
        return
    try:
        verified = _verify_tunnel_hello(
            raw_hello, org, store, int(now_fn())
        )
    except _ProtocolVersionMismatch as exc:
        with contextlib.suppress(Exception):
            await websocket.send_json({
                "ok": False,
                "error": {
                    "code": "protocol_version_mismatch",
                    "connector_version": exc.connector_version,
                    "registry_version": HELLO_VERSION_2,
                },
            })
        await _close_quietly(websocket, CLOSE_PROTOCOL_MISMATCH)
        return
    except HelloError as exc:
        logger.warning("tunnel hello refused (%d) org=%s: %s", CLOSE_UNAUTHENTICATED, org[:8], exc)
        with contextlib.suppress(Exception):
            await websocket.send_json({"ok": False, "error": str(exc)})
        await _close_quietly(websocket, CLOSE_UNAUTHENTICATED, str(exc)[:120])
        return

    if store.org_is_blocked(org):
        from .blocks import BLOCKED_WORD
        _ops("tunnel.blocked", org=org[:8])
        with contextlib.suppress(Exception):
            await websocket.send_json({"ok": False, "error": BLOCKED_WORD})
        await _close_quietly(websocket, CLOSE_ORG_BLOCKED, BLOCKED_WORD)
        return

    accepted_caps = tuple(
        cap for cap in verified.caps if cap in REGISTRY_CAPS
    )
    tunnel = Tunnel(
        websocket,
        org,
        persona_pub=verified.persona_pub,
        signer_pub=verified.signer_pub,
        machine=verified.machine,
        caps=accepted_caps,
        version=verified.version,
        proven_seq=verified.proven_seq,
    )
    # Same RelayMetrics the lease events use; None only when the process runs
    # without host routes (tests). Lets relay-initiated viewer closes count.
    tunnel.metrics = getattr(host_routes, "_metrics", None)
    replaced = hub.register(tunnel)
    if replaced is not None:
        # Same (persona, machine) reconnect: the replaced connection's
        # leases fail closed immediately — never silently migrated.
        if host_routes is not None:
            host_routes.drop_connection(replaced)
        # Beside the answer, not before it: the old line may be a dead one.
        closing = asyncio.create_task(_close_within(replaced.ws, CLOSE_REPLACED))
        _closing.add(closing)
        closing.add_done_callback(_closing.discard)
    # Every accepted hello is v2 or v3 now, so the reply always carries the
    # negotiated capabilities; there is no versionless branch left.
    await websocket.send_json({
        "ok": True, "v": verified.version, "caps": list(accepted_caps),
    })

    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break
            raw = message.get("bytes")
            if raw is None:
                continue  # unexpected text frame mid-mux: ignore
            try:
                frame = decode_frame(raw)
            except FrameError as exc:
                logger.warning("tunnel dropped (%d) org=%s: malformed frame: %s", CLOSE_PROTOCOL_MISMATCH, org[:8], exc)
                await _close_quietly(websocket, CLOSE_PROTOCOL_MISMATCH, f"malformed frame: {exc}"[:120])
                break  # protocol violation: drop the tunnel
            if frame.type == FRAME_CTRL:
                # Control frames are org-level acts of the (already
                # hello-authenticated) tunnel, not viewer traffic. A
                # malformed payload is a protocol violation → drop.
                try:
                    await _handle_ctrl_frame(
                        tunnel, frame.payload, store, base_url, int(now_fn()),
                        turn_issuer=turn_issuer,
                        host_routes=host_routes,
                        directed_streams=directed_streams,
                    )
                except FrameError as exc:
                    # A protocol violation inside a control op (an oversized
                    # frontier advert) drops the tunnel with the same code
                    # as a malformed frame, so the connector's log names it.
                    logger.warning(
                        "tunnel dropped (%d) org=%s: control violation: %s",
                        CLOSE_PROTOCOL_MISMATCH, org[:8], exc,
                    )
                    await _close_quietly(
                        websocket, CLOSE_PROTOCOL_MISMATCH,
                        f"control violation: {exc}"[:120],
                    )
                    break
                continue
            raw_stream = tunnel.raw_streams.get(frame.channel_id)
            if raw_stream is not None:
                # Raw-stream frames (auto-9z1xh): enqueue only — a stream's
                # own pumps do the blocking work, never this receive loop.
                if frame.type == FRAME_STREAM_CTRL:
                    raw_stream.on_ctrl_raw(frame.payload)
                elif frame.type == FRAME_DATA:
                    raw_stream.on_data(frame.payload)
                elif frame.type == FRAME_CLOSE:
                    raw_stream.on_close()
                continue
            if frame.type == FRAME_STREAM_CTRL:
                continue  # stale frame for a torn-down stream
            if frame.channel_id not in tunnel.channels:
                if frame.type == FRAME_DATA:
                    # Not a live viewer channel -- try the same 16 bytes
                    # as a stream token instead (auto-albp6.7): a relay
                    # link token is a 128-bit CSPRNG value (idkit I2),
                    # raw-byte-identical in length to a channel id, so a
                    # publish reuses FRAME_DATA's existing shape rather
                    # than adding a second frame type. A token naming no
                    # stream is discarded, matching the existing
                    # stale-frame behavior below.
                    tunnel.publish_stream(
                        frame.channel_id.hex(), frame.payload, now_fn()
                    )
                continue  # viewer already gone; stale frame
            if frame.type == FRAME_DATA:
                tunnel.enqueue_viewer(frame.channel_id, frame.payload)
            elif frame.type == FRAME_CLOSE:
                # A connector that refused the channel says why in the
                # frame (relaykit.close_codes, 45xx + its own words) and the
                # viewer hears exactly that. An empty frame is the normal
                # end of a served channel: 1000, as before.
                from tools.network.relaykit.close_codes import decode_close_payload

                code, reason = decode_close_payload(frame.payload)
                channel = tunnel.channels.get(frame.channel_id)
                if code == 1000 and channel is not None and not channel.served:
                    code, reason = CLOSE_CHANNEL_NOT_SERVED, "connector closed before serving a byte"
                # The connector ended this viewer: say so, distinctly from a
                # close the relay decided (relay_viewer_closes_total).
                logger.info(
                    "relay viewer closed by connector: org=%s channel=%s code=%d "
                    "reason=%r served=%s", org[:8], frame.channel_id.hex()[:16],
                    code, reason, bool(channel is not None and channel.served),
                )
                if tunnel.metrics is not None:
                    tunnel.metrics.viewer_close_forwarded(org, code)
                tunnel.end_viewer(frame.channel_id, code, reason)
    finally:
        # Lease removal precedes viewer teardown — the same admission-first
        # ordering close_revoked uses, so a routed open can never race onto
        # a dying connection (route disappearance is synchronous here).
        if host_routes is not None:
            host_routes.drop_connection(tunnel)
        hub.unregister(tunnel)
        await tunnel.close_all_viewers(CLOSE_TUNNEL_TORN_DOWN, "the org's tunnel disconnected")


def _resolve_live_link(store: RegistryStore, token: str, now: int):
    """Same liveness rules as the envelope endpoint (§4.6)."""
    link = store.get_link(token)
    if (
        link is None
        or link.revoked_at is not None
        or link.is_expired_at(now)
    ):
        return None
    binding = store.get_org(link.org_uuid)
    if binding is None or binding.expires_at < now or store.org_is_blocked(link.org_uuid):
        return None
    return link


def _link_refusal(store: RegistryStore, token: str, now: int) -> tuple[int, str]:
    """WHY a link is not live: the close code and reason for the viewer. One
    code per reason — the publisher's dashboard reads this after a publish."""
    link = store.get_link(token)
    if link is None:
        return CLOSE_UNKNOWN_LINK, "unknown link"
    if link.revoked_at is not None:
        return CLOSE_LINK_REVOKED, "link revoked"
    if link.is_expired_at(now):
        return CLOSE_LINK_EXPIRED, "link expired"
    if store.org_is_blocked(link.org_uuid):
        from .blocks import BLOCKED_WORD
        return CLOSE_ORG_BLOCKED, BLOCKED_WORD
    return CLOSE_ORG_BINDING_DEAD, "org binding missing or expired"


async def viewer_endpoint(
    websocket: WebSocket,
    token: str,
    hub: TunnelHub,
    store: RegistryStore,
    now_fn,
    *,
    abuse_limiter: RelayAbuseLimiter | None = None,
) -> None:
    """Handle one viewer (bootloader) connection for its whole lifetime."""
    await websocket.accept()
    admission = None
    if abuse_limiter is not None:
        peer = getattr(websocket, "client", None)
        admission = abuse_limiter.begin(
            peer.host if peer is not None else "unknown"
        )
        if admission is None:
            logger.warning(
                "relay dial refused (%d): admission limiter denied source, "
                "link=%s", CLOSE_LIMITED_SOURCE, link_ref(token),
            )
            await _close_quietly(websocket, CLOSE_LIMITED_SOURCE, "admission limiter denied the source")
            return
    link = _resolve_live_link(store, token, int(now_fn()))
    resolved = None
    if link is not None and abuse_limiter is not None:
        resolved = abuse_limiter.resolve(admission, token, link.org_uuid)
        if resolved is None:
            logger.warning(
                "relay dial refused (%d): admission limiter denied link/org, "
                "link=%s org=%s", CLOSE_LIMITED_LINK, link_ref(token), link.org_uuid,
            )
            await _close_quietly(websocket, CLOSE_LIMITED_LINK, "admission limiter denied the link or org")
            return
    # No freshness check at viewer admission: a tunnel behind the latest
    # checkpoint is still a valid target during its re-prove deadline (the
    # accepted removal latency). Closing it here would interrupt an honest
    # member who has not yet answered the push. Enforcement is the deadline
    # in push_reprove_and_enforce, which closes only a still-behind tunnel.
    now = float(now_fn())
    candidates: list = []
    if link is not None:
        candidates = _route_candidates(link, hub, token, now)
    if link is None or not candidates:
        # One close code per reason: the publisher's dashboard dials its own
        # link after every publish and reads this code.
        if link is None:
            code, reason = _link_refusal(store, token, int(now_fn()))
            logger.warning(
                "relay dial refused (%d): link not live (%s), link=%s",
                code, reason, link_ref(token),
            )
        elif getattr(link, "serving_machine", None) is not None:
            code, reason = CLOSE_SERVING_MACHINE_OFFLINE, "declared serving machine has no tunnel"
            logger.warning(
                "relay dial refused (%d): declared serving machine has no "
                "tunnel parked, link=%s org=%s machine=%s",
                code, link_ref(token), link.org_uuid, link.serving_machine[:16],
            )
        elif getattr(link, "requires", None) and _pool_size(hub, link.org_uuid):
            code, reason = CLOSE_NO_COVERING_MEMBER, "no member has synced this link yet"
            logger.warning(
                "relay dial refused (%d): %d tunnel(s) parked for org but none "
                "covers the link's %d persona(s), and its publisher has no "
                "tunnel, link=%s org=%s",
                code, _pool_size(hub, link.org_uuid), len(link.requires),
                link_ref(token), link.org_uuid,
            )
        else:
            code, reason = CLOSE_NO_TUNNEL, "no tunnel parked for the org"
            logger.warning(
                "relay dial refused (%d): no tunnel parked for org, "
                "link=%s org=%s", code, link_ref(token), link.org_uuid,
            )
        await _close_quietly(websocket, code, reason)
        return

    pool = candidates
    tunnels_for = getattr(hub, "tunnels_for", None)
    if tunnels_for is not None:
        pool = tunnels_for(link.org_uuid)

    # The viewer's socket is read by ONE task across every candidate: a
    # refusal moves the channel, never the socket.
    loop = asyncio.get_running_loop()
    recv_task: Optional[asyncio.Task] = None
    replay: list[bytes] = []
    replay_bytes = 0
    tried: list[tuple[str, int, str]] = []
    metrics = getattr(candidates[0], "metrics", None)

    try:
        for index, tunnel in enumerate(candidates[:FAILOVER_MAX_CANDIDATES]):
            machine = (tunnel.machine or "")[:16]
            # Bound concurrent viewer channels per org tunnel: one bearer-link
            # holder cannot open unbounded attachment-streaming channels to
            # exhaust relay memory on the shared tunnel. Per tunnel, not global.
            if len(tunnel.channels) >= MAX_VIEWER_CHANNELS_PER_TUNNEL:
                logger.warning(
                    "relay dial skipped candidate (%d): tunnel at max viewer "
                    "channels (%d), link=%s org=%s machine=%s",
                    CLOSE_VIEWER_CAP, MAX_VIEWER_CHANNELS_PER_TUNNEL, link_ref(token),
                    link.org_uuid, machine,
                )
                tried.append((machine, CLOSE_VIEWER_CAP, "tunnel at its viewer-channel cap"))
                continue
            abuse_lease = None
            if abuse_limiter is not None:
                # Charged per candidate: a bearer guesser pays for every
                # member it makes resolve the token.
                abuse_lease = abuse_limiter.acquire(resolved)
                if abuse_lease is None:
                    if metrics is not None:
                        metrics.refused_full()
                    logger.warning(
                        "relay dial refused (%d): active-connection lease denied, "
                        "link=%s org=%s", CLOSE_LEASE_DENIED, link_ref(token), link.org_uuid,
                    )
                    await _close_quietly(websocket, CLOSE_LEASE_DENIED, "active-connection lease denied")
                    return
            channel_id = new_channel_id()
            try:
                relay_channel = tunnel.add_viewer(
                    channel_id, websocket, abuse_lease=abuse_lease,
                )
            except Exception:
                if abuse_lease is not None:
                    abuse_lease.release()
                raise
            # Every channel is a candidate stream listener (auto-albp6.7) -- the
            # relay cannot see target_type (it never parses grants, I5), so it
            # cannot know here whether this token names a session/mission. That
            # is fine: an un-published-to stream costs one empty buffer and one
            # idle listener entry, and only auto-albp6.8's connector-side
            # publisher ever decides which tokens actually receive frames.
            try:
                relay_channel.stream_token = token
                tunnel.attach_listener(token, channel_id, relay_channel)
                # The member resolves its grant and channel key by this id;
                # a link from before O-C carries none and is keyed by its token.
                await tunnel.send_frame(FRAME_OPEN, channel_id,
                                        canonical_json({"token": token,
                                                        "grant": getattr(link, "grant_id", None) or token}))
                for raw in replay:
                    await tunnel.send_frame(FRAME_DATA, channel_id, raw)
            except Exception:
                tunnel.detach_viewer(channel_id, relay_channel)
                tunnel.detach_listener(token, channel_id)
                relay_channel.abandon()
                logger.warning(
                    "relay dial candidate failed (%d): could not open channel on "
                    "tunnel (send/attach error), link=%s org=%s machine=%s",
                    CLOSE_OPEN_FAILED, link_ref(token), link.org_uuid, machine, exc_info=True,
                )
                tried.append((machine, CLOSE_OPEN_FAILED, "could not open the channel on the tunnel"))
                continue
            logger.info(
                "relay dial routed: link=%s org=%s tunnel machine=%s persona=%s "
                "(candidate %d of %d; %d of %d tunnel(s) in the org's pool, %d viewer(s) on it)",
                link_ref(token), link.org_uuid[:8], machine,
                (tunnel.persona_pub or "")[:16], index + 1, len(candidates),
                pool.index(tunnel) + 1 if tunnel in pool else 0,
                len(pool), len(tunnel.channels),
            )

            # Pump viewer frames to this candidate until it serves, refuses,
            # or the viewer goes away.
            deadline: Optional[float] = None
            if replay:
                deadline = loop.time() + FAILOVER_OPEN_BUDGET_S
            viewer_close = (1001, "")  # the viewer itself went away
            outcome = "ended"
            while True:
                if recv_task is None:
                    recv_task = asyncio.ensure_future(websocket.receive())
                waits = {recv_task, relay_channel.refusal}
                timeout = None
                if deadline is not None and not relay_channel.served:
                    timeout = max(0.0, deadline - loop.time())
                done, _pending = await asyncio.wait(
                    waits, timeout=timeout, return_when=asyncio.FIRST_COMPLETED,
                )
                if relay_channel.refusal in done:
                    outcome = "refused"
                    break
                if not done:
                    if relay_channel.served:
                        deadline = None
                        continue
                    outcome = "timeout"
                    break
                message = recv_task.result()
                recv_task = None
                if message["type"] == "websocket.disconnect":
                    break
                raw = message.get("bytes")
                if raw is None:
                    continue
                if tunnel.channels.get(channel_id) is not relay_channel:
                    # Torn down from the dashboard side: either a refusal
                    # (recorded on the channel) or a coded close after serving.
                    if relay_channel.refusal.done():
                        outcome = "refused"
                    break
                if abuse_lease is not None and not abuse_lease.charge_bytes(len(raw)):
                    viewer_close = (CLOSE_BYTE_RATE_EXHAUSTED, "byte-rate lease exhausted")
                    break
                try:
                    await tunnel.send_frame(FRAME_DATA, channel_id, raw)
                except Exception:
                    viewer_close = (CLOSE_TUNNEL_TORN_DOWN, "the org's tunnel died mid-channel")
                    break
                if metrics is not None:
                    metrics.moved(link.org_uuid, "link", "in", len(raw))
                if not relay_channel.served:
                    if replay_bytes + len(raw) <= FAILOVER_REPLAY_MAX_BYTES:
                        replay.append(bytes(raw))
                        replay_bytes += len(raw)
                    if deadline is None:
                        deadline = loop.time() + FAILOVER_OPEN_BUDGET_S

            if outcome in ("refused", "timeout"):
                if outcome == "refused":
                    code, reason = relay_channel.refusal.result()
                else:
                    code, reason = CLOSE_OPEN_FAILED, "no answer within the open budget"
                if tunnel.detach_viewer(channel_id, relay_channel):
                    tunnel.detach_listener(token, channel_id)
                relay_channel.abandon()
                with contextlib.suppress(Exception):
                    await tunnel.send_frame(FRAME_CLOSE, channel_id)
                if outcome == "refused" and code not in FAILOVER_CODES:
                    # A refusal about the LINK (bad fragment key, connector
                    # error) ends the dial with that code, no second opinion.
                    logger.info(
                        "relay viewer channel ended by connector before serving, not "
                        "member-local: link=%s org=%s machine=%s code=%d reason=%r",
                        link_ref(token), link.org_uuid[:8], machine, code, reason,
                    )
                    await _close_quietly(websocket, code, reason)
                    return
                tried.append((machine, code, reason))
                if metrics is not None:
                    metrics.viewer_failover(link.org_uuid, code)
                logger.warning(
                    "relay viewer failover: candidate %d of %d (machine=%s) %s "
                    "(%d %r) before serving a byte, link=%s org=%s",
                    index + 1, len(candidates), machine, outcome, code, reason,
                    link_ref(token), link.org_uuid[:8],
                )
                continue

            # Served (or the viewer left): end exactly as before.
            if tunnel.detach_viewer(channel_id, relay_channel):
                tunnel.detach_listener(token, channel_id)
                logger.info(
                    "relay viewer channel ended: link=%s org=%s code=%d reason=%r "
                    "served=%s originator=%s", link_ref(token), link.org_uuid[:8],
                    viewer_close[0], viewer_close[1], relay_channel.served,
                    "viewer" if viewer_close[0] == 1001 else "relay",
                )
                await relay_channel.close(*viewer_close)
                with contextlib.suppress(Exception):
                    await tunnel.send_frame(FRAME_CLOSE, channel_id)
            else:
                await relay_channel.wait_closed()
            return

        # Every candidate failed before serving a byte: the most actionable
        # code wins, and the reason names each member tried.
        code, reason = _failover_verdict(tried)
        logger.warning(
            "relay dial failed over every candidate (%d): link=%s org=%s tried=%s",
            code, link_ref(token), link.org_uuid,
            [(m, c) for m, c, _r in tried],
        )
        await _close_quietly(websocket, code, reason)
    finally:
        if recv_task is not None and not recv_task.done():
            recv_task.cancel()


def _pool_size(hub, org_uuid: str) -> int:
    tunnels_for = getattr(hub, "tunnels_for", None)
    return len(list(tunnels_for(org_uuid))) if tunnels_for is not None else 0


def _serving_links(tunnels) -> list:
    """The tunnels that serve link viewers: all but those marked
    serves-no-links/1 (CAP_SERVES_NO_LINKS)."""
    return [t for t in tunnels if CAP_SERVES_NO_LINKS not in (getattr(t, "caps", None) or ())]


def _route_candidates(link, hub: TunnelHub, token: str, now: float) -> list:
    """The ordered tunnels a viewer of *link* may be routed to.

    A machine-pinned link (auto-nh1po: design/present/mission, stores that do
    not fleet-sync) has exactly one candidate, the tunnel whose authenticated
    hello named the declared machine; declared machine offline == none. A
    link published within FRESH_LINK_PIN_S orders its publisher first --
    its grant lives in that machine's cache until org sync replicates it --
    and the rest of the org pool least-loaded after it; the pin orders, it
    never refuses (graph://6ad52a52-f75 principle 2). Otherwise least-loaded.
    An invitation keeps that order while it lives, the inviter's other
    computers second (INVITATION_PIN_MAX_S).
    """
    tunnels_for = getattr(hub, "tunnels_for", None)
    pool = list(tunnels_for(link.org_uuid)) if tunnels_for is not None else []
    serving_machine = getattr(link, "serving_machine", None)
    if serving_machine is not None:
        return [t for t in _serving_links(pool) if t.machine == serving_machine][:1]
    # The hub's own rule picks the first candidate (least-loaded with
    # capacity, the pool decision graph://cd304e9e-c3b); the rest of the pool
    # follows by load so a refusal has somewhere to go.
    first = hub.get(link.org_uuid)
    if tunnels_for is None and first is not None:
        pool = [first]                      # a hub that only answers get()
    # A tunnel that serves no links (a host service's: auto-nskts) is never a
    # viewer's candidate: when the hub's pick is one, the least-loaded of the
    # rest goes first; an org whose only live tunnels are such has no tunnel
    # for its links.
    pool = _serving_links(pool)
    if first is not None and first not in pool:
        first = min(pool, key=lambda t: len(t.channels)) if pool else None
    if first is None:
        return []
    ordered = [first] + [
        t for t in sorted(pool, key=lambda t: len(t.channels)) if t is not first
    ]
    fresh_link_machine = getattr(hub, "fresh_link_machine", None)
    fresh_machine = fresh_link_machine(token, now) if fresh_link_machine is not None else None
    publisher = [t for t in ordered if t.machine == fresh_machine] if fresh_machine else []
    requires = getattr(link, "requires", None)
    if requires:
        # Persona-frontier routing (auto-xs9hz, graph://d9153c5a-76e O-C):
        # only a member whose advertised frontiers cover every author
        # persona the link names is dialed; a member behind on one of
        # them is never tried. The publisher inside the pin window is the
        # one exception, since it holds the rows by construction even
        # before its persona cut catches up: the pin orders, it never
        # refuses.
        ordered = [t for t in ordered if _covers(t, requires)]
    inviter = getattr(hub, "inviter", None)
    persona = inviter(token, now) if inviter is not None else None
    if persona:
        # An invitation: after the publisher, the inviter's other computers.
        ordered.sort(key=lambda t: t.persona_pub != persona)
    if publisher:
        ordered = publisher + [t for t in ordered if t is not publisher[0]]
    return ordered


def _failover_verdict(tried: list) -> tuple[int, str]:
    """The close (code, reason) after every candidate failed before serving."""
    codes = [code for _m, code, _r in tried]
    code = next((c for c in FAILOVER_PRECEDENCE if c in codes), codes[-1] if codes else CLOSE_NO_TUNNEL)
    detail = "; ".join(f"{m or '-'}:{c}" for m, c, _r in tried)
    reason = f"{len(tried)} member(s) tried, none served: {detail}"
    return code, reason[:120]

async def host_probe_endpoint(
    websocket: WebSocket,
    host: str,
    host_routes: HostRoutes,
    now_fn,
    *,
    abuse_limiter: RelayAbuseLimiter | None = None,
) -> None:
    """One-shot hostname routing diagnostic (auto-0zdky).

    Resolves *host* through the live lease table exactly the way the
    tls-stream OPEN (auto-9z1xh) will, opens a probe channel on the leased
    tunnel, relays the connector's single echo record to the prober, and
    closes. Every miss — unknown host, no lease, expired lease, offline
    tunnel — is the same uniform 4404; nothing distinguishes "reserved but
    idle" from "never reserved".
    """
    await websocket.accept()
    admission = None
    if abuse_limiter is not None:
        peer = getattr(websocket, "client", None)
        admission = abuse_limiter.begin(
            peer.host if peer is not None else "unknown"
        )
        if admission is None:
            await _close_quietly(websocket, CLOSE_UNKNOWN_LINK)
            return
    tunnel = host_routes.route(host)
    if tunnel is None:
        await _close_quietly(websocket, CLOSE_UNKNOWN_LINK)
        return
    resolved = None
    if abuse_limiter is not None:
        resolved = abuse_limiter.resolve(admission, host, tunnel.org)
        if resolved is None:
            await _close_quietly(websocket, CLOSE_UNKNOWN_LINK)
            return
    if len(tunnel.channels) >= MAX_VIEWER_CHANNELS_PER_TUNNEL:
        await _close_quietly(websocket, CLOSE_UNKNOWN_LINK)
        return
    abuse_lease = None
    if abuse_limiter is not None:
        abuse_lease = abuse_limiter.acquire(resolved)
        if abuse_lease is None:
            await _close_quietly(websocket, CLOSE_UNKNOWN_LINK)
            return
    channel_id = new_channel_id()
    try:
        relay_channel = tunnel.add_viewer(
            channel_id, websocket, abuse_lease=abuse_lease
        )
    except Exception:
        if abuse_lease is not None:
            abuse_lease.release()
        raise
    reservation = host_routes.reservation_for(host)
    try:
        await tunnel.send_frame(
            FRAME_OPEN,
            channel_id,
            canonical_json({
                "kind": "host-probe", "host": host,
                "reservation": reservation,
            }),
        )
    except Exception:
        tunnel.detach_viewer(channel_id, relay_channel)
        await relay_channel.close(CLOSE_UNKNOWN_LINK)
        return
    try:
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                break
            if tunnel.channels.get(channel_id) is not relay_channel:
                break  # echoed and closed from the connector side
    finally:
        if tunnel.detach_viewer(channel_id, relay_channel):
            await relay_channel.close(1001)
            with contextlib.suppress(Exception):
                await tunnel.send_frame(FRAME_CLOSE, channel_id)
        else:
            await relay_channel.wait_closed()
