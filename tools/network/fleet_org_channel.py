"""Member-gated admission for an organization's sync scope (auto-coea3).

The personal fleet handshake (fleet_sync_channel) is signed over one
operator's personal root and authorizes a machine against that operator's
roster; two members of one organization share neither, so an org scope is
admitted by the ORG HELLO defined here instead:

    {v, org, machine_pub, eph_pub, persona_cert, ts, sig}

- ``org`` is the organization's genesis id; the signed payload and the
  transcript are bound to it and to the per-connection session.
- ``persona_cert`` is an idkit certificate issued by the member persona to
  the machine key: scope ``fleet:sync``, subject ``("persona", persona)``,
  org = genesis. Its chain proves which persona the dialling machine speaks
  for.
- ``ts`` gives ±clock.MAX_CLOCK_SKEW freshness (the registry's rule); the
  ephemeral key binds the channel to the party that produced the hello.
- ``sig`` is the machine key's signature over the domain-separated payload.

Membership is decided from THIS node's own organization ledger: the peer's
persona must be in the member list of this node's fold of its complete
ledger (``org_member_channel.member_list``). No membership checkpoint is
consulted here: a dashboard has the ledger and verifies membership by it;
checkpoints exist for the registry, which holds none.

- Membership is checked once per connection, at the hello (operator
  decision 2, 2026-11-23). After the hello, ``authorize`` checks only that
  the machine was admitted: a member removed while connected keeps that
  connection until it closes and is refused at its next hello. Nothing
  after the hello reads the ledger.
- A hello is refused "not a member" when the peer's persona is not in the
  list, and "no ledger" when this node holds none for the organization.
  Nothing raises out of the hello other than a typed HandshakeError.
- A hello under this computer's OWN persona is refused, whichever side it
  comes from: a person's computers reach each other by the personal route,
  which asks their roster every time.
- A computer its member has removed is refused (``ended``: the rows their
  persona signed, autonomy.org.ended-computer), and let go within seconds
  when that row arrives while it is connected.
- Admission is mutual: the server answers with the same fields for its own
  persona plus ``client_machine_pub``. Every check fails with a typed
  HandshakeError naming the check.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from tools.network.idkit import DelegationCert, IdkitError, KeyPair, canonical_json
from tools.network.idkit.keys import verify_signature
from tools.network.idkit.verify import verify_chain
from tools.network.relaykit.channel import HandshakeError

from tools.network import clock

ORG_HANDSHAKE_VERSION = 2
ORG_HANDSHAKE_DOMAIN = b"autonomy.network.fleet-org-channel.handshake.v2\n"
ORG_SYNC_SCOPE = "fleet:sync"
#: How often a standing connection's computer is looked up among the removed.
ENDED_RECHECK_S = 5.0
#: Close code for a peer whose persona is not a member in this node's own
#: ledger (the registry's CLOSE_MEMBERSHIP_STALE, tools/network/registry/relay.py).
CLOSE_MEMBERSHIP_STALE = 4417
#: A client hello's ephemeral key is remembered this long: a captured hello
#: replayed inside the ts freshness window is refused by it, and one that
#: arrives later is refused by the ts check.
HELLO_REPLAY_MEMORY_S = 2 * clock.MAX_CLOCK_SKEW
ORG_EPOCH_DOMAIN = b"autonomy.network.fleet-sync.org-epoch.v1\n"
ORG_PEER_STATE_DOMAIN = b"autonomy.network.fleet-sync.org-peer-state.v1\n"


def org_epoch(org: str) -> str:
    """The org scope's wire epoch: the organization, in the 64-hex shape
    every roster_epoch field and validator already accepts. It rides the org
    scope's pull request, done frame and checkpoint manifest in place of the
    personal roster hash, which two members of one organization compute
    differently by construction. The same on every member's machine, so it
    never differs between two members; admission is the hello's."""
    return hashlib.sha256(
        ORG_EPOCH_DOMAIN + canonical_json({"org": org})
    ).hexdigest()


def org_state_key(org: str) -> str:
    """The org scope's fleet_sync_peer_state key (design §2): the org id
    alone, so per-peer state is keyed by (machine pair, org) and a
    membership change -- join, leave, removal, rekey -- neither changes the
    key nor forces a re-checkpoint."""
    return hashlib.sha256(
        ORG_PEER_STATE_DOMAIN + canonical_json({"org": org})
    ).hexdigest()

ORG_CLIENT_FIELDS = frozenset({
    "v", "org", "machine_pub", "eph_pub", "persona_cert",
    "ts", "addresses", "sig",
})
#: Bound on the addresses a client hello may introduce (fleet_direct_config
#: MAX_ADVERTISE_ADDRS).
MAX_HELLO_ADDRESSES = 8
#: The server answers with its own persona; it introduces no
#: addresses (the client dialled it) and names the client machine instead.
ORG_SERVER_FIELDS = (ORG_CLIENT_FIELDS - {"addresses"}) | {"client_machine_pub"}


def _hex64(value: object, what: str) -> str:
    if (
        not isinstance(value, str) or len(value) != 64
        or any(ch not in "0123456789abcdef" for ch in value)
    ):
        raise HandshakeError(f"{what} must be 64 lowercase hex chars")
    return value


def _parse(raw: object, fields: frozenset[str], what: str) -> dict[str, Any]:
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = bytes(raw).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HandshakeError(f"{what} is not valid UTF-8") from exc
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise HandshakeError(f"{what} is not valid JSON") from exc
    if not isinstance(data, dict) or set(data) != fields:
        raise HandshakeError(f"{what} must carry exactly {sorted(fields)}")
    if data["v"] != ORG_HANDSHAKE_VERSION:
        raise HandshakeError(f"unsupported {what} version: {data['v']!r}")
    if not isinstance(data["org"], str) or not data["org"]:
        raise HandshakeError(f"{what} org must be a non-empty string")
    _hex64(data["machine_pub"], f"{what} machine_pub")
    _hex64(data["eph_pub"], f"{what} eph_pub")
    if not isinstance(data["persona_cert"], dict):
        raise HandshakeError(f"{what} persona_cert must be an object")
    if type(data["ts"]) is not int:
        raise HandshakeError(f"{what} ts must be an integer")
    if "addresses" in fields:
        addresses = data["addresses"]
        if (
            not isinstance(addresses, list) or len(addresses) > MAX_HELLO_ADDRESSES
            or any(
                not isinstance(a, str) or not a or len(a) > 256
                or not (a.startswith("ws://") or a.startswith("wss://"))
                for a in addresses
            )
        ):
            raise HandshakeError(
                f"{what} addresses must be at most {MAX_HELLO_ADDRESSES} ws:// or wss:// URLs"
            )
    if not isinstance(data["sig"], str):
        raise HandshakeError(f"{what} sig must be a string")
    if "client_machine_pub" in fields:
        _hex64(data["client_machine_pub"], f"{what} client_machine_pub")
    return data


def _eph_pub(private_key: X25519PrivateKey) -> str:
    return private_key.public_key().public_bytes_raw().hex()


def _payload(side: str, **fields: Any) -> bytes:
    return ORG_HANDSHAKE_DOMAIN + canonical_json(
        {"v": ORG_HANDSHAKE_VERSION, "side": side, **fields}
    )


def _transcript(*, org: str, session: str, client_machine_pub: str,
                client_eph: str, server_machine_pub: str, server_eph: str) -> bytes:
    return hashlib.sha256(ORG_HANDSHAKE_DOMAIN + canonical_json({
        "v": ORG_HANDSHAKE_VERSION, "org": org, "session": session,
        "client_machine_pub": client_machine_pub, "client_eph": client_eph,
        "server_machine_pub": server_machine_pub, "server_eph": server_eph,
    })).digest()


#: The FleetHandshakeRefused code (fleet_sync_channel) for a server hello
#: from a different machine than the one dialled. It says nothing about
#: either side's membership, so note_refusal does not rotate on it: a
#: candidate address that reaches another machine, such as a container
#: bridge address a machine auto-detects and advertises, must not move a
#: pair off a root both hold.
REFUSAL_UNEXPECTED_MACHINE = "peer-server-unexpected-machine"


class MembershipStaleError(HandshakeError):
    """The peer's persona is not a member in this node's own fold of its
    ledger: the hello is refused (close code CLOSE_MEMBERSHIP_STALE where a
    transport closes on it). This is how a removal, once folded here, takes
    effect: at the removed member's next hello."""

    close_code = CLOSE_MEMBERSHIP_STALE


@dataclass(frozen=True)
class AdmittedPeer:
    machine_pub: str
    persona_pub: str
    #: Addresses the peer introduced itself at in its client hello (signed
    #: by its machine key), or () for a server-side peer. Sync is pull-only,
    #: so this is how the machine that is dialled first learns where to
    #: dial back; a hint only, superseded by the peer's replicated
    #: reachability row (auto-mldvv) once that has crossed.
    addresses: tuple[str, ...] = ()


class OrgFleetAuthenticator:
    """Org-scope admission for one endpoint: this machine's own persona
    certificate, and verification of a peer's against this node's own
    ledger.

    ``ledger_members()`` returns the member persona keys of this node's
    fold of its complete organization ledger, or None when this node holds
    no ledger for the organization (then every peer is refused at the
    hello: there is nothing to decide membership from). It is consulted at
    the hello and in discovery only, never per served message.
    """

    def __init__(
        self,
        machine_key: KeyPair,
        *,
        org: str,
        persona_cert: DelegationCert,
        ledger_members: Callable[[], Iterable[str] | None],
        now: Callable[[], float] = time.time,
        advertised_addresses: Callable[[], Sequence[str]] | None = None,
        ended: Callable[[str, str], bool] | None = None,
    ) -> None:
        if not isinstance(org, str) or not org:
            raise HandshakeError("org must be a non-empty string")
        self.machine_key = machine_key
        self.machine_pub = machine_key.public_hex
        self.org = org
        self.persona_cert = persona_cert
        self.persona_pub = str(persona_cert.subject.id)
        self._ledger_members = ledger_members
        #: ``ended(machine_pub, persona_pub)``: whether that member has removed
        #: that computer of theirs (autonomy.org.ended-computer). Asked at the
        #: hello, and again while a connection stands, every ENDED_RECHECK_S
        #: (:meth:`authorize`). One that cannot answer refuses.
        self._ended = ended
        self._ended_asked: dict[str, float] = {}
        #: This machine's dialable addresses, introduced in its client hello.
        self._advertised = advertised_addresses
        self._now = now
        #: machine_pub -> AdmittedPeer for peers this endpoint admitted.
        self._admitted: dict[str, AdmittedPeer] = {}
        #: Observability (auto-qrmlg.2): per peer, the last completed hello
        #: and the last refusal; plus the last failed dial (not a refusal).
        self._last_completed: dict[str, dict[str, Any]] = {}
        self._last_refused: dict[str, dict[str, Any]] = {}
        self._last_dial_error: dict[str, Any] | None = None
        #: Client hello ephemeral keys seen recently (replay refusal).
        self._seen_client_eph: dict[str, float] = {}

    def _verify_peer(self, data: dict[str, Any], what: str) -> str:
        """Every admission check, in order; returns the peer's persona."""
        if data["org"] != self.org:
            raise HandshakeError(f"{what} is for another organization")
        try:
            cert = DelegationCert.from_dict(data["persona_cert"])
        except (IdkitError, ValueError, TypeError, KeyError) as exc:
            raise HandshakeError(f"{what} persona_cert is malformed: {exc}") from exc
        if cert.org != self.org:
            raise HandshakeError(f"{what} persona_cert is for another organization")
        if cert.subject.kind != "persona":
            raise HandshakeError(f"{what} persona_cert subject must be a persona")
        persona_pub = _hex64(cert.subject.id, f"{what} persona")
        if persona_pub == self.persona_pub:
            raise HandshakeError(f"{what} is of this computer's own person: their computers come by the personal route")
        try:
            verified = verify_chain(
                cert, persona_pub, org=self.org, now=int(self._now()),
                required_scope=ORG_SYNC_SCOPE,
            )
        except IdkitError as exc:
            raise HandshakeError(f"{what} persona_cert chain failed: {exc}") from exc
        if verified.leaf_pub != data["machine_pub"]:
            raise HandshakeError(f"{what} persona_cert names another machine")
        if abs(int(self._now()) - data["ts"]) > clock.MAX_CLOCK_SKEW:
            raise HandshakeError(
                f"{what} ts outside ±{clock.MAX_CLOCK_SKEW}s freshness window"
            )
        self._require_current_member(persona_pub, what)
        if self._ended is not None:
            try:
                ended = self._ended(data["machine_pub"], persona_pub)
            except Exception as exc:  # noqa: BLE001 -- unknown is no admission
                raise HandshakeError(f"{what}: whether this computer was removed can't be read: {exc}") from exc
            if ended:
                raise HandshakeError(f"{what} is from a computer its member has removed")
        return persona_pub

    def _require_current_member(self, persona_pub: str, what: str) -> None:
        """The hello's membership check (never called after the hello)."""
        member = self.is_member(persona_pub)
        if member is None:
            raise HandshakeError(
                f"{what}: no ledger: this node holds no ledger for the organization "
                "to decide membership from")
        if member is False:
            raise MembershipStaleError(
                f"{what} persona is not a member in this node's ledger")

    def _refuse_replay(self, client_eph: str) -> None:
        """A client hello carries a fresh ephemeral key by construction; one
        seen before is a replayed capture, refused before any other check.
        (Its signature would still bind a replay to the original session id,
        which the client chooses, so binding alone is not freshness.)"""
        now = self._now()
        expired = [k for k, until in self._seen_client_eph.items() if until <= now]
        for key in expired:
            del self._seen_client_eph[key]
        if client_eph in self._seen_client_eph:
            raise HandshakeError("ORG_CLIENT_HELLO is a replayed capture (eph_pub seen before)")
        self._seen_client_eph[client_eph] = now + HELLO_REPLAY_MEMORY_S

    def _own_fields(self) -> dict[str, Any]:
        """This machine's hello fields."""
        return {
            "persona_cert": self.persona_cert.to_dict(),
            "ts": int(self._now()),
        }

    def _completed(self, peer_machine: str) -> None:
        self._last_completed[peer_machine] = {
            "peer": peer_machine, "at": int(self._now()),
        }

    def note_refusal(self, peer_machine: str, error: object) -> None:
        """This machine's own hello to *peer_machine* did not complete: a
        typed refusal (HandshakeError: the peer answered and refused) is
        reported as a refusal; a failed dial tested nothing and is reported
        as a dial error."""
        if isinstance(error, HandshakeError):
            self._last_refused[peer_machine] = {
                "peer": peer_machine, "error": str(error)[:200], "at": int(self._now()),
            }
        else:
            self._last_dial_error = {
                "peer": peer_machine, "error": f"{type(error).__name__}: {error}"[:200],
                "at": int(self._now()),
            }

    def hello_state(self) -> dict[str, Any]:
        """For the org sync report: per peer the last hello that completed
        and the last refusal, and whether any peer has refused this node's
        hello since the last completion with it."""
        peers: dict[str, dict[str, Any]] = {}
        for machine in set(self._last_completed) | set(self._last_refused):
            completed = self._last_completed.get(machine)
            refused = self._last_refused.get(machine)
            peers[machine] = {
                "last_completed": dict(completed) if completed else None,
                "last_refused": dict(refused) if refused else None,
                "stuck": refused is not None and (
                    completed is None or refused["at"] >= completed["at"]
                ),
            }
        members = self.members()
        return {
            "ledger_members": None if members is None else len(set(members)),
            "peers": peers,
            "stuck": any(entry["stuck"] for entry in peers.values()),
            "last_dial_error": dict(self._last_dial_error) if self._last_dial_error else None,
        }

    # -- handshake ------------------------------------------------------

    def build_client_hello(
        self, session: str, *, peer: str | None = None,
    ) -> tuple[X25519PrivateKey, bytes]:
        """*peer* is the machine being dialled (kept for callers; the hello
        is the same for every peer)."""
        private_key = X25519PrivateKey.generate()
        eph_pub = _eph_pub(private_key)
        own = self._own_fields()
        addresses: list[str] = []
        if self._advertised is not None:
            try:
                addresses = list(dict.fromkeys(self._advertised()))[:MAX_HELLO_ADDRESSES]
            except Exception:
                addresses = []
        body = {
            "v": ORG_HANDSHAKE_VERSION, "org": self.org,
            "machine_pub": self.machine_pub, "eph_pub": eph_pub, **own,
            "addresses": addresses,
        }
        body["sig"] = self.machine_key.sign_hex(_payload(
            "client", org=self.org, session=session, machine_pub=self.machine_pub,
            eph_pub=eph_pub, **own, addresses=addresses,
        ))
        return private_key, canonical_json(body)

    def accept_client(
        self, raw: object, *, session: str
    ) -> tuple[str, X25519PrivateKey, bytes, bytes]:
        data = _parse(raw, ORG_CLIENT_FIELDS, "ORG_CLIENT_HELLO")
        client_pub = data["machine_pub"]
        self._refuse_replay(data["eph_pub"])
        persona_pub = self._verify_peer(data, "ORG_CLIENT_HELLO")
        try:
            verify_signature(client_pub, data["sig"], _payload(
                "client", org=self.org, session=session, machine_pub=client_pub,
                eph_pub=data["eph_pub"], persona_cert=data["persona_cert"],
                ts=data["ts"], addresses=data["addresses"],
            ))
        except IdkitError as exc:
            raise HandshakeError(f"client machine proof failed: {exc}") from exc
        self._admitted[client_pub] = AdmittedPeer(
            client_pub, persona_pub, tuple(data["addresses"]),
        )
        self._completed(client_pub)
        private_key = X25519PrivateKey.generate()
        server_eph = _eph_pub(private_key)
        own = self._own_fields()
        body = {
            "v": ORG_HANDSHAKE_VERSION, "org": self.org,
            "machine_pub": self.machine_pub, "eph_pub": server_eph,
            "client_machine_pub": client_pub, **own,
        }
        body["sig"] = self.machine_key.sign_hex(_payload(
            "server", org=self.org, session=session, client_machine_pub=client_pub,
            client_eph=data["eph_pub"], machine_pub=self.machine_pub,
            eph_pub=server_eph, **own,
        ))
        transcript = _transcript(
            org=self.org, session=session, client_machine_pub=client_pub,
            client_eph=data["eph_pub"], server_machine_pub=self.machine_pub,
            server_eph=server_eph,
        )
        return client_pub, private_key, canonical_json(body), transcript

    def verify_server(
        self, raw: object, *, session: str, client_eph: str, expected_machine_pub: str,
    ) -> tuple[str, bytes]:
        data = _parse(raw, ORG_SERVER_FIELDS, "ORG_SERVER_HELLO")
        if data["client_machine_pub"] != self.machine_pub:
            raise HandshakeError("server hello names another client machine")
        if data["machine_pub"] != expected_machine_pub:
            from tools.network.fleet_sync_channel import FleetHandshakeRefused

            raise FleetHandshakeRefused(
                REFUSAL_UNEXPECTED_MACHINE, "server hello is from an unexpected machine")
        persona_pub = self._verify_peer(data, "ORG_SERVER_HELLO")
        try:
            verify_signature(data["machine_pub"], data["sig"], _payload(
                "server", org=self.org, session=session,
                client_machine_pub=self.machine_pub, client_eph=client_eph,
                machine_pub=data["machine_pub"], eph_pub=data["eph_pub"],
                persona_cert=data["persona_cert"], ts=data["ts"],
            ))
        except IdkitError as exc:
            raise HandshakeError(f"server machine proof failed: {exc}") from exc
        # A server hello introduces no addresses; keep the ones this peer
        # gave us in its own client hello, if it has dialled us before.
        known = self._admitted.get(data["machine_pub"])
        self._admitted[data["machine_pub"]] = AdmittedPeer(
            data["machine_pub"], persona_pub,
            known.addresses if known is not None else (),
        )
        self._completed(data["machine_pub"])
        return data["eph_pub"], _transcript(
            org=self.org, session=session, client_machine_pub=self.machine_pub,
            client_eph=client_eph, server_machine_pub=data["machine_pub"],
            server_eph=data["eph_pub"],
        )

    # -- membership (the hello and discovery) and per-message authorization --

    def members(self) -> frozenset[str] | None:
        """This node's member list for the organization, or None when it
        holds no ledger, or the ledger cannot be read (logged). Never
        raises: a hello or a discovery round treats None as "cannot tell"."""
        import logging

        try:
            members = self._ledger_members()
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "org %s: member list unavailable: %s: %s",
                self.org[:12], type(exc).__name__, exc)
            return None
        return None if members is None else frozenset(members)

    async def refresh_members(self) -> None:
        """Bring the member list up to date on a worker thread, so the hello
        that follows on the event loop finds it current (a rebuild after a
        ledger write never runs on the loop). Never raises."""
        import asyncio

        await asyncio.to_thread(self.members)

    def is_member(self, persona_pub: str) -> bool | None:
        """Whether *persona_pub* is a member in this node's own fold of its
        organization ledger; None when this node holds no (readable) ledger
        for it. Never raises."""
        members = self.members()
        if members is None:
            return None
        return persona_pub in members

    def admitted(self, machine_pub: str) -> AdmittedPeer | None:
        return self._admitted.get(machine_pub)

    def authorize(self, machine_pub: str) -> None:
        """Called per served message and per received frame (the same call
        sites dispatch to the personal fleet's roster check): the peer must
        have been admitted by a hello on this endpoint. Membership was
        decided at that hello; nothing here reads the ledger (operator
        decision 2, 2026-11-23). A computer its member removes meanwhile is
        let go within ENDED_RECHECK_S."""
        peer = self._admitted.get(machine_pub)
        if peer is None:
            raise HandshakeError("machine is not admitted to this organization's scope")
        if self._ended is None:
            return
        # A clock set back doesn't put the question off.
        if 0 <= self._now() - self._ended_asked.get(machine_pub, float("-inf")) < ENDED_RECHECK_S:
            return
        try:
            ended = self._ended(machine_pub, peer.persona_pub)
        except Exception as exc:  # noqa: BLE001 -- unknown is no admission
            raise HandshakeError(f"whether this computer was removed can't be read: {exc}") from exc
        self._ended_asked[machine_pub] = self._now()
        if ended:
            self._admitted.pop(machine_pub, None)
            raise HandshakeError("this computer's member has removed it")

    def admitted_addresses(self) -> dict[str, tuple[str, ...]]:
        """machine_pub -> addresses for every admitted peer that introduced
        any and whose persona is in this node's member list (every such
        peer while the list cannot be read: the next hello decides)."""
        members = self.members()
        out: dict[str, tuple[str, ...]] = {}
        for peer in self._admitted.copy().values():
            if not peer.addresses:
                continue
            if members is not None and peer.persona_pub not in members:
                continue
            out[peer.machine_pub] = peer.addresses
        return out
