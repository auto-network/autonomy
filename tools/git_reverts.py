"""Which commits a commit takes out again. Used for what is live
(dashboard/plugins/summary/asked.py) and for what has landed (landing/watch.py)."""

from __future__ import annotations

import re
from typing import Collection


def undone_by(title: str, body: str, commits: Collection[str], newest: dict[str, str]) -> list[str]:
    """The ones of *commits*, all older, that the commit with this *title* and
    *body* takes out. *newest* is ``{title: the newest commit with it}``, the
    newest last. Found by git's own line, "This reverts commit ...", else by
    its title: on 2026-12-23 the microphone box was taken out by a commit that
    had no such line and was not its exact reverse."""
    named = [c for c in re.findall(r"This reverts commit ([0-9a-f]{40})", body) if c in commits]
    if not named and title.startswith("Revert"):
        named = [c for h in re.findall(r"\b[0-9a-f]{7,40}\b", title) for c in commits if c.startswith(h)]
    m = re.fullmatch(r'(Revert|Reapply) "(.*)"', title)
    if named or not m:
        return named
    # Written by hand it often leaves out the end of the title, such as "(OD-120)".
    start = m[2] if m[1] == "Revert" else f'Revert "{m[2]}'
    return [c for t, c in reversed(newest.items()) if t.startswith(start)][:1]
