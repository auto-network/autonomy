"""An organization's member channel, armed from a member's own keys
(auto-yhsbs.3; decision note graph://d8214670-eb6 §7.3 item 5, §10 "Channel").

The organization hello (``fleet_org_channel.OrgFleetAuthenticator``) needs,
besides a member's serving key and its ``fleet:sync`` certificate, the
membership facts both sides prove and check: the adopted checkpoints this
node retains and the member sets its own ledger folds to. This module holds
that logic once, over a :class:`MembershipSource`: a dashboard's (the
Settings checkpoint cache and the organization's LedgerStore by slug,
``tools/dashboard/org_sync_channels``) and a host service's (the LedgerStore
and checkpoint records its join left on its disk). It imports nothing of the
dashboard or the graph, so a host service can load it.

The organization hello decides membership from the node's own ledger
fold (:func:`ledger_members`); the checkpoint helpers here remain for the
registry-facing proof riders and host-side readers.
"""

from __future__ import annotations

from typing import Any, Callable, Protocol

from tools.network.ledger import membership_commitment as mc
from tools.network.ledger.membership_commitment import MEMBER_SET_EVENT_TYPES as _LEAF_CHANGING


class MembershipSource(Protocol):
    """Where one organization's membership facts come from on this node."""

    #: Distinguishes sources in the memo of own-fold candidates.
    key: str

    def history(self) -> dict[int, dict]:
        """Every retained adopted checkpoint record, by seq."""

    def open_ledger(self):
        """A fresh LedgerStore of the organization's events (the caller
        closes it)."""


def is_head(value) -> bool:
    """Whether *value* names a ledger event (64 hex)."""
    return isinstance(value, str) and len(value) == 64


def _fold_current(source: MembershipSource):
    store = source.open_ledger()
    try:
        return store.fold()
    finally:
        store.close()


def _fold_at(source: MembershipSource, heads):
    store = source.open_ledger()
    try:
        return store.fold(heads=list(heads))
    finally:
        store.close()


def members_at(source: MembershipSource, record: dict) -> tuple[str, ...]:
    """The member set of the fold at *record*'s ledger head (the current
    fold when the record names none)."""
    head = record.get("ledger_head")
    state = _fold_at(source, [head]) if is_head(head) else _fold_current(source)
    return tuple(mc.member_pubs(state))


#: (source key, persona, heads) -> own-fold candidates. The list changes only
#: when events arrive (the heads change), so a hello never re-folds.
_own_fold_cache: dict[tuple[str, str, tuple[str, ...]], list] = {}


def own_fold_roots(source: MembershipSource, persona_pub: str) -> list[tuple[str, tuple[str, ...]]]:
    """(members_root, members) of this node's OWN fold at heads it holds,
    newest first and distinct by root: the current fold, then the fold at
    each LEAF-CHANGING event as a head in reverse HLC order, back to and
    including this persona's admission claim (OrgAdmissionBundleBound.tla
    ProveOwnFold / Rotate, master ac114f59: a prover with no usable retained
    record still reaches a checkpointed root, since every member-set event
    is checkpointed and the claim's head is the floor). Other events cannot
    change the root (membership_commitment.MEMBER_SET_EVENT_TYPES), so they
    are not folded. Only folds whose set includes this persona are
    candidates. Memoized per head set."""
    store = source.open_ledger()
    try:
        heads = tuple(store.heads())
        key = (source.key, persona_pub, heads)
        cached = _own_fold_cache.get(key)
        if cached is not None:
            return list(cached)
        out: list[tuple[str, tuple[str, ...]]] = []
        seen: set[str] = set()
        current = store.fold()
        claim_id = None
        for member in current.members.values():
            if member.current_key == persona_pub:
                claim_id = str(member.claim_id)
        events = sorted(
            (e for e in store.events() if e.type in _LEAF_CHANGING),
            key=lambda e: (e.hlc.ts, e.hlc.count), reverse=True,
        )
        head_sets: list[list[str]] = [list(heads)] + [[e.event_id] for e in events]
        for index, hs in enumerate(head_sets):
            try:
                state = current if index == 0 else store.fold(heads=hs)
                members = tuple(mc.member_pubs(state))
            except Exception:
                continue
            root = mc.compute_root(members)
            if root not in seen and persona_pub in members:
                seen.add(root)
                out.append((root, members))
            if claim_id is not None and hs and hs[0] == claim_id:
                break
        if len(_own_fold_cache) > 256:
            _own_fold_cache.clear()
        _own_fold_cache[key] = list(out)
        return out
    finally:
        store.close()


def claim_id_at(source: MembershipSource, record: dict | None, persona_pub: str) -> str | None:
    """The claim event that admits the member whose CURRENT key is
    *persona_pub* in the fold at *record*'s ledger_head (None: not a member
    there, or that head is not held). The newest fold (record None) gives
    the persona's current admission; a persona re-admitted after a removal
    carries a new claim id, and a rekey keeps its claim id."""
    try:
        if record is None:
            state = _fold_current(source)
        else:
            head = record.get("ledger_head")
            state = _fold_at(source, [head]) if is_head(head) else _fold_current(source)
    except Exception:
        return None
    for member in state.members.values():
        if member.current_key == persona_pub:
            return str(member.claim_id)
    return None


def ledger_members(source: MembershipSource,
                   version: Callable[[], Any] | None = None) -> Callable[[], tuple[str, ...] | None]:
    """The member persona keys of this node's fold of its WHOLE organization
    ledger, as OrgFleetAuthenticator's ``ledger_members`` callable: what the
    organization hello decides membership from (operator, 2026-11-23: the
    dashboard uses the ledger to verify membership).

    *version*, when given, returns a value that changes whenever the
    ledger's store changes; the fold is then recomputed only on a change,
    so the per-message check does not reload the ledger. Without it every
    call folds afresh. None when this node holds no ledger for the
    organization."""
    cache: dict[str, Any] = {}

    def members() -> tuple[str, ...] | None:
        stamp = version() if version is not None else None
        if stamp is not None and cache.get("stamp") == stamp:
            return cache["members"]
        try:
            state = _fold_current(source)
        except FileNotFoundError:
            return None
        result = tuple(mc.member_pubs(state))
        if stamp is not None:
            cache["stamp"], cache["members"] = stamp, result
        return result

    return members


def authenticator(machine_key, persona_cert, source: MembershipSource, *,
                  advertised_addresses: Callable[[], Any] | None = None,
                  version: Callable[[], Any] | None = None):
    """The organization hello's authenticator for a member holding
    *machine_key* (its serving key) and *persona_cert* (its fleet:sync
    certificate over that key), deciding membership from *source*'s ledger."""
    from tools.network.fleet_org_channel import OrgFleetAuthenticator

    return OrgFleetAuthenticator(
        machine_key, org=str(persona_cert.org), persona_cert=persona_cert,
        advertised_addresses=advertised_addresses,
        ledger_members=ledger_members(source, version))


# -- a process that serves organization members only ---------------------------


class _NoPersonalHello:
    """The personal-roster authenticator of a process that holds no
    personal fleet runtime: every personal hello is refused. The
    organization hello goes to the org channel (serve_fleet_transport routes
    by the hello's ``org``), never here."""

    def accept_client(self, raw, *, session):
        from tools.network.fleet_sync_channel import FleetHandshakeRefused

        raise FleetHandshakeRefused(
            "not-in-roster", "this process serves organization members only")

    def authorize(self, peer):
        from tools.network.fleet_sync_channel import FleetHandshakeRefused

        raise FleetHandshakeRefused(
            "not-in-roster", "this process serves organization members only")


class _Scheduler:
    def __init__(self, channels: dict):
        self._channels = channels
        self.authenticator = _NoPersonalHello()

    def _org_channel_for_genesis(self, genesis: str):
        return self._channels.get(genesis)


class OrgOnlyRuntime:
    """What member_message.OrgScope and session_control serve over, for a
    member armed from its own keys and certificates with no
    FleetRuntimeCredential (auto-yhsbs.3): ``scheduler.authenticator``
    refuses every personal hello; ``scheduler._org_channel_for_genesis``
    returns the organization's armed authenticator. *channels* maps genesis
    id -> OrgFleetAuthenticator and may change (a renewed certificate
    re-arms its organization)."""

    def __init__(self, channels: dict | None = None):
        self.channels: dict = channels if channels is not None else {}
        self.scheduler = _Scheduler(self.channels)
