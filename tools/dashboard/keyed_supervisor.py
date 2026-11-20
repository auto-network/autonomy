"""One task per wanted key, and a connection that comes back.

The shape RemoteEvents (a machine's event stream) and the microvm transcript
receiver (a session's transcript stream) share: a wanted set of keys, one
task per key, the task of a key that left the set cancelled, and inside each
task a connection reopened with backoff that resets after a connection that
was up.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)

#: The one set of reconnect constants.
RECONNECT_INITIAL_S = 2.0
RECONNECT_MAX_S = 60.0


#: What an attempt returns when there is nothing left to reconnect for (a
#: followed stream the far side closed for good): :func:`reconnecting` ends.
DONE = "done"


async def reconnecting(attempt) -> None:
    """Run ``await attempt()`` until cancelled, or until it returns
    :data:`DONE`. It returns when its connection ends, True when that
    connection was up (the next wait starts over from
    :data:`RECONNECT_INITIAL_S`). Each wait doubles, to at most
    :data:`RECONNECT_MAX_S`."""
    delay = RECONNECT_INITIAL_S
    while True:
        result = await attempt()
        if result == DONE:
            return
        if result:
            delay = RECONNECT_INITIAL_S
        await asyncio.sleep(delay)
        delay = min(delay * 2, RECONNECT_MAX_S)


class KeyedTasks:
    """``wanted()`` (run in a thread) gives the keys to hold, as a set or a
    ``{key: value}`` map; each new key gets ``hold(key, value)`` as its task;
    a key that left has its task cancelled and ``on_drop(key)`` called. An
    unreadable ``wanted()`` changes nothing."""

    def __init__(self, wanted, hold, *, interval: float, on_drop=None, what: str = "tasks"):
        self._wanted = wanted
        self._hold = hold
        self._on_drop = on_drop
        self._interval = interval
        self._what = what
        self.tasks: dict = {}
        self._runner: asyncio.Task | None = None

    async def once(self) -> set:
        try:
            wanted = await asyncio.to_thread(self._wanted)
        except Exception:
            logger.debug("%s: wanted set unreadable", self._what, exc_info=True)
            return set(self.tasks)
        if not isinstance(wanted, dict):
            wanted = {key: key for key in wanted}
        for key, value in wanted.items():
            task = self.tasks.get(key)
            if task is None or task.done():
                self.tasks[key] = asyncio.get_running_loop().create_task(self._hold(key, value))
        for key in set(self.tasks) - set(wanted):
            self.tasks.pop(key).cancel()
            if self._on_drop is not None:
                self._on_drop(key)
        return set(wanted)

    async def _run(self) -> None:
        while True:
            await self.once()
            await asyncio.sleep(self._interval)

    def start(self) -> None:
        if self._runner is None:
            self._runner = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        tasks = [t for t in (self._runner, *self.tasks.values()) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.tasks.clear()
        self._runner = None
