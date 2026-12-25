"""A member's augmented ledger: the organization's events plus private group events.

A private group's charter and membership events are full signed ledger
events that never enter the replicated organization ledger (design of record
graph://912cc9da-fb3 §2a). A member who can open them folds them together
with the public events in one in-memory :class:`Ledger`, and runs the
unchanged ``fold``: ``FoldState.groups`` then includes the private groups,
and ⊆, cascade (intersection with the roster), concurrent-revoke-outranks,
the admin-set rule and the per-group loss heads all apply as written. The
ledger's own ancestry is the union ancestry acceptance needs.

This module takes the DECRYPTED private events as its input; where they are
stored and how they are opened is the envelope pool's (B2), and joining the
two is B3's.

A private event's parents are the organization heads plus its group's heads,
so organization events never cite a private one. A private event is only ever
a group record or a group's content entry: any other kind of event carried
privately would give the members who hold it a different organization fold
from everyone else. A content entry changes no organization state.
"""

from __future__ import annotations

import dataclasses
import threading
import weakref
from collections import OrderedDict, deque

from tools.network.ledger import Ledger, fold

from .errors import MalformedRecordError
from .groups import CHARTER_EVENT, EVENT_TYPE_FOR_OP, record_from_ledger_payload

#: A private group's content entry: every row of the group (content or
#: secured-layer generation) counts only through one (auto-9wy3r.1).
CONTENT_EVENT = "group.content"
PRIVATE_EVENT_TYPES = frozenset({CHARTER_EVENT, *EVENT_TYPE_FOR_OP.values(), CONTENT_EVENT})


def event_group_id(event) -> str:
    """The group a private event belongs to: a content entry names it, a
    charter, add or remove carries it as its record's charter id."""
    if event.type == CONTENT_EVENT:
        return event.payload["group_id"]
    return record_from_ledger_payload(event.payload).charter_id


def content_entry_payload(group_id: str, digest: str, signer: str, object_id: str) -> dict:
    """The payload of the entry that anchors one row in the group's chain:
    the row (its digest and signer) and the slot it writes (*object_id*)."""
    return {"type": CONTENT_EVENT, "group_id": group_id, "digest": digest, "signer": signer,
            "object": object_id}


def augmented_ledger(public: Ledger, private_events) -> Ledger:
    """A fresh in-memory ledger holding *public*'s events and *private_events*.

    Raises :class:`MalformedRecordError` for a private event that is not a
    group charter, add or remove, and the ledger's own errors for one that
    does not verify or whose parents are in neither set.
    """
    private_events = list(private_events)
    for event in private_events:
        if event.type not in PRIVATE_EVENT_TYPES:
            raise MalformedRecordError(
                f"a private event must be a group record, not {event.type!r}"
            )
    ledger = Ledger()
    ledger.ingest([*public.events(), *private_events])
    return ledger


def ledger_seams(ledger: Ledger, now=None) -> tuple:
    """``(frontier, fold_at, ancestry)`` over *ledger*, in the shape a vault
    sealer's ``ledger_provider`` returns."""
    return (
        fold(ledger, now=now),
        lambda heads: fold(ledger, heads=list(heads), now=now),
        ledger.ancestry,
    )


def _refuse(self, *_args, **_more):
    raise TypeError("this state is shared by everybody who asks: read it, never change it")


class _Kept(dict):
    """A table as any other to whoever reads it; it refuses every change. A
    copy of it is an ordinary one."""

    __setitem__ = __delitem__ = __ior__ = _refuse
    clear = pop = popitem = setdefault = update = _refuse

    def __reduce_ex__(self, _protocol):
        return dict, (dict(self),)


class _KeptList(list):
    """The same for a list."""

    __setitem__ = __delitem__ = __iadd__ = __imul__ = _refuse
    append = clear = extend = insert = pop = remove = reverse = sort = _refuse

    def __reduce_ex__(self, _protocol):
        return list, (list(self),)


def _all_kept(value):
    """*value* with every table and list in it, however deep, refusing changes."""
    if isinstance(value, dict):
        return _Kept({key: _all_kept(one) for key, one in value.items()})
    if isinstance(value, list):
        return _KeptList(map(_all_kept, value))
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        inside = {f.name: _all_kept(one) for f in dataclasses.fields(value) if f.init
                  and isinstance(one := getattr(value, f.name), (dict, list))}
        return dataclasses.replace(value, **inside) if inside else value
    return value


def _unchangeable(state):
    """*state* as it may be handed to many."""
    for name, table in list(vars(state).items()):
        if isinstance(table, dict) and not name.startswith("_"):
            setattr(state, name, _all_kept(table))
    state.let_go()
    return state


#: What all kept states of this process may take together, about.
KEPT_BYTES = 64 * 1024 * 1024
#: What one is reckoned at, for itself and for each entry it folds: twice what
#: was measured (20 KB at 40 entries, 126 KB at 500).
_STATE_BYTES, _ENTRY_BYTES = 16_000, 500
_kept: "OrderedDict[tuple, tuple]" = OrderedDict()      # (whose, heads) -> (state, bytes)
_kept_bytes = 0
_kept_lock = threading.Lock()                           # nothing is waited for under it
_ended: "deque[object]" = deque()                       # views that are gone, their states not yet


def _drop(keys) -> None:
    global _kept_bytes
    for key in keys:
        gone = _kept.pop(key, None)
        if gone is not None:
            _kept_bytes -= gone[1]


class KeptStates:
    """The states one view asked for, by the heads they are at. A state
    depends on its heads' ancestors alone (an id is the hash of the whole
    entry, its parents included) and on no time, so it stays true whatever
    comes after them, and in every ledger that holds them. All views of the
    process share one measure: the longest unused goes first."""

    def __init__(self):
        self._whose = object()
        weakref.finalize(self, _forget_all, self._whose)

    def at(self, ledger: Ledger, heads=None):
        at = ledger.heads() if heads is None else tuple(sorted(set(heads)))
        for head in at:
            ledger.get(head)                    # one that isn't here is refused as ever
        key = (self._whose, at)
        with _kept_lock:
            _forget_ended()
            if key in _kept:
                _kept.move_to_end(key)
                return _kept[key][0]
        state = _unchangeable(fold(ledger, heads=list(at)))
        size = _STATE_BYTES + _ENTRY_BYTES * len(state.valid)
        global _kept_bytes
        with _kept_lock:
            _drop([key])
            _kept[key] = state, size
            _kept_bytes += size
            while _kept_bytes > KEPT_BYTES and len(_kept) > 1:
                _drop([next(iter(_kept))])
        return state

    def carry_into(self, ledger: Ledger) -> None:
        """*ledger* is the whole chain as it is now: what was at heads it no
        longer holds goes, the rest reads from it."""
        held = ledger.all_ids()
        with _kept_lock:
            mine = [(key, state) for key, (state, _size) in _kept.items() if key[0] is self._whose]
            _drop([key for key, _state in mine if not held.issuperset(key[1])])
        for (_whose, at), state in mine:
            if held.issuperset(at):
                state.let_go(ledger)


def _forget_ended() -> None:
    """Under the lock: the states of views that are gone."""
    while _ended:
        whose = _ended.popleft()
        _drop([key for key in _kept if key[0] is whose])


def _forget_all(whose) -> None:
    """A view is gone. The collector may call this in the middle of anything,
    also while this very thread holds the lock: it never waits for it. Then
    whoever takes the lock next does it."""
    _ended.append(whose)
    if _kept_lock.acquire(blocking=False):
        try:
            _forget_ended()
        finally:
            _kept_lock.release()


def kept_seams(ledger: Ledger, states: KeptStates) -> tuple:
    """:func:`ledger_seams` to be kept and handed out as long as *ledger* is
    what there is."""
    return states.at(ledger), lambda heads: states.at(ledger, heads), ledger.ancestry
