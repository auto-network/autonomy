"""How much an open question needs the operator now: the one order of the page.

It goes by what can be checked, never by how urgent a session says it is.
"""
from __future__ import annotations

from tools.dashboard.plugins.summary import asks

HELD, DUE, REPLIED, WAITS, LOOK, UNSURE, OWED = range(7)


def of(a: dict) -> int:
    """The rank of an open question as the page gets it, 0 first.

    HELD      work stands still until they answer
    DUE       its answer is needed by a time, the nearest first
    REPLIED   its session wrote on it last
    WAITS     it asks them to choose
    LOOK      it asks for their own words, such as what they think of a design
    UNSURE    nobody has confirmed lately that it is still needed
    OWED      they wrote last, or asked for better choices: it is not their turn"""
    lines = (a.get("talk") or {}).get("lines") or []
    if (a.get("better") or {}).get("state") or lines and lines[-1]["who"] == "you":
        return OWED
    if a.get("holds_up"):
        return HELD
    if a.get("needed_by", "") > asks.now_iso():
        return DUE
    if not (a.get("recheck") or {}).get("counts", True):
        return UNSURE
    if lines:
        return REPLIED
    return LOOK if a.get("open") else WAITS


def waits(a: dict) -> bool:
    """An open question that stands on the page and hasn't been hidden."""
    return "answer" not in a and not a.get("good")


def _time(a: dict) -> str:
    return (a["needed_by"] if a["rank"] == DUE else a.get("asked_at")) or ""


def card(a: dict) -> tuple:
    """Where a card stands in its section: what holds work up, a card that came
    back and that they haven't seen since, the other questions, the rest."""
    ans = a.get("answer") or {}
    if "answer" in a:
        return (1, 0, "") if ans.get("back", "") > (a.get("seen_at") or "") else (9, 0, ans.get("at") or "")
    r = a["rank"]
    return (0 if r == HELD else 2, r, _time(a))


def section(t: dict) -> tuple:
    """Where a section stands: by the question in it that needs them most, the
    oldest first where work stands still and the nearest time first where there
    is one, then where more of them wait."""
    l = [a for a in t["asks"] if waits(a)]
    top = min((a["rank"] for a in l), default=9)
    return (not t["asks"] and not t.get("status"), top, min((_time(a) for a in l if a["rank"] == top and top <= DUE), default="~"),
            -sum(1 for a in l if a["rank"] < UNSURE))
