"""Settings that arrived in a connector's process, told to the dashboard.

Rows from other computers are applied in two processes: a pull over a direct
address runs in the dashboard, one over the relay in the serving connector.
Only the dashboard keeps answers in memory and open pages up to date, so the
connector tells it which Settings arrived, over the local stream the dashboard
holds to it (connector_link), and the dashboard does what it does for its own
pulls (``fleet_sync_scheduler.set_settings_materialization_hook``).

It is a wake hint without payload, as the hook itself: the reader reads the
rows again. What the dashboard hasn't acknowledged stays and is sent again,
so a dashboard that starts later or was away hears of it once it is back.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Callable, Optional

from tools.network.fleet_sync_scheduler import (
    MaterializedSettingsAddress,
    set_settings_materialization_hook,
)

logger = logging.getLogger(__name__)

CAPABILITY = "settings-arrived"
#: Arrivals within this long go in one message: a first copy brings
#: thousands of transactions.
GATHER_S = 0.5
#: For a gap ("something arrived") the dashboard forgets everything it holds
#: and open pages ask anew, and a first copy may run for an hour: at most one
#: in this long. What is named goes out at once also meanwhile.
GAP_EVERY_S = 10.0
#: Above so many addresses the message only says that something arrived.
MAX_ADDRESSES = 256
REPLY_TIMEOUT_S = 30.0
#: Without an acknowledgement it is tried again after this long, twice as
#: long each time up to the second.
RETRY_S = 1.0
RETRY_MAX_S = 30.0


class Teller:
    """The connector's half: gathers what arrived and sends it."""

    def __init__(self, link) -> None:
        self._link = link
        self._addresses: set[MaterializedSettingsAddress] = set()
        self._gap = False
        self._next_gap = 0.0            # not before this, on the loop's clock
        self._arrived = asyncio.Event()
        self._loop = asyncio.get_running_loop()

    def hook(self, addresses=(), gap: bool = False) -> None:
        """Called after rows were applied, on whichever thread did it."""
        self._loop.call_soon_threadsafe(self._add, tuple(addresses), bool(gap))

    def _add(self, addresses, gap: bool) -> None:
        if not addresses and not gap:
            return
        self._addresses.update(addresses)
        self._gap = self._gap or gap
        if len(self._addresses) > MAX_ADDRESSES:
            self._addresses.clear()
            self._gap = True
        self._arrived.set()

    async def run(self) -> None:
        wait = RETRY_S
        while True:
            await self._something_due()
            await asyncio.sleep(GATHER_S)
            addresses, self._addresses = self._addresses, set()
            gap = self._gap and self._loop.time() >= self._next_gap
            if gap:
                self._gap = False
            elif not addresses:
                continue
            try:
                reply = await self._link.call(CAPABILITY, {
                    "gap": gap,
                    "addresses": sorted([a.set_id, a.schema_revision, a.key] for a in addresses),
                }, REPLY_TIMEOUT_S)
            except Exception:
                logger.warning("arrived Settings not told to the dashboard", exc_info=True)
                reply = None
            if isinstance(reply, dict) and reply.get("ok") is True:
                wait = RETRY_S
                if gap:
                    self._next_gap = self._loop.time() + GAP_EVERY_S
                continue
            self._add(addresses, gap)
            await asyncio.sleep(wait)
            wait = min(wait * 2, RETRY_MAX_S)

    async def _something_due(self) -> None:
        """Until there is an address to name, or a gap whose time has come."""
        while not self._addresses:
            self._arrived.clear()
            left = max(0.0, self._next_gap - self._loop.time()) if self._gap else None
            if left == 0.0:
                return
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._arrived.wait(), left)


async def tell_dashboard(link=None) -> None:
    """Run in a connector's process for as long as it serves."""
    if link is None:
        from tools.network import session_control

        link = session_control.dashboard
    teller = Teller(link)
    set_settings_materialization_hook(teller.hook)
    try:
        await teller.run()
    finally:
        set_settings_materialization_hook(None)


def listen(arrived: Callable[..., object]) -> None:
    """The dashboard's half: *arrived* ``(addresses=, gap=)`` is what it does
    for rows its own pulls applied."""
    from tools.dashboard import connector_link

    async def answer(request: dict) -> dict:
        addresses = _addresses(request.get("addresses"))
        # Something this dashboard can't read is still something that arrived.
        arrived(addresses=addresses or (), gap=addresses is None or bool(request.get("gap")))
        return {"v": 1, "ok": True}

    connector_link.register(CAPABILITY, answer)


def _addresses(rows) -> Optional[tuple[MaterializedSettingsAddress, ...]]:
    try:
        out = tuple(MaterializedSettingsAddress(*row) for row in rows)
    except TypeError:
        return None
    good = all(isinstance(a.set_id, str) and isinstance(a.key, str) and type(a.schema_revision) is int for a in out)
    return out if good else None
