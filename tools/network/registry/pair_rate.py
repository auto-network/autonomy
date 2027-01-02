"""How fast the relay hands on machine-to-machine data, for each organization.

A frame that has no room yet waits in its queue; nothing is dropped or closed.
The receiver's credit then comes later and the sender slows down by itself.

* Every organization has a rate of its own over all its machines: the one of
  its grant, or :data:`ORG_RATE`.
* What others send slows nobody: there is no rate that several share.
* Steering a session and messages count too, but synchronization leaves the
  last :data:`KEPT_BYTES` to them: a large copy never holds up a keystroke.
"""

from __future__ import annotations

import time
from typing import Callable, Dict

from tools.network.relaykit.stream_wire import STREAM_MAX_DATA

from .abuse import ByteLimit, _TokenBucket
from .grants import Grant

MIB = 1024 * 1024
#: Bytes a second for one organization without a grant.
ORG_RATE = 8 * MIB
#: What may go at once after a quiet time.
BURST_BYTES = 256 * MIB
KEPT_BYTES = 1 * MIB
#: Organizations remembered before the ones with a full bucket are forgotten.
SWEEP_AT = 1024


class PairRate:
    def __init__(self, *, org_rate: float = ORG_RATE,
                 burst: float = BURST_BYTES, kept: float = KEPT_BYTES,
                 clock: Callable[[], float] = time.monotonic):
        if burst < kept + STREAM_MAX_DATA:
            # Synchronization would wait for room that never comes.
            raise ValueError("the burst must hold one frame beside what is kept")
        self._org_rate, self._burst, self._kept = org_rate, burst, kept
        self._clock = clock
        self._orgs: Dict[str, _TokenBucket] = {}

    def _bucket(self, org: str, grant: Grant, now: float) -> tuple[_TokenBucket, ByteLimit]:
        limit = ByteLimit(grant.rate_bytes if grant.priority else self._org_rate, self._burst)
        bucket = self._orgs.get(org)
        if bucket is None:
            if len(self._orgs) >= SWEEP_AT:
                # A full bucket is what a new one is, so forgetting it gives
                # nothing away. One that is still owing stays.
                slowest = ByteLimit(self._org_rate, self._burst)
                self._orgs = {o: b for o, b in self._orgs.items() if b.full_at(slowest, now) > now}
            bucket = self._orgs[org] = _TokenBucket(limit, now)
        bucket.refill(limit, now)
        return bucket, limit

    def wait_for(self, org: str, grant: Grant, size: int, *, sync: bool) -> float:
        """Seconds until *size* bytes may go; 0 when they may now."""
        need = size + (self._kept if sync else 0)
        bucket, limit = self._bucket(org, grant, self._clock())
        return max(0.0, (need - bucket.tokens) / limit.rate)

    def spend(self, org: str, grant: Grant, size: int) -> None:
        self._bucket(org, grant, self._clock())[0].tokens -= size
