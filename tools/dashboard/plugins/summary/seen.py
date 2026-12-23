"""What the operator last saw of each card, so a change since then shows as new.

One personal Settings row per card (``session.ask.seen``): it follows the
operator between their machines, and two machines looking at different cards
never overwrite each other. It is never written to the question's own row,
which belongs to the asking session's machine.

``seen_at`` only moves forward. Looking at cards is frequent, so marks are
held in memory, visible at once on this machine, and written together by the
asks loop. A mark lost in a restart only makes a card glow once more.

A card the operator put away has a mark of the same kind (``away:``), and Undo
takes that back. The later of two values wins, here and between machines, so
an older one can't simply be written again: ``<time>/open/<mark>`` is written
instead, later than what it takes back, and counts as ``<mark>``, which is what
stood there before and is mostly nothing. Only this file knows that form.
"""
from __future__ import annotations

import logging
import threading

from tools.dashboard.plugins.summary.entrypoints.schemas import SCHEMA_REVISION, SEEN_SET_ID, AskSeenV1

logger = logging.getLogger(__name__)
OPEN = "/open/"


def counts_as(value: str) -> str:
    """The mark a stored value stands for."""
    return value.partition(OPEN)[2] if OPEN in value else value


def later_for(value: str, than: str) -> str:
    """*value* in the form that wins against *than*, which is stored now."""
    from tools.dashboard.plugins.summary import answers, asks
    return f"{answers.after(asks.now_iso(), than.partition('/')[0])}{OPEN}{value}"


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
        #: put away here -> (number of the dismissal, the mark before it, number of the Undo)
        self._before: dict[str, tuple[str, str, str]] = {}

    def mark(self, key: str, at: str) -> None:
        with self._lock:
            self._held[key] = max(at, self._held.get(key, ""))

    def put_away(self, marks: dict[str, str], n: str = "") -> None:
        """The operator dismissed what each key stands for, as it was at its
        time. *n*: the number their page gave it; the same one again changes
        nothing."""
        stored = self.store.all()
        with self._lock:
            for key, at in marks.items():
                if n and self._before.get(key, ("",))[0] == n:
                    continue
                now = max(stored.get(key, ""), self._held.get(key, ""))
                self._before[key] = (n, counts_as(now), "")
                if at > now or OPEN in now:     # after an Undo, what is put away again may be older than that
                    self._held[key] = at if at > now else later_for(at, now)

    def take_back(self, keys: list[str], n: str = "") -> bool:
        """Undo :meth:`put_away`: what counted before counts again. False when
        none of them was put away."""
        stored, any_ = self.store.all(), False
        with self._lock:
            for key in keys:
                now, was = max(stored.get(key, ""), self._held.get(key, "")), self._before.get(key, ("", "", ""))
                if n and was[2] == n:
                    any_ = True
                elif counts_as(now):
                    self._held[key], self._before[key], any_ = later_for(was[1], now), (was[0], was[1], n), True
        return any_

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
        return {k: counts_as(v) for k, v in out.items() if counts_as(v)}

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
