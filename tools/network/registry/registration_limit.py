"""How many NEW organizations one source may register.

Registering needs no account and no approval, so the only bound is by source:
an IPv4 address, or an IPv6 /64 (abuse.py uses the same). Twenty may come at
once, then one more every fifteen minutes: a company whose people all start on
one morning waits minutes for the next one, never a day. Only a registration
that would create an organization counts; an organization that registers again
or renews never does.

Process memory only: nothing about a source is stored, the key is a keyed
hash, and a restart gives everybody the twenty again. How much all of them
together may store is bounded on its own (store.MAX_SHARED_BUNDLE_BYTES).
"""

from __future__ import annotations

import hashlib
import hmac
import math
import secrets
import time
from collections import OrderedDict
from typing import Callable

from .abuse import _source_inputs

NEW_ORGS_PER_SOURCE = 20
ONE_MORE_EVERY_S = 15 * 60
#: Sources remembered at once; the least recently seen is forgotten first.
MAX_SOURCES = 20_000


class RegistrationLimiter:
    def __init__(self, *, limit: int = NEW_ORGS_PER_SOURCE, every_s: float = ONE_MORE_EVERY_S,
                 clock: Callable[[], float] = time.monotonic, max_sources: int = MAX_SOURCES):
        self._limit, self._every, self._clock = limit, float(every_s), clock
        self._max_sources = max_sources
        self._secret = secrets.token_bytes(32)
        #: source -> (places left, as of when)
        self._left: OrderedDict[bytes, tuple[float, float]] = OrderedDict()

    def admit(self, host: str) -> int:
        """Count one new organization from *host*: 0 when it may, else the
        seconds until the next one may."""
        key = hmac.new(self._secret, _source_inputs(host)[0], hashlib.sha256).digest()
        now = self._clock()
        left, since = self._left.pop(key, (float(self._limit), now))
        left = min(float(self._limit), left + (now - since) / self._every)
        admitted = left >= 1
        self._left[key] = (left - 1 if admitted else left, now)
        while len(self._left) > self._max_sources:
            self._left.popitem(last=False)
        return 0 if admitted else max(1, math.ceil((1 - left) * self._every))
