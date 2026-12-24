"""What went out and could not be noted as sent is not sent again at every pass.

Something is sent, then its row says so. When that write fails, the loop finds
the row as it was 15 seconds later, and a session got the same words again and
again. So this process remembers what went out until its row says it. After an
hour it is sent once more: whoever got it may be somebody else by then, and one
line too many an hour is better than one that was lost. A restart forgets."""
from __future__ import annotations

import threading
from typing import Callable

AGAIN_S = 3600


class Once:
    def __init__(self, clock: Callable[[], float]) -> None:
        self.clock, self._out, self._lock = clock, {}, threading.Lock()

    def send(self, to: str, what: str, do: Callable[[], object]) -> bool:
        """Send *what* to *to* by *do*, unless it went out within the hour and
        :meth:`noted` hasn't been said since. Whether it has got there."""
        now = self.clock()
        with self._lock:
            self._out = {k: at for k, at in self._out.items() if now - at < AGAIN_S}
            if (to, what) in self._out:
                return True
        if not do():
            return False
        with self._lock:
            self._out[(to, what)] = now
        return True

    def noted(self, to: str, what: str) -> None:
        with self._lock:
            self._out.pop((to, what), None)
