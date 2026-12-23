"""How full the disk of the registry's database is, and the net below it.

Every kind of row has, or should have, a bound of its own. The net holds for
all of them together: from :data:`FULL_PCT` on, nothing that ADDS is accepted
from an organization without a relay grant -- a new organization, a link, a
public name, a bundle, an announcement, a listing, an attestation, a witness
entry. Everything else goes on: reading, connecting, signing in again,
renewing, revoking, leaving, a new member list, and all that deletes.
"""

from __future__ import annotations

import os
import shutil
import time
from typing import Callable

FULL_PCT = 90
CHECK_EVERY_S = 5.0
NO_ROOM = ("this network has no room for anything new right now; what is stored stays, "
           "and connecting, renewing, revoking and leaving still work")


def used_pct(path: str) -> int:
    """Percent used of the disk *path* is on; 0 for a database in memory."""
    if path == ":memory:":
        return 0
    usage = shutil.disk_usage(os.path.dirname(os.path.abspath(path)))
    return round(100 * (usage.total - usage.free) / usage.total)


class DiskNet:
    def __init__(self, path: str, has_grant: Callable[[str], bool], *,
                 clock: Callable[[], float] = time.monotonic):
        self._path, self._has_grant, self._clock = path, has_grant, clock
        self._full, self._until = False, float("-inf")

    def refuses(self, org: str | None) -> bool:
        """May *org* (None: nobody's in particular) add nothing right now?"""
        now = self._clock()
        if now >= self._until:
            self._full, self._until = used_pct(self._path) >= FULL_PCT, now + CHECK_EVERY_S
        return self._full and not (org is not None and self._has_grant(org))
