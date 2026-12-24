"""Saves into a graph store that never hold the event loop up.

SQLite lets one write into a store at a time, and a large change from another
computer can take some seconds. A save on the event loop waited for it with
everybody else (one ``graph set`` held the dashboard for 4.7 s and then ended
in a 500; auto-kd6tl). Here it waits in a thread, by
itself.
"""

from __future__ import annotations

import asyncio
import logging
import math
import sqlite3
import weakref
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from tools.dashboard import clock_wait

logger = logging.getLogger(__name__)

#: How long a save waits for its turn; SQLite then waits as long again.
TURN_S = 5.0
NOT_SAVED = "Not saved: another write is going on. Try again."
CLOCKS_DIFFER = ("Not saved: another computer's clock is about {} ahead of this one's. "
                 "Set the clocks right, then try again.")

#: Per event loop: store -> whose turn it is to write there.
_turns: "weakref.WeakKeyDictionary[Any, dict[str, asyncio.Lock]]" = weakref.WeakKeyDictionary()
#: One thread, so what is handed to it happens in that order.
_beside = ThreadPoolExecutor(max_workers=1, thread_name_prefix="store-save")


class NotSaved(RuntimeError):
    """The store was written to by somebody else for too long."""

    def __init__(self, why: str = NOT_SAVED) -> None:
        super().__init__(why)


def on_a_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def patiently(call: Callable[[], Any]) -> Any:
    """``call()``, in a thread, waiting out a clock a little behind another
    computer's (clock_wait) and a busy store (SQLite, 5 s). :class:`NotSaved`
    after that. *call* must save everything in one transaction or nothing."""
    from tools.network.fleet_sync.compaction import WatermarkError
    behind = 0.0

    def once():
        nonlocal behind
        try:
            return call()
        except WatermarkError as exc:
            behind = max(behind, clock_wait.behind_s(exc))
            raise
    try:
        return clock_wait.write(once)
    except WatermarkError as exc:
        if not clock_wait.is_clock(exc):
            raise
        seconds = math.ceil(behind)
        far = f"{seconds} second{'s' * (seconds != 1)}" if seconds < 120 else f"{seconds // 60} minutes"
        raise NotSaved(CLOCKS_DIFFER.format(far)) from exc
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc) or "busy" in str(exc):
            raise NotSaved from exc
        raise


async def save(store: str | None, call: Callable[[], Any]) -> Any:
    """``call()``, which writes into *store*, in a thread, with the caller's
    context. Saves into one store keep the order in which they were asked for.
    (None and the organization's own name can be one store with two turns:
    SQLite's own wait keeps those two apart.)
    One that has begun ends, also when whoever asked has gone meanwhile.
    :class:`NotSaved` when the store was busy for too long."""
    async def in_turn():
        turn = _turns.setdefault(asyncio.get_running_loop(), {}).setdefault(store or "", asyncio.Lock())
        try:
            await asyncio.wait_for(turn.acquire(), TURN_S)
        except TimeoutError:
            raise NotSaved from None
        try:
            return await asyncio.to_thread(patiently, call)
        finally:
            turn.release()
    saving = asyncio.ensure_future(in_turn())
    # Asked for, or nobody is left to hear of it.
    saving.add_done_callback(lambda done: done.cancelled() or done.exception())
    return await asyncio.shield(saving)


def beside(call: Callable[[], Any], what: str) -> None:
    """``call()`` now, or after what was handed over before it when this is an
    event loop: for tidying up, whose end nobody waits for."""
    if not on_a_loop():
        call()
        return

    def run():
        try:
            call()
        except Exception:
            logger.warning("%s failed", what, exc_info=True)
    _beside.submit(run)
