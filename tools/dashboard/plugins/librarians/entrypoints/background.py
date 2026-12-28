"""The librarians' one loop: whoever is due runs, one after the other."""
from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)
TICK_S = 60.0


async def _librarians() -> None:
    from tools.dashboard.plugins.backup.entrypoints.background import _at_work
    from tools.dashboard.plugins.librarians import service
    if service.MOCK:
        await asyncio.Event().wait()
    while True:
        await asyncio.sleep(TICK_S)
        if not _at_work():
            continue
        for librarian in service.librarians():
            try:
                await asyncio.to_thread(service.runner().tick, librarian)
            except Exception:  # noqa: BLE001 -- the others run, and this one again when it is due
                logger.exception("librarians: %s failed", librarian.name)


def tasks():
    return [_librarians]
