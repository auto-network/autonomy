"""Seven days of spend, day by day: sessions beside background work, each kind
of background work, and single sessions (auto-km73a, drawing 4ef54226).

A day is the operator's own, midnight to midnight where they are. Every machine
answers for its own calls (:func:`local`) and one joins them (:func:`build`).

What a plan covers is given in hundredths of ONE WEEK of all plans together. A
provider only says how much of its week is used; how much work a whole week
holds follows from that and from the work recorded in the same time. So it is
an estimate, and None as long as no plan has used enough to tell. Work of a
plan nobody can tell this of, and calls of a model without a price, are not in
the shares: how many calls are missing is said for each day. What an API
account was charged stays in dollars and what ran on the own computer in
minutes: the three are never added together.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from agents import use_gate
from tools.dashboard import model_prices
from tools.dashboard.dao.dashboard_db import USAGE_COMPONENTS, USAGE_SLOT_S
from tools.dashboard.plugins.tokens import ledger_read

DAYS = 7
#: Sessions a machine names; the others of a day are one sum, so the days stay whole.
NAMED = 60
#: A plan's week is worked out once this much of it is used: below that, the
#: rounding of the provider's whole percent is most of the figure.
ENOUGH_PERCENT = 3
WEEK_S = 7 * 86400
_SUMMED = ("runs", "cost_usd", "unknown", "ms")
SESSIONS = (use_gate.SESSION_USE, use_gate.CHILD_SESSION_USE)
_SUMS = ", ".join(f"SUM({c})" for c in USAGE_COMPONENTS)


def bounds_of(text: str) -> list[float]:
    """The eight midnights the page asks for: it knows where the operator is,
    and that a day the clock changes in has 23 or 25 hours."""
    try:
        days = [float(x) for x in text.split(",")]
    except ValueError:
        days = []
    if len(days) != DAYS + 1 or any(not 22 * 3600 <= b - a <= 26 * 3600 for a, b in zip(days, days[1:])):
        raise ValueError("days must be the eight midnights around seven days, in epoch seconds")
    return days


def _weight(model: str | None, counts: Iterable[Any]) -> float | None:
    """None for a model without a price: its calls are ``uncounted``, never nothing."""
    return model_prices.weight(model, tuple(int(c or 0) for c in counts))


def provider(harness: str | None, model: str | None) -> str:
    """Whose plan a call was on, when its record doesn't say it by the account."""
    name = model_prices.model_key(model)
    return harness or next((h for h, starts in (("claude", "claude"), ("codex", "gpt"), ("grok", "grok")) if name.startswith(starts)), "")


def _day(conn: Any, since: float, until: float) -> tuple[dict, dict, dict[str, str]]:
    """One day's sums: by (use, payer), and by session; and the plans that were
    used. ``plans`` in a sum: {plan: [weight, calls, calls without a price]}."""
    plans: dict[str, str] = {}
    uses: dict[tuple, dict[str, Any]] = {}
    sessions: dict[str, dict[str, Any]] = {}

    def of(use: str | None, paid_by: str) -> dict[str, Any]:
        return uses.setdefault((use, paid_by), {**dict.fromkeys(_SUMMED, 0), "plans": {}})

    def session(name: str, org: str | None) -> dict[str, Any]:
        return sessions.setdefault(name, {"org": org, "cost_usd": 0.0, "plans": {}})
    slots = (int(since // USAGE_SLOT_S), int(until // USAGE_SLOT_S))
    for use, paid_by, name, model, account, harness, org, cost, unknown, ms, calls, *counts in conn.execute(
            f"SELECT NULLIF(use, ''), paid_by, tmux_name, model, account, harness, NULLIF(MAX(org), ''), SUM(cost_usd), SUM(cost_unknown), SUM(duration_ms), SUM(calls), {_SUMS} "
            "FROM token_usage_sums WHERE slot >= ? AND slot < ? GROUP BY 1, 2, 3, 4, 5, 6", slots):
        into = of(use, paid_by)
        if paid_by == "plan":
            weight = _weight(model, counts)
            # A call whose launch recorded no account goes by its provider.
            harness = provider(harness, model)
            plan = account or f"?{harness}"
            for where in (into, *([session(name, org)] if use in SESSIONS and name else ())):
                p = where["plans"].setdefault(plan, [0.0, 0, 0])
                p[0], p[1], p[2] = p[0] + (weight or 0.0), p[1] + int(calls), p[2] + (int(calls) if weight is None else 0)
            if account:
                plans[account] = harness
        elif paid_by == "api":
            into["cost_usd"] += float(cost or 0.0)
            into["unknown"] += int(unknown or 0)
            if name:                            # a call of its own through the dashboard, or a session on a priced key
                session(name, org)["cost_usd"] += float(cost or 0.0)
        else:
            into["ms"] += int(ms or 0)
    for use, paid_by, runs in conn.execute(
            "SELECT NULLIF(use, ''), paid_by, COUNT(DISTINCT COALESCE(NULLIF(run_id, ''), NULLIF(tmux_name, ''))) + SUM(CASE WHEN run_id = '' AND tmux_name = '' THEN calls ELSE 0 END) "
            "FROM token_usage_sums WHERE slot >= ? AND slot < ? GROUP BY 1, 2", slots):
        of(use, paid_by)["runs"] = int(runs)
    return uses, sessions, plans


def by_hour(conn: Any, bounds: list[float]) -> dict[str, dict[str, list[list[float]]]]:
    """The weight of plan work in each hour of each day, by kind and plan. A day
    has as many hours as its clock gave it."""
    hours = [round((b - a) / 3600) for a, b in zip(bounds, bounds[1:])]
    starts = [int(b // USAGE_SLOT_S) for b in bounds]
    out: dict[str, dict[str, list[list[float]]]] = {}
    for day, (since, until) in enumerate(zip(starts, starts[1:])):
        for hour, use, account, harness, model, *counts in conn.execute(
                f"SELECT (slot - ?) / {3600 // USAGE_SLOT_S}, use, account, harness, model, {_SUMS} FROM token_usage_sums "
                "WHERE slot >= ? AND slot < ? AND paid_by = 'plan' GROUP BY 1, 2, 3, 4, 5", (since, since, until)):
            kind = "sessions" if use in SESSIONS else "background" if use else "unknown"
            days = out.setdefault(kind, {}).setdefault(account or f"?{provider(harness, model)}", [[0.0] * h for h in hours])
            days[day][hour] = round(days[day][hour] + (_weight(model, counts) or 0.0), 4)
    return out


def worked(conn: Any, account: str, since: float, until: float) -> float:
    """The weight of what *account* did in any stretch of time: whole quarter
    hours from their sums, the parts of one at either end from the calls."""
    first, last = -int(-since // USAGE_SLOT_S), int(until // USAGE_SLOT_S)
    if first >= last:
        ends, first, last = [(since, until)], 0, 0
    else:
        ends = [(since, first * USAGE_SLOT_S), (last * USAGE_SLOT_S, until)]
    rows = [conn.execute(f"SELECT model, {_SUMS} FROM token_usage_sums WHERE slot >= ? AND slot < ? AND paid_by = 'plan' AND account = ? GROUP BY 1", (first, last, account)),
            *(conn.execute(f"SELECT model, {_SUMS} FROM token_usage WHERE kind = 'usage' AND paid_by = 'plan' AND account = ? AND at >= ? AND at < ? GROUP BY 1",
                           (account, a, b)) for a, b in ends if b > a)]
    return sum(_weight(model, counts) or 0.0 for found in rows for model, *counts in found)


def local(conn: Any, *, bounds: list[float], readings: dict[str, tuple[float, float]], now: float,
          openrouter_at: float | None = None) -> dict[str, Any]:
    """This machine's part. *readings*: for each plan the time its provider's
    percentage is about, from the start of its week to when it was read;
    *openrouter_at*: when OpenRouter's own figures were read."""
    plans: dict[str, str] = {}
    days = len(bounds) - 1
    uses: dict[tuple, dict[str, Any]] = {}
    sessions: dict[str, dict[str, Any]] = {}

    def spread(into: dict[str, Any], day: int, found: dict[str, list]) -> None:
        for plan, sums in found.items():
            into.setdefault(plan, [[0, 0, 0] for _ in range(days)])[day] = sums
    for day, (since, until) in enumerate(zip(bounds, bounds[1:])):
        by_use, by_session, used = _day(conn, since, until)
        plans.update(used)
        for (use, paid_by), sums in by_use.items():
            into = uses.setdefault((use, paid_by), {"use": use, "paid_by": paid_by, "plans": {}, **{k: [0] * days for k in _SUMMED}})
            for k in _SUMMED:
                into[k][day] = sums[k]
            spread(into["plans"], day, sums["plans"])
        for name, sums in by_session.items():
            s = sessions.setdefault(name, {"session": name, "org": sums["org"], "cost_usd": [0.0] * days, "plans": {}})
            s["cost_usd"][day] = sums["cost_usd"]
            spread(s["plans"], day, sums["plans"])
    weight = lambda s, day: sum(p[day][0] for p in s["plans"].values())
    unweighed = lambda s, day: 0 if weight(s, day) else sum(p[day][1] for p in s["plans"].values())        # by its calls, so that it is named too
    # Every day's heaviest first, so that none of them loses its own to a busier day.
    keep: set[str] = set()
    ranked = [sorted((n for n in sessions if of(sessions[n], day)), key=lambda n: -of(sessions[n], day))
              for of in (weight, lambda s, day: s["cost_usd"][day], unweighed) for day in range(days)]
    for place in range(max(map(len, ranked), default=0)):
        for names in ranked:
            if place < len(names) and len(keep) < NAMED:
                keep.add(names[place])
    marks = ",".join("?" for _ in keep)
    labels = dict(conn.execute(f"SELECT tmux_name, label FROM tmux_sessions WHERE tmux_name IN ({marks})", sorted(keep))) if keep else {}
    named = [{**s, "label": labels.get(n) or ""} for n, s in sessions.items() if n in keep]
    rest = [s for n, s in sessions.items() if n not in keep]
    others: dict[str, list[list]] = {}
    for s in rest:
        for plan, sums in s["plans"].items():
            into = others.setdefault(plan, [[0, 0, 0] for _ in range(days)])
            for d in range(days):
                into[d] = [a + b for a, b in zip(into[d], sums[d])]
    return {
        "uses": list(uses.values()), "sessions": named, "by_hour": by_hour(conn, bounds),
        "others": {"n": len(rest), "plans": others},
        "hits": use_gate.hits(since=bounds[0]), "plans": plans, "starts": use_gate.starts_by_hour(bounds),
        "openrouter": None if openrouter_at is None else ledger_read.recorded_at_openrouter(conn, openrouter_at),
        "read": {account: worked(conn, account, since, until) for account, (since, until) in readings.items()},
    }


def readings_of(accounts: dict[str, dict[str, Any]], now: float) -> dict[str, tuple[float, float]]:
    """The time each plan's percentage is about: its week so far or, when its
    use fell in the middle of the week, what came after that."""
    out = {}
    for account, a in accounts.items():
        r = a.get("reading") or {}
        ends = r.get("weekly_resets_at")
        try:
            read_at = datetime.fromisoformat(str(r.get("updated_at")).replace("Z", "+00:00")).timestamp()
        except ValueError:
            continue
        # A reading from the week before says nothing about this one.
        if isinstance(ends, (int, float)) and r.get("weekly_used_percent") is not None and ends - WEEK_S <= read_at <= ends and ends > now:
            out[account] = (float(max(ends - WEEK_S, r.get("weekly_fell_at") or 0)), read_at)
    return out


def sizes(accounts: dict[str, dict[str, Any]], read: dict[str, float]) -> dict[str, float]:
    """How much work one week of each plan holds, for the plans it can be told
    of. One that can't be told yet counts as the average of the others of its
    provider; with none of them known it isn't here. ``?claude`` stands for
    calls whose launch recorded no account."""
    own: dict[str, float] = {}
    for account, a in accounts.items():
        percent = (a.get("reading") or {}).get("weekly_used_percent")
        if isinstance(percent, (int, float)):
            percent -= (a.get("reading") or {}).get("weekly_fell_to") or 0
        if read.get(account) and isinstance(percent, (int, float)) and percent >= ENOUGH_PERCENT:
            own[account] = read[account] / percent * 100
    out = {}
    for harness in {accounts[account]["harness"] for account in own}:
        alike = [size for account, size in own.items() if accounts[account]["harness"] == harness]
        average = out[f"?{harness}"] = sum(alike) / len(alike)
        out.update({account: own.get(account, average) for account, a in accounts.items() if a["harness"] == harness})
    return out


def _by(who: str) -> str:
    return who if who in ("limit", "operator") else "session"


def _control(row: dict[str, Any], label: str, machine: str) -> dict[str, Any]:
    stopped = bool(row["stopped"])
    return {"use": row["use"], "org": row["org"], "label": label, "state": "stopped" if stopped else "on",
            "by": _by(row["by"]) if stopped else None, "at": row["at"] if stopped else None,
            "per_hour": row["per_hour"], "per_day": row["per_day"], "machine": machine,
            "last_hour": row["last_hour"], "last_day": row["last_day"]}


def controls_of(uses: list[dict[str, Any]], *, label_of: Callable[[str], str], machine: str) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for row in uses:
        out.setdefault(row["use"], []).append(_control(row, label_of(row["use"]), machine))
    return out


def left(answers: list[dict[str, Any]], *, accounts: dict[str, dict[str, Any]], openrouter: dict[str, Any] | None) -> list[dict[str, Any]]:
    """What is left: of each plan's week in percent, at OpenRouter in dollars.
    A plan is ``on`` the machines that used it in these days."""
    out = [{"id": account, "kind": "plan", "name": a.get("alias"), "harness": a["harness"],
            "left": None if percent is None else max(0, 100 - percent), "resets_at": r.get("weekly_resets_at"),
            "on": [m["label"] for m in answers if account in m["data"].get("plans", ())]}
           for account, a in accounts.items() for r in [a.get("reading") or {}] for percent in [r.get("weekly_used_percent")]]
    if openrouter:
        # Whichever ends first refuses the next call.
        ends = [x for x in (openrouter.get("limit_remaining"), openrouter.get("balance")) if x is not None]
        limit, rest = openrouter.get("limit"), openrouter.get("limit_remaining")
        # What was used of the limit; not said when the balance ends before it.
        used = max(0.0, limit - rest) if None not in (limit, rest) and rest == min(ends) else None
        out.append({"id": "openrouter", "kind": "money", "name": "OpenRouter", "left": max(0.0, min(ends)) if ends else None, "used": used, "of": limit,
                    "per": openrouter.get("limit_reset"), "resets_at": openrouter.get("resets_at"), "read_at": openrouter.get("read_at"),
                    "today": openrouter.get("usage_daily"), "unexplained": openrouter.get("unexplained")})
    return out


def settled_work(rows: Iterable[tuple[str, str, list[dict[str, Any]]]], *, machines: set[str],
                 readings: dict[str, tuple[float, float]]) -> dict[str, float]:
    """What the machines that don't answer now did for each plan in the time its
    percentage is about, from the days they had settled: without it a plan's
    week would look smaller than it is, and every share larger. A day that
    lies partly in that time counts for that part."""
    out: dict[str, float] = {}
    for day, machine, entries in rows:
        if machine not in machines:
            continue
        begins = datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()
        for e in entries:
            since, until = readings.get(e["account"], (0.0, 0.0))
            inside = min(begins + 86400, until) - max(begins, since)
            if inside > 0 and e.get("paid_by", "plan") == "plan":
                out[e["account"]] = out.get(e["account"], 0.0) + inside / 86400 * (_weight(e["model"], (e[c] for c in USAGE_COMPONENTS)) or 0.0)
    return out


def address(session: str, machine: dict[str, Any]) -> str:
    """A session by its machine's key, which finds it from any other. Alone in
    no fleet a machine has none, and the session its name only."""
    pub = machine.get("machine_pub", machine["label"])
    return f"{session}@{pub}" if pub else session


def build(answers: list[dict[str, Any]], *, bounds: list[float], accounts: dict[str, dict[str, Any]],
          label_of: Callable[[str], str], controls: dict[str, list[dict[str, Any]]] | None = None, absent: dict[str, float] | None = None) -> dict[str, Any]:
    """The seven days of the view state, from each machine's ``{label, data}``.
    *controls*: the limits and stops of each kind of work, by its use. *absent*:
    :func:`settled_work` of the machines that did not answer."""
    days = len(bounds) - 1
    read = dict(absent or {})
    harness: dict[str, str] = {}
    for m in answers:
        harness.update(m["data"]["plans"])
        for account, weight in m["data"]["read"].items():
            read[account] = read.get(account, 0.0) + weight
    known = sizes(accounts, read)
    week = sum(known.get(account, 0.0) for account in accounts) or None
    # An account that isn't signed in any more goes by its provider, too.
    told = lambda plan: plan in known or f"?{harness.get(plan, '')}" in known
    weight = lambda plans: [sum(p[d][0] for plan, p in plans.items() if told(plan)) for d in range(days)]
    share = lambda weights: [round(w / week * 100, 2) for w in weights] if week else None

    def join(into: dict[str, list], more: dict[str, list]) -> None:
        for plan, sums in more.items():
            mine = into.setdefault(plan, [[0, 0, 0] for _ in range(days)])
            for d in range(days):
                mine[d] = [a + b for a, b in zip(mine[d], sums[d])]
    plus = lambda into, more: [a + b for a, b in zip(into, more)]
    none = [0.0] * days
    kinds: dict[tuple, dict[str, Any]] = {}
    where: dict[str, dict[str, list[int]]] = {}
    for m in answers:
        for u in m["data"]["uses"]:
            k = kinds.setdefault((u["use"], u["paid_by"]), {"plans": {}, **{n: list(none) for n in _SUMMED}})
            for n in _SUMMED:
                k[n] = plus(k[n], u[n])
            join(k["plans"], u["plans"])
            if u["use"]:
                at = where.setdefault(u["use"], {})
                at[m["label"]] = plus(at.get(m["label"], none), u["runs"])
    for k in kinds.values():
        k["weight"] = weight(k["plans"])
    total = lambda chosen: [sum(k["weight"][d] for (use, paid_by), k in kinds.items() if paid_by == "plan" and chosen(use)) for d in range(days)]
    # One of which nothing could be counted has no share; nothing used is 0.
    any_told = lambda plans: not plans or any(told(plan) and any(p[d][1] > p[d][2] for d in range(days)) for plan, p in plans.items())
    agents = []
    for use in sorted({use for use, paid_by in kinds if use and use not in SESSIONS and paid_by != "local" and not use.startswith("session.")}):
        plan, api = kinds.get((use, "plan")), kinds.get((use, "api"))
        agents.append({
            "id": use, "label": label_of(use), "runs": [int(r) for r in plus((plan or {}).get("runs", none), (api or {}).get("runs", none))],
            "used": share(plan["weight"]) if plan and any_told(plan["plans"]) else None, "cost": [round(c, 4) for c in api["cost_usd"]] if api else None,
            **({"unknown": [int(n) for n in api["unknown"]]} if api and any(api["unknown"]) else {}),
            "hit": sorted({d for m in answers for at in m["data"].get("hits", {}).get(use, ()) for d in range(days) if bounds[d] <= at < bounds[d + 1]}),
            "controls": (controls or {}).get(use, []),
            "hours": [[sum(h) for h in zip([0] * 24, *(m["data"]["starts"][use][d] for m in answers if use in m["data"].get("starts", {})))] for d in range(days)],
            "where": {label: [int(n) for n in runs] for label, runs in where[use].items()}})
    def one(m: dict[str, Any], s: dict[str, Any]) -> dict[str, Any]:
        # By the machine's key: that finds it whatever the machine is called, on either one.
        most = max(s["plans"], key=lambda plan: sum(p[1] for p in s["plans"][plan]), default="")
        return {"id": f"{s['session']}@{m['label']}", "session": address(s["session"], m), "label": s["label"] or s["session"], "org": s["org"],
                "plan": (accounts.get(most) or {}).get("alias"), "used": share(weight(s["plans"])) if any_told(s["plans"]) else None,
                **({"cost": [round(c, 4) for c in s["cost_usd"]]} if any(s["cost_usd"]) else {})}
    sessions = [one(m, s) for m in answers for s in m["data"]["sessions"]]
    others: dict[str, list] = {}
    for m in answers:
        join(others, m["data"]["others"]["plans"])
    sums = {"sessions": share(total(lambda use: use in SESSIONS)), "background": share(total(lambda use: use and use not in SESSIONS)), "unknown": share(total(lambda use: not use))}
    plans = [x for (_use, paid_by), k in kinds.items() if paid_by == "plan" for x in k["plans"].items()]
    calls = [sum(p[d][1] for _plan, p in plans) for d in range(days)]
    uncounted = [sum(p[d][2] if told(plan) else p[d][1] for plan, p in plans) for d in range(days)]
    # Each day's hours, by kind; a machine whose code doesn't say them yet has none.
    count = [round((b - a) / 3600) for a, b in zip(bounds, bounds[1:])]
    of_hour = lambda kind, d, h: sum(p[d][h] for m in answers for plan, p in m["data"].get("by_hour", {}).get(kind, {}).items() if told(plan))
    hours = [[{kind: round(of_hour(kind, d, h) / week * 100, 3) for kind in ("sessions", "background", "unknown")} for h in range(count[d])] if week else None for d in range(days)]
    # If each kind ran up to its limit with its heaviest run of these days. The
    # limits hold for an organization on each machine by itself.
    most = 0.0
    for a in agents:
        plan = kinds.get((a["id"], "plan"))
        runs = max((plan["weight"][d] / plan["runs"][d] for d in range(days) if plan and plan["runs"][d]), default=0.0)
        most += runs * sum(c["per_day"] for c in a["controls"]) * len(answers)
    return {
        "week": week, "sizes": known, "estimated": True, "week_known": week is not None,
        "days": [{"at": bounds[d], **{n: v[d] if v else None for n, v in sums.items()}, "calls": calls[d], "uncounted": uncounted[d], "hours": hours[d]} for d in range(days)],
        "background": {"agents": agents, "most_in_a_day": round(most / week * 100, 1) if week and most else None},
        "sessions": sorted(sessions, key=lambda s: -sum(s["used"] or none)),
        "others": {"n": sum(m["data"]["others"]["n"] for m in answers), "used": share(weight(others))},
        "local": [{"id": use, "label": label_of(use), "minutes": [round(ms / 60000, 1) for ms in k["ms"]]} for (use, paid_by), k in sorted(kinds.items(), key=lambda x: str(x[0])) if paid_by == "local" and use],
    }
