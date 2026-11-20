"""SQLite connection boundary for production-authored fleet mutations.

The synchronization catalog's triggers are deliberately fail-closed, but the
three production stores that share ``personal.db`` historically own their own
connections and transaction scopes.  This connection subclass supplies one
small lifecycle seam: a catalog hook may enter an authored context before a
replicated statement and finalize or discard it with the exact SQLite
commit/rollback that owns the application row.

No SQL is interpreted here.  The attached catalog decides which statements
need authorship; statements it does not recognize still meet fail-closed
triggers if they mutate a replicated table.

"""

from __future__ import annotations

import sqlite3
from typing import Protocol


class AuthoredTransactionHook(Protocol):
    def take_statement(self, sql: object) -> bool:
        """Run *sql* in the hook's own way instead of the caller's, or return
        False to let it run normally. Only a write-intent BEGIN (IMMEDIATE or
        EXCLUSIVE) is ever taken: an ActivationWatch issues the caller's own
        statement so it can re-check for activation under the write lock the
        caller asked for; a plain BEGIN is a read and runs untouched."""

    def before_statement(self, sql: object) -> bool:
        """Enter authorship when needed; return whether an error owns rollback."""

    def before_commit(self) -> None:
        """Finalize authored metadata inside the pending SQLite transaction."""

    def after_transaction(self) -> None:
        """Forget in-memory transaction state after commit or rollback."""


def raw_execute(conn: sqlite3.Connection, sql, parameters=()):
    """Run *sql* on *conn* with no hook, on every Python this code runs on.

    The C cursor execute on one of *conn*'s cursors. Not
    ``sqlite3.Connection.execute(conn, ...)``: on Python 3.10 (the host
    service's Ubuntu 22.04 image) that calls back into ``conn.cursor()`` and
    the cursor's own Python ``execute``, so a hooked connection re-enters
    its hook without end; from 3.11 it stays in C. This is what 3.11+ does,
    on both."""
    return sqlite3.Cursor.execute(conn.cursor(), sql, parameters)


class FleetSyncCursor(sqlite3.Cursor):
    """Cursor variant that preserves the same authored boundary as connection DML."""

    def execute(self, sql, parameters=(), /):
        connection = self.connection
        hook = connection._hook()
        take = getattr(hook, "take_statement", None)
        if take is not None and take(sql):
            return self
        rollback_on_error = hook.before_statement(sql) if hook is not None else False
        try:
            return super().execute(sql, parameters)
        except Exception:
            if rollback_on_error:
                sqlite3.Connection.rollback(connection)
                hook.after_transaction()
            raise

    def executemany(self, sql, seq_of_parameters, /):
        connection = self.connection
        hook = connection._hook()
        rollback_on_error = hook.before_statement(sql) if hook is not None else False
        try:
            return super().executemany(sql, seq_of_parameters)
        except Exception:
            if rollback_on_error:
                sqlite3.Connection.rollback(connection)
                hook.after_transaction()
            raise


class FleetSyncConnection(sqlite3.Connection):
    """A normal SQLite connection with an optional authored-write hook."""

    def install_fleet_sync_hook(self, hook: AuthoredTransactionHook) -> None:
        current = getattr(self, "_fleet_sync_hook", None)
        if (
            current is not None and current is not hook
            and getattr(current, "captures", True)
        ):
            raise sqlite3.IntegrityError(
                "fleet-sync connection already has an authored-write hook"
            )
        self._fleet_sync_hook = hook

    def _hook(self) -> AuthoredTransactionHook | None:
        return getattr(self, "_fleet_sync_hook", None)

    def cursor(self, factory=FleetSyncCursor):
        return super().cursor(factory)

    def execute(self, sql, parameters=(), /):
        hook = self._hook()
        take = getattr(hook, "take_statement", None)
        if take is not None and take(sql):
            return self.cursor()
        rollback_on_error = hook.before_statement(sql) if hook is not None else False
        try:
            return raw_execute(self, sql, parameters)
        except Exception:
            if rollback_on_error:
                super().rollback()
                hook.after_transaction()
            raise

    def executemany(self, sql, seq_of_parameters, /):
        hook = self._hook()
        rollback_on_error = hook.before_statement(sql) if hook is not None else False
        try:
            # The C cursor executemany, as raw_execute: no hook re-entry on 3.10.
            return sqlite3.Cursor.executemany(self.cursor(), sql, seq_of_parameters)
        except Exception:
            if rollback_on_error:
                super().rollback()
                hook.after_transaction()
            raise

    def executescript(self, sql_script, /):
        if getattr(self._hook(), "captures", self._hook() is not None):
            # sqlite3_exec commits a pending transaction before parsing the
            # script, bypassing the authored commit hook. Schema upgrades on
            # an activated store therefore need an explicit coordinated path.
            raise sqlite3.IntegrityError(
                "fleet-sync activated connection refuses executescript"
            )
        return super().executescript(sql_script)

    def commit(self) -> None:
        hook = self._hook()
        try:
            if hook is not None:
                hook.before_commit()
            super().commit()
        except Exception:
            super().rollback()
            if hook is not None:
                hook.after_transaction()
            raise
        if hook is not None:
            hook.after_transaction()

    def rollback(self) -> None:
        hook = self._hook()
        try:
            super().rollback()
        finally:
            if hook is not None:
                hook.after_transaction()

    def __enter__(self) -> "FleetSyncConnection":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> bool:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        return False

    def close(self) -> None:
        hook = self._hook()
        try:
            super().close()
        finally:
            if hook is not None:
                hook.after_transaction()
