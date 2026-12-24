"""Whether a link that a session puts on a card opens for the operator.

Looked at before the card takes it, by whatever holds the thing: a file on the
machine its session ran on, a note in the graph, a page in the dashboard's own
routes. A lookup says yes, no, or that it can't tell because a machine is away;
only a no refuses a link.
"""
from __future__ import annotations

import logging
import re
from typing import Callable
from urllib.parse import unquote, urlsplit

logger = logging.getLogger(__name__)

NO = "This link can't be opened from a card: {why}. Use --design ID for a picture, a design or a deck, or link a page."
FILE = re.compile(r"/api/session/([^/]+)/output/(.+)")
ATTACHMENT = re.compile(r"/api/attachment/([0-9a-f-]{8,36})")
NOTE = re.compile(r"/(?:graph|source)/([^/@]+)")
TASK = re.compile(r"/bead/([^/]+)")
SESSION = re.compile(r"/session/(?:[^/]+/)?([^/]+)")
DESIGN = re.compile(r"/(design|present)/([0-9a-f-]{8,36})(?:/\d+)?", re.I)
#: Addresses that only the machine itself, or a container beside it, reaches.
ONLY_HERE = re.compile(r"(?:localhost|127(?:\.\d+){3}|\[?::1\]?|0\.0\.0\.0|host\.docker\.internal|[^.]+)", re.I)

#: name -> (organization, what is looked for) -> True | False | None: can't be told now.
Look = Callable[..., "bool | None"]


def trouble(org: str, href: str, look: dict[str, Look]) -> str:
    """'' when *href* opens, or when that can't be told now; else a sentence
    for the session that offers it."""
    u = urlsplit(href)
    if u.scheme:
        return NO.format(why="only this machine reaches that address") if ONLY_HERE.fullmatch(u.hostname or "") else ""
    path = unquote(u.path)

    def there(name: str, *what) -> bool | None:
        try:
            return look[name](org, *what)
        except Exception:  # noqa: BLE001 — a machine is away: not the same as "it isn't there"
            logger.info("summary: a link to %s could not be looked up", name, exc_info=True)
            return None
    if m := FILE.fullmatch(path):
        return "" if there("file", m[1], m[2]) is not False else NO.format(why="that session has no such file")
    if m := ATTACHMENT.fullmatch(path):
        return "" if there("attachment", m[1]) is not False else NO.format(why="there is no such attachment")
    if path.startswith(("/api/", "/static/", "/pages/")):
        return NO.format(why="it leads to data, not to a page")
    if there("page", path) is False:
        return NO.format(why="the dashboard has no such page")
    for name, pattern, why in (("note", NOTE, "there is no such note"), ("task", TASK, "there is no such task"),
                               ("session", SESSION, "there is no such session"), ("design", DESIGN, "there is no such design or deck")):
        if (m := pattern.fullmatch(path)) and there(name, *([m[2], u.query] if name == "design" else [m[1]])) is False:
            return NO.format(why=why)
    return ""
