"""A test double for the dashboard at the far end of a connector's local stream.

The relay harness tests drive a connector's inbound requests by hand: each
request a peer sends is parked here until the test takes it with
:meth:`QueuedBroker.next` and answers it with :meth:`QueuedBroker.reply`.
The real hand-over (``session_control.DashboardLink`` over
``relaykit.local_stream``) is proven in tools/dashboard/tests/
test_connector_link.py; this double only stands in for the dashboard's
answer.
"""

from __future__ import annotations

import asyncio
from typing import Optional

from tools.network import session_control


class _QueuedDashboard:
    def __init__(self) -> None:
        self.queue: asyncio.Queue = asyncio.Queue()
        self.waiting: dict[str, asyncio.Future] = {}

    async def call(self, capability: str, item: dict, timeout: float,
                   timing: Optional[dict] = None, request_body=None) -> dict:
        future = asyncio.get_running_loop().create_future()
        self.waiting[item["id"]] = future
        self.queue.put_nowait(item)
        try:
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            return session_control.refusal(session_control.DASHBOARD_UNAVAILABLE,
                                           "the test did not answer in time")
        finally:
            self.waiting.pop(item["id"], None)


class QueuedBroker(session_control.InboundBroker):
    """An InboundBroker whose dashboard is the test itself."""

    def __init__(self, capability: str = "session-control", **kwargs) -> None:
        self.dashboard = _QueuedDashboard()
        super().__init__(capability, link=self.dashboard, **kwargs)

    async def next(self, wait_s: float) -> Optional[dict]:
        """The next request still waiting for an answer, or None."""
        deadline = asyncio.get_running_loop().time() + wait_s
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return None
            try:
                item = await asyncio.wait_for(self.dashboard.queue.get(), remaining)
            except asyncio.TimeoutError:
                return None
            if item["id"] in self.dashboard.waiting:
                return item

    def reply(self, request_id: str, record: dict) -> bool:
        future = self.dashboard.waiting.get(request_id)
        if future is None or future.done():
            return False
        future.set_result(record)
        return True
