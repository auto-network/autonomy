"""Per-connection SQLite defaults every process applies (operator ruling
2026-09-29: never ``synchronous=FULL``).

``PRAGMA synchronous`` is a CONNECTION setting, not a database one (unlike
``journal_mode=WAL``, which is persisted in the file), so every opener
decides it and the library default is FULL: an fsync of the WAL on every
commit. On the fleet-sync apply path that is one durable commit per
replicated transaction — measured at 12 ms each on an overlay filesystem
(2026-09-29, auto-fkqz6), a ceiling of 83 transactions per second, 46
observed, the reason a catch-up crawls. With WAL, ``synchronous=NORMAL``
keeps the database consistent across application and OS crashes and syncs
the WAL before each checkpoint; only the last commits before a power loss
may roll back. Measured: 63,000 commits per second on the same disk.

Two places keep FULL deliberately and are left as written: the usage
accounting spool and ledger (tools/network/accounting), which write one
row per five-minute batch and state a durable-before-delivery contract.

This module lives in the network tree because the registry's shipped tree
(the relay) opens SQLite stores too and never carries ``tools.graph``: a
``tools.graph`` import in the ledger store or the registry store blocked
the registry deploy at its import-closure preflight (2026-09-30 02:26Z).
:func:`apply` sets the defaults on one connection. The process-wide
install (wrapping ``sqlite3.connect``) is the graph package's
(``tools.graph.sqlite_defaults.install``), which the dashboard worker, the
serving connector and the graph CLI call at start.
"""

from __future__ import annotations

import sqlite3
import time

#: WAL-appropriate durability: consistent across crashes, no fsync per commit.
SYNCHRONOUS = "NORMAL"


def apply(conn: sqlite3.Connection) -> sqlite3.Connection:
    """Set this process's per-connection defaults on *conn*; returns it."""
    try:
        conn.execute(f"PRAGMA synchronous={SYNCHRONOUS}")
    except sqlite3.Error:
        # A connection mid-transaction, or already closed: the caller's
        # own pragma (if any) stands; this must never fail an open.
        pass
    return conn


#: How long an opener tries to put a new file into WAL mode.
WAL_SWITCH_S = 5.0


def use_wal(conn: sqlite3.Connection) -> sqlite3.Connection:
    """Put *conn*'s file into WAL mode, waiting for another opener; returns it.

    A file that is in WAL mode already answers at once. The switch of a new
    one needs the file alone, and when two open it together SQLite refuses
    one with "database is locked" immediately: no busy timeout applies to it.
    So it is tried again here until the other one is through."""
    deadline = time.monotonic() + WAL_SWITCH_S
    pause = 0.002
    while True:
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            return conn
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or time.monotonic() >= deadline:
                raise
        time.sleep(pause)
        pause = min(pause * 2, 0.1)


def add_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    """Add *column*, or find that another opener of the same file just did."""
    try:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    except sqlite3.OperationalError as exc:
        if "duplicate column name" not in str(exc):
            raise
