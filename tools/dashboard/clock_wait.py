"""A Settings write that waits out a clock a little behind.

The sync engine refuses a machine's own write while its clock is behind a row
it has received (WatermarkError). That lasts as long as the clock is behind,
often a moment, so what a person does is tried again for that long.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, Callable

CLOCK_WAIT_S = 3.0


def write(call: Callable[[], Any], *, wait_s: float = CLOCK_WAIT_S,
          instead: Callable[[], Any] | None = None) -> Any:
    """``call()``, tried again for ``wait_s`` while it is refused. A refusal
    means that rows have just arrived: before each further try ``instead()``
    is asked, and what it returns, if anything, is returned and nothing is
    written. Never waits on an event loop, where it would hold up everybody."""
    from tools.network.fleet_sync.compaction import WatermarkError
    until = time.monotonic() + wait_s
    while True:
        try:
            return call()
        except WatermarkError:
            if time.monotonic() >= until or _on_a_loop():
                raise
        time.sleep(0.1)
        found = instead() if instead else None
        if found is not None:
            return found


def _on_a_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False
