"""A long copy over the relay goes on in the connector while the dashboard's
scheduler goes on with everything else, and nothing is loaded beside it."""
from __future__ import annotations

import asyncio

from tools.network.fleet_sync.tests.test_bootstrap_wait import A, B, _scheduler


class _Relay:
    def __init__(self):
        self.asked, self.runs = [], True

    async def __call__(self, *, peer_machine_pub, scope, operation_id, org="personal", **_kw):
        self.asked.append((peer_machine_pub, scope))
        if scope == "long" and self.runs:
            return {"outcome": "running", "operation_id": operation_id}
        return {"outcome": "ok"}

    async def running(self, org, operation_id):
        return self.runs


def test_a_copy_left_running_holds_up_nobody_and_is_not_doubled(tmp_path, monkeypatch):
    scheduler, relay = _scheduler(tmp_path), _Relay()
    object.__setattr__(scheduler.config, "relay_pull", relay)

    async def pull(machine_pub, addresses, scope, *, org_channel=None):
        await scheduler._relay_fallback(machine_pub, scope, ConnectionError("no direct road"))
    monkeypatch.setattr(scheduler, "_pull_scope", pull)

    async def rounds():
        for machine in (A, B, A):
            for scope in ("long", "short"):
                assert await scheduler._sync_scope(machine, (), scope) == "ok"
        assert relay.asked == [(A, "long"), (A, "short"), (B, "short"), (A, "short")]
        relay.runs = False                                   # it ended, one way or the other
        assert await scheduler._sync_scope(B, (), "long") == "ok"
        assert relay.asked[-1] == (B, "long") and scheduler._left_running == {}
    asyncio.run(rounds())
