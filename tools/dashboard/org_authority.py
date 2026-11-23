"""Fold-based dashboard authorization — authority from the signed ledger.

Every dashboard authority decision is computed from the verified event
chain, never from a mutable projection (register D18). ``authorize``
opens the organization's authority ledger (hydration content-verifies
every stored event; a forged event never entered — ``Ledger.add``
verifies signatures at append), folds it at the requested head, reads
the persona's roles, and answers whether the union of those roles'
scope sets covers the required scope under the attenuation order
(exact, ``*``, and ``prefix:*`` covering).

Fail closed: a missing or genesis-less ledger raises (``GenesisError``
or the store's own errors) — the caller must refuse the action, but
must surface ``GenesisError`` as "ledger not founded", never as a
permission denial. Folds carry no ``now``, so authority is a pure function of
the head set and the head-keyed cache stays sound: a head advance
changes the key and recomputes; pinning ``at_head`` reproduces a past
decision exactly. The current fold is cached under the ledger depth, read
before the store is opened, so an unchanged ledger is answered from memory
with no store open.
"""

from __future__ import annotations

import threading
from typing import Dict, Optional, Tuple

from tools.network.ledger import LedgerStore, org_ledger_db_path, set_covers

#: (org, key) -> FoldState. One entry per org -- the most recent wins; a
#: miss evicts the org's older entries. The key of the current fold is the
#: ledger depth (settingskit.authority.ledger_depth, read before the store
#: is opened), so a hit opens no LedgerStore; a pinned head set is keyed by
#: the heads themselves.
_fold_cache: Dict[Tuple[str, tuple], object] = {}
#: Guards _fold_cache: discovery threads and the event loop read and
#: replace entries concurrently.
_fold_cache_lock = threading.Lock()


def _depth(path) -> Optional[tuple]:
    """The ledger depth of the database at *path*, or None when it cannot
    be read (no file): the caller then opens the store, which fails closed
    exactly as before."""
    import sqlite3
    from pathlib import Path
    from urllib.parse import quote

    from tools.network.settingskit.authority import ledger_depth

    if not Path(path).exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{quote(str(path), safe='/')}?mode=ro", uri=True)
    except sqlite3.Error:
        return None
    try:
        return ledger_depth(conn)
    finally:
        conn.close()


def _cached(org: str, key: tuple):
    with _fold_cache_lock:
        return _fold_cache.get((org, key))


def _remember(org: str, key: tuple, state) -> None:
    with _fold_cache_lock:
        for old in [k for k in _fold_cache if k[0] == org]:
            del _fold_cache[old]
        _fold_cache[(org, key)] = state


def _fold_at(org: str, at_head) -> object:
    path = org_ledger_db_path(org)
    if at_head is not None:
        key = ("heads",) + tuple(sorted(set(at_head)))
        cached = _cached(org, key)
        if cached is not None:
            return cached
        store = LedgerStore(path)
        try:
            state = store.fold(heads=list(key[1:]))
        finally:
            store.close()
        _remember(org, key, state)
        return state
    depth = _depth(path)
    key = ("depth", str(path), depth)
    if depth is not None:
        cached = _cached(org, key)
        if cached is not None:
            return cached
    store = LedgerStore(path)
    try:
        state = store.fold()
    finally:
        store.close()
    if depth is not None and depth[0]:
        _remember(org, key, state)
    return state


def authorize(org: str, persona_pub: str, required_scope: str, at_head=None) -> bool:
    """True iff *persona_pub*'s roles cover *required_scope* at the head.

    *at_head* pins an explicit head set (an iterable of event ids);
    ``None`` folds at the ledger's current heads.
    """
    state = _fold_at(org, at_head)
    patterns = set()
    for role in state.roles(persona_pub):
        view = state.role_defs.get(role)
        if view is not None:
            patterns.update(view.scope_set)
    return set_covers(patterns, required_scope)


#: The host role's marker scope (decision note graph://d8214670-eb6 §7.2).
HOST_SCOPE = "host:serve"


def is_host(org: str, persona_pub: str, at_head=None) -> bool:
    """True iff *persona_pub* -- the key a hello proves: a member's current
    key -- holds a role that names ``host:serve`` itself in its scope set,
    at the head (decision note graph://d8214670-eb6, T8: "is a
    host" is read from the fold at each point of use).

    Deliberately NOT :func:`authorize`: its covering order lets an owner's
    ``*`` (or a ``host:*``) cover ``host:serve``, which would make every owner
    a host -- synced the host projection, called as a host caller. Being a
    host is holding the host role, never being allowed what it allows.
    Fails closed as :func:`authorize` does (a missing ledger raises).
    """
    return _holds_host(_fold_at(org, at_head), persona_pub)


def _holds_host(state, key: str) -> bool:
    """Whether *key* is a host's key in *state*: a member's CURRENT key (a
    key it rekeyed away from, or a removed member's, is no host's), or a key
    holding a bare role grant, whose roles name ``host:serve``."""
    persona = state.persona_for_key(key)
    if persona is not None:
        member = state.members.get(persona)
        if member is None or member.current_key != key:
            return False
        roles = member.roles
    else:
        roles = state.roles(key)
    for role in roles:
        view = state.role_defs.get(role)
        if view is not None and HOST_SCOPE in view.scope_set:
            return True
    return False


def hosts_of(state) -> list:
    """The current members of the folded *state* that are hosts, as the
    fold's ``MemberView`` rows (claim ``profile`` included), by current
    key; a host is called by its ``current_key``."""
    return sorted((view for view in state.members.values()
                   if _holds_host(state, view.current_key)), key=lambda v: v.current_key)


def hosts(org: str, at_head=None) -> list:
    """:func:`hosts_of` *org* at the head. A removed member is in none of
    them. Fails closed as :func:`is_host` does."""
    return hosts_of(_fold_at(org, at_head))
