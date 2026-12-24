"""Saves into a graph store that never hold the event loop up.

SQLite lets one write into a store at a time, and a large change from another
computer can take some seconds. A save on the event loop waited for it with
everybody else (seen 2026-12-24: one ``graph set`` held the dashboard for
4.7 s and then ended in a 500; auto-kd6tl). Here it waits in a thread, by
itself.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import weakref
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

logger = logging.getLogger(__name__)

#: How long a save waits for its turn; SQLite then waits as long again.
TURN_S = 5.0
NOT_SAVED = "Not saved: another write is going on. Try again."

#: Per event loop: store -> whose turn it is to write there.
_turns: "weakref.WeakKeyDictionary[Any, dict[str, asyncio.Lock]]" = weakref.WeakKeyDictionary()
#: One thread, so what is handed to it happens in that order.
_beside = ThreadPoolExecutor(max_workers=1, thread_name_prefix="store-save")


class NotSaved(RuntimeError):
    """The store was written to by somebody else for too long."""

    def __init__(self) -> None:
        super().__init__(NOT_SAVED)


def on_a_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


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
            return await asyncio.to_thread(call)
        except sqlite3.OperationalError as exc:
            if "locked" in str(exc) or "busy" in str(exc):
                raise NotSaved from exc
            raise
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
