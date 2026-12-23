"""Where a session is: ``name@machine``, in one place (auto-kh7zk).

A machine is called by its fleet name. A computer has none before a second one
joins or somebody types one in, and then it is called by the beginning of its
durable key, as everywhere else in the dashboard: that stays the same over
updates, resolves to one machine at most, and still does once it has a name.

Until 2026-12-23 such a computer wrote the name its system gives itself, in
Docker the container's id: nothing resolved that, so no answer and no message
reached a session there, and it was another one after every update. Rows with
such an address are still found: a session's name stands in the table of the
machine it ran on, and in that machine's presence rows.

Written with :func:`here`, read through :func:`now` (runtime.own_rows),
delivered to :func:`at`. Never shown to a person."""
from __future__ import annotations

import logging
import re
import threading
import time

logger = logging.getLogger(__name__)
KEPT_S = 3.0                    # a page asks for hundreds of addresses
KEY = 12                        # of the 64 characters; resolve_machine takes 8 or more and refuses two that fit
LIKE_A_KEY = re.compile(r"[0-9a-f]{8,}", re.I)          # as resolve_machine reads one
_lock = threading.Lock()
_NONE: tuple = ("", {}, {}, {}, {})
_kept: tuple[float, tuple[str, dict, dict, dict, dict]] = (float("-inf"), _NONE)


def _machines() -> tuple[str, dict[str, str], dict[str, str], dict, dict]:
    """(this machine's key or '', {key: machine id}, {machine id: name},
    {session: keys of the machines it ran on, '' this one} once it was needed,
    {machine as written: its key or None}, filled as they are asked for)"""
    global _kept
    with _lock:
        if time.monotonic() - _kept[0] >= KEPT_S:
            from tools.dashboard import session_presence
            local = session_presence.local_machine()
            _kept = (time.monotonic(), (local.machine_pub if local else "", session_presence._active_roster() or {}, session_presence._machine_names(), {}, {}))
        return _kept[1]


def forget() -> None:
    """For a name that was given just now, and for tests."""
    global _kept
    _kept = (float("-inf"), _NONE)


def called(pub: str) -> str:
    """What the machine with the key *pub* is called in an address."""
    _here, roster, names, *_ = _machines()
    name = names.get(roster.get(pub, "")) or ""
    # Two of one name resolve to neither, and one that reads like a key is taken for a key.
    return name if name and not LIKE_A_KEY.fullmatch(name) and sum(1 for i in roster.values() if (names.get(i) or "").lower() == name.lower()) == 1 else pub[:KEY]


def by_id(machine_id: str) -> str:
    """The same from a machine's id, '' for one that isn't in the fleet."""
    pub = next((p for p, i in _machines()[1].items() if i == machine_id), "")
    return called(pub) if pub else ""


def here() -> str:
    """This machine, '' before it has a key: then nobody has signed in yet."""
    pub = _machines()[0]
    return called(pub) if pub else ""


def _whose(name: str) -> str | None:
    """The one machine that has a session of this *name*: '' this one, a key,
    or None when none or more than one says so. A name carries the second it
    was started in, so two are rare; then nobody is written to."""
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db
    mine, roster, _names, ran, _written = _machines()
    if not ran:
        there = {n: {p for p in pubs if p in roster and p != mine} for n, pubs in session_presence.ran_on().items()}
        for n in dashboard_db.session_names():
            there.setdefault(n, set()).add("")
        ran.update(there or {"": set()})
    found = ran.get(name) or ()
    return next(iter(found)) if len(found) == 1 else None


def _pub(ref: str) -> str | None:
    """The key of the machine *ref* is on, '' for this one, None unknown."""
    from tools.dashboard import session_control_client
    name, _, machine = ref.partition("@")
    mine, roster, names, _ran, written = _machines()
    if not machine:
        return ""
    if machine not in written:
        written[machine] = session_control_client.resolve_machine(machine, roster=roster, names=names)
    pub = written[machine]
    return ("" if pub == mine else pub) if pub else _whose(name)


def at(ref: str) -> tuple[str, object] | None:
    """Where to send what is for *ref*, as remote_api.resolve says it."""
    from tools.dashboard import remote_api
    machine = ref.partition("@")[2]
    found = remote_api.resolve(machine) if machine else None
    if found is None or found[0] != "unknown":
        return found
    pub = _whose(ref.partition("@")[0])
    return found if pub is None else None if pub == "" else (remote_api.FLEET, pub)


def is_here(ref: str) -> bool:
    return at(ref) is None


def now(ref: str) -> str:
    """*ref* as it is written today, whatever its machine was called when it
    was stored. One that nobody knows stays as it is."""
    name, _, machine = str(ref or "").partition("@")
    if not machine:
        return ref
    try:
        pub = _pub(ref)
        called_ = None if pub is None else here() if pub == "" else called(pub)
        return f"{name}@{called_}" if called_ else ref
    except Exception:  # noqa: BLE001 — an address is never worth a page
        logger.warning("summary: the address %s can't be looked up", ref, exc_info=True)
        return ref
