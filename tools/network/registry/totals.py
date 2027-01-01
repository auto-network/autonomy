"""Is anybody using the network, how many, how much: one row of totals an hour.

The row (``network_totals``) names no organization, machine, address or link.
It lives in the registry database, so the hourly backup has it and a restart
keeps it. It is added to every minute, so a crash loses a minute at most.

What a number means, and does not:

* An *organization* here is what the registry calls one, and every person who
  registered has one of their own as well. Its number is made from the
  person's root key (fleet_runtime.personal_org_uuid) and every other one is
  random, so *people* can be counted. That is used for these counts only: no
  row, log line or answer says of an organization that it is a person.
* A *machine* is one connection key. A machine uses another key for each
  organization, on purpose, so it counts once in each.
* ``*_today`` counts distinct ones since midnight UTC, from memory: after a
  restart it counts again from zero and the higher value stays, so it can be
  too low on such a day, never too high.
* The administrator's own are counted nowhere but in the bytes: who has a
  grant (grants.py), and whoever ``admin totals leave-out`` names, such as the
  people of a test.
* Bytes count once, as handed to the receiving side.
* ``visits_peak`` is the most visits open at once in the hour, everybody's and
  ours, beside ``visits_limit``, how many may be (room.py).

With one organization connected the row IS that organization, so the hourly
rows answer only the network's operator: the organization the administrator
named (``admin totals operator <org_uuid>``), by a signed request.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import secrets
from pathlib import Path

from . import disk
from .names import is_person

logger = logging.getLogger("registry.totals")

SAMPLE_S = 60.0
HOUR_S = 3600
DAY_S = 86_400
#: network_settings name: whose signed request may read the rows.
OPERATOR_ORG = "operator_org"
MAX_HOURS = 24 * 92
#: network_settings name: a JSON list of the organizations not counted.
LEFT_OUT = "totals_left_out"


#: Said before it is full: the phone can ring while there is time to act.
SHARED_BUNDLES_LOW = 3 * 1024 * 1024 * 1024
DISK_USED_LOW_PCT = 85


MEMORY_LOW_BYTES = 400_000_000
CONNECTIONS_LOW = 5_000


def available_memory() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


def open_https_connections() -> int | None:
    """Count established TCP sockets with local port 443."""
    try:
        ipv4 = Path("/proc/net/tcp").read_text()
        ipv6 = Path("/proc/net/tcp6")
        tables = (ipv4, ipv6.read_text() if ipv6.exists() else "")
    except OSError:
        return None
    count = 0
    for table in tables:
        for line in table.splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 4 and fields[1].endswith(":01BB") and fields[3] == "01":
                count += 1
    return count


def running_low(store, path: str, room=None) -> list[str]:
    """What is nearly used up: "disk", "mailbox", "visits", or nothing."""
    low = []
    if disk.used_pct(path) >= DISK_USED_LOW_PCT:
        low.append("disk")
    if store.shared_bundle_bytes() >= SHARED_BUNDLES_LOW:
        low.append("mailbox")
    if room is not None and room.low():
        low.append("visits")
    memory = available_memory()
    if memory is not None and memory < MEMORY_LOW_BYTES:
        low.append("memory")
    connections = open_https_connections()
    if connections is not None and connections >= CONNECTIONS_LOW:
        low.append("connections")
    return low


def left_out(store) -> set[str]:
    return set(json.loads(store.network_setting(LEFT_OUT) or "[]"))


def joined(store, ours, *, since: int) -> list[dict]:
    """By UTC day: how many people and organizations registered, without ours."""
    days: dict[int, dict] = {}
    skip = left_out(store)
    for org, created_at in store.orgs_created(since=since):
        if org in skip or ours(org):
            continue
        day = created_at // DAY_S * DAY_S
        row = days.setdefault(day, {"day": day, "people": 0, "orgs": 0})
        row["people" if is_person(org) else "orgs"] += 1
    return [days[day] for day in sorted(days)]


class NetworkTotals:
    def __init__(self, hub, store, metrics, now_fn, *, relay: str = "relay",
                 path: str = ":memory:", ours=lambda org: False, room=None, host_routes=None):
        self._host_routes = host_routes
        self._hub, self._store, self._metrics = hub, store, metrics
        self._now, self._relay, self._path = now_fn, relay, path
        self._ours, self._room = ours, room
        self._secret = secrets.token_bytes(32)
        self._day: int | None = None
        self._orgs: set[bytes] = set()
        self._machines: set[bytes] = set()
        self._people: set[bytes] = set()
        self._new_people: set[bytes] = set()
        self._before = metrics.sums()

    def _mark(self, *parts: str) -> bytes:
        return hmac.new(self._secret, "\0".join(parts).encode(), hashlib.sha256).digest()[:12]

    def sample(self) -> None:
        now = int(self._now())
        if now // DAY_S != self._day:
            self._day, self._orgs, self._machines = now // DAY_S, set(), set()
            self._people, self._new_people = set(), set()
        skip = left_out(self._store)
        live = [(org, tunnel.machine or "") for org, slots in list(self._hub._tunnels.items())
                if org not in skip and not self._ours(org) for tunnel in list(slots.values())]
        people = {org for org, _ in live if is_person(org)}
        new = {org for org, _ in self._store.orgs_created(since=now // DAY_S * DAY_S)}
        self._people |= {self._mark(org) for org in people}
        self._new_people |= {self._mark(org) for org in people & new}
        self._orgs |= {self._mark(org) for org, _ in live}
        self._machines |= {self._mark(org, machine) for org, machine in live}
        sums = self._metrics.sums()
        added = {name: value - self._before[name] for name, value in sums.items()}
        memory = available_memory()
        connections = open_https_connections()
        capacity = {}
        if connections is not None:
            capacity["connections_peak"] = connections
        if self._host_routes is not None:
            capacity["domains_active_peak"] = self._host_routes.active_count(now)
        self._store.add_network_totals(
            now // HOUR_S * HOUR_S, self._relay,
            highest={**capacity, "orgs_registered": self._store.count_registered_orgs(now=now),
                     "orgs_today": len(self._orgs), "machines_today": len(self._machines),
                     "people_today": len(self._people),
                     "people_new_today": len(self._new_people), "people_peak": len(people),
                     "orgs_peak": len({org for org, _ in live}),
                     "machines_peak": len(set(live)),
                     "mailbox_shared": self._store.shared_bundle_bytes(),
                     "disk_used_pct": disk.used_pct(self._path),
                     **(self._room.take() if self._room is not None else {})},
            added={**added, "minutes_up": 1},
            lowest={"memory_available_min_bytes": memory} if memory is not None else {})
        self._before = sums     # only once they are stored

    async def run(self) -> None:
        while True:
            await asyncio.sleep(SAMPLE_S)
            try:
                self.sample()
            except Exception:
                logger.exception("totals: a sample was not stored; its counts go into the next")
