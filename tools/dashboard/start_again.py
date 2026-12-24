"""Begin an unfinished set-up again, as if nobody had been here.

A set-up without its password (unfinished_setup.py) can only go on in the
browser that has its hold, or with a recovery code that was saved. Where both
are gone nobody can ever open that key, and the person has to begin anew.

What the set-up wrote lies in many places of this computer's own store and the
person's. So nothing is picked out: just before the key is stored,
:func:`keep` copies both stores, and :func:`start_again` puts the copies back.
Only the ticket is carried over by which this computer gets a name back that
it gave up (own_name.py). Then the worker ends, so that nothing of the old key
stays in memory; the supervisor starts another.

It refuses unless the set-up is unfinished by the key itself and nothing was
made here: a computer with a session or an organization is somebody's.
"""
from __future__ import annotations

import functools
import logging
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

logger = logging.getLogger("uvicorn.error")

STORES = ("machine", "personal")        # in this order, see start_again()
TICKET_SET = "autonomy.network.own-name-ticket"
IDENTITY_SET = "autonomy.identity.personal"
#: The stores, held against any write until this worker has ended.
_shut: list[sqlite3.Connection] = []
_LOCK = threading.Lock()


class Refused(Exception):
    """Why it isn't done, for the person."""


def _folder() -> Path:
    from tools.data_paths import DATA_ROOT
    return Path(DATA_ROOT) / "unfinished-setup"


def _path(store: str) -> Path:
    from tools.graph.db import _org_db_path
    return Path(_org_db_path(store))


def keep() -> None:
    """Copy both stores as they are before the key. Raises when it can't:
    then no unfinished key is stored either."""
    from tools import sqlite_snapshot
    from tools.graph.db import GraphDB

    folder = _folder()
    forget()
    folder.mkdir(mode=0o700, parents=True)
    for store in STORES:
        if not _path(store).exists():       # nobody has needed it on this computer yet
            GraphDB(_path(store), create=True).close()
        sqlite_snapshot.snapshot(_path(store), folder / f"{store}.db")
        os.chmod(folder / f"{store}.db", 0o600)
    with closing(sqlite3.connect(folder / "personal.db")) as copy:
        if copy.execute("SELECT 1 FROM settings WHERE set_id = ?", (IDENTITY_SET,)).fetchone():
            forget()
            raise RuntimeError("somebody is here already")


def forget() -> None:
    """The set-up is finished, or begins anew: the copies go."""
    shutil.rmtree(_folder(), ignore_errors=True)


def _something_was_made() -> bool:
    from tools.dashboard import identity_routes, passkey_gate, server
    from tools.dashboard.dao import auth_db

    return (auth_db.any_session_started() or server._has_collaborative_org()
            or bool(identity_routes._passkey_rows()) or passkey_gate.enrolled_count() > 0)


def _ticket() -> list[tuple[int, str, dict]]:
    """The tickets this computer holds, to be written again afterwards."""
    from tools.graph import schemas, settings_ops

    if not any(schemas.get_schema(TICKET_SET, r) for r in (1, 2, 3)):
        return []
    revision = max(r for r in (1, 2, 3) if schemas.get_schema(TICKET_SET, r))
    return [(revision, key, dict(member.payload))
            for key, member in settings_ops.read_owned_set(TICKET_SET, org="machine").to_dict().items()]


def _put_back(store: str) -> None:
    """The copy becomes the store, in one change that every open connection
    sees; the file stays the same one."""
    with closing(sqlite3.connect(f"file:{_folder() / f'{store}.db'}?mode=ro", uri=True)) as copy, \
            closing(sqlite3.connect(_path(store), timeout=15)) as live:
        copy.backup(live)
        live.execute("PRAGMA wal_checkpoint(TRUNCATE)")


#: What the store has and its copy doesn't, but for the ticket.
_ONLY_IN_THE_STORE = ("SELECT 1 FROM (SELECT set_id, key, payload FROM main.settings WHERE set_id != ?"
                      " EXCEPT SELECT set_id, key, payload FROM copy.settings)")


def _shut_the_stores() -> None:
    """Until the worker ends, whatever still runs in it knows the old key. So
    both stores take no write from here on: this holds their write lock, and
    then looks whether something slipped in after the copies were put back."""
    for conn in _shut:
        conn.close()
    _shut.clear()
    for store in STORES:
        conn = sqlite3.connect(_path(store), timeout=15, check_same_thread=False, isolation_level=None)
        _shut.append(conn)
        conn.execute("ATTACH DATABASE ? AS copy", (str(_folder() / f"{store}.db"),))
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute(_ONLY_IN_THE_STORE, (TICKET_SET,)).fetchone():
            raise _SlippedIn(store)


class _SlippedIn(Exception):
    pass


def open_again() -> None:
    """For a caller whose worker goes on after all."""
    for conn in _shut:
        conn.close()
    _shut.clear()


def _forget_in_memory() -> None:
    """What the old key left in memory-backed folders: its certificate, the
    connection's key, the gate's files, the vault's copies."""
    from tools.dashboard import link_serving_supervisor, passkey_gate, service_certificate, unlock_routes

    unlock_routes._clear_vault_snapshot()
    for folder in (link_serving_supervisor._serving_key_ramfs_dir(), service_certificate.PERSONA_CERT_ROOT, passkey_gate.runtime_dir()):
        _left_lying(functools.partial(_empty, folder))


def _empty(folder: Path) -> None:
    """All that is in it goes; the folder itself stays. A container has it
    mounted, and would go on with a removed one, not see a new one. What
    can't be removed doesn't keep the rest, and is said at the end."""
    try:
        inside = list(os.scandir(folder))
    except FileNotFoundError:
        return
    left: list[Exception] = []
    for entry in inside:
        try:
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(entry.path, onexc=lambda _call, _path, why: left.append(why))
            else:
                os.unlink(entry.path)
        except OSError as why:
            left.append(why)
    if left:
        raise ExceptionGroup("not everything could be removed", left)


def name_after() -> str:
    """What would become of the name, asked before the person decides."""
    try:
        from tools.dashboard import own_name
        return own_name.give_back(only_ask=True)
    except Exception:           # noqa: BLE001 - not known: the safer sentence
        logger.warning("start again: what becomes of the name is not known", exc_info=True)
        return "stays"


def start_again() -> str:
    """Do it. Returns what becomes of the name: "free", "stays" or "none".
    The worker ends soon after; the caller ends it as soon as the answer is
    out (:func:`end_worker`)."""
    from tools.dashboard import link_serving_supervisor, unfinished_setup, unlock_routes
    from tools.dashboard.dao import identity_sessions
    from tools.graph import settings_ops

    with _LOCK:
        unfinished_setup.bust()
        if not unfinished_setup.unfinished():
            raise Refused("This account is finished. There is nothing to begin again.")
        if _something_was_made():
            raise Refused("There is something in Autonomy already, so it can't begin again.")
        if not all((_folder() / f"{store}.db").is_file() for store in STORES):
            raise Refused("This set-up can't begin again by itself. Remove Autonomy and install it once more.")
        # The sign-ins lie in a store of their own, which isn't put back: none
        # of the old key's may be there for the next person. First of all,
        # before the name is given back: if this fails nothing is changed.
        # Whoever still has the hold signs in again.
        identity_sessions.revoke_all(reason="set-up begun again", now=time.time())
        name = "none"
        try:
            from tools.dashboard import own_name
            name = own_name.give_back()
        except Exception:       # noqa: BLE001 - the name stays taken; that stops nothing
            logger.warning("start again: the name was not given back", exc_info=True)
            name = "stays"
        tickets = _ticket()
        link_serving_supervisor.get_supervisor().stop_all()
        # From here on there is one way out: this worker ends, whatever is
        # raised and whoever has gone away before the answer. Its memory
        # belongs to the old key, and the stores stay shut as long as it lives.
        _end_in(PUT_BACK_WITHIN_S)
        try:
            # This computer's store first: a key without it can begin again
            # once more, while a computer's entry without its key could not.
            for attempt in range(3):
                open_again()
                for store in STORES:
                    _put_back(store)
                for revision, key, payload in tickets:
                    settings_ops.upsert_by_key(TICKET_SET, revision, key, payload, org="machine")
                try:
                    _shut_the_stores()
                    break
                except _SlippedIn:
                    if attempt == 2:
                        raise
            _left_lying(forget)
        finally:
            # Also when it broke off: the key may be gone by then.
            _left_lying(_forget_in_memory)
            # Once more: a page with the hold signs in by itself, also in the
            # seconds since.
            _left_lying(lambda: identity_sessions.revoke_all(reason="set-up begun again", now=time.time()))
            _left_lying(unlock_routes.bust_enforce_cache)
            _end_in(ANSWER_WITHIN_S)
        logger.warning("start again: the unfinished set-up is gone (name: %s)", name)
        return name


def _left_lying(clear) -> None:
    """Clear something away that the next worker can do without."""
    try:
        clear()
    except Exception:       # noqa: BLE001 - said, and the rest goes on
        logger.exception("start again: something of the old set-up was left lying")


#: How long putting the copies back may take at most, and how long the answer
#: may take to go out afterwards.
PUT_BACK_WITHIN_S, ANSWER_WITHIN_S = 60.0, 2.0
_clock: threading.Timer | None = None


def _end_in(seconds: float) -> None:
    """End this worker by then, at the latest."""
    global _clock
    if _clock is not None:
        _clock.cancel()
    _clock = threading.Timer(seconds, lambda: end_worker())
    _clock.daemon = True
    _clock.start()


def end_worker() -> None:
    """End this worker without the vault copy a reload keeps: what is in its
    memory belongs to the key that is gone."""
    from tools.dashboard import unlock_routes

    try:
        unlock_routes._clear_vault_snapshot()
    finally:
        os._exit(0)
