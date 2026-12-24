"""The backup plugin's one loop: a copy when the last good one is old enough.

Only the dashboard at work runs it: during a hand-over the one before is still
there, and the container's fixed name keeps two copies apart in any case. The
loops this plugin had until September filled a stored inbox that is gone; this
one writes the runs' own rows.
"""
from __future__ import annotations

import asyncio
import logging
import os

logger = logging.getLogger(__name__)
TICK_S = 60.0


def _at_work() -> bool:
    import sys
    server = sys.modules.get("tools.dashboard.server")
    return bool(server is not None and getattr(server, "_worker_activated", False))


async def _copies() -> None:
    if os.environ.get("DASHBOARD_MOCK"):
        await asyncio.Event().wait()                    # the mock has no Docker
    from tools.dashboard.plugins.backup import node_run
    while True:
        if _at_work():
            for step in (node_run.tick, node_run.tick_state):
                try:
                    await asyncio.to_thread(step)
                except Exception:  # noqa: BLE001 -- the next minute tries again
                    logger.warning("backup: %s failed", step.__name__, exc_info=True)
        await asyncio.sleep(TICK_S)


def tasks():
    return [_copies]
