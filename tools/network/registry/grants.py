"""Relay grants: which organizations have priority on this relay.

The relay is the only authority on an organization's priority. A member
never claims it: its endpoint offers the protocol's largest receive window
(relaykit/fleet_stream_wire.py) and the directed-stream broker grants the
sender ``min(offer, grant)`` in READY, where the grant is this module's
answer for the pair's organization. An organization without a row gets the
default grant (DEFAULT_GRANT) and a bounded number of pairs (PLACES), so a transfer that asked for more
simply runs at the default speed, with no error and no retry.

A grant may also exempt the organization's public links from byte and
admission shaping (registry/abuse.py), the per-identity replacement for
exempting a source address.

A personal fleet is an organization to the relay (graph://2ffba1aa-d96), so
one table covers organizations and personal fleets alike. Rows live in the
registry database (``relay_grants``) and are written by the administrator
CLI (registry/admin.py ``grant``); the relay re-reads them every
REFRESH_S, so a change applies to the next pair without a restart.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Callable, Dict, Iterable

from tools.network.relaykit.fleet_stream_wire import (
    CAP_FLEET_DIRECTED_STREAM,
    CAP_MEMBER_MESSAGE,
    CAP_SESSION_CONTROL,
    FLEET_STREAM_GRANT_BYTES,
    FLEET_STREAM_GRANT_SLOTS,
    FLEET_STREAM_MAX_WINDOW_BYTES,
    FLEET_STREAM_MAX_WINDOW_SLOTS,
    FLEET_STREAM_MIN_WINDOW_BYTES,
)

logger = logging.getLogger("registry.grants")

#: Seconds between re-reads of the grant table.
REFRESH_S = 10.0
#: The smallest frame a grant's slots are sized for: a grant of N bytes
#: carries N / this many frames, between the default and the protocol's
#: slot ceiling.
GRANT_FRAME_BYTES = 16 * 1024


@dataclass(frozen=True)
class Grant:
    window_bytes: int
    window_slots: int
    shaping_exempt: bool = False
    #: False only for DEFAULT_GRANT: an organization without a row.
    priority: bool = True
    #: Machine-to-machine bytes a second, over all its machines
    #: (pair_rate.py; an organization without a row has ORG_RATE there).
    rate_bytes: int = 64 * 1024 * 1024


#: What an organization without a row gets. Smaller than the wire's default
#: (FLEET_STREAM_GRANT_BYTES, which the machines read as well): it bounds what
#: this relay retains for all of them together.
DEFAULT_GRANT = Grant(512 * 1024, FLEET_STREAM_GRANT_SLOTS, priority=False)
#: What a priority organization falls back to: past the process's priority
#: budget, or toward a machine whose code predates grants.
WIRE_DEFAULT = Grant(FLEET_STREAM_GRANT_BYTES, FLEET_STREAM_GRANT_SLOTS)


@dataclass(frozen=True)
class Places:
    """Machine-to-machine pairs, of one capability, without a grant."""
    per_org: int
    #: Kept free of them, for the organizations with a grant.
    reserved: int
    #: The most of DEFAULT_GRANT's window a pair of this kind gets.
    window_bytes: int = DEFAULT_GRANT.window_bytes


#: The window decides how fast ONE pair can go over a distance: it is refilled
#: once per round trip, machine to machine. Synchronization is one large copy
#: and gets the whole; steering and messages are small and get half.
PLACES = {
    CAP_FLEET_DIRECTED_STREAM: Places(per_org=16, reserved=64),
    # A machine holds one connection to each other machine, each direction its
    # own: four machines need twelve.
    CAP_SESSION_CONTROL: Places(per_org=16, reserved=16, window_bytes=256 * 1024),
    CAP_MEMBER_MESSAGE: Places(per_org=16, reserved=16, window_bytes=256 * 1024),
}


def slots_for(window_bytes: int) -> int:
    """The frame slots that go with a grant of *window_bytes*."""
    return max(FLEET_STREAM_GRANT_SLOTS,
               min(FLEET_STREAM_MAX_WINDOW_SLOTS, int(window_bytes) // GRANT_FRAME_BYTES))


def check_grant(window_bytes: int) -> None:
    if not FLEET_STREAM_MIN_WINDOW_BYTES <= int(window_bytes) <= FLEET_STREAM_MAX_WINDOW_BYTES:
        raise ValueError(
            f"a grant's window must be between {FLEET_STREAM_MIN_WINDOW_BYTES} and "
            f"{FLEET_STREAM_MAX_WINDOW_BYTES} bytes; got {window_bytes}")


def check_rate(rate_bytes: int) -> None:
    if not 1024 * 1024 <= int(rate_bytes) <= 1024 * 1024 * 1024:
        raise ValueError(f"a grant's rate must be between 1 and 1024 MiB/s; got {rate_bytes} bytes")


class RelayGrants:
    """The grant table as the relay process reads it: cached, refreshed
    every *refresh_s*. A failed refresh keeps the last table (and says so)
    rather than demoting every organization to the default."""

    def __init__(self, load: Callable[[], Iterable[dict]], *,
                 clock: Callable[[], float] = time.monotonic,
                 refresh_s: float = REFRESH_S):
        self._load = load
        self._clock = clock
        self._refresh_s = float(refresh_s)
        self._grants: Dict[str, Grant] = {}
        self._loaded_at: float | None = None

    def _refresh(self) -> None:
        now = self._clock()
        if self._loaded_at is not None and now - self._loaded_at < self._refresh_s:
            return
        self._loaded_at = now
        try:
            rows = list(self._load())
        except Exception:
            logger.exception("relay grants: reload failed; keeping %d grant(s)",
                             len(self._grants))
            return
        self._grants = {
            row["org_uuid"]: Grant(int(row["window_bytes"]), int(row["window_slots"]),
                                   bool(row["shaping_exempt"]),
                                   rate_bytes=int(row.get("rate_bytes") or Grant.rate_bytes))
            for row in rows
        }

    def for_org(self, org: str) -> Grant:
        self._refresh()
        return self._grants.get(org, DEFAULT_GRANT)

    def shaping_exempt(self, org: str) -> bool:
        return self.for_org(org).shaping_exempt
