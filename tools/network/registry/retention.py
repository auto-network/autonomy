"""What is deleted after a while: links that were revoked or have expired, and
encrypted bundles in the mailbox.

Each is off until the administrator switches it on (``admin links retention
on``, ``admin mailbox retention on``), which first says how many that deletes
at once and wants that number back. Then the relay does it once an hour. A deleted link's address does not
come back: the registry draws every address at random.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger("registry.retention")

#: network_settings name: days a revoked or expired link is kept.
LINK_DAYS = "dead_link_days"
#: network_settings name: days a bundle stays in the mailbox.
BUNDLE_DAYS = "bundle_days"
EVERY_S = 3600.0


def cutoff(days: int, now: int) -> int:
    return int(now) - int(days) * 86_400


def delete_due(store, *, now: int) -> tuple[int, int]:
    """Delete what is due: (links, bundles). Nothing while switched off."""
    links, bundles = store.network_setting(LINK_DAYS), store.network_setting(BUNDLE_DAYS)
    return (0 if links is None else store.delete_dead_links(before=cutoff(int(links), now)),
            0 if bundles is None else store.delete_old_bundles(before=cutoff(int(bundles), now)))


async def run(store, now_fn) -> None:
    while True:
        try:
            counts = delete_due(store, now=int(now_fn()))
            if any(counts):
                logger.warning("deleted %d link(s) and %d bundle(s) past their time", *counts)
        except Exception:
            logger.exception("deleting what is due failed; trying again in an hour")
        await asyncio.sleep(EVERY_S)
