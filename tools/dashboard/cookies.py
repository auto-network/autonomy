"""Our own cookies in a request.

A request can carry several cookies of one name. All of them are looked at, and
the one this dashboard made counts: it is signed or random, and nobody else can
make one. This is the only place that looks our cookies up.
"""

from __future__ import annotations

from http import cookies as http_cookies
from typing import Callable, TypeVar

#: As many as are looked at: more than a browser keeps for one domain. Telling
#: whose one is costs a few microseconds.
AT_MOST = 200

T = TypeVar("T")


def values(headers, name: str) -> list[str]:
    """Every value *name* has in the request, in the order they came."""
    found = []
    for line in headers.getlist("cookie"):
        for part in line.split(";"):
            key, equals, value = part.partition("=")
            if equals and key.strip() == name:
                # As Starlette reads them (starlette.requests.cookie_parser).
                found.append(http_cookies._unquote(value.strip()))
                if len(found) == AT_MOST:
                    return found
    return found


def ours(headers, name: str, check: Callable[[str], T | None]) -> T | None:
    """What *check* makes of the value that is ours, or None. Of two of ours
    the later counts: a browser sends the newer one after the older."""
    for value in reversed(values(headers, name)):
        made = check(value)
        if made is not None:
            return made
    return None


def forget(response, host: str | None, name: str) -> None:
    """Take *name* out of the browser: this address's own, and those set for a
    domain above it, as far as the browser lets an address do that."""
    response.delete_cookie(name, path="/")
    labels = (host or "").rsplit(":", 1)[0].lower().split(".")
    if len(labels) < 3 or labels[-1].isdigit() or "[" in labels[0]:
        return                  # localhost, an address in numbers
    for above in range(1, len(labels) - 1):
        response.delete_cookie(name, path="/", domain=".".join(labels[above:]))
