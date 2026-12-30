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

The organization hello and discovery decide membership from the node's
own ledger (:func:`member_list`); the checkpoint helpers here remain for
the registry-facing proof riders and host-side readers.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from typing import Any, Callable, Protocol

from tools.network.ledger import membership_commitment as mc
from tools.network.ledger.membership_commitment import MEMBER_SET_EVENT_TYPES as _LEAF_CHANGING


class MembershipSource(Protocol):
    """Where one organization's membership facts come from on this node."""

    #: Distinguishes sources in the memo of own-fold candidates.
    key: str
    #: The database file holding the organization's ledger event rows.
    ledger_path: str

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


def read_proof(source: MembershipSource, persona_pub: str) -> dict | None:
    """A membership-proof rider for *persona_pub* under the newest retained
    adopted checkpoint whose members root this node's own fold at the
    record's head reproduces and whose set holds the persona: what a member
    attaches to read the registry's membership state (auto-qy39h). The
    registry accepts a proof under any checkpoint it adopted (OrgAdmission.tla
    E-any-adm), so the reader need not know the current seq it is about to
    learn.

    A node retaining no such record (a member that joined but has not
    adopted yet) proves by root instead: under its own fold at its admission
    claim, the oldest of :func:`own_fold_roots`, which checkpoint-at-admission
    committed. None when neither exists."""
    try:
        history = source.history()
    except Exception:
        history = {}
    for seq in sorted(history, reverse=True):
        record = history[seq]
        try:
            members = sorted(set(members_at(source, record)))
            if persona_pub not in members \
                    or mc.compute_root(members) != record.get("members_root"):
                continue
            index, path = mc.inclusion_proof(members, persona_pub)
        except Exception:
            continue
        return {"v": 1, "checkpoint_seq": int(seq), "index": index, "path": path}
    try:
        candidates = own_fold_roots(source, persona_pub)
        if not candidates:
            return None
        members_root, members = candidates[-1]
        index, path = mc.inclusion_proof(sorted(set(members)), persona_pub)
    except Exception:
        return None
    return {"v": 1, "members_root": members_root, "index": index, "path": path}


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


#: database path -> (ledger depth read before the events, member list).
#: One entry per organization database in this process; never holds an
#: empty "no ledger" answer.
_member_lists: dict[str, tuple[tuple, frozenset]] = {}
_member_lists_lock = threading.Lock()
#: database path -> the lock held across one caller's depth read and
#: rebuild, so concurrent callers after a ledger write rebuild once: the
#: others wait and then find the fresh list.
_path_locks: dict[str, threading.Lock] = {}


def _path_lock(path: str) -> threading.Lock:
    with _member_lists_lock:
        lock = _path_locks.get(path)
        if lock is None:
            lock = _path_locks[path] = threading.Lock()
        return lock


def member_list(path) -> frozenset | None:
    """The member list of the organization database at *path*: the current
    persona keys of the members in this node's fold of its complete ledger
    (orphaned events set aside, ``ledger.store.ledger_from_wires``). What the
    organization hello and discovery decide membership from (operator,
    2026-11-23).

    Cached per process under the path together with the ledger depth
    (``settingskit.authority.ledger_depth``: event-row count and newest
    rowid), read BEFORE the events: each call reads the depth (one query)
    and returns the cached list when it is unchanged, else rebuilds. One
    lock per path is held across the depth read and the rebuild, so
    concurrent callers after a ledger write rebuild once. A
    write that lands during a rebuild changes the depth, so the next call
    rebuilds again. Callers on an event loop call it through
    :func:`member_list_async` so a rebuild runs on a worker thread.

    None when this node holds no ledger there (no file, no event rows, or
    no genesis); that answer is never cached. A ledger that cannot be
    loaded (a row failing its content address or signature) raises."""
    from urllib.parse import quote

    from tools.network.ledger import fold
    from tools.network.ledger.settings_bridge import read_event_wires
    from tools.network.ledger.store import ledger_from_wires
    from tools.network.settingskit.authority import ledger_depth

    path = str(path)
    if not os.path.exists(path):
        return None
    with _path_lock(path):
        try:
            conn = sqlite3.connect(f"file:{quote(path, safe='/')}?mode=ro", uri=True)
        except sqlite3.Error:
            return None
        try:
            depth = ledger_depth(conn)
            if not depth[0]:
                return None
            with _member_lists_lock:
                cached = _member_lists.get(path)
            if cached is not None and cached[0] == depth:
                return cached[1]
            ledger = ledger_from_wires(read_event_wires(conn), where=path)
        finally:
            conn.close()
        if ledger.genesis_id is None:
            return None
        members = frozenset(mc.member_pubs(fold(ledger)))
        with _member_lists_lock:
            _member_lists[path] = (depth, members)
        return members


def ended_computer(path, machine_pub: str, persona_pub: str) -> bool:
    """Whether the member *persona_pub* has removed their computer that shows
    *machine_pub* in this organization, by the store at *path*: a row signed
    with their persona's own key. One signed by another member, or by a
    computer's delegate, says nothing."""
    from urllib.parse import quote

    from tools.graph.schemas.org_ended_computer import ENDED_COMPUTER_SET_ID

    conn = sqlite3.connect(f"file:{quote(str(path), safe='/')}?mode=ro", uri=True)
    try:
        return conn.execute(
            "SELECT 1 FROM settings WHERE set_id=? AND key=? AND signing_key=? "
            "AND signature IS NOT NULL LIMIT 1",
            (ENDED_COMPUTER_SET_ID, machine_pub, persona_pub)).fetchone() is not None
    finally:
        conn.close()


def ended_writers(conn: sqlite3.Connection) -> dict[str, set[str]]:
    """``{writer: personas}``: whose the removed computers were that wrote in
    the organization's store on *conn*, by the rows :func:`ended_computer`
    reads: signed with a persona's own key."""
    from tools.graph.schemas.org_ended_computer import ENDED_COMPUTER_SET_ID

    out: dict[str, set[str]] = {}
    for key, payload, persona in conn.execute(
            "SELECT key, payload, signing_key FROM settings WHERE set_id=? "
            "AND signature IS NOT NULL AND signing_key=terminal_persona", (ENDED_COMPUTER_SET_ID,)):
        out.setdefault(str(json.loads(payload).get("writer") or key), set()).add(str(persona))
    return out


async def member_list_async(path) -> frozenset | None:
    """:func:`member_list` on a worker thread, for a caller on an event loop."""
    import asyncio

    return await asyncio.to_thread(member_list, path)


def authenticator(machine_key, persona_cert, source: MembershipSource, *,
                  advertised_addresses: Callable[[], Any] | None = None):
    """The organization hello's authenticator for a member holding
    *machine_key* (its serving key) and *persona_cert* (its fleet:sync
    certificate over that key), deciding membership from the member list of
    *source*'s ledger database (:func:`member_list`)."""
    from tools.network.fleet_org_channel import OrgFleetAuthenticator

    path = str(source.ledger_path)
    return OrgFleetAuthenticator(
        machine_key, org=str(persona_cert.org), persona_cert=persona_cert,
        advertised_addresses=advertised_addresses,
        ledger_members=lambda: member_list(path),
        ended=lambda machine, persona: ended_computer(path, machine, persona))


# -- a process that serves organization members only ---------------------------


class _NoPersonalHello:
    """The personal-roster authenticator of a process that holds no
    personal fleet runtime: every personal hello is refused. The
    organization hello goes to the org channel (serve_fleet_transport routes
    by the hello's ``org``), never here. It has no machine key of its own
    (an org-only fleet sync scheduler: no personal root)."""

    machine_pub = None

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
