"""Relay-side broker for fleet-directed-stream/1 (auto-fh2nv).

Joins two AUTHENTICATED outbound tunnels of one organization at this
relay process — the single-POP software switchboard of the operator's
scope ruling — and forwards frames between them under bounded,
transport-owned credit.

What this consumes, unchanged:

* ``directed_pair.resolve_directed_pair`` for "which live tunnel is the
  destination", with its typed refusals, and ``directed_pair.DirectedPair``
  for the offered/active/terminal lifecycle fenced on pinned tunnel objects.
* ``Tunnel.raw_streams`` as the dispatch seam: a leg registers under its
  channel id and the tunnel receive loop hands it DATA / STREAM_CTRL / CLOSE
  exactly as it does for a public ``tls-stream/1`` stream. The receive loop
  is not modified.
* ``Tunnel.send_frame`` as the ONLY writer. Every legacy caller keeps its
  path; directed DATA joins the same lock through a per-tunnel scheduler
  that sends one frame per turn.

Custody is conserved per direction. A leg's send window IS the peer's
offered receive window, forwarded verbatim in READY; the relay validates
every DATA against that window before it retains a byte, forwards each
frame one-to-one, keeps a FIFO receipt per forwarded frame, and returns
credit to the sender only when the receiver's ``fleet-credit`` names an
exact prefix of those receipts. Dequeuing is not a refund. So, per
direction::

    sender_outstanding == relay_queued + receiver_outstanding <= receiver_window

and the relay's retained payload for a pair is bounded by the two GRANTED
windows, before counting the parser's single materialized frame.

The relay grants, it does not forward: each leg's offer is clamped to the
organization's grant (registry/grants.py) before READY carries it, so an
endpoint may always offer the protocol maximum and an organization without
priority falls back to the default grant silently. Priority custody, the
granted bytes above the default, is bounded per process by
PRIORITY_CUSTODY_BYTES; a pair that would exceed it gets the default grant.

A stalled consumer is therefore backpressure, never a discard: the sender
reaches zero credit and waits. There is no idle reset on a directed pair
by design; a dead PEER is the tunnel's own liveness problem (ping/pong),
and tunnel loss tears down every pair the tunnel is a leg of.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections import deque
from dataclasses import replace
from typing import Callable, Dict, Optional, TYPE_CHECKING

from tools.network.relaykit.frames import (
    FRAME_DATA,
    FRAME_OPEN,
    FRAME_STREAM_CTRL,
    new_channel_id,
)
from tools.network.relaykit.fleet_stream_wire import (
    CAP_FLEET_DIRECTED_STREAM,
    CAP_FLEET_GRANTS,
    FLEET_STREAM_GRANT_BYTES,
    KIND_FOR_CAPABILITY,
    PAIR_CAPS_FOR_CAPABILITY,
    FLEET_OPEN_DEADLINE_S,
    FLEET_PAIRS_PER_PROCESS,
    FLEET_PAIRS_PER_TUNNEL,
    FleetWindow,
    ROLE_DESTINATION,
    ROLE_SOURCE,
    ReceiptLedger,
    build_fleet_open,
    build_fleet_ready,
    build_fleet_credit,
    parse_fleet_ctrl,
    parse_fleet_open_args,
)
from tools.network.relaykit.stream_wire import (
    RESET_ORDERLY,
    RESET_PROTOCOL,
    RESET_ROUTE_RELEASED,
    RESET_TIMEOUT,
    RESET_TUNNEL_LOSS,
    STREAM_MAX_DATA,
    StreamProtocolError,
    _env_int,
    build_ctrl_eof,
    build_ctrl_reset,
)

from .pair_rate import PairRate
from .grants import DEFAULT_GRANT, PLACES, WIRE_DEFAULT, Grant, Places
from .directed_pair import (
    DirectedPair,
    PAIR_OK,
    resolve_directed_pair,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .relay import Tunnel, TunnelHub

logger = logging.getLogger("registry.directed")

#: Granted bytes above the default grant that this process may hold across
#: all pairs at once (both directions). Default custody is already bounded
#: by the pair caps x the default grant; this bounds what priority adds.
#: Env: AUTONOMY_RELAY_PRIORITY_CUSTODY_BYTES.
PRIORITY_CUSTODY_BYTES = _env_int("AUTONOMY_RELAY_PRIORITY_CUSTODY_BYTES", 256 * 1024 * 1024)

#: Admission refusals this broker adds to the resolver's.
PAIR_CAP_TUNNEL = "pair-cap-tunnel"
PAIR_CAP_PROCESS = "pair-cap-process"
#: An organization without a grant holds its share of the places (grants.PLACES).
#: PAIR_CAP_PROCESS says the relay is full; this says the organization is.
PAIR_CAP_ORGANIZATION = "organization-pair-cap"
PAIR_INVALID_ARGS = "invalid-fleet-open-args"
PAIR_OPEN_DELIVERY_FAILED = "open-delivery-failed"
#: One pair per (source tunnel, destination tunnel, operation_id): the
#: deterministic arbitration the identity contract's generation fencing
#: relies on. The first admitted open wins; a later duplicate is refused in
#: its own control reply, so the loser is told without a round trip.
PAIR_OPERATION_OPEN = "operation-already-open"

#: Terminal reasons recorded on the pair (operator readout / tests).
CLOSED_OPEN_TIMEOUT = "open-timeout"
CLOSED_PROTOCOL = "protocol"
CLOSED_ORDERLY = "orderly"
CLOSED_TUNNEL_LOSS = "tunnel-loss"
CLOSED_READY_DELIVERY_FAILED = "ready-delivery-failed"
CLOSED_PEER_RESET = "peer-reset"


class DirectedStreamError(Exception):
    """A typed refusal of a ``fleet-open`` control op."""


class _Leg:
    """One end of a pair on one pinned tunnel. Registered in that tunnel's
    ``raw_streams`` under its channel id; the receive loop calls the
    ``on_*`` entry points, which never block."""

    #: The raw_streams contract: lease removal resets streams by
    #: reservation; a directed leg has none and is never matched that way.
    reservation = None

    def __init__(self, pair: "_Pair", tunnel: "Tunnel", role: str):
        self.pair = pair
        self.tunnel = tunnel
        self.role = role
        self.channel_id = new_channel_id()
        self.nonce = secrets.token_hex(16)
        #: What THIS leg offered to receive (its open-ok), clamped to the
        #: organization's grant before READY; bounds the relay's custody for
        #: frames travelling toward it.
        self.offered_bytes = 0
        self.offered_slots = 0
        self.accepted = False
        self.ready_sent = False
        #: The relay's view of what this leg may still send: the PEER's
        #: offer, replenished by the peer's credits.
        self.send_window = FleetWindow()
        #: Frames forwarded TO this leg and not yet credited back by it.
        self.receipts = ReceiptLedger()
        #: Items queued toward this leg (DATA and in-order controls).
        self.outbound: deque = deque()
        self.queued_bytes = 0
        self.queued_slots = 0
        self.sent_eof = False   # this leg's peer half-closed toward it
        self.recv_eof = False   # this leg half-closed

    @property
    def peer(self) -> "_Leg":
        return self.pair.other(self)

    # -- entry points from the tunnel receive loop (never block) ------------

    def on_data(self, payload: bytes) -> None:
        pair = self.pair
        if pair.done:
            return
        if not pair.state.may_send(self.tunnel) or self.recv_eof:
            pair.broker._close(pair, CLOSED_PROTOCOL, RESET_PROTOCOL, by=self)
            return
        if not self.send_window.can_send(len(payload)):
            pair.broker._close(pair, CLOSED_PROTOCOL, RESET_PROTOCOL, by=self)
            return
        self.send_window.consume(len(payload))
        peer = self.peer
        # Defense in depth: the credit math already bounds this, so reaching
        # the receiver's offer here means a broker bug, not a peer fault, and
        # the honest reaction is still to stop rather than retain.
        if (
            peer.queued_bytes + len(payload) > peer.offered_bytes
            or peer.queued_slots + 1 > peer.offered_slots
        ):
            logger.error("directed custody bound exceeded pair=%s", pair.pair_id[:8])
            pair.broker._close(pair, CLOSED_PROTOCOL, RESET_PROTOCOL, by=self)
            return
        peer.queued_bytes += len(payload)
        peer.queued_slots += 1
        peer.outbound.append(("data", payload))
        pair.broker._wake(peer.tunnel)

    def on_ctrl_raw(self, payload: bytes) -> None:
        pair = self.pair
        if pair.done:
            return
        try:
            msg = parse_fleet_ctrl(payload)
        except StreamProtocolError:
            pair.broker._close(pair, CLOSED_PROTOCOL, RESET_PROTOCOL, by=self)
            return
        op = msg["op"]
        if op == "fleet-open-ok":
            if self.accepted or msg["nonce"] != self.nonce:
                pair.broker._close(pair, CLOSED_PROTOCOL, RESET_PROTOCOL, by=self)
                return
            self.offered_bytes = msg["window"]["bytes"]
            self.offered_slots = msg["window"]["slots"]
            self.accepted = True
            pair.state.leg_accepted(self.tunnel)
            pair.accepted_event.set()
        elif op == "fleet-credit":
            if not self.accepted:
                pair.broker._close(pair, CLOSED_PROTOCOL, RESET_PROTOCOL, by=self)
                return
            try:
                self.receipts.credited(msg["bytes"], msg["slots"])
            except StreamProtocolError:
                pair.broker._close(pair, CLOSED_PROTOCOL, RESET_PROTOCOL, by=self)
                return
            peer = self.peer
            peer.send_window.grant(msg["bytes"], msg["slots"])
            peer.outbound.append(("ctrl", build_fleet_credit(
                bytes_=msg["bytes"], slots=msg["slots"])))
            pair.broker._wake(peer.tunnel)
        elif op == "eof":
            if self.recv_eof or not pair.state.may_send(self.tunnel):
                pair.broker._close(pair, CLOSED_PROTOCOL, RESET_PROTOCOL, by=self)
                return
            self.recv_eof = True
            peer = self.peer
            peer.outbound.append(("ctrl", build_ctrl_eof()))
            pair.broker._wake(peer.tunnel)
        elif op == "reset":
            pair.broker._close(pair, CLOSED_PEER_RESET, msg["code"], by=self)
        else:  # fleet-ready is relay → leg only
            pair.broker._close(pair, CLOSED_PROTOCOL, RESET_PROTOCOL, by=self)

    def on_close(self) -> None:
        self.pair.broker._close(self.pair, CLOSED_ORDERLY, RESET_ORDERLY, by=self)

    def signal_reset(self, code: int) -> None:
        """Relay-initiated reset (the raw_streams contract)."""
        self.pair.broker._close(self.pair, CLOSED_ORDERLY, code, by=None)

    async def teardown(self) -> None:
        """This leg's tunnel is going away."""
        self.pair.broker._close(
            self.pair, CLOSED_TUNNEL_LOSS, RESET_TUNNEL_LOSS, by=self, dead=self,
        )


class _Pair:
    def __init__(self, broker: "DirectedStreamBroker", source: "Tunnel",
                 destination: "Tunnel", operation_id: str,
                 claimed_machine_pub: Optional[str],
                 capability: str = CAP_FLEET_DIRECTED_STREAM):
        self.broker = broker
        self.pair_id = secrets.token_hex(16)
        self.operation_id = operation_id
        self.claimed_machine_pub = claimed_machine_pub
        self.capability = capability
        self.state = DirectedPair(source, destination, capability)
        self.source = _Leg(self, source, ROLE_SOURCE)
        self.destination = _Leg(self, destination, ROLE_DESTINATION)
        self.accepted_event = asyncio.Event()
        self.task: Optional[asyncio.Task] = None
        self.done = False
        self.closed_reason: Optional[str] = None
        #: Granted bytes above the default, charged to the process budget.
        self.priority_custody = 0

    def other(self, leg: _Leg) -> _Leg:
        return self.destination if leg is self.source else self.source

    @property
    def legs(self) -> tuple[_Leg, _Leg]:
        return (self.source, self.destination)


class _TunnelScheduler:
    """Directed-only sender for one tunnel: round-robin over peer tunnels,
    then over pairs with that peer, one item per turn, every item through
    the tunnel's existing ``send_frame``. Legacy callers are untouched and
    keep their own ordering; this task only competes for the same lock."""

    def __init__(self, broker: "DirectedStreamBroker", tunnel: "Tunnel"):
        self.broker = broker
        self.tunnel = tunnel
        self.wake = asyncio.Event()
        self.task = asyncio.create_task(self._run())
        self._peer_cursor = 0
        self._pair_cursor: Dict[int, int] = {}

    def _wait_for(self, leg: _Leg) -> float:
        """Seconds until this leg's next item may go. A control always may."""
        kind, payload = leg.outbound[0]
        if kind != "data":
            return 0.0
        return self.broker.rate.wait_for(
            self.tunnel.org, self.broker._grant_of(self.tunnel.org), len(payload),
            sync=leg.pair.capability == CAP_FLEET_DIRECTED_STREAM)

    def _pick(self) -> tuple[Optional[_Leg], Optional[float]]:
        """The next leg on this tunnel whose next item may go now, fair across
        peers first and pairs within a peer second. Without one: None and the
        seconds until the first may, or None when nothing is queued."""
        by_peer: Dict[int, list] = {}
        soonest: Optional[float] = None
        for pair in self.broker._pairs_on(self.tunnel):
            leg = pair.source if pair.source.tunnel is self.tunnel else pair.destination
            if not leg.outbound:
                continue
            wait = self._wait_for(leg)
            if wait > 0:
                soonest = wait if soonest is None else min(soonest, wait)
                continue
            by_peer.setdefault(id(leg.peer.tunnel), []).append(leg)
        if not by_peer:
            return None, soonest
        peers = sorted(by_peer)
        self._peer_cursor %= len(peers)
        peer_key = peers[self._peer_cursor]
        self._peer_cursor += 1
        legs = sorted(by_peer[peer_key], key=lambda l: l.pair.pair_id)
        cursor = self._pair_cursor.get(peer_key, 0) % len(legs)
        self._pair_cursor[peer_key] = cursor + 1
        return legs[cursor], None

    async def _run(self) -> None:
        while True:
            leg, wait = self._pick()
            if leg is None:
                # Something new may be allowed to go before the rest is.
                self.wake.clear()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(
                        self.wake.wait(), None if wait is None else max(0.005, wait))
                continue
            kind, payload = leg.outbound.popleft()
            if kind == "data":
                leg.queued_bytes -= len(payload)
                leg.queued_slots -= 1
                # Receipt BEFORE the send: the receiver's credit can only
                # follow its receipt of this frame, but recording after the
                # await would race it.
                leg.receipts.forwarded(len(payload))
                self.broker.rate.spend(
                    self.tunnel.org, self.broker._grant_of(self.tunnel.org), len(payload))
                frame_type = FRAME_DATA
            else:
                frame_type = FRAME_STREAM_CTRL
            try:
                await self.tunnel.send_frame(frame_type, leg.channel_id, payload)
            except Exception:
                self.broker._close(
                    leg.pair, CLOSED_TUNNEL_LOSS, RESET_TUNNEL_LOSS,
                    by=leg, dead=leg,
                )
                continue
            metrics = getattr(self.tunnel, "metrics", None)
            if kind == "data" and metrics is not None:
                metrics.moved(self.tunnel.org, "machine", "through", len(payload))


class DirectedStreamBroker:
    """All directed pairs of one relay process."""

    def __init__(self, hub: "TunnelHub", *,
                 pairs_per_tunnel: int = FLEET_PAIRS_PER_TUNNEL,
                 pairs_per_process: int = FLEET_PAIRS_PER_PROCESS,
                 open_deadline: float = FLEET_OPEN_DEADLINE_S,
                 grants: Optional[Callable[[str], Grant]] = None,
                 priority_custody_bytes: int = PRIORITY_CUSTODY_BYTES,
                 places: Optional[Dict[str, Places]] = None,
                 rate: Optional[PairRate] = None):
        self.hub = hub
        #: org -> Grant; the relay's answer to "how much may this pair have".
        self.grants = grants or (lambda org: DEFAULT_GRANT)
        self.places = PLACES if places is None else places
        self.rate = rate or PairRate()
        self.priority_custody_bytes = int(priority_custody_bytes)
        self._priority_custody = 0
        self.pairs_per_tunnel = int(pairs_per_tunnel)
        self.pairs_per_process = int(pairs_per_process)
        self.open_deadline = float(open_deadline)
        self._pairs: Dict[str, _Pair] = {}
        self._schedulers: Dict[int, _TunnelScheduler] = {}
        self._background: set = set()

    # -- readouts -----------------------------------------------------------

    def _pairs_on(self, tunnel: "Tunnel",
                  capability: Optional[str] = None) -> list:
        return [
            pair for pair in self._pairs.values()
            if (pair.source.tunnel is tunnel or pair.destination.tunnel is tunnel)
            and (capability is None or pair.capability == capability)
        ]

    def _caps(self, capability: str) -> tuple[int, int]:
        """(per tunnel, per process) admission caps for *capability*.
        fleet-directed-stream/1 keeps this broker's configured caps."""
        if capability == CAP_FLEET_DIRECTED_STREAM:
            return self.pairs_per_tunnel, self.pairs_per_process
        return PAIR_CAPS_FOR_CAPABILITY[capability]

    def snapshot(self, org: Optional[str] = None) -> dict:
        """Operator/test readout: counts and retained custody, never payload.
        With *org*, only pairs whose source tunnel is in that org — what an
        authenticated member may ask about (the ``fleet-pairs`` control op)."""
        pairs = [
            pair for pair in self._pairs.values()
            if org is None or pair.source.tunnel.org == org
        ]
        schedulers = (
            len(self._schedulers) if org is None
            else len({id(leg.tunnel) for pair in pairs for leg in pair.legs
                      if id(leg.tunnel) in self._schedulers})
        )
        return {
            "pairs": len(pairs),
            "schedulers": schedulers,
            "queued_bytes": sum(leg.queued_bytes for pair in pairs for leg in pair.legs),
            "queued_slots": sum(leg.queued_slots for pair in pairs for leg in pair.legs),
            "outstanding_bytes": sum(
                leg.receipts.outstanding_bytes for pair in pairs for leg in pair.legs
            ),
            "priority_custody_bytes": sum(pair.priority_custody for pair in pairs),
        }

    def pairs_by_capability(self) -> tuple[dict, dict]:
        """(pairs held now, process-wide ceiling), each by capability."""
        held = dict.fromkeys(PAIR_CAPS_FOR_CAPABILITY, 0)
        for pair in self._pairs.values():
            held[pair.capability] += 1
        return held, {cap: self._caps(cap)[1] for cap in held}

    def pair(self, pair_id: str) -> Optional[_Pair]:
        return self._pairs.get(pair_id)

    # -- admission ----------------------------------------------------------

    async def open(self, source: "Tunnel", args: object, *,
                   capability: str = CAP_FLEET_DIRECTED_STREAM) -> dict:
        """Handle one ``fleet-open`` (or, for *capability*
        session-control/1, ``session-open``) control op from *source*.

        Returns the control reply body on admission; raises
        :class:`DirectedStreamError` with the typed reason otherwise. The
        reply means "both legs have been sent OPEN", not readiness: the
        source's endpoint learns readiness from its own READY.
        """
        if capability not in KIND_FOR_CAPABILITY:
            raise DirectedStreamError(f"unknown directed capability {capability!r}")
        try:
            request = parse_fleet_open_args(args)
        except StreamProtocolError as exc:
            raise DirectedStreamError(f"{PAIR_INVALID_ARGS}: {exc}") from exc
        destination, reason = resolve_directed_pair(
            self.hub, source, request["dst_persona_pub"], request["dst_machine"],
            capability,
        )
        if reason != PAIR_OK:
            raise DirectedStreamError(reason)
        for existing in self._pairs.values():
            if (
                existing.source.tunnel is source
                and existing.destination.tunnel is destination
                and existing.operation_id == request["operation_id"]
            ):
                raise DirectedStreamError(PAIR_OPERATION_OPEN)
        # Admission BEFORE allocation: count what this pair would add, over
        # pairs of the same capability only, so control and sync never
        # starve each other.
        per_tunnel, per_process = self._caps(capability)
        same = [p for p in self._pairs.values() if p.capability == capability]
        refusal = PAIR_CAP_PROCESS if len(same) >= per_process else None
        places = self.places.get(capability)
        if places is not None and not self._grant_of(source.org).priority:
            without = [p for p in same if not self._grant_of(p.source.tunnel.org).priority]
            if sum(p.source.tunnel.org == source.org for p in without) >= places.per_org:
                refusal = PAIR_CAP_ORGANIZATION
            elif len(without) >= per_process - places.reserved:
                refusal = PAIR_CAP_PROCESS
        if refusal is not None:
            metrics = getattr(source, "metrics", None)
            if metrics is not None:
                metrics.pair_refused("organization" if refusal == PAIR_CAP_ORGANIZATION else "relay")
            raise DirectedStreamError(refusal)
        for tunnel in (source, destination):
            if len(self._pairs_on(tunnel, capability)) >= per_tunnel:
                raise DirectedStreamError(PAIR_CAP_TUNNEL)

        pair = _Pair(
            self, source, destination, request["operation_id"],
            request["claimed_machine_pub"], capability,
        )
        self._pairs[pair.pair_id] = pair
        for leg in pair.legs:
            leg.tunnel.raw_streams[leg.channel_id] = leg
        try:
            for leg in pair.legs:
                peer = leg.peer
                await leg.tunnel.send_frame(FRAME_OPEN, leg.channel_id, build_fleet_open(
                    pair_id=pair.pair_id, leg_nonce=leg.nonce, role=leg.role,
                    operation_id=pair.operation_id,
                    peer_persona_pub=peer.tunnel.persona_pub,
                    peer_machine=peer.tunnel.machine,
                    kind=KIND_FOR_CAPABILITY[capability],
                    # The hint travels to the DESTINATION only: it is the
                    # source's claim about itself.
                    claimed_machine_pub=(
                        pair.claimed_machine_pub
                        if leg.role == ROLE_DESTINATION else None
                    ),
                ))
        except Exception as exc:
            self._close(pair, CLOSED_TUNNEL_LOSS, RESET_TUNNEL_LOSS, by=None)
            raise DirectedStreamError(PAIR_OPEN_DELIVERY_FAILED) from exc
        pair.task = asyncio.create_task(self._run_pair(pair))
        return {
            "pair_id": pair.pair_id,
            "channel_id": pair.source.channel_id.hex(),
            "leg_nonce": pair.source.nonce,
        }

    async def _run_pair(self, pair: _Pair) -> None:
        """Wait for both open-oks, re-validate, then READY both legs."""
        try:
            try:
                deadline = asyncio.get_event_loop().time() + self.open_deadline
                while not (pair.source.accepted and pair.destination.accepted):
                    remaining = deadline - asyncio.get_event_loop().time()
                    if remaining <= 0:
                        raise asyncio.TimeoutError
                    pair.accepted_event.clear()
                    await asyncio.wait_for(pair.accepted_event.wait(), remaining)
            except asyncio.TimeoutError:
                self._close(pair, CLOSED_OPEN_TIMEOUT, RESET_TIMEOUT, by=None)
                return
            if pair.done:
                return
            reason = pair.state.activate(self.hub)
            if reason != PAIR_OK:
                self._close(pair, reason, RESET_ROUTE_RELEASED, by=None)
                return
            self._grant(pair)
            # Each leg's send window is the PEER's granted offer.
            pair.source.send_window = FleetWindow(
                pair.destination.offered_bytes, pair.destination.offered_slots)
            pair.destination.send_window = FleetWindow(
                pair.source.offered_bytes, pair.source.offered_slots)
            # Destination first: the responder is ready before the initiator
            # is told it may send its hello. Either order is safe (receiving
            # is legal from open-ok), this one just avoids the common wait.
            for leg in (pair.destination, pair.source):
                if pair.done:
                    return
                peer = leg.peer
                try:
                    await leg.tunnel.send_frame(
                        FRAME_STREAM_CTRL, leg.channel_id, build_fleet_ready(
                            pair_id=pair.pair_id,
                            source_nonce=pair.source.nonce,
                            destination_nonce=pair.destination.nonce,
                            bytes_=peer.offered_bytes, slots=peer.offered_slots,
                        ),
                    )
                except Exception:
                    self._close(
                        pair, CLOSED_READY_DELIVERY_FAILED, RESET_TUNNEL_LOSS,
                        by=None, dead=leg,
                    )
                    return
                leg.ready_sent = True
                pair.state.ready_enqueued(leg.tunnel)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("directed pair setup failed pair=%s", pair.pair_id[:8])
            self._close(pair, CLOSED_PROTOCOL, RESET_PROTOCOL, by=None)

    def _grant_of(self, org: str) -> Grant:
        try:
            return self.grants(org)
        except Exception:
            logger.exception("directed grant lookup failed org=%s", org[:12])
            return DEFAULT_GRANT

    def _grant(self, pair: _Pair) -> None:
        """Clamp both legs' offers to the organization's grant (and to the
        default toward a leg on code that predates grants), charging what
        exceeds the default to the process's priority budget; past the
        budget the pair gets the default grant."""
        org = pair.source.tunnel.org

        def clamp(grant: Grant) -> int:
            for leg in pair.legs:
                leg.offered_bytes = min(leg.offered_bytes, grant.window_bytes)
                leg.offered_slots = min(leg.offered_slots, grant.window_slots)
            return sum(max(0, leg.offered_bytes - FLEET_STREAM_GRANT_BYTES)
                       for leg in pair.legs)

        grant = self._grant_of(org)
        places = self.places.get(pair.capability)
        if not grant.priority and places is not None:
            grant = replace(grant, window_bytes=min(grant.window_bytes, places.window_bytes))
        clamp(grant)
        # A leg whose code predates grants refuses a READY window above the
        # default: never send it one. Its READY carries its peer's offer.
        for leg in pair.legs:
            if CAP_FLEET_GRANTS not in (leg.tunnel.caps or ()):
                peer = leg.peer
                peer.offered_bytes = min(peer.offered_bytes, WIRE_DEFAULT.window_bytes)
                peer.offered_slots = min(peer.offered_slots, WIRE_DEFAULT.window_slots)
        extra = sum(max(0, leg.offered_bytes - FLEET_STREAM_GRANT_BYTES)
                    for leg in pair.legs)
        if extra and self._priority_custody + extra > self.priority_custody_bytes:
            logger.warning(
                "directed priority budget full pair=%s org=%s held=%d: default grant",
                pair.pair_id[:8], org[:12], self._priority_custody)
            extra = clamp(WIRE_DEFAULT)
        pair.priority_custody = extra
        self._priority_custody += extra

    # -- teardown -----------------------------------------------------------

    def _close(self, pair: _Pair, reason: str, code: int, *,
               by: Optional[_Leg], dead: Optional[_Leg] = None) -> None:
        """Terminate *pair* once. *by* is the leg whose event caused it
        (fenced by pinned tunnel identity through DirectedPair.close);
        *dead* is a leg whose tunnel is known gone, so no reset is sent
        there. Resources are released exactly once, whatever ended the
        pair."""
        pair.state.close(by.tunnel if by is not None else None, reason)
        if not pair.state.claim_cleanup():
            return
        pair.done = True
        pair.closed_reason = reason
        self._priority_custody -= pair.priority_custody
        pair.priority_custody = 0
        pair.accepted_event.set()
        self._pairs.pop(pair.pair_id, None)
        if pair.task is not None and pair.task is not asyncio.current_task():
            pair.task.cancel()
        for leg in pair.legs:
            if leg.tunnel.raw_streams.get(leg.channel_id) is leg:
                del leg.tunnel.raw_streams[leg.channel_id]
            leg.outbound.clear()
            leg.queued_bytes = 0
            leg.queued_slots = 0
            if leg is dead:
                continue
            # The leg that reset us already knows; everyone else is told
            # with the code we were given. Best effort: its tunnel may be
            # dying too.
            if leg is by and reason == CLOSED_PEER_RESET:
                continue
            self._spawn(self._send_reset(leg, code))
        self._reap_scheduler(pair.source.tunnel)
        self._reap_scheduler(pair.destination.tunnel)

    async def _send_reset(self, leg: _Leg, code: int) -> None:
        with contextlib.suppress(Exception):
            await leg.tunnel.send_frame(
                FRAME_STREAM_CTRL, leg.channel_id, build_ctrl_reset(code))

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    # -- scheduling ---------------------------------------------------------

    def _wake(self, tunnel: "Tunnel") -> None:
        scheduler = self._schedulers.get(id(tunnel))
        if scheduler is None:
            scheduler = _TunnelScheduler(self, tunnel)
            self._schedulers[id(tunnel)] = scheduler
        scheduler.wake.set()

    def _reap_scheduler(self, tunnel: "Tunnel") -> None:
        if self._pairs_on(tunnel):
            return
        scheduler = self._schedulers.pop(id(tunnel), None)
        if scheduler is not None and scheduler.task is not asyncio.current_task():
            scheduler.task.cancel()

    async def close_all(self) -> None:
        """Process shutdown: terminate every pair and scheduler."""
        for pair in list(self._pairs.values()):
            self._close(pair, CLOSED_TUNNEL_LOSS, RESET_TUNNEL_LOSS, by=None)
        for scheduler in list(self._schedulers.values()):
            scheduler.task.cancel()
        self._schedulers.clear()
        tasks = list(self._background)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
