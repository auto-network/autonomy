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

    folder = _folder()
    forget()
    folder.mkdir(mode=0o700, parents=True)
    for store in STORES:
        sqlite_snapshot.snapshot(_path(store), folder / f"{store}.db")
        os.chmod(folder / f"{store}.db", 0o600)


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


def _forget_in_memory() -> None:
    """What the old key left in memory-backed folders: its certificate, the
    connection's key, the gate's files, the vault's copies."""
    from tools.dashboard import link_serving_supervisor, passkey_gate, service_certificate, unlock_routes

    unlock_routes._clear_vault_snapshot()
    for folder in (link_serving_supervisor._serving_key_ramfs_dir(), service_certificate.PERSONA_CERT_ROOT, passkey_gate.runtime_dir()):
        shutil.rmtree(folder, ignore_errors=True)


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
    The caller ends the worker once the answer is out (:func:`end_worker`)."""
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
        name = "none"
        try:
            from tools.dashboard import own_name
            name = own_name.give_back()
        except Exception:       # noqa: BLE001 - the name stays taken; that stops nothing
            logger.warning("start again: the name was not given back", exc_info=True)
            name = "stays"
        tickets = _ticket()
        link_serving_supervisor.get_supervisor().stop_all()
        # This computer's store first: a key without it can begin again once
        # more, while a computer's entry without its key could not.
        for store in STORES:
            _put_back(store)
        for revision, key, payload in tickets:
            settings_ops.upsert_by_key(TICKET_SET, revision, key, payload, org="machine")
        identity_sessions.revoke_all(reason="set-up begun again", now=time.time())
        _forget_in_memory()
        unlock_routes.bust_enforce_cache()
        logger.warning("start again: the unfinished set-up is gone (name: %s)", name)
        return name


def end_worker() -> None:
    """End this worker without the vault copy a reload keeps: what is in its
    memory belongs to the key that is gone."""
    from tools.dashboard import unlock_routes

    try:
        unlock_routes._clear_vault_snapshot()
    finally:
        os._exit(0)
