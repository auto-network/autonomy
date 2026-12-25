"""What a few sessions used in the last twelve hours, hour by hour (auto-qacbc):
for the tile above the history of an item somebody works on.

In hundredths of one week of all plans together, as the Tokens page has it
(week.py), and read from the ready quarter-hour sums. It is all those sessions
did in that time, also what was for something else.
"""
from __future__ import annotations

from typing import Any

from tools.dashboard.dao.dashboard_db import USAGE_SLOT_S
from tools.dashboard.plugins.tokens import week

HOURS = 12
#: Items asked about at once, and sessions of one.
MOST_ITEMS, MOST_SESSIONS = 30, 40
Session = tuple[str, str]           # its name, and its machine where that is said


def items_of(body: Any) -> dict[str, list[Session]]:
    """``{"items": {id: ["name", "name@machine", ...]}}``, each session once."""
    items = body.get("items") if isinstance(body, dict) else None
    if not isinstance(items, dict) or not 1 <= len(items) <= MOST_ITEMS:
        raise ValueError(f"items must be 1 to {MOST_ITEMS} lists of sessions by their id")
    out = {}
    for item, sessions in items.items():
        if len(item) > 200 or not isinstance(sessions, list) or len(sessions) > MOST_SESSIONS or not all(isinstance(s, str) and 0 < len(s) <= 300 for s in sessions):
            raise ValueError(f"an item has up to {MOST_SESSIONS} sessions, each by its name")
        out[item] = sorted({(name, where.lower()) for name, _, where in (s.partition("@") for s in sessions) if name})
    return out


def is_on(session: Session, machine: dict[str, Any]) -> bool:
    """Whether *session* is to be looked for there: one that names no machine is
    looked for on each."""
    return session[1] in ("", str(machine["label"]).lower(), str(machine.get("machine_pub") or "").lower())


def starts(now: float) -> list[int]:
    """The beginnings of the twelve hours, the one that runs last."""
    this = int(now // 3600) * 3600
    return [this - (HOURS - 1 - i) * 3600 for i in range(HOURS)]


def local(conn: Any, names: list[str], *, readings: dict[str, tuple[float, float]], now: float) -> dict[str, Any]:
    """This machine's part: ``sessions``: {name: {plan: twelve weights}};
    ``unmeasured``: those that did something no plan's week can say, on a key
    or a model without a price; ``read``: what each plan's percentage is about,
    as in week.local."""
    first, wanted = starts(now)[0] // USAGE_SLOT_S, set(names)
    sessions: dict[str, dict[str, list[float]]] = {}
    unmeasured: set[str] = set()
    rows = conn.execute(
        f"SELECT tmux_name, (slot - ?) / {3600 // USAGE_SLOT_S}, account, harness, model, paid_by, {week._SUMS} FROM token_usage_sums "
        "WHERE slot >= ? AND slot < ? GROUP BY 1, 2, 3, 4, 5, 6", (first, first, first + HOURS * 3600 // USAGE_SLOT_S)) if wanted else ()
    for name, hour, account, harness, model, paid_by, *counts in rows:
        if name not in wanted:
            continue
        weight = week._weight(model, counts) if paid_by == "plan" else None
        if weight is None:
            unmeasured.add(name)
        else:
            sessions.setdefault(name, {}).setdefault(account or f"?{week.provider(harness, model)}", [0.0] * HOURS)[hour] += weight
    return {"sessions": sessions, "unmeasured": sorted(unmeasured), "read": {account: week.worked(conn, account, since, until) for account, (since, until) in readings.items()}}


def build(items: dict[str, list[Session]], answers: list[dict[str, Any]], *, accounts: dict[str, dict[str, Any]],
          absent: dict[str, float]) -> dict[str, list[float] | None]:
    """``{item: twelve parts, oldest first}``; None when nobody can tell how
    much a week holds, or when all that was done is such that nobody can say
    how much it was: twelve zeros mean that nobody worked. A session of two
    items counts in both."""
    read = dict(absent)
    for m in answers:
        for account, weight in m["data"]["read"].items():
            read[account] = read.get(account, 0.0) + weight
    known = week.sizes(accounts, read)
    whole = sum(known.get(account, 0.0) for account in accounts)
    if not whole:
        return dict.fromkeys(items)
    told = lambda plan: plan in known or f"?{accounts.get(plan, {}).get('harness', '')}" in known          # noqa: E731
    out = {}
    for item, sessions in items.items():
        sums, unsaid = [0.0] * HOURS, False
        for m in answers:
            for session in sessions:
                unsaid = unsaid or is_on(session, m) and session[0] in m["data"]["unmeasured"]
                for plan, weights in m["data"]["sessions"].get(session[0], {}).items() if is_on(session, m) else ():
                    if told(plan):
                        sums = [a + b for a, b in zip(sums, weights)]
                    else:
                        unsaid = True
        out[item] = None if unsaid and not any(sums) else [round(w / whole * 100, 3) for w in sums]
    return out
