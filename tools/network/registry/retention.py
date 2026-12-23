"""Links that were revoked or have expired are deleted after a while.

Off until the administrator switches it on (``admin links retention on``),
which first says how many links that deletes at once and wants that number
back. Then the relay does it once an hour. A deleted link's address does not
come back: the registry draws every address at random.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger("registry.retention")

#: network_settings name: days a revoked or expired link is kept.
LINK_DAYS = "dead_link_days"
EVERY_S = 3600.0


def cutoff(days: int, now: int) -> int:
    return int(now) - int(days) * 86_400


def delete_due(store, *, now: int) -> int:
    """Delete what is due; 0 while it is switched off."""
    days = store.network_setting(LINK_DAYS)
    return 0 if days is None else store.delete_dead_links(before=cutoff(int(days), now))


async def run(store, now_fn) -> None:
    while True:
        try:
            count = delete_due(store, now=int(now_fn()))
            if count:
                logger.warning("deleted %d link(s) past their time", count)
        except Exception:
            logger.exception("deleting old links failed; trying again in an hour")
        await asyncio.sleep(EVERY_S)
