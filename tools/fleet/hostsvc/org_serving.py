"""The host service serves each organization it joined, over that
organization's member channel (auto-yhsbs.3; decision note graph://d8214670-eb6
§10 "Channel" and "Calls"; scenario Q1).

For each organization ``join.joined()`` lists, the host:

* derives its persona and serving key (``identity``), and mints its own
  ``fleet:sync`` (persona -> serving key) and ``tunnel:serve`` (persona -> a
  fresh delegate held in memory only) certificates
  (``tools/network/org_serving_certs``), renewing them by the dashboard's own
  rule (``needs_renewal``), checked at start and daily;
* arms the organization hello from those and its own ledger
  (``tools/network/org_member_channel``: the membership logic every
  dashboard uses, over :class:`LedgerSource`), with no personal-fleet runtime;
* runs a relay connector on the organization's registry relay offering
  ``member-message/1`` and ``fleet-directed-stream/1`` (the host's fleet sync,
  fleet_runtime), and answers each request's ``api`` op by
  dispatching it into the host's own session app in-process
  (:class:`AppLink`): no listener, port or relay capability is added;
* keeps its copy of the organization's ledger current (auto-jydk0): when the
  registry's checkpoint names a ledger head this host does not hold, the
  rider first pulls the events from a live member's dashboard over the same
  channel (:meth:`HostOrgServing.pull_ledger`), verified as the join
  verified them.

A member's dashboard reaching the host this way is an ``org`` caller of that
organization (``remote_api.RemoteCaller``); the host's routes take it and
check it against their own records (``session_api.HOST_CALLERS``).
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import time
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

#: How often the certificates are checked for renewal after start.
RENEW_CHECK_S = 24 * 3600
#: The whole ledger pull's time: inside the relay's re-prove budget
#: (registry/relay.py MEMBERSHIP_REPROVE_DEADLINE_S, 5 s: a tunnel that has
#: not re-proven by then is closed), leaving a second for the re-prove itself.
PULL_BUDGET_S = 4.0
#: How often a connector's last disconnect is read for the relay's refusal.
REFUSAL_CHECK_S = 5.0
#: The relay's own words for a serving key outside the organization's
#: registered set (registry/relay.py _verify_tunnel_hello).
SERVING_KEY_REFUSED = "serving machine key not registered for this org"


class LedgerSource:
    """An organization's membership facts on this host
    (org_member_channel.MembershipSource): the LedgerStore its join verified
    and stored, and the adopted checkpoint records it holds, each retained
    only when this host's own fold at the record's ledger head has the
    record's members root (a served record is a hint, never trusted)."""

    def __init__(self, genesis_id: str, ledger_path: str, records=()):
        self.key = f"host:{genesis_id}"
        self.ledger_path = ledger_path
        self._records: dict[int, dict] = {}
        for record in records:
            self.offer(record)

    def open_ledger(self):
        from tools.network.ledger import LedgerStore

        return LedgerStore(self.ledger_path)

    def offer(self, record) -> bool:
        """Retain *record* if this host's own fold agrees with it."""
        from tools.network import org_member_channel
        from tools.network.ledger import membership_commitment as mc

        if not isinstance(record, dict) or not isinstance(record.get("seq"), int) \
                or not isinstance(record.get("members_root"), str):
            return False
        try:
            members = org_member_channel.members_at(self, record)
        except Exception:
            return False            # its head is not held here
        if mc.compute_root(members) != record["members_root"]:
            logger.warning("hostsvc: a served checkpoint (seq %s) disagrees with this "
                           "host's ledger; not retained", record.get("seq"))
            return False
        self._records[int(record["seq"])] = record
        return True

    def history(self) -> dict[int, dict]:
        return dict(self._records)

    def holds(self, event_id) -> bool:
        """Whether this host's ledger holds the event *event_id*."""
        store = self.open_ledger()
        try:
            return isinstance(event_id, str) and event_id in store.ledger
        finally:
            store.close()


def _link_gone() -> dict:
    from tools.network.relaykit.close_codes import CLOSE_LINK_EXPIRED, CLOSE_LINK_REVOKED

    return {CLOSE_LINK_EXPIRED: "an expired link", CLOSE_LINK_REVOKED: "a revoked link"}


#: The relay's close codes for a join link that is gone for good
#: (relaykit/close_codes.py; registry/relay.py _link_refusal).
LINK_GONE = _link_gone()


class LinkCatchUpRefused(Exception):
    """The join link cannot serve this host's catch-up; the message names
    why and the remedy (a rejoin)."""


class LedgerPullRefused(Exception):
    """A pulled ledger failed the join's verification; nothing was stored."""


class HostRemoved(Exception):
    """The verified ledger shows this host removed from the organization: its
    events were stored; the host closes it out (HostOrgServing.close_out;
    operator D5, graph://ab78ce59-8f5 task 1)."""


def append_verified(source: LedgerSource, record: dict, persona_pub: str, wires) -> int:
    """Add the events in *wires* (the organization's whole ledger, as a
    member's dashboard serves it) that this host lacks to its ledger,
    verified by the join's own verifier (ledger/install.verify_bootstrap)
    against the facts this host's join pinned in *record* (org.json: the
    organization's uuid, genesis id, root key and registry url), and then
    the join's host-only role check (join.bootstrap). Returns how many were
    appended; raises :class:`LedgerPullRefused` (nothing is stored). Served
    events whose fold explicitly revokes this host's claim are stored too; then,
    when the fold of the host's MERGED ledger shows it removed (not a member,
    its claim explicitly revoked: operator D5, "learns ... that it was
    removed"), :class:`HostRemoved` is raised. A peer serving a stale or
    partial ledger cannot close the host out over what its own store holds."""
    from tools.fleet.hostsvc import join
    from tools.network.ledger import LedgerError
    from tools.network.ledger.install import verify_bootstrap

    try:
        verified = verify_bootstrap(
            list(wires), org_uuid=record["org"], genesis_id=record["genesis_id"],
            persona_pub=persona_pub,
            binding={"org_uuid": record["org"], "root_pub": record["root_pub"],
                     "registry_url": record["registry_url"]},
            require_member=False)
    except (LedgerError, ValueError, TypeError, KeyError) as exc:
        raise LedgerPullRefused(f"the pulled ledger does not verify: {exc}") from None
    served = verified.state
    member = served.members.get(persona_pub)
    if member is not None:
        if served.valid.get(member.claim_id) is not True:
            raise LedgerPullRefused("the pulled ledger does not verify: the ledger does not "
                                    "admit this persona")
        if set(member.roles) != {join.HOST_ROLE}:
            raise LedgerPullRefused("the pulled ledger gives this host another role")
    elif not served.claim_revoked(persona_pub):
        raise LedgerPullRefused("the pulled ledger does not verify: the ledger does not "
                                "admit this persona")
    store = source.open_ledger()
    try:
        known = {event.event_id for event in store.events()}
        new = [event for event in verified.events if event.event_id not in known]
        if new:
            store.append_bundle(new)
            store.refresh_projections(now=max(event.hlc.ts for event in new))
        merged = store.fold()
    finally:
        store.close()
    if persona_pub not in merged.members and merged.claim_revoked(persona_pub):
        raise HostRemoved("this host was removed from the organization")
    return len(new)


def delivery_wires(source: LedgerSource, wires, persona_pub: str) -> list:
    """This host's own ledger and the delivered events it keeps, as one
    ledger's wires for :func:`append_verified` (auto-lndht). A delivery is a
    revoke of one of this host's own claims (*persona_pub*'s member.claim
    events) and part of that revoke's ancestry, every delivered event in it;
    anything else is :class:`LedgerPullRefused` (no chain of events that is
    not this removal's). Every delivered event must extend this host's
    ledger (its parents held or delivered) and be marked valid by the fold
    of the merged ledger, or the whole delivery is refused: nothing of it is
    stored."""
    from tools.network.ledger import Event, Ledger, LedgerError
    from tools.network.ledger.fold import fold

    store = source.open_ledger()
    try:
        own = store.events()
    finally:
        store.close()
    held = {event.event_id for event in own}
    claims = {event.event_id for event in own
              if event.type == "member.claim" and event.payload.get("persona_pub") == persona_pub}
    try:
        delivered = [Event.from_json(wire.encode("utf-8")) for wire in wires]
        anchors = [event for event in delivered if event.type == "revoke"
                   and event.payload.get("target_event") in claims]
        if len(anchors) != 1:
            raise LedgerPullRefused("the delivery carries no single revoke of this host's claim")
        by_id = {event.event_id: event for event in delivered}
        reach: set = set()
        stack = [anchors[0].event_id]
        while stack:
            event_id = stack.pop()
            if event_id in reach or event_id in held:
                continue
            reach.add(event_id)
            if event_id in by_id:
                stack.extend(by_id[event_id].parents)
        if set(by_id) - reach:
            raise LedgerPullRefused("the delivery carries events outside the revoke's ancestry")
        ledger = Ledger()
        ledger.ingest(own)
        ledger.ingest(delivered)
    except LedgerPullRefused:
        raise
    except (LedgerError, ValueError, TypeError, KeyError) as exc:
        raise LedgerPullRefused(f"the delivered events do not verify: {exc}") from None
    verdict = fold(ledger)
    invalid = [event.event_id for event in delivered if verdict.valid.get(event.event_id) is not True]
    if invalid:
        raise LedgerPullRefused(f"the delivered event {invalid[0][:12]} is not valid: "
                                + verdict.reasons.get(invalid[0], "invalid"))
    return [event.to_json().decode("utf-8") for event in own + delivered]


class AppLink:
    """The inbound broker's link for a process that is its own dashboard:
    each request is dispatched into *app* in-process as the ``org`` caller
    the organization hello proved (``remote_api.dispatch``), and its reply
    streamed back (``session_control.StreamedReply``). A request from an
    organization this host has not joined is refused here, before any route
    runs. Only the ``api`` op is answered."""

    def __init__(self, app, joined_orgs):
        self.app = app
        #: Genesis ids of the organizations this host joined.
        self.joined_orgs = joined_orgs

    async def call(self, capability: str, item: dict, timeout, timing=None,
                   request_body=None):
        from tools.dashboard import remote_api
        from tools.network import session_control as sc

        started = time.monotonic()
        if timing is not None:
            timing["wait_ms"] = 0.0
        org = str(item.get("org") or "")
        if org not in self.joined_orgs():
            return sc.refusal("unknown-organization", "this host has not joined that organization")
        if item.get("op") != "api":
            return sc.refusal("unknown-op", f"{item.get('op')!r} is not served by a host")
        caller = remote_api.RemoteCaller(
            remote_api.ORG, machine_pub=str(item.get("peer_machine_pub") or ""),
            persona=str(item.get("persona_pub") or ""), org=org)
        reply = await remote_api.dispatch(self.app, item.get("body") or {}, caller, request_body)
        if timing is not None:
            timing["run_ms"] = (time.monotonic() - started) * 1000
        if isinstance(reply, dict):
            return reply
        pieces = reply.__aiter__()
        record = json.loads(await pieces.__anext__())
        return sc.StreamedReply(record, _Rest(reply, pieces))


class _Rest:
    """A dispatched response's remaining pieces, as a peer session's reply
    rest: ``(chunk, end)`` in order, and ``cancel()`` stopping the app."""

    def __init__(self, reply, pieces):
        self._reply, self._pieces = reply, pieces

    def __aiter__(self):
        return self._chunks()

    async def _chunks(self):
        async for piece in self._pieces:
            yield piece, False

    async def cancel(self):
        await self._reply._stop()


@dataclass
class ServedOrg:
    """One organization this host serves, and its live connector."""

    record: dict
    source: LedgerSource
    fleet_sync: object = None
    tunnel_serve: object = None
    connector: object = None
    task: object = None
    refusal_logged: bool = False
    #: Why this host cannot catch up over its join link, once found: kept
    #: until restart, so a refused link is not dialled again on every hello.
    link_refusal: object = None
    #: The registry seq the last rider was built at, and the event a refused
    #: hello sets (auto-e1s5u: one "membership proved" line per transition).
    proof_seq: object = None
    refused: object = None
    watch: object = None
    extra: dict = field(default_factory=dict)

    @property
    def genesis_id(self) -> str:
        return self.record["genesis_id"]


def registry_state(registry_url: str, org_uuid: str, *, signer=None) -> dict:
    """The registry's adopted checkpoint for the organization:
    ``{seq, members_root, ledger_head, ...}``. The registry answers only its
    own members (auto-qy39h): *signer* is ``(key, cert, proof)``, the host's
    tunnel:serve delegate, its persona certificate, and a membership-proof
    rider under a checkpoint this host retains
    (org_member_channel.read_proof). Without one, the read is anonymous,
    which only a registry from before that change answers."""
    from tools.network.registry.membership_read import read_membership_state

    key, cert, proof = signer if signer is not None else (None, None, None)
    return read_membership_state(registry_url, org_uuid, key, cert, proof=proof)


class HostOrgServing:
    """Every organization the host joined, served (see the module)."""

    def __init__(self, app, host_identity, *, orgs_dir: str | None = None,
                 connector_factory=None, registry_state_for=registry_state,
                 link_transport_for=None):
        from tools.fleet.hostsvc import join
        from tools.init import join as node_join
        from tools.network.org_member_channel import OrgOnlyRuntime

        #: The join channel's transport for an invitation (the join link):
        #: node_join.production_transport unless given.
        self._link_transport_for = link_transport_for or node_join.production_transport

        self.app = app
        self.identity = host_identity
        self.orgs_dir = orgs_dir or join.ORGS_DIR
        self.runtime = OrgOnlyRuntime()
        self.served: dict[str, ServedOrg] = {}
        self.link = AppLink(app, lambda: set(self.served))
        self._connector_factory = connector_factory
        self._registry_state_for = registry_state_for
        #: The host's fleet sync holder (fleet_runtime.HostFleetRuntime), set by
        #: the serve loop: each connector's fleet-directed-stream/1 offers are
        #: served by its scheduler. None refuses every offer.
        self.fleet = None
        #: Close-outs running (a reference, so they are not collected).
        self._closing: set = set()

    # ---- calls out, and membership (auto-yhsbs.5, .6) ----------------------
    async def request(self, genesis_id: str, *, machine_pub: str, persona_pub: str, op: str,
                      body: dict, timeout: float, request_body=None):
        """One request to the member *persona_pub*'s machine *machine_pub*
        (its serving key) in the organization *genesis_id*, over that
        organization's armed connector -- the call a dashboard's connector
        makes for member_message_client: ``(record, rest)``, *rest* the
        streamed remainder or None. A typed transport refusal when the host
        has not joined or armed that organization."""
        from tools.network import session_control as sc
        from tools.network.member_message import OrgScope

        org = self.served.get(genesis_id)
        if org is None or org.connector is None:
            return sc.refusal("connector-refused-request",
                              "this host does not serve that organization", at="local"), None
        reply = await sc.request(org.connector, self.runtime, machine_pub=machine_pub, op=op,
                                 body=body, timeout=timeout, scope=OrgScope(genesis_id),
                                 persona_pub=persona_pub, request_body=request_body)
        if isinstance(reply, sc.StreamedReply):
            return reply.record, reply.rest
        return reply, None

    async def forward(self, grant: dict, payload: dict, request_body=None):
        """The session relay's forward (relay.Relay): a hosted session's call
        to its member's dashboard in its organization's scope, the target
        the grant names -- the organization, the member's persona, and the
        dashboard by its serving key there. No bound: a relayed long poll
        waits as a local one does (§3.3)."""
        import math

        return await self.request(grant["org"], machine_pub=grant["dashboard_machine_pub"],
                                  persona_pub=grant["persona_pub"], op="api", body=payload,
                                  timeout=math.inf, request_body=request_body)

    async def pull_ledger(self, org: ServedOrg) -> int:
        """Fetch the organization's ledger from a live member's dashboard over
        the member channel (its ``GET /api/org/host-ledger``, served to hosts
        only) and append what this host lacks, verified
        (:func:`append_verified`). The member is the first slot the relay
        lists live for this organization with member-message/1 that is a
        current member in this host's own fold and not a host. One peer, no
        retry on another: a failure, verification above all, propagates.
        The whole pull fits the relay's re-prove budget
        (:data:`PULL_BUDGET_S`). Returns how many events were added."""
        from tools.dashboard import org_authority
        from tools.network.fleet_relay_carrier import list_org_slots
        from tools.network.ledger.membership_commitment import member_pubs
        from tools.network.relaykit.fleet_stream_wire import CAP_MEMBER_MESSAGE

        deadline = time.monotonic() + PULL_BUDGET_S
        persona_pub = str(org.fleet_sync.subject.id)
        store = org.source.open_ledger()
        try:
            state = store.fold()
        finally:
            store.close()
        members = set(member_pubs(state))
        hosts = {view.current_key for view in org_authority.hosts_of(state)}
        slots = await list_org_slots(org.connector, timeout=PULL_BUDGET_S)
        peer = next((slot for slot in slots
                     if slot.get("persona_pub") != persona_pub
                     and slot.get("persona_pub") in members
                     and slot.get("persona_pub") not in hosts
                     and CAP_MEMBER_MESSAGE in (slot.get("caps") or ())), None)
        if peer is None:
            raise LookupError("no member dashboard of this organization is live on the relay")
        wires = await self._ledger_wires(org, peer["persona_pub"], peer.get("machine"), deadline)
        try:
            added = await asyncio.to_thread(append_verified, org.source, org.record, persona_pub,
                                            wires)
        except HostRemoved:
            # This pull runs in the organization's own connector, which the
            # close-out halts: it runs as its own task.
            self._closing.add(asyncio.get_running_loop().create_task(
                self.close_out(org.genesis_id)))
            raise
        logger.info("hostsvc: ledger pulled org=%s: %d event(s) added from %s…",
                    org.record["org"], added, str(peer["persona_pub"])[:12])
        return added

    def _served_org(self, genesis_id: str) -> ServedOrg:
        org = self.served.get(genesis_id)
        if org is None:
            raise LookupError("this host does not serve that organization")
        return org

    def owner(self, genesis_id: str) -> str | None:
        """The persona that invited this host into the organization (its
        claim's sponsor in that organization's ledger): the host's owning
        operator there, who alone reclaims its shared space beyond the safe
        tier (auto-gpenb). None when the host does not serve it or holds no
        claim in its fold."""
        org = self.served.get(genesis_id)
        if org is None:
            return None
        store = org.source.open_ledger()
        try:
            state = store.fold()
        finally:
            store.close()
        view = state.members.get(str(org.fleet_sync.subject.id))
        return view.sponsor if view is not None else None

    async def ledger_heads(self, genesis_id: str) -> list:
        """This host's ledger heads in the organization (GET /api/host/ledger,
        auto-lndht): the removing dashboard sends only what these do not
        already hold."""
        org = self._served_org(genesis_id)

        def heads():
            store = org.source.open_ledger()
            try:
                return list(store.heads())
            finally:
                store.close()

        return await asyncio.to_thread(heads)

    async def receive_ledger(self, genesis_id: str, wires) -> dict:
        """One batch of the removal the removing dashboard delivers (POST
        /api/host/ledger, auto-lndht): a revoke of this host's own claim and
        part of its ancestry. Only what the merged fold marks valid is kept
        (:func:`delivery_wires`), then verified and appended exactly as a
        pull's (:func:`append_verified`). The close-out is decided as a pull
        decides it, whichever batch completes the removal: when the merged
        fold shows this host's claim explicitly revoked (HostRemoved), it runs
        as its own task (the delivery rides the organization's connector,
        which it halts): ``{removed: true}``; else ``{removed: false, added:
        n}``. A delivery that is not one is :class:`LedgerPullRefused`,
        nothing stored; an organization this host does not serve raises
        :class:`LookupError`."""
        org = self._served_org(genesis_id)
        persona_pub = str(org.fleet_sync.subject.id)
        merged = await asyncio.to_thread(delivery_wires, org.source, wires, persona_pub)
        try:
            added = await asyncio.to_thread(append_verified, org.source, org.record, persona_pub,
                                            merged)
        except HostRemoved:
            self._closing.add(asyncio.get_running_loop().create_task(self.close_out(genesis_id)))
            return {"removed": True}
        return {"removed": False, "added": added}

    async def catch_up_over_link(self, org: ServedOrg) -> int:
        """Catch up with the organization's ledger over this host's JOIN
        LINK, when it has no tunnel to pull through (auto-jydk0): the join's
        own ``bootstrap`` request (a consumed invitation's link still serves
        it to the persona it admitted: claim_service.bootstrap checks the
        persona's signed proof and the fold, not the invitation), verified
        by join.bootstrap (install.verify_bootstrap and the host-only role),
        and the events this host lacks appended.

        Terminal, refused with the reason and the remedy and kept until
        restart (so the link is not dialled again on every hello), are only
        the link's two gone answers: its invitation expired (read from this
        host's own ledger, no dial) and the relay closing the dial as an
        expired or revoked link (4422, 4423). No kept link file is refused
        each time without a dial. Everything else (an unreadable or
        malformed link file, an unreadable expiry, a transient failure, the
        organization's own refusal) raises as it is, to the connector's
        normal retry."""
        import datetime

        from tools.fleet.hostsvc import join
        from tools.init import join as node_join
        from tools.network.invitation import decode_invitation

        if org.link_refusal is not None:
            raise LinkCatchUpRefused(org.link_refusal)

        def refuse(why: str):
            org.link_refusal = (
                f"this host cannot catch up with the organization's ledger over its join "
                f"link: {why}. A join link lives only until its invitation's expiry, "
                f"or until it is deactivated; rejoin this host with a new invitation "
                f"(hostsvc join --invitation <code>)")
            logger.error("hostsvc: join-link-catch-up-refused org=%s: %s", org.record["org"],
                         org.link_refusal)
            raise LinkCatchUpRefused(org.link_refusal)

        code = join.read_link(org.genesis_id, self.orgs_dir)
        if code is None:
            raise LinkCatchUpRefused(
                "this host cannot catch up with the organization's ledger: no join link is "
                "kept for it (it joined before links were kept); place its invitation code "
                f"in {join.LINK_FILE} or rejoin it (hostsvc join --invitation <code>)")
        invitation = decode_invitation(code)        # a malformed code raises
        expiry = await asyncio.to_thread(self._invite_expiry, org, invitation.invite_ref)
        if expiry <= int(time.time() * 1000):
            at = datetime.datetime.fromtimestamp(expiry / 1000, datetime.timezone.utc)
            refuse(f"its invitation expired at {at:%Y-%m-%d %H:%M}Z")
        persona = self.identity.persona(org.genesis_id)
        try:
            transport = self._link_transport_for(invitation)
            verified, _reply = await asyncio.to_thread(
                join.bootstrap, invitation, transport, persona=persona,
                genesis_id=org.genesis_id)
        except node_join.ChannelFailed as exc:
            if exc.close_code in LINK_GONE:
                refuse(f"the relay closed it as {LINK_GONE[exc.close_code]} "
                       f"(close {exc.close_code})")
            raise
        added = await asyncio.to_thread(
            join.store_events, verified, join.ledger_path(org.genesis_id, self.orgs_dir))
        logger.info("hostsvc: ledger caught up over the join link org=%s: %d event(s) added",
                    org.record["org"], added)
        return added

    @staticmethod
    def _invite_expiry(org: ServedOrg, invite_ref: str) -> int:
        """The invitation's expiry (ms) from this host's own ledger; raises
        when it cannot be read (the host's own claim names this invite, so
        its ledger holds it)."""
        store = org.source.open_ledger()
        try:
            return int(store.get(invite_ref).payload["expiry"])
        finally:
            store.close()

    async def _ledger_wires(self, org: ServedOrg, persona_pub: str, machine_pub: str,
                            deadline: float) -> list:
        """Every page of the member's ledger, as the join's bootstrap pages
        it: a page that says ``more`` but carries no events is refused."""
        wires: list = []
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("the ledger pull overran the re-prove budget")
            record, rest = await self.request(
                org.genesis_id, machine_pub=machine_pub, persona_pub=persona_pub, op="api",
                body={"method": "GET", "path": "/api/org/host-ledger",
                      "query": f"after={len(wires)}", "headers": {}}, timeout=remaining)
            body = b""
            if rest is not None:
                async for chunk, _end in rest:
                    body += chunk
            status = (record.get("result") or {}).get("status") if record.get("ok") else None
            if status != 200:
                raise ConnectionError(f"the member answered {status or record.get('refusal')}")
            page = json.loads(body)
            if not isinstance(page.get("events"), list):
                raise ValueError("the member's answer carries no events")
            if page.get("more") and not page["events"]:
                raise ValueError("the member served an empty page that says there is more")
            wires += page["events"]
            if not page.get("more"):
                return wires

    # ---- arming --------------------------------------------------------------
    def load(self) -> list[str]:
        """Read the organizations the host joined; returns their genesis ids."""
        from tools.fleet.hostsvc import join

        for record in join.joined(self.orgs_dir):
            genesis = record["genesis_id"]
            if genesis not in self.served:
                source = LedgerSource(genesis, join.ledger_path(genesis, self.orgs_dir),
                                      [record.get("checkpoint")])
                self.served[genesis] = ServedOrg(record=record, source=source)
        return sorted(self.served)

    def arm(self, org: ServedOrg, *, now: int | None = None) -> None:
        """Mint (or renew) the organization's certificates and arm its hello."""
        from tools.network import org_member_channel, org_serving_certs as certs

        persona = self.identity.persona(org.genesis_id)
        serving = self.identity.serving(org.genesis_id)
        org.fleet_sync = certs.mint_fleet_sync(persona, serving.public_hex, org.genesis_id,
                                               now=now)
        org.tunnel_serve = certs.mint_tunnel_serve(persona, org.record["org"], now=now)
        self.runtime.channels[org.genesis_id] = org_member_channel.authenticator(
            serving, org.fleet_sync, org.source)

    def due(self, org: ServedOrg, *, now: int | None = None) -> bool:
        from tools.network import org_serving_certs as certs

        return org.fleet_sync is None or certs.needs_renewal(org.fleet_sync, now=now) \
            or certs.needs_renewal(org.tunnel_serve[1], now=now)

    def connector_for(self, org: ServedOrg):
        """The organization's relay connector: member-message/1 only, its
        requests answered by :attr:`link`."""
        from tools.dashboard import membership_plane
        from tools.dashboard.link_probe import registry_to_relay_ws
        from tools.network import member_message, org_member_channel, session_control
        from tools.network.relaykit.connector import TunnelConnector

        delegate, tunnel_cert = org.tunnel_serve
        persona_pub = str(org.fleet_sync.subject.id)
        broker = session_control.InboundBroker("member-message", link=self.link)

        async def rider(*, hello=True):
            """The v3 hello's rider at the registry's adopted checkpoint, from
            this host's own fold. A failure is logged with its cause, named,
            and raised: the connector then refuses the tunnel ("refusing
            organization tunnel without membership proof") and retries; the
            host never dials a v2 hello in its place. A hello's refusal is
            noted for the proved line (_watch_proof); a re-prove's is not, as
            its tunnel is still up."""
            try:
                read_proof = await asyncio.to_thread(
                    org_member_channel.read_proof, org.source, persona_pub)
                state = await asyncio.to_thread(
                    functools.partial(
                        self._registry_state_for, org.record["registry_url"],
                        org.record["org"], signer=(delegate, tunnel_cert, read_proof)))
                head = state.get("ledger_head")
                if org_member_channel.is_head(head) and not await asyncio.to_thread(
                        org.source.holds, head):
                    # The registry checkpointed events this host has not got
                    # (a member admitted since its join): fetch them first, over
                    # the tunnel when it is up (a re-prove), else over the join
                    # link (a hello: a restart, or a tunnel closed across the
                    # checkpoint).
                    if org.connector is not None and org.connector.connected.is_set():
                        await self.pull_ledger(org)
                    else:
                        await self.catch_up_over_link(org)
                members = await asyncio.to_thread(
                    lambda: org_member_channel.members_at(org.source, {}))
                proof = await asyncio.to_thread(
                    membership_plane.build_rider, persona_pub, state["seq"],
                    state["members_root"], members, registry_ledger_head=head,
                    members_at_registry_head=(
                        (lambda: org_member_channel.members_at(org.source, state))
                        if org_member_channel.is_head(head) else None))
                org.proof_seq = state["seq"]
                # Adopt the record proved at, so this host's org hello admits
                # members proving under it (fleet_org_channel _match_retained);
                # offer() keeps it only if this host's fold at its head agrees.
                await asyncio.to_thread(org.source.offer, {
                    "seq": state["seq"], "members_root": state["members_root"],
                    "ledger_head": head})
                return proof
            except Exception as exc:
                if hello and org.refused is not None:
                    org.refused.set()
                logger.error("hostsvc: membership-proof-unavailable org=%s: the tunnel is "
                             "refused until it can be proved: %s: %s", org.record["org"],
                             type(exc).__name__, exc)
                raise

        async def rider_for_seq(_seq):
            return await rider(hello=False)

        from tools.network.fleet_relay_carrier import fleet_stream_offer_handler
        from tools.network.relaykit.fleet_stream_wire import (
            CAP_FLEET_DIRECTED_STREAM, CAP_MEMBER_MESSAGE, CAP_SERVES_NO_LINKS)

        factory = self._connector_factory or TunnelConnector
        return factory(
            registry_to_relay_ws(org.record["registry_url"]), org.record["org"], delegate,
            tunnel_cert, handler=_no_viewers, machine_key=self.identity.serving(org.genesis_id),
            # A host serves no links: the marker keeps the relay from offering
            # it a link's viewers (auto-nskts). fleet-directed-stream/1 is the
            # capability organization sync rides through the relay
            # (graph://e76eed17-f80 §2, §8.1.1).
            caps=(CAP_MEMBER_MESSAGE, CAP_SERVES_NO_LINKS, CAP_FLEET_DIRECTED_STREAM),
            fleet_stream_offer=fleet_stream_offer_handler(self.fleet),
            membership_proof_for=rider,
            on_reprove=rider_for_seq,
            channel_authorization_for=_serves_no_links,
            member_message_offer=session_control.session_control_offer_handler(
                self.runtime, broker, scope=member_message.ORG_SERVING))

    # ---- running --------------------------------------------------------------
    async def start(self) -> None:
        for genesis in self.load():
            org = self.served[genesis]
            self.arm(org)
            self._launch(org)

    def _launch(self, org: ServedOrg) -> None:
        org.connector = self.connector_for(org)
        org.refusal_logged = False
        org.refused = asyncio.Event()
        loop = asyncio.get_running_loop()
        org.task = loop.create_task(org.connector.run())
        org.watch = loop.create_task(self._watch_proof(org))
        logger.info("hostsvc: serving organization %s (genesis %s…) as persona %s…",
                    org.record["org"], org.genesis_id[:12], str(org.fleet_sync.subject.id)[:12])

    async def _watch_proof(self, org: ServedOrg) -> None:
        """One line when the registry accepts this host's membership proof
        (the connector's tunnel is up after a hello carrying the rider): at
        the first tunnel, and again only after a refused hello. Nothing
        periodic (auto-e1s5u)."""
        connector = org.connector
        while True:
            await connector.connected.wait()
            logger.info("hostsvc: membership proved at seq %s org=%s: the tunnel is up",
                        org.proof_seq, org.record["org"])
            org.refused.clear()
            await org.refused.wait()       # a hello refused: the tunnel is down

    async def close_out(self, genesis_id: str) -> None:
        """This host was removed from the organization (operator D5,
        graph://ab78ce59-8f5 task 1; the verified events are already stored,
        append_verified): stop serving it (out of :attr:`served`, so no
        request or sync of it is answered, and its connector halted), then
        kill its VMs through SessionService.kill (the guest asked to shut down
        first, then its watch, relay and status: the host's one stop,
        session_api.stop_session). Last, its folder content on this host is
        destroyed (E5.7, auto-od8ch: HostFleetRuntime.destroy_org), once its
        VMs, which attach its folder images and clones, are stopped (S8: the
        destroy runs all the same; what a still-running VM holds refuses its
        destroy, reported as undone)."""
        from tools.fleet.hostsvc import session_api

        org = self.served.pop(genesis_id, None)
        if org is not None:
            await self._halt([org])
        logger.warning("hostsvc: removed from organization %s (genesis %s…): it is no longer "
                       "served", org.record["org"] if org else "?", genesis_id[:12])
        state = self.app.state
        service = state.service
        for name in service.sessions():
            record = await asyncio.to_thread(service.session, name)
            if record is None or record.get("stopped") or record["grant"].get("org") != genesis_id:
                continue
            try:
                await asyncio.to_thread(
                    session_api.stop_session, service, name, record,
                    guests=getattr(state, "guests", None), relay=getattr(state, "relay", None),
                    hub=getattr(state, "hub", None))
            except Exception:
                # S8: the content is destroyed all the same; a volume this VM
                # still holds refuses its zfs destroy by itself (never forced)
                logger.exception("hostsvc: stopping %s for the removal failed", name)
        if self.fleet is not None:
            await self.fleet.destroy_org(genesis_id)

    @staticmethod
    def _tasks(org: ServedOrg) -> list:
        return [t for t in (org.task, org.watch) if t is not None]

    async def _halt(self, orgs) -> None:
        tasks = [t for org in orgs for t in self._tasks(org)]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def stop(self) -> None:
        await self._halt(self.served.values())

    async def renew_due(self, *, now: int | None = None) -> list[str]:
        """Re-mint and reconnect every organization whose certificates are
        due (needs_renewal); returns their genesis ids."""
        renewed = []
        for org in self.served.values():
            if not self.due(org, now=now):
                continue
            await self._halt([org])
            self.arm(org, now=now)
            self._launch(org)
            renewed.append(org.genesis_id)
        return renewed

    def log_refusals(self) -> None:
        """Name the relay's refusal of an unregistered serving key in the
        log, with its remedy, once per connector (the coordinator's ruling:
        the operator then registers the key with backfill_serving_keys)."""
        for org in self.served.values():
            state = getattr(org.connector, "_tunnel_state", None) or {}
            last = state.get("last_disconnect") or {}
            text = f"{last.get('reason') or ''} {last.get('error') or ''}"
            if SERVING_KEY_REFUSED in text and not org.refusal_logged:
                org.refusal_logged = True
                logger.error(
                    "hostsvc: serving-key-not-registered org=%s: the relay refuses this "
                    "host's serving key %s; register it for that organization with "
                    "tools/network/registry/backfill_serving_keys.py (keyed by org uuid)",
                    org.record["org"], self.identity.serving(org.genesis_id).public_hex)

    async def run_forever(self) -> None:
        await self.start()
        renew_at = time.monotonic() + RENEW_CHECK_S
        while True:
            await asyncio.sleep(REFUSAL_CHECK_S)
            self.log_refusals()
            if time.monotonic() >= renew_at:
                renew_at = time.monotonic() + RENEW_CHECK_S
                try:
                    await self.renew_due()
                except Exception:
                    logger.warning("hostsvc: certificate renewal failed", exc_info=True)


def _serves_no_links(token, grant=None):
    """A link viewer the relay offered to this host's tunnel (auto-nskts: the
    relay puts host tunnels in an organization's viewer pool): refused as not
    served, a failover code, with why. A host serves no links."""
    from tools.network.relaykit.close_codes import ChannelNotServed

    raise ChannelNotServed("this tunnel serves no links: it is a host service's, which "
                           "carries its organization's member messages only")


async def _no_viewers(token: str, message: bytes) -> bytes:
    """A host serves no link viewers: a viewer channel on its tunnel is
    refused."""
    raise ConnectionError("a host service serves no link viewers")
