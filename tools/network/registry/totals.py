"""Is anybody using the network, how many, how much: one row of totals an hour.

The row (``network_totals``) names no organization, machine, address or link.
It lives in the registry database, so the hourly backup has it and a restart
keeps it. It is added to every minute, so a crash loses a minute at most.

What a number means, and does not:

* An *organization* here is what the registry calls one; every person has a
  personal one as well, so there are more organizations than people.
* A *machine* is one connection key. A machine uses another key for each
  organization, on purpose, so it counts once in each.
* ``*_today`` counts distinct ones since midnight UTC, from memory: after a
  restart it counts again from zero and the higher value stays, so it can be
  too low on such a day, never too high.
* Bytes count once, as handed to the receiving side.

With one organization connected the row IS that organization, so the hourly
rows answer only the network's operator: the organization the administrator
named (``admin totals operator <org_uuid>``), by a signed request.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import secrets

logger = logging.getLogger("registry.totals")

SAMPLE_S = 60.0
HOUR_S = 3600
DAY_S = 86_400
#: network_settings name: whose signed request may read the rows.
OPERATOR_ORG = "operator_org"
MAX_HOURS = 24 * 92


class NetworkTotals:
    def __init__(self, hub, store, metrics, now_fn, *, relay: str = "relay"):
        self._hub, self._store, self._metrics = hub, store, metrics
        self._now, self._relay = now_fn, relay
        self._secret = secrets.token_bytes(32)
        self._day: int | None = None
        self._orgs: set[bytes] = set()
        self._machines: set[bytes] = set()
        self._before = metrics.sums()

    def _mark(self, *parts: str) -> bytes:
        return hmac.new(self._secret, "\0".join(parts).encode(), hashlib.sha256).digest()[:12]

    def sample(self) -> None:
        now = int(self._now())
        if now // DAY_S != self._day:
            self._day, self._orgs, self._machines = now // DAY_S, set(), set()
        live = [(org, tunnel.machine or "") for org, slots in list(self._hub._tunnels.items())
                for tunnel in list(slots.values())]
        self._orgs |= {self._mark(org) for org, _ in live}
        self._machines |= {self._mark(org, machine) for org, machine in live}
        sums = self._metrics.sums()
        added = {name: value - self._before[name] for name, value in sums.items()}
        self._store.add_network_totals(
            now // HOUR_S * HOUR_S, self._relay,
            highest={"orgs_registered": self._store.count_registered_orgs(now=now),
                     "orgs_today": len(self._orgs), "machines_today": len(self._machines),
                     "orgs_peak": len({org for org, _ in live}),
                     "machines_peak": len(set(live))},
            added={**added, "minutes_up": 1})
        self._before = sums     # only once they are stored

    async def run(self) -> None:
        while True:
            await asyncio.sleep(SAMPLE_S)
            try:
                self.sample()
            except Exception:
                logger.exception("totals: a sample was not stored; its counts go into the next")
