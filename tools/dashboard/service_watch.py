"""Ring the operator's phone when a service stops answering, and again when it
is back.

The rows are ``dashboard.service-watch`` (none by default, so nothing is
asked). Every machine of the operator checks every service for itself, once a
minute, from outside the server it runs on: a server that is down cannot say
so.

**One outage is one ring.** The machines cannot agree on who rings while the
thing that connects them may be what is down, so it is settled beforehand: the
row's ``rings_from`` names the machine. Another machine rings only when it had
not heard from that one for :data:`AWAY_S` when the outage began.

**An outage is not a dead line.** When the service does not answer, the
machine asks the row's control addresses. If none answers, its own line is
down: that is logged, and nothing rings.

**An address may report instead of just being there** (the row's ``says``):
it rings with that sentence only when the address itself answered "not ok". When it doesn't answer at all, this row is silent; the one that watches
whether the service is there rings.

When every one of the operator's machines is off or offline, nobody checks
and nothing rings.

The start of an outage is in the event's id, so a restarted dashboard finds
the outage it already rang for (``web_push.open_service_outage``).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Callable

logger = logging.getLogger(__name__)

POLL_S = 60.0
#: After a first missed answer the next look comes sooner.
RECHECK_S = 20.0
#: Looks in a row that must miss before it is an outage, and that must answer
#: before it is over.
CONFIRM = 2
TIMEOUT_S = 10.0
#: The ringing machine counts as away when this one had not pulled from it for
#: this long at the start of the outage.
AWAY_S = 15 * 60

UP, DOWN, OWN_LINE = "up", "down", "own-line"


@dataclass
class Watched:
    """What this process knows about one service."""

    misses: int = 0
    answers: int = 0
    first_miss: float | None = None
    #: Start of the outage that was rung for, None while there is none.
    rung_since: float | None = None
    #: The store was asked for an outage a previous process rang for.
    resumed: bool = False


@dataclass(frozen=True)
class Ring:
    since: float
    back: bool
    title: str
    body: str


def look(urls: list, controls: list, answers: Callable[[str], bool]) -> str:
    if all(answers(url) for url in urls):
        return UP
    return DOWN if any(answers(url) for url in controls) else OWN_LINE


def look_at_report(urls: list, reports: Callable[[str], bool | None]) -> str:
    """For a row with a sentence of its own: down only when an address answered
    and said that something is wrong. No answer is another row's business."""
    said = [reports(url) for url in urls]
    if any(word is False for word in said):
        return DOWN
    return OWN_LINE if any(word is None for word in said) else UP


def step(state: Watched, seen: str, *, now: float, label: str, machine: str,
         may_ring: Callable[[float], bool], says: str | None = None) -> Ring | None:
    """Advance *state* by one look; the ring it calls for, if any. Pure but
    for *state* and *may_ring*, which is asked only when a ring is due."""
    if seen == OWN_LINE:
        # Says nothing about the service, either way.
        return None
    if seen == UP:
        state.misses, state.first_miss = 0, None
        state.answers += 1
        if state.rung_since is None or state.answers < CONFIRM:
            return None
        since, state.rung_since = state.rung_since, None
        minutes = max(1, round((now - since) / 60))
        lasted = f"about {minutes} minute{'' if minutes == 1 else 's'}"
        return Ring(since, True, f"{label} is fine again" if says else f"{label} answers again",
                    f"It lasted {lasted}." if says else f"It was away for {lasted}.")
    state.answers = 0
    state.misses += 1
    if state.first_miss is None:
        state.first_miss = now
    if state.misses < CONFIRM or state.rung_since is not None or not may_ring(state.first_miss):
        return None
    state.rung_since = state.first_miss
    minutes = max(1, round((now - state.first_miss) / 60))
    return Ring(state.first_miss, False, says or f"{label} doesn't answer",
                f"For about {minutes} minute{'' if minutes == 1 else 's'} now, "
                f"seen from {machine}, whose own line works.")


def rings_here(*, local_id: str | None, rings_from: str, last_heard: float | None,
               since: float) -> bool:
    """Does this machine ring for an outage that began at *since*?"""
    if local_id is None or local_id == rings_from:
        return True
    return last_heard is None or since - last_heard > AWAY_S


def answers(url: str) -> bool:
    request = urllib.request.Request(url, headers={"User-Agent": "service-watch"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as reply:
            return reply.status < 400
    except (urllib.error.URLError, OSError, ValueError):
        return False
    except Exception:  # noqa: BLE001 -- a broken answer is not an answer
        logger.debug("service watch: %s", url, exc_info=True)
        return False


def reports(url: str) -> bool | None:
    """True: it answered that all is well. False: it answered 503 and said
    itself that it is not. None: no answer, or somebody else's (a web server in
    front answers 502 or 503 too, but not with this body)."""
    request = urllib.request.Request(url, headers={"User-Agent": "service-watch"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as reply:
            return True if reply.status < 400 else None
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read(4096))
        except Exception:  # noqa: BLE001 -- some other server's error page
            return None
        return False if exc.code == 503 and body == {"ok": False} else None
    except Exception:  # noqa: BLE001 -- no answer
        return None


def _rows() -> dict[str, dict]:
    from tools.graph import settings_ops
    from tools.graph.schemas.service_watch import SCHEMA_REVISION, SERVICE_WATCH_SET_ID

    members = settings_ops.read_set(SERVICE_WATCH_SET_ID, target_revision=SCHEMA_REVISION,
                                    org="personal").members
    return {member.key: member.payload for member in members
            if member.payload.get("enabled", True)}


def _here() -> tuple[str | None, str, dict[str, float]]:
    """This machine's id and name, and when it last heard from each other one."""
    from tools.dashboard import fleet_machines

    local, roster, names, last = fleet_machines._context()
    if local is None:
        return None, "this machine", {}
    heard = {roster[pub]: float(at) for pub, at in last.items() if pub in roster}
    return local.machine_id, names.get(local.machine_id) or "this machine", heard


@dataclass
class ServiceWatch:
    states: dict[str, Watched] = field(default_factory=dict)

    def tick(self, now: float | None = None) -> bool:
        """Look at every service once; True when one needs a sooner look."""
        from tools.dashboard import web_push

        rows = _rows()
        for key in set(self.states) - set(rows):
            del self.states[key]
        if not rows:
            return False
        local_id, machine, heard = _here()
        soon = False
        for key, row in rows.items():
            state = self.states.setdefault(key, Watched())
            if not state.resumed:
                state.rung_since = web_push.open_service_outage(key)
                state.resumed = True
            says = row.get("says")
            seen = (look_at_report(row["urls"], reports) if says
                    else look(row["urls"], row["controls"], answers))
            at = time.time() if now is None else now
            if seen == OWN_LINE and not says:
                logger.warning("service watch: %s and every control are silent; "
                               "this machine's own line is down", key)
            ring = step(state, seen, now=at, label=row["label"], machine=machine, says=says,
                        may_ring=lambda since, row=row: rings_here(
                            local_id=local_id, rings_from=row["rings_from"],
                            last_heard=heard.get(row["rings_from"]), since=since))
            if ring is not None:
                devices = 0
                try:
                    devices = web_push.register_service_watch_sync(
                        key, ring.since, back=ring.back, title=ring.title, body=ring.body)
                finally:
                    if not devices:
                        # Nobody was told: the next look rings again.
                        state.rung_since = ring.since if ring.back else None
                log = logger.info if devices else logger.error
                log("service watch: %s -- %s (%d device(s))", key, ring.title, devices)
            soon = soon or (seen == DOWN and state.misses < CONFIRM) \
                or (seen == UP and state.rung_since is not None)
        return soon


async def run() -> None:
    """The dashboard worker's loop (started at activation, one per machine)."""
    watch = ServiceWatch()
    while True:
        try:
            soon = await asyncio.to_thread(watch.tick)
        except Exception:
            logger.exception("service watch: a look failed; trying again")
            soon = False
        await asyncio.sleep(RECHECK_S if soon else POLL_S)
