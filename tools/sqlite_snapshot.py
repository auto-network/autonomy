"""A consistent, verified copy of one SQLite database.

One rule for every caller that snapshots a store: the node-volume snapshot
(tools/portability.py) and Forget's backup of an organization's file
(tools/graph/org_ops.remove_org, auto-epr2e). The source is opened
read-only with a bounded busy wait, the copy is the backup API's image and
must pass ``PRAGMA integrity_check``, and it keeps the source's mode (a
store may be 0600).
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from urllib.parse import quote


class SnapshotError(RuntimeError):
    """The copy could not be made, or did not verify."""


def verify(conn: sqlite3.Connection, name: object) -> None:
    """Raise :class:`SnapshotError` unless the database is whole. With the
    app's SQL functions, as tools.graph.db registers them: an org or personal
    store that takes part in sync carries an expression index over
    fleet_sha256_text(), and integrity_check needs it to exist
    (backup_stores' integrity command, for the same reason)."""
    from tools.graph.db import _register_fleet_sync_sql_functions

    _register_fleet_sync_sql_functions(conn)
    result = conn.execute("PRAGMA integrity_check").fetchone()
    if result is None or result[0] != "ok":
        raise SnapshotError(
            f"SQLite integrity check failed for {name}: "
            f"{result[0] if result else 'no result'}"
        )


def snapshot(source: Path, target: Path) -> None:
    """Copy *source* to *target*. A copy that cannot be made or does not
    verify is removed before :class:`SnapshotError` is raised: an
    unverified file beside a store must never pass for its backup."""
    target.parent.mkdir(parents=True, exist_ok=True)
    source_uri = f"file:{quote(str(source), safe='/')}?mode=ro"
    try:
        source_conn = sqlite3.connect(source_uri, uri=True, timeout=5)
        target_conn = sqlite3.connect(str(target))
        try:
            source_conn.backup(target_conn)
            verify(target_conn, source)
        finally:
            target_conn.close()
            source_conn.close()
    except (sqlite3.Error, SnapshotError) as exc:
        target.unlink(missing_ok=True)
        if isinstance(exc, SnapshotError):
            raise
        raise SnapshotError(f"could not snapshot SQLite store {source}: {exc}") from exc
    shutil.copymode(source, target)
