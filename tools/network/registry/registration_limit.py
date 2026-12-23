"""How many NEW organizations one source may register in a day.

Registering needs no account and no approval, so the only bound is by source:
an IPv4 address, or an IPv6 /64 (abuse.py uses the same). Only a registration
that would create an organization counts; an organization that registers again
or renews never does. A person registers two (their personal one and their
first organization), so the limit admits ten new people behind one address.

Process memory only: nothing about a source is stored, the key is a keyed
hash, and a restart starts the day again.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections import OrderedDict, deque
from typing import Callable

from .abuse import _source_inputs

NEW_ORGS_PER_SOURCE = 20
WINDOW_S = 24 * 3600
#: Sources remembered at once; the least recently seen is forgotten first.
MAX_SOURCES = 20_000


class RegistrationLimiter:
    def __init__(self, *, limit: int = NEW_ORGS_PER_SOURCE, window_s: float = WINDOW_S,
                 clock: Callable[[], float] = time.monotonic, max_sources: int = MAX_SOURCES):
        self._limit, self._window, self._clock = limit, window_s, clock
        self._max_sources = max_sources
        self._secret = secrets.token_bytes(32)
        self._seen: OrderedDict[bytes, deque] = OrderedDict()

    def admit(self, host: str) -> bool:
        """Count one new organization from *host*; False when it is over."""
        key = hmac.new(self._secret, _source_inputs(host)[0], hashlib.sha256).digest()
        now = self._clock()
        times = self._seen.setdefault(key, deque())
        self._seen.move_to_end(key)
        while times and now - times[0] >= self._window:
            times.popleft()
        if len(times) >= self._limit:
            return False
        times.append(now)
        while len(self._seen) > self._max_sources:
            self._seen.popitem(last=False)
        return True
