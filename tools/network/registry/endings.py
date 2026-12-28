"""Under which of our endings names are given out.

    admin endings show
    admin endings on <ending or domain>... --by <who> --why <reason>
    admin endings off <ending or domain>... --by <who> --why <reason>

An ending is ours to give once the domain above it leads there and an address
under it has opened: until then nobody is offered it and no name is given out
under it. The first one, serve.auto.network, is always on. ``uni.lat`` means
all of its words at once. Switching one off takes nobody's name away. Who, when
and why stands in the same log as the blocks.
"""

from __future__ import annotations

import json
from typing import Iterable

from .domains import BASE_DOMAIN, NAME_DOMAINS, ROOT_DOMAINS, root_of

SETTING = "name_endings"


def given_out(store) -> tuple[str, ...]:
    """The endings that are on, in the order they are offered."""
    row = store.network_setting(SETTING)
    on = {BASE_DOMAIN, *(json.loads(row) if row else ())}
    return tuple(ending for ending in NAME_DOMAINS if ending in on)


def switch(store, asked: Iterable[str], on: bool, *, by_whom: str, reason: str, now: int) -> None:
    named: set[str] = set()
    for one in asked:
        found = [e for e in NAME_DOMAINS if one in (e, root_of(e)) and (on or e != BASE_DOMAIN)]
        if not found:
            raise ValueError(f"{one} is none of our endings that can be switched; "
                             f"the domains are {', '.join(ROOT_DOMAINS)}")
        named.update(found)
    before = set(given_out(store))
    after = before | named if on else before - named
    if after == before:
        raise ValueError("nothing changes: they are already " + ("on" if on else "off"))
    store.set_network_setting(SETTING, json.dumps(sorted(after - {BASE_DOMAIN})))
    store.log_act("*", f"names {'on' if on else 'off'}: {' '.join(sorted(after ^ before))}",
                  by_whom=by_whom, reason=reason, now=now)
