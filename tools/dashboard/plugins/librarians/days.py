"""How often a librarian was right, by day, for the Tokens page."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

FIGURES = ("found", "right", "wrong")


def results(rows: dict[str, dict[str, Any]], bounds: list[float]) -> dict[str, list[dict[str, int]]]:
    """``{use: [{found, right, wrong} for each day between two of *bounds*]}``
    from the ``librarian.day`` rows of every computer. Their days are UTC; one
    counts for the day of the reader that shares most hours with it."""
    days = [datetime.fromtimestamp((a + b) / 2, timezone.utc).strftime("%Y-%m-%d") for a, b in zip(bounds, bounds[1:])]
    out: dict[str, list[dict[str, int]]] = {}
    for key, row in rows.items():
        day, _, rest = key.partition(":")
        name = rest.rpartition(":")[2]
        if day in days and name:
            into = out.setdefault(f"librarian.{name}", [dict.fromkeys(FIGURES, 0) for _ in days])[days.index(day)]
            for figure in FIGURES:
                into[figure] += int(row.get(figure) or 0)
    return out


def results_here(bounds: list[float]) -> dict[str, list[dict[str, int]]]:
    from tools.dashboard.plugins.librarians.entrypoints.schemas import DAY_SET_ID
    from tools.dashboard.plugins.librarians.run import Settings
    return results(Settings().rows(DAY_SET_ID, "personal"), bounds)
