"""The last month by day and the last year by month: sessions beside background
work, and by organization, model and plan (auto-km73a).

Read from the settled days (tools.dashboard.tokens_rollup), which every machine
writes for itself and all of the operator's machines have, so no machine has to
answer. They are UTC days, and the day that isn't over isn't among them: the
page takes it from the seven days, which are the operator's own.

Only what plans cover, in the unit of week.py. Before calls said what they were
for, on 22 December 2026, background work can't be told from sessions: that is
``unknown``, not zero.
"""
from __future__ import annotations

import time
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from tools.dashboard import model_prices
from tools.dashboard.dao.dashboard_db import USAGE_COMPONENTS
from tools.dashboard.plugins.tokens.week import SESSIONS, provider
from tools.dashboard.tokens_rollup import TOKENS_ROLLUP_ORG, TOKENS_ROLLUP_SET_ID

MONTH_DAYS, YEAR_MONTHS = 30, 12
KINDS = ("sessions", "background", "unknown")


def months_of(today: date) -> list[str]:
    """The last twelve, this one last: ``2026-12``."""
    at = today.year * 12 + today.month - 1
    return [f"{m // 12}-{m % 12 + 1:02d}" for m in range(at - YEAR_MONTHS + 1, at + 1)]


#: A day that is over hardly changes, and the page asks every minute.
KEPT_S = 600
_kept: tuple[float, list[str], list] = (0.0, [], [])


def weight_of(entry: dict[str, Any]) -> float:
    return model_prices.weight(entry["model"], tuple(entry[c] for c in USAGE_COMPONENTS)) or 0.0


def settled(months: Iterable[str]) -> list[tuple[str, str, list[dict[str, Any]]]]:
    """``[(day, machine id, entries)]`` of every machine, each entry with its
    ``weight``. Kept for :data:`KEPT_S`."""
    global _kept
    from tools.graph import settings_ops
    months, now = list(months), time.monotonic()
    at, of, rows = _kept
    if of == months and now - at < KEPT_S:
        return rows
    rows = [(m.key.partition(":")[0], m.key.partition(":")[2], [{**e, "weight": weight_of(e)} for e in m.payload["entries"]]) for month in months
            for m in settings_ops.read_set(TOKENS_ROLLUP_SET_ID, org=TOKENS_ROLLUP_ORG, peers=[], key_prefix=f"{month}-").members]
    _kept = (now, months, rows)
    return rows


def build(rows: list[tuple[str, str, list[dict[str, Any]]]], *, today: date, week: float | None, plan_of: Callable[[str], str | None],
          sizes: dict[str, float] | None = None) -> dict[str, Any]:
    """*week*: what one week of all plans holds. *sizes*: of which plans that is
    known (week.sizes); work of another is not in the bars, which are shares of
    that week, but in the parts, which are not."""
    days = [(today - timedelta(days=MONTH_DAYS - i)).isoformat() for i in range(MONTH_DAYS)]        # up to yesterday
    months = months_of(today)
    bars = {"month": {d: dict.fromkeys(KINDS, 0.0) for d in days}, "year": {m: dict.fromkeys(KINDS, 0.0) for m in months}}
    by: dict[str, dict[str, dict[Any, float]]] = {r: {"org": {}, "model": {}, "plan": {}} for r in bars}
    for day, _machine, entries in rows:
        places = [(r, k) for r, k in (("month", day), ("year", day[:7])) if k in bars[r]]
        for e in entries:
            if e.get("paid_by", "plan") != "plan":
                continue
            weight = e["weight"] if "weight" in e else weight_of(e)
            use = e.get("use")
            kind = "unknown" if not use else "sessions" if use in SESSIONS else "background"
            told = sizes is None or e["account"] in sizes or f"?{provider(None, e['model'])}" in sizes
            for r, k in places:
                bars[r][k][kind] += weight if told else 0.0
                for name, key in (("org", e["org"]), ("model", model_prices.model_key(e["model"])), ("plan", plan_of(e["account"]))):
                    by[r][name][key] = by[r][name].get(key, 0.0) + weight
    share = lambda w: round(w / week * 100, 2) if week else None
    at = lambda text: datetime.fromisoformat(text if len(text) == 10 else text + "-01").replace(tzinfo=timezone.utc).timestamp()
    whole = lambda values: sum(values.values()) or 1.0
    return {r: {
        "bars": [{"at": at(k), **{n: share(w) for n, w in v.items()}} for k, v in bars[r].items()],
        # Parts of the whole need no week: they are known also when no plan can be told.
        "by": {n: [{"label": k, "part": round(w / whole(v), 4)} for k, w in sorted(v.items(), key=lambda x: -x[1])] for n, v in by[r].items()},
    } for r in bars}
