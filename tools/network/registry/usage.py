"""How much each organization sent through this relay, by day.

One row (``org_usage_days``) for an organization, a UTC day and a relay, and
only when something was sent. It lives in the registry database, so a restart
keeps it and the hourly backup has it. It is added to every minute, so a crash
loses a minute at most. It names no member, machine, link or address, and only
the organization's own members read it (``POST /v1/orgs/{org}/usage/query``).

Bytes count once, as handed to the receiving side: ``machine`` between two
machines of the organization, ``link`` through shared links, ``page`` for
published pages. A minute across midnight counts for the new day, so a day
that is over never changes.

This is what an organization is shown. Bills come from the accounting library
(tools/network/accounting), and this is the second count to hold them against.
"""

from __future__ import annotations

import asyncio
import logging

from .metrics import OTHER_ORG, RELAY_PATHS

logger = logging.getLogger("registry.usage")

SAMPLE_S = 60.0
DAY_S = 86_400
#: A year and a month: this month beside the same one last year.
KEEP_DAYS = 400
#: network_settings name: the first day counted, so that a day before it reads
#: "not counted" and not "nothing sent".
COUNTED_SINCE = "usage_counted_since"


class OrgUsage:
    def __init__(self, store, metrics, now_fn, *, relay: str = "relay"):
        self._store, self._metrics, self._now, self._relay = store, metrics, now_fn, relay
        self._before = metrics.by_organization()
        self._purged_for: int | None = None
        if store.network_setting(COUNTED_SINCE) is None:
            store.set_network_setting(COUNTED_SINCE, str(self._today()))

    def _today(self) -> int:
        return int(self._now()) // DAY_S * DAY_S

    def sample(self) -> None:
        today, sums = self._today(), self._metrics.by_organization()
        added = {}
        for org, moved in sums.items():
            before = self._before.get(org, {})
            grown = {path: moved[path] - before.get(path, 0) for path in RELAY_PATHS}
            if org != OTHER_ORG and any(grown.values()):
                added[org] = grown
        if added:
            self._store.add_org_usage(today, self._relay, added)
        self._before = sums     # only once they are stored
        if today != self._purged_for:
            self._store.delete_org_usage(before=today - KEEP_DAYS * DAY_S)
            self._purged_for = today

    def answer(self, org_uuid: str, *, days: int) -> dict:
        today = self._today()
        return {
            "today": today,
            "counted_since": int(self._store.network_setting(COUNTED_SINCE)),
            "days": self._store.org_usage(org_uuid, since=today - (days - 1) * DAY_S),
        }

    async def run(self) -> None:
        while True:
            await asyncio.sleep(SAMPLE_S)
            try:
                self.sample()
            except Exception:
                logger.exception("usage: a sample was not stored; its counts go into the next")
