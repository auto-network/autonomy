"""What the operator last saw of each card, so a change since then shows as new.

One personal Settings row per card (``session.ask.seen``): it follows the
operator between their machines, and two machines looking at different cards
never overwrite each other. It is never written to the question's own row,
which belongs to the asking session's machine.

``seen_at`` only moves forward. Looking at cards is frequent, so marks are
held in memory, visible at once on this machine, and written together by the
asks loop. A mark lost in a restart only makes a card glow once more.
"""
from __future__ import annotations

import logging
import threading

from tools.dashboard.plugins.summary.entrypoints.schemas import SCHEMA_REVISION, SEEN_SET_ID, AskSeenV1

logger = logging.getLogger(__name__)


class SettingsSeenStore:
    def all(self) -> dict[str, str]:
        from tools.graph import settings_ops
        return {m.key: str(m.payload.get("at") or "")
                for m in settings_ops.read_set(SEEN_SET_ID, org="personal", peers=[]).members}

    def write(self, key: str, at: str) -> None:
        from tools.graph import settings_ops
        settings_ops.write_by_key(SEEN_SET_ID, SCHEMA_REVISION, key, {"at": at}, org="personal")

    def remove(self, keys: list[str]) -> None:
        from tools.graph import settings_ops
        ids = [m.id for m in settings_ops.read_set(SEEN_SET_ID, org="personal", peers=[]).members if m.key in keys]
        settings_ops.remove_raw_settings(ids, org="personal")


class MemorySeenStore:
    def __init__(self) -> None:
        self.rows: dict[str, str] = {}
        self.writes = 0

    def all(self):
        return dict(self.rows)

    def write(self, key, at):
        from tools.dashboard.plugins.summary.runtime import validate_row
        validate_row(AskSeenV1, {"at": at})
        self.rows[key], self.writes = at, self.writes + 1

    def remove(self, keys):
        for k in keys:
            self.rows.pop(k, None)


class SeenBook:
    def __init__(self, store) -> None:
        self.store = store
        self._held: dict[str, str] = {}
        self._lock = threading.Lock()

    def mark(self, key: str, at: str) -> None:
        with self._lock:
            self._held[key] = max(at, self._held.get(key, ""))

    def all(self) -> dict[str, str] | None:
        """``{ask key: seen_at}``; None when it cannot be read, and then the
        page is told nothing rather than that every card is new."""
        try:
            out = self.store.all()
        except Exception:  # noqa: BLE001
            logger.warning("summary: what the operator has seen is unreadable", exc_info=True)
            return None
        with self._lock:
            for k, at in self._held.items():
                out[k] = max(at, out.get(k, ""))
        return out

    def flush(self, gone=None) -> int:
        """Write the held marks. ``gone(stored)`` names the marks of what left the
        page, whose rows are removed; it is asked only when there is something to write."""
        with self._lock:
            held = dict(self._held)
        if not held:
            return 0
        stored, n = self.store.all(), 0
        for k, at in held.items():
            if at > stored.get(k, ""):
                self.store.write(k, at)
                n += 1
        with self._lock:                        # only what was written; a later mark stays held
            for k, at in held.items():
                if self._held.get(k) == at:
                    del self._held[k]
        stale = sorted(set(stored) & set(gone(stored) if gone else ()))
        if stale:
            self.store.remove(stale)
        return n
