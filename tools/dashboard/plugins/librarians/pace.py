"""How often a librarian comes back to the same thing.

A librarian that runs when something changes can set itself off: its feedback
makes somebody change the thing, and the change makes it run again. These rules
end that, for any such librarian. For each target:

1. It waits until the target has not changed for ``quiet_s``.
2. After feedback it looks once more, at what changed alone.
3. Then the target rests: until ``part`` of it is new, or ``rest_s`` have gone by.
4. It never looks more than ``most`` times in ``rest_s``, whatever changes.

What is remembered is one small dictionary for each target, which the librarian
stores with its results. Its owner calls :func:`decide` before a run,
:func:`looked` after it (:func:`tried` when it failed), and :func:`gave_feedback` when somebody was told.
How much may start in an hour, over all targets, is agents/use_gate.py's:
``admit(..., wait=True)`` and ``line()``.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Pace:
    quiet_s: float = 10 * 60
    part: float = 1 / 3
    rest_s: float = 24 * 3600
    most: int = 4


@dataclass(frozen=True)
class Decision:
    """``only``: the units to look at, None for the whole target. ``until``:
    when it is worth asking again; 0 when only a change can make it so."""
    ready: bool
    why: str
    only: frozenset[str] | None = None
    until: float = 0.0
    follow_up: bool = False


def plain(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def sentences(line: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?:])\s+", line) if plain(s)]


def unit(sentence: str) -> str:
    return hashlib.sha256(plain(sentence).encode()).hexdigest()[:10]


def units(text: str) -> list[str]:
    """A text as its sentences, each a short hash, so that layout and order
    don't count as change. A librarian of something else brings its own."""
    return list(dict.fromkeys(unit(s) for line in text.splitlines() for s in sentences(line)))


def fresh(state: dict | None, now_there: list[str]) -> list[str]:
    seen = set((state or {}).get("units") or [])
    return [u for u in now_there if u not in seen]


def decide(pace: Pace, state: dict | None, now_there: list[str], *, changed_at: float, now: float) -> Decision:
    new = fresh(state, now_there)
    if state and not new:
        return Decision(False, "nothing new")
    if now - changed_at < pace.quiet_s:
        return Decision(False, "still changing", until=changed_at + pace.quiet_s)
    if not state:
        return Decision(True, "first look")
    looks = [at for at in state["looks"] if now - at < pace.rest_s]
    if len(looks) >= pace.most:
        return Decision(False, "rests", until=looks[-pace.most] + pace.rest_s)
    if state.get("feedback"):
        return Decision(True, "after feedback", only=frozenset(new), follow_up=True)
    if len(new) >= pace.part * len(now_there) or not looks:
        return Decision(True, "much is new" if looks else "rested", only=frozenset(new))
    return Decision(False, "rests", until=looks[-1] + pace.rest_s)


def looked(pace: Pace, state: dict | None, now_there: list[str], *, now: float, follow_up: bool = False) -> dict:
    return {"units": now_there, "looks": [*(at for at in (state or {}).get("looks") or [] if now - at < pace.rest_s), now],
            "feedback": False, "followed": follow_up}


def tried(pace: Pace, state: dict | None, *, now: float) -> dict:
    """A look that failed counts as one, and nothing was seen by it."""
    state = state or {"units": [], "looks": [], "feedback": False, "followed": False}
    return {**state, "looks": [*(at for at in state["looks"] if now - at < pace.rest_s), now]}


def gave_feedback(state: dict) -> dict:
    """Somebody was told. What came of the look after an earlier feedback
    doesn't call for another one."""
    return state if state.get("followed") else {**state, "feedback": True}
