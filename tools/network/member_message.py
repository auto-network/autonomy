"""member-message/1: the organization scope of the one peer session.

A co-member's dashboard reaches a session on this machine over the same peer
session the operator's own machines use (``session_control``,
graph://9642ab99-bae T3): one connection per (serving machine, organization),
id-tagged requests, chunked replies, the broker that hands each request to
the dashboard over its local stream. Only the parameters below differ, and
:class:`OrgScope` carries them:

* the pairs ride the ORGANIZATION tunnel under their own relay capability
  (``member-message/1``, graph://bace7454-c77 part 1), addressed to the exact
  (persona, serving machine) slot of the member;
* inside the pair the ORG hello runs -- the persona certificate over the
  serving machine key plus the membership proof against the adopted
  checkpoint, mutual, exactly what the organization sync responder serves
  (fleet_relay_carrier);
* on every request the serving side admits only a CONFIRMED current member,
  and the dashboard receives WHO the hello proved: the organization, the
  persona and the serving machine, never a claim from the body.

The relay and the connector never read the body: what it carries (a sealed,
signed message) is the dashboard's to build and to open (part 3). Every
failure is a typed refusal record, never a hang.
"""

from __future__ import annotations

import logging
from typing import Optional

from tools.network.relaykit.channel import HandshakeError
from tools.network.session_control import (
    Scope,
    SessionControlError,
)

logger = logging.getLogger(__name__)

# Typed refusals, as the session-control ones: each names its check.
NOT_NEGOTIATED = "member-message-not-negotiated"     # the relay offered no member-message/1 on this tunnel
UNARMED = "member-message-unarmed"                   # no fleet runtime armed in this process
NO_ORG_CHANNEL = "member-message-no-org-channel"     # this process holds no org hello for the organization
NOT_ORG_ADMITTED = "member-message-not-org-admitted" # the pair was not admitted by the org hello
NOT_A_MEMBER = "member-message-not-a-member"         # the pair was not admitted by this organization's hello
WRONG_MEMBER = "member-message-wrong-member"         # the target's hello proved a persona other than the one addressed
ORG_HELLO_REFUSED = "member-message-org-hello-refused" # the target's org hello check refused ours (detail names it)
FAILED = "member-message-failed"                     # an exception no path above names

#: Refusal codes a peer may report in place of its hello (see
#: session_control._send_refusal): recognised, others fold to peer-refused.
PEER_REFUSAL_CODES = frozenset({UNARMED, NO_ORG_CHANNEL, NOT_ORG_ADMITTED, NOT_A_MEMBER, ORG_HELLO_REFUSED})


class MemberMessageError(SessionControlError):
    """A member-message refusal decided here (``refusal`` names it)."""


def org_authenticator(runtime, genesis: str):
    """The org hello authenticator this ARMED process holds for the
    organization *genesis*, or a typed refusal."""
    scheduler = getattr(runtime, "scheduler", None)
    if scheduler is None:
        raise MemberMessageError(UNARMED, "this process is not armed")
    resolver = getattr(scheduler, "_org_channel_for_genesis", None)
    channel = resolver(genesis) if resolver is not None else None
    if channel is None:
        raise MemberMessageError(
            NO_ORG_CHANNEL, f"no organization channel for {genesis[:12]} in this process")
    return channel


class OrgScope(Scope):
    """An organization's scope of the peer session. *genesis* names the
    organization a caller addresses; the serving side's instance
    (:data:`ORG_SERVING`) has none, because the org hello says which
    organization each pair was admitted in."""

    adapter = "member_streams"
    inbound = "member-message"
    not_negotiated = NOT_NEGOTIATED
    peer_refusal_codes = PEER_REFUSAL_CODES
    failed = FAILED
    hello_refused = ORG_HELLO_REFUSED

    def __init__(self, genesis: Optional[str]):
        self.genesis = genesis
        self.name = genesis or "organization"

    def authenticator(self, runtime):
        return org_authenticator(runtime, self.genesis)

    async def slot(self, connector, runtime, machine_pub: str, persona_pub: Optional[str],
                   timeout: float, resolve_slot=None) -> tuple[str, str]:
        # The member's slot is named outright by the roster row the
        # dashboard addressed: its persona and serving machine.
        if not persona_pub:
            raise MemberMessageError(WRONG_MEMBER, "no member persona addressed")
        return persona_pub, machine_pub

    def reached(self, authenticator, machine_pub: str) -> Optional[str]:
        # The hello proved the machine (expected_machine_pub); this is the
        # persona it proved for that machine.
        admitted = authenticator.admitted(machine_pub)
        return admitted.persona_pub if admitted is not None else None

    def check_target(self, reached: Optional[str], persona_pub: Optional[str]) -> None:
        if reached is None or reached != persona_pub:
            raise MemberMessageError(
                WRONG_MEMBER, "the target's hello proved a persona other than the one addressed")

    def serving(self, runtime) -> dict:
        scheduler = getattr(runtime, "scheduler", None)
        if scheduler is None:
            raise MemberMessageError(UNARMED, "this process is not armed")
        return {"authenticator": scheduler.authenticator,
                "org_channel_for": scheduler._org_channel_for_genesis}

    def admit(self, runtime, client_pub: str, extra: dict) -> dict:
        # Only the org hello admits a member's request: a personal-roster
        # hello (the operator's own machine) has session control for that,
        # and a follow admission never reaches a pair.
        admitted_org = extra.get("admitted_org")
        if admitted_org is None:
            raise MemberMessageError(
                NOT_ORG_ADMITTED, "the pair was not admitted by the organization hello")
        scheduler = getattr(runtime, "scheduler", None)
        if scheduler is None:
            raise MemberMessageError(UNARMED, "this process is not armed")
        channel = scheduler._org_channel_for_genesis(admitted_org)
        peer = channel.admitted(client_pub) if channel is not None else None
        # Membership was decided at this connection's org hello, and only
        # there (operator ruling, 2026-11-23): a request on an admitted
        # connection is not checked again. A member removed since its hello
        # is refused at its next hello.
        if peer is None:
            raise MemberMessageError(
                NOT_A_MEMBER, "the peer was not admitted by this organization's hello")
        # Asked for every request, and every few seconds while the pair stands
        # (session_control._close_revoked): a computer its member has removed
        # meanwhile is let go.
        try:
            channel.authorize(client_pub)
        except HandshakeError as exc:
            raise MemberMessageError(NOT_A_MEMBER, str(exc)) from exc
        return {"org": admitted_org, "persona_pub": peer.persona_pub}


#: The organization connector's serving scope.
ORG_SERVING = OrgScope(None)
