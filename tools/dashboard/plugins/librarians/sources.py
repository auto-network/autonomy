"""Where librarians read. One source so far: the session logs of this computer.

Each librarian has its own position in every log, so a new one starts where the
logs end now and a slow one holds up nobody. A position is stored only after
the results of what lies before it are.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Iterable

from tools.dashboard.plugins.librarians.librarian import Batch, Piece

logger = logging.getLogger(__name__)
#: Fields of an entry that name it and hold no text.
NAMES = frozenset({"timestamp", "message_id", "entry_ref", "tool_id", "type", "role", "model", "usage", "harness", "source_ref"})
SPOKEN = frozenset({"user", "assistant_text", "crosstalk", "thinking", "compact_summary"})
PICTURES = frozenset({"read_image"})
LATELY_S = 2 * 24 * 3600            # logs of sessions quiet for longer have nothing new


def words(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(filter(None, map(words, value.values())))
    if isinstance(value, list):
        return "\n".join(filter(None, map(words, value)))
    return ""


def texts(harness: Any, raw: bytes) -> Iterable[tuple[dict, str]]:
    """The entries of one line of a log with their text; pictures have none."""
    try:
        entries = harness.parse_line(raw.decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 -- one line that can't be read doesn't stop the log
        return
    for entry in entries if isinstance(entries, list) else [entries] if entries else []:
        text = "" if entry.get("type") in PICTURES else words({k: v for k, v in entry.items() if k not in NAMES})
        if text.strip():
            yield entry, text


class SessionLogs:
    """The new text of every session's log on this computer: what was said,
    the commands and what came back, without pictures. A batch is at most a
    few megabytes of one log."""

    def read(self, librarian: str) -> Iterable[Batch]:
        from tools.dashboard import token_ledger
        from tools.dashboard.dao import dashboard_db
        conn = dashboard_db.get_conn()
        new_here = conn.execute("SELECT 1 FROM librarian_positions WHERE librarian = ? AND path = ''", (librarian,)).fetchone() is None
        rows = conn.execute("SELECT * FROM tmux_sessions WHERE COALESCE(last_activity, created_at, 0) > ? ORDER BY created_at",
                            (time.time() - LATELY_S,)).fetchall()
        for row in map(dict, rows):
            for path in token_ledger.transcript_files(row):
                try:
                    yield from self._log(conn, librarian, row, path, new_here)
                except OSError:
                    logger.info("librarians: a log of %s could not be read", row["tmux_name"], exc_info=True)
        if new_here:
            self._store(conn, librarian, "", 0)     # written last: a first start that broke off begins again

    @staticmethod
    def _store(conn, librarian: str, path: str, offset: int) -> None:
        conn.execute("INSERT INTO librarian_positions (librarian, path, offset) VALUES (?, ?, ?) "
                     "ON CONFLICT(librarian, path) DO UPDATE SET offset = excluded.offset", (librarian, path, offset))
        conn.commit()

    def _log(self, conn, librarian: str, row: dict, path: Path, new_here: bool) -> Iterable[Batch]:
        from tools.dashboard import token_ledger
        from tools.dashboard.org_identity import session_org_slug
        from tools.dashboard.session_harness import resolve_harness_for_path
        if new_here:
            self._store(conn, librarian, str(path), path.stat().st_size)
            return
        found = conn.execute("SELECT offset FROM librarian_positions WHERE librarian = ? AND path = ?", (librarian, str(path))).fetchone()
        offset, harness, org = int(found[0]) if found else 0, None, session_org_slug(row) or ""
        while True:
            data, start, offset = token_ledger._read_new_lines(path, offset)
            if not data:
                return
            harness = harness or resolve_harness_for_path(path).harness
            pieces, at = [], start
            for raw in data.splitlines(keepends=True):
                for entry, text in texts(harness, raw):
                    pieces.append(Piece(text, {"of": row["tmux_name"], "session": row["tmux_name"], "file": str(path), "line_at": at,
                                               "said_at": str(entry.get("timestamp") or ""), "entry": str(entry.get("type") or "")},
                                        org, entry.get("type") in SPOKEN))
                at += len(raw)
            yield Batch(tuple(pieces), lambda offset=offset: self._store(conn, librarian, str(path), offset), str(path), start)
