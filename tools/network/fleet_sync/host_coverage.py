"""Which host-readable sets a host's store has been swept for, and the
re-sweep that fetches a set the host was never swept for.

A host pulls an organization store under Projection.HOST: a delta serves the
transactions above its watermark that cite rows of the host-readable sets.
A set made host-readable later (auto-ioidh's autonomy.workspace.provision)
has rows the host's watermark passed while the set was not readable: no
delta ever cites them again, and only a sweep carries them.

So a server names the sets its HOST projection serves (``host_sets`` on
``sweep.begin`` and on the ``pull.begin`` that opens every HOST delta), and
the host keeps, per store, the sets its completed sweeps covered. When a
server names a set the host was not swept for, the host clears its finished
bootstrap and asks for a sweep on its next pull. That is correct whichever
side updated first: a server without the set names nothing new, and the one
that has it triggers the sweep when it serves. A store that predates this
record has covered nothing, so it sweeps once.

Local bookkeeping: these tables are not replicated (no TABLE_POLICIES entry).
"""

from __future__ import annotations

import sqlite3
from typing import Iterable

_COVERED = ("CREATE TABLE IF NOT EXISTS fleet_sync_host_coverage("
            "set_id TEXT PRIMARY KEY)")
_PENDING = ("CREATE TABLE IF NOT EXISTS fleet_sync_host_resweep("
            "singleton INTEGER PRIMARY KEY CHECK(singleton=1))")
#: A server names at most this many sets (today: five).
MAX_HOST_SETS = 256


def parse_host_sets(control: object) -> "frozenset[str] | None":
    """The ``host_sets`` a control record names, or None when it names none
    (a server older than this record). Malformed is None too: a bad list
    never triggers a sweep and never records coverage."""
    value = control.get("host_sets") if isinstance(control, dict) else None
    if (not isinstance(value, list) or len(value) > MAX_HOST_SETS
            or not all(isinstance(s, str) and s and len(s) <= 200 for s in value)):
        return None
    return frozenset(value)


def _exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (table,)).fetchone() is not None


def covered(conn: sqlite3.Connection) -> frozenset[str]:
    if not _exists(conn, "fleet_sync_host_coverage"):
        return frozenset()
    return frozenset(r[0] for r in conn.execute("SELECT set_id FROM fleet_sync_host_coverage"))


def record_covered(conn: sqlite3.Connection, set_ids: Iterable[str]) -> None:
    """A completed sweep carried every row of *set_ids*."""
    with conn:
        conn.execute(_COVERED)
        conn.executemany("INSERT OR IGNORE INTO fleet_sync_host_coverage(set_id) VALUES(?)",
                         [(s,) for s in set_ids])


def resweep_pending(conn: sqlite3.Connection) -> bool:
    return _exists(conn, "fleet_sync_host_resweep") and conn.execute(
        "SELECT 1 FROM fleet_sync_host_resweep").fetchone() is not None


def request_resweep(conn: sqlite3.Connection) -> None:
    """Ask for a sweep on the next pull: the marker, and the finished
    bootstrap row cleared so the sweep anchors afresh (begin_bootstrap
    keeps an existing row's frontier). Never called while a bootstrap is in
    progress (the caller checks)."""
    with conn:
        conn.execute(_PENDING)
        conn.execute("INSERT OR IGNORE INTO fleet_sync_host_resweep(singleton) VALUES(1)")
        if _exists(conn, "fleet_sync_bootstrap"):
            conn.execute("DELETE FROM fleet_sync_bootstrap WHERE phase='complete'")


def clear_resweep(conn: sqlite3.Connection) -> None:
    """The asked-for sweep began: its own bootstrap row now carries it."""
    if _exists(conn, "fleet_sync_host_resweep"):
        with conn:
            conn.execute("DELETE FROM fleet_sync_host_resweep")
