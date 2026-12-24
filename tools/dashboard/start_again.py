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
made here since: a session or an organization is somebody's. What was there
before the key stands in no way: it is in the copies too, or in stores of its
own, which stay as they are.

While it is at work nothing else is (unfinished_setup.begins_again): a password
saved meanwhile would finish a key that goes.
"""
from __future__ import annotations

import functools
import json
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
    (folder / BEFORE).write_text(json.dumps(_there()))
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


#: What was on this computer before the key, beside the copies.
BEFORE = "before.json"


def _there() -> dict[str, list[str]]:
    from tools.dashboard import identity_routes, passkey_gate, server
    from tools.dashboard.dao import auth_db

    return {"sessions": auth_db.sessions_ever_started(), "organizations": server._collaborative_orgs(),
            "passkeys": [row.key for row in identity_routes._passkey_rows()],
            "passkeys at the address": [row["credential_id"] for row in passkey_gate.record().get("credentials") or []]}


def _something_was_made() -> bool:
    """Whether there is anything that wasn't there before the key."""
    before = json.loads((_folder() / BEFORE).read_text())
    return any(set(now) - set(before[what]) for what, now in _there().items())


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


def _files_since() -> list[str]:
    """The files stored since the key, a photo chosen for the person. Their
    rows go with the store, so nobody would find them again. One that another
    store names too stays, and so do all of them when one can't be asked."""
    from tools.graph.cross_org import all_store_slugs

    def named(path: Path) -> set[str]:
        with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=15)) as conn:
            return {file for file, in conn.execute("SELECT file_path FROM attachments")}
    since = named(_path("personal")) - named(_folder() / "personal.db")
    for slug in all_store_slugs() if since else ():
        if slug != "personal":
            since -= named(_path(slug))
    return sorted(since)


def _slipped_in(conn: sqlite3.Connection) -> str | None:
    """The first table of the store with something its copy doesn't have, but
    for the ticket. The search index is left out: it only repeats the others."""
    tables = conn.execute("SELECT name, sql FROM main.sqlite_master WHERE type = 'table'").fetchall()
    copied = {name for name, in conn.execute("SELECT name FROM copy.sqlite_master WHERE type = 'table'")}
    index = tuple(name for name, sql in tables if (sql or "").upper().startswith("CREATE VIRTUAL"))
    for name, _sql in tables:
        if name in index or name.startswith(tuple(f"{one}_" for one in index)) or name.startswith("sqlite_"):
            continue
        what, but, args = "*", "", ()
        if name == "settings":                  # a time written anew says nothing
            what, but, args = "set_id, key, payload", " WHERE set_id != ?", (TICKET_SET,)
        table = '"' + name.replace('"', '""') + '"'
        more = f" EXCEPT SELECT {what} FROM copy.{table}" if name in copied else ""
        if conn.execute(f"SELECT 1 FROM (SELECT {what} FROM main.{table}{but}{more}) LIMIT 1", args).fetchone():
            return name
    return None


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
        if table := _slipped_in(conn):
            raise _SlippedIn(f"{store}: {table}")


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
    from tools.dashboard import carried_hold, unfinished_setup, unlock_routes
    from tools.dashboard.dao import identity_sessions

    with _LOCK:
        unfinished_setup.begins_again(True)
        try:
            unfinished_setup.bust()
            if not unfinished_setup.unfinished():
                raise Refused("Your password is saved already, so nothing begins again.")
            if not all((_folder() / name).is_file() for name in (BEFORE, *(f"{store}.db" for store in STORES))):
                raise Refused("This set-up can't begin again by itself. Remove Autonomy and install it once more.")
            if _something_was_made():
                raise Refused("There is something in Autonomy already, so it can't begin again.")
            # The sign-ins lie in a store of their own, which isn't put back:
            # none of the old key's may be there for the next person. If this
            # fails nothing is changed. Whoever still has the hold signs in again.
            identity_sessions.revoke_all(reason="set-up begun again", now=time.time())
            carried_hold.forget()
        except BaseException:
            unfinished_setup.begins_again(False)        # nothing was changed; it goes on
            raise
        # From here on there is one way out: this worker ends, whatever is
        # raised and whoever has gone away before the answer. Its memory
        # belongs to the old key, and the stores stay shut as long as it lives.
        _end_in(DONE_WITHIN_S)
        try:
            return _begin_again()
        finally:
            # Also when it broke off: the key may be gone by then.
            _left_lying(_stop_the_connections)
            _left_lying(_forget_in_memory)
            _left_lying(lambda: identity_sessions.revoke_all(reason="set-up begun again", now=time.time()))
            _left_lying(unlock_routes.bust_enforce_cache)
            _end_in(ANSWER_WITHIN_S)


def _begin_again() -> str:
    from tools.graph import settings_ops

    name = "none"
    try:
        from tools.dashboard import own_name
        name = own_name.give_back()
    except Exception:       # noqa: BLE001 - the name stays taken; that stops nothing
        logger.warning("start again: the name was not given back", exc_info=True)
        name = "stays"
    # Nothing here may keep the person from beginning again: tried once more,
    # it would only stop at the same thing.
    tickets = _left_lying(_ticket) or []
    files = _left_lying(_files_since) or []
    _left_lying(_stop_the_connections)
    # This computer's store first: a key without it can begin again once more,
    # while a computer's entry without its key could not.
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
    for path in files:
        _left_lying(functools.partial(Path(path).unlink, missing_ok=True))
    _left_lying(forget)
    logger.warning("start again: the unfinished set-up is gone (name: %s)", name)
    return name


def _stop_the_connections() -> None:
    from tools.dashboard import link_serving_supervisor
    link_serving_supervisor.get_supervisor().stop_all()


def _left_lying(clear):
    """Clear something away, or look for it, that the next worker can do without."""
    try:
        return clear()
    except Exception:       # noqa: BLE001 - said, and the rest goes on
        logger.exception("start again: something of the old set-up was left lying")


#: How long all of it may take at most (the name's network has 25 s of it), and how long the answer
#: may take to go out afterwards.
DONE_WITHIN_S, ANSWER_WITHIN_S = 90.0, 2.0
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
        # One begun in between would outlive this worker, with the old key.
        last = threading.Thread(target=_left_lying, args=(_stop_the_connections,), daemon=True)
        last.start()
        last.join(5)
    finally:
        os._exit(0)
