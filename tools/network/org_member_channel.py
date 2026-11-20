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

Nothing here is new behaviour: :func:`callables` is the dashboard's
membership callables as they were in ``org_sync_channels``, moved.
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


def callables(source: MembershipSource, persona_pub: str) -> dict[str, Callable]:
    """The membership callables OrgFleetAuthenticator takes, for the member
    *persona_pub*, over *source*."""

    def history():
        return {seq: rec for seq, rec in source.history().items() if "seq" in rec}

    def newest_adopted_seq():
        held = history()
        return max(held) if held else None

    def adopted_checkpoint_for(seq):
        return history().get(int(seq))

    def adopted_members_for(seq):
        record = adopted_checkpoint_for(seq)
        return members_at(source, record) if record is not None else None

    def retained_checkpoints():
        return list(history().values())

    member_sets: dict[tuple[int, str], tuple[str, ...]] = {}

    def members_for(record):
        key = (int(record["seq"]), str(record.get("ledger_head")))
        if key not in member_sets:
            member_sets[key] = members_at(source, record)
        return member_sets[key]

    def rider_under(label, members):
        index, path = mc.inclusion_proof(members, persona_pub)
        return {"v": 1, "checkpoint_seq": int(label), "index": index, "path": path}

    def membership_proof_for(under=None, root=None, attempt=0):
        """This machine's rider.

        *root* given (the server proving back at a client's level): under the
        retained record whose root that is, labelled *under*.

        Else the *attempt*-th candidate root, recomputed per call and
        rotated modulo the list (OrgAdmissionBundleBound.tla Rotate, master
        ac114f59): retained records whose head is held and whose set
        includes this persona, newest first; then this node's own fold at
        heads it holds, newest first, back to its admission claim. The
        label of an own-fold candidate is the newest retained seq, or 0; the
        verifier matches by root and reads the label as a hint only.
        Never raises: with nothing to prove under, the rider is empty and
        the peer refuses it."""
        held = history()
        if root is not None:
            for record in held.values():
                if record.get("members_root") != root:
                    continue
                try:
                    return rider_under(under if under is not None else record["seq"], members_for(record))
                except Exception:
                    break
        candidates: list[tuple[int, tuple[str, ...]]] = []
        for record in (held[k] for k in sorted(held, reverse=True)):
            try:
                members = members_for(record)
            except Exception:
                continue  # head not held yet
            if persona_pub in members:
                candidates.append((int(record["seq"]), members))
        newest_label = max(held) if held else 0
        retained_roots = {mc.compute_root(m) for _s, m in candidates}
        try:
            own = own_fold_roots(source, persona_pub)
        except Exception:
            own = []
        candidates += [(newest_label, m) for r, m in own if r not in retained_roots]
        if not candidates:
            return {"v": 1, "checkpoint_seq": int(newest_label), "index": 0, "path": []}
        label, members = candidates[int(attempt) % len(candidates)]
        return rider_under(label, members)

    def admission_ok_for(seq, peer_persona):
        """E-any-adm's floor: the record *seq* is at or after *peer_persona*'s
        current admission, i.e. the persona's claim in the fold at that
        record's head is the same claim that admits it in the newest fold.
        None when this node cannot tell (head not held, no record)."""
        record = history().get(int(seq))
        if record is None:
            return None
        at_record = claim_id_at(source, record, peer_persona)
        if at_record is None:
            return False
        current = claim_id_at(source, None, peer_persona)
        if current is None:
            return False
        return at_record == current

    return {
        "newest_adopted_seq": newest_adopted_seq,
        "adopted_checkpoint_for": adopted_checkpoint_for,
        "adopted_members_for": adopted_members_for,
        "retained_checkpoints": retained_checkpoints,
        "membership_proof_for": membership_proof_for,
        "admission_ok_for": admission_ok_for,
    }


def authenticator(machine_key, persona_cert, source: MembershipSource, *,
                  advertised_addresses: Callable[[], Any] | None = None):
    """The organization hello's authenticator for a member holding
    *machine_key* (its serving key) and *persona_cert* (its fleet:sync
    certificate over that key), over *source*."""
    from tools.network.fleet_org_channel import OrgFleetAuthenticator

    return OrgFleetAuthenticator(
        machine_key, org=str(persona_cert.org), persona_cert=persona_cert,
        advertised_addresses=advertised_addresses,
        **callables(source, str(persona_cert.subject.id)))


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
