"""How densely a session's idle nag is firing, and the text it sends.

A nag fires only after the session has been idle for one interval, so the
time between two nags is the interval plus however long the session worked
after the first. Density is the interval divided by the average time between
the remembered nags: near 100% means the session answers each nag and goes
idle again; real work between nags pushes it down.
"""
from __future__ import annotations

import json

#: How many firing times are remembered per session.
NAG_HISTORY = 3
#: Density at or above which the nag tells the session it is spinning.
SPIN_DENSITY = 0.90


def parse_history(raw) -> list[float]:
    """The stored firing times (a JSON list), oldest first; [] if unreadable."""
    try:
        values = json.loads(raw) if isinstance(raw, str) else list(raw or [])
        return [float(v) for v in values][-NAG_HISTORY:]
    except (TypeError, ValueError):
        return []


def append_firing(history: list[float], now: float) -> list[float]:
    return [*history, float(now)][-NAG_HISTORY:]


def density(history: list[float], interval_s: float) -> float | None:
    """interval / average time between the remembered nags; None until the
    history is full."""
    if len(history) < NAG_HISTORY or interval_s <= 0:
        return None
    average = (history[-1] - history[0]) / (len(history) - 1)
    if average <= 0:
        return None
    return interval_s / average


def nag_text(message: str, history: list[float], interval_s: float) -> str:
    """The text to send for a firing whose time is already in *history*."""
    value = density(history, interval_s)
    if value is None or value < SPIN_DENSITY:
        return message
    minutes = round((history[-1] - history[0]) / 60)
    return (
        f"This nag has fired {len(history)} times in {minutes} minutes and each "
        "time you replied and went idle. You are spinning and not respecting "
        "the nag. Either find a way to proceed and complete valid work, or "
        "disable the nag with `graph set-nag --off` and state why.\n\n"
        f"{message}"
    )
