"""Two switches: one for a time away, one for a bad hour.

    admin switch new-organizations off --by <who> --why <reason>
    admin switch reached-from-outside off --by <who> --why <reason>
    admin switch show

* ``new-organizations off``: nobody registers a new organization. Everybody
  who is registered signs in, renews and works on.
* ``reached-from-outside off``: an emergency brake. NOBODY without a relay grant
  is reached under a public address: neither their published pages nor THEIR
  OWN DASHBOARD on their phone. Both come through the same door, encrypted up
  to the owner's computer, and the relay can't tell them apart. For the same
  reason the visitor gets no sentence, only a closed connection. For one bad
  page the way is to block that one organization (blocks.py), not this.
  Names, leases and connections stay, so ``on`` brings everything back at once.

Shared links stay open with both, because an invitation is one. Both are on unless
switched off, survive a restart, and are read again every few seconds. Who,
when and why stands in the same log as the blocks (``admin block log``).
"""

from __future__ import annotations

import time
from typing import Callable

#: What the command calls them -> the network_settings name; a row is "off".
SWITCHES = {"new-organizations": "new_organizations_off", "reached-from-outside": "reached_from_outside_off"}
REFRESH_S = 5.0
NO_NEW_ORGANIZATIONS = ("this network takes no new organizations right now; everybody who is "
                        "registered goes on as before")


class Switches:
    def __init__(self, store, has_grant: Callable[[str], bool], *,
                 clock: Callable[[], float] = time.monotonic):
        self._store, self._has_grant, self._clock = store, has_grant, clock
        self._off: frozenset = frozenset()
        self._until = float("-inf")

    def _is_off(self, name: str) -> bool:
        now = self._clock()
        if now >= self._until:
            self._off = frozenset(n for n, row in SWITCHES.items()
                                  if self._store.network_setting(row) is not None)
            self._until = now + REFRESH_S
        return name in self._off

    def new_organizations_off(self) -> bool:
        return self._is_off("new-organizations")

    def closed_to_outside(self, org: str) -> bool:
        return self._is_off("reached-from-outside") and not self._has_grant(org)

    def close_open_visits(self, hub) -> int:
        """End the visits that were open when the brake was pulled."""
        from tools.network.relaykit.stream_wire import RESET_ROUTE_RELEASED

        ended = 0
        for org in list(hub._tunnels):
            if not self.closed_to_outside(org):
                continue
            for tunnel in hub.tunnels_for(org):
                for stream in list(tunnel.raw_streams.values()):
                    if getattr(stream, "host", None) is not None:    # a visit, not a pair
                        stream.signal_reset(RESET_ROUTE_RELEASED)
                        ended += 1
        return ended


def flip(store, name: str, off: bool, *, by_whom: str, reason: str, now: int) -> bool:
    """Switch *name*; False when it is already so."""
    row = SWITCHES[name]
    if (store.network_setting(row) is not None) == off:
        return False
    store.set_network_setting(row, str(now) if off else None)
    store.log_act("*", f"{name} {'off' if off else 'on'}", by_whom=by_whom, reason=reason, now=now)
    return True
