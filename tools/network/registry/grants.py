"""Relay grants: which organizations have priority on this relay.

The relay is the only authority on an organization's priority. A member
never claims it: its endpoint offers the protocol's largest receive window
(relaykit/fleet_stream_wire.py) and the directed-stream broker grants the
sender ``min(offer, grant)`` in READY, where the grant is this module's
answer for the pair's organization. An organization without a row gets the
default grant (FLEET_STREAM_GRANT_BYTES), so a transfer that asked for more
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

    @property
    def priority(self) -> bool:
        return self.window_bytes > FLEET_STREAM_GRANT_BYTES or self.shaping_exempt


DEFAULT_GRANT = Grant(FLEET_STREAM_GRANT_BYTES, FLEET_STREAM_GRANT_SLOTS)


def slots_for(window_bytes: int) -> int:
    """The frame slots that go with a grant of *window_bytes*."""
    return max(FLEET_STREAM_GRANT_SLOTS,
               min(FLEET_STREAM_MAX_WINDOW_SLOTS, int(window_bytes) // GRANT_FRAME_BYTES))


def check_grant(window_bytes: int) -> None:
    if not FLEET_STREAM_MIN_WINDOW_BYTES <= int(window_bytes) <= FLEET_STREAM_MAX_WINDOW_BYTES:
        raise ValueError(
            f"a grant's window must be between {FLEET_STREAM_MIN_WINDOW_BYTES} and "
            f"{FLEET_STREAM_MAX_WINDOW_BYTES} bytes; got {window_bytes}")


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
                                   bool(row["shaping_exempt"]))
            for row in rows
        }

    def for_org(self, org: str) -> Grant:
        self._refresh()
        return self._grants.get(org, DEFAULT_GRANT)

    def shaping_exempt(self, org: str) -> bool:
        return self.for_org(org).shaping_exempt
