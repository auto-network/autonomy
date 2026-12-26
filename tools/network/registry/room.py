"""How many visits may be open on this relay at the same time.

    admin room show
    admin room set <visits> --by <who> --why <reason>
    admin room default --by <who> --why <reason>

A visit is one connection to a published address or a shared link; a browser
holds two as long as a page is open. Whoever comes when all are taken is turned
away. The number is kept in the registry's database, holds within ten seconds
without a restart, and survives one. Lowering it ends nobody's visit; new ones
wait until enough have left.

It has a ceiling that follows from the machine's memory: a visitor who reads
nothing can make the relay hold a megabyte, and visits get three fifths of the
memory at most. Who, when and why stands in the same log as the blocks.
"""

from __future__ import annotations

import os

from .abuse import ACTIVE_LIMITS

SETTING = "visits_at_once"
FEWEST = 64
WORST_BYTES = 1024 * 1024
#: Said before it is full: the phone can ring while there is time to act.
LOW_PCT = 80


def ceiling() -> int:
    memory = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    return max(FEWEST, memory * 3 // 5 // WORST_BYTES)


def wanted(store) -> int:
    row = store.network_setting(SETTING)
    return min(ACTIVE_LIMITS["process"] if row is None else int(row), ceiling())


def choose(store, visits: int | None, *, by_whom: str, reason: str, now: int) -> None:
    """Keep *visits* as the number; None goes back to the program's own."""
    if visits is not None and not FEWEST <= visits <= ceiling():
        raise ValueError(f"between {FEWEST} and {ceiling()}: more doesn't fit into this machine's memory")
    store.set_network_setting(SETTING, None if visits is None else str(visits))
    store.log_act("*", f"visits at once: {'default' if visits is None else visits}",
                  by_whom=by_whom, reason=reason, now=now)


class Room:
    """The number at work: read from the store, handed to the limiter."""

    def __init__(self, store, limiter):
        self._store, self._limiter = store, limiter
        self.apply()

    def apply(self) -> None:
        self._limiter.set_most_visits(wanted(self._store))

    def low(self) -> bool:
        return self._limiter.peak * 100 >= self._limiter.most_visits * LOW_PCT

    def take(self) -> dict:
        """The most open at once since the last call, and the limit."""
        return {"visits_peak": self._limiter.take_peak(), "visits_limit": self._limiter.most_visits}
