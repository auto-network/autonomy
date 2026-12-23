"""Seven days of spend, day by day: sessions beside background work, each kind
of background work, and single sessions (auto-km73a, drawing 4ef54226).

A day is the operator's own, midnight to midnight where they are. Every machine
answers for its own calls (:func:`local`) and one joins them (:func:`build`).

What a plan covers is given in hundredths of ONE WEEK of all plans together. A
provider only says how much of its week is used; how much work a whole week
holds follows from that and from the work recorded in the same time. So it is
an estimate, and None as long as no plan has used enough to tell. What an API
account was charged stays in dollars and what ran on the own computer in
minutes: the three are never added together.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Callable, Iterable

from agents import use_gate
from tools.dashboard import model_prices
from tools.dashboard.dao.dashboard_db import USAGE_COMPONENTS
from tools.dashboard.plugins.tokens import ledger_read

DAYS = 7
#: Sessions a machine names; the others of a day are one sum, so the days stay whole.
NAMED = 60
#: A plan's week is worked out once this much of it is used: below that, the
#: rounding of the provider's whole percent is most of the figure.
ENOUGH_PERCENT = 3
WEEK_S = 7 * 86400
KEPT_S = 600
_SUMMED = ("weight", "runs", "cost_usd", "unknown", "ms")
_days: dict[tuple[float, float], tuple[float, tuple[dict, dict, set[str]]]] = {}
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


def _weight(model: str | None, counts: Iterable[Any]) -> float:
    return model_prices.weight(model, tuple(int(c or 0) for c in counts)) or 0.0


def _day(conn: Any, since: float, until: float) -> tuple[dict, dict, set[str]]:
    """One day's sums: by (use, payer), and by session; and the plans that were used."""
    plans: set[str] = set()
    uses: dict[tuple, dict[str, float]] = {}
    sessions: dict[str, dict[str, Any]] = {}

    def of(use: str | None, paid_by: str) -> dict[str, float]:
        return uses.setdefault((use, paid_by), dict.fromkeys(_SUMMED, 0))

    def session(name: str, org: str | None) -> dict[str, Any]:
        return sessions.setdefault(name, {"org": org, "weight": 0.0, "cost_usd": 0.0, "accounts": {}})
    for use, paid_by, name, model, account, org, cost, unknown, ms, *counts in conn.execute(
            f"SELECT use, paid_by, tmux_name, model, account, MAX(org), SUM(cost_usd), SUM(cost_usd IS NULL), SUM(duration_ms), {_SUMS} "
            "FROM token_usage WHERE kind = 'usage' AND at >= ? AND at < ? GROUP BY 1, 2, 3, 4, 5", (since, until)):
        into = of(use, paid_by)
        if paid_by == "plan":
            weight = _weight(model, counts)
            into["weight"] += weight
            plans |= {account} - {None, ""}
            if use in SESSIONS and name:
                s = session(name, org)
                s["weight"] += weight
                s["accounts"][account or ""] = s["accounts"].get(account or "", 0.0) + weight
        elif paid_by == "api":
            into["cost_usd"] += float(cost or 0.0)
            into["unknown"] += int(unknown or 0)
            if name:                            # a call of its own through the dashboard, or a session on a priced key
                session(name, org)["cost_usd"] += float(cost or 0.0)
        else:
            into["ms"] += int(ms or 0)
    for use, paid_by, runs in conn.execute(
            "SELECT use, paid_by, COUNT(DISTINCT COALESCE(NULLIF(run_id, ''), NULLIF(tmux_name, ''), event_key)) "
            "FROM token_usage WHERE kind = 'usage' AND at >= ? AND at < ? GROUP BY 1, 2", (since, until)):
        of(use, paid_by)["runs"] = int(runs)
    return uses, sessions, plans


def _kept_day(conn: Any, since: float, until: float, now: float) -> tuple[dict, dict, set[str]]:
    """A day that is over hardly changes, so its sums are kept for a while."""
    if until > now:
        return _day(conn, since, until)
    hit = _days.get((since, until))
    if hit is None or now - hit[0] > KEPT_S:
        for old in [k for k, v in _days.items() if now - v[0] > KEPT_S]:
            _days.pop(old, None)
        hit = _days[(since, until)] = (now, _day(conn, since, until))
    return hit[1]


def local(conn: Any, *, bounds: list[float], readings: dict[str, tuple[float, float]], now: float,
          openrouter_at: float | None = None) -> dict[str, Any]:
    """This machine's part. *readings*: for each plan the time its provider's
    percentage is about, from the start of its week to when it was read;
    *openrouter_at*: when OpenRouter's own figures were read."""
    plans: set[str] = set()
    days = len(bounds) - 1
    uses: dict[tuple, dict[str, Any]] = {}
    sessions: dict[str, dict[str, Any]] = {}
    for day, (since, until) in enumerate(zip(bounds, bounds[1:])):
        by_use, by_session, used = _kept_day(conn, since, until, now)
        plans |= used
        for (use, paid_by), sums in by_use.items():
            into = uses.setdefault((use, paid_by), {"use": use, "paid_by": paid_by, **{k: [0] * days for k in _SUMMED}})
            for k in _SUMMED:
                into[k][day] = sums[k]
        for name, sums in by_session.items():
            s = sessions.setdefault(name, {"session": name, "org": sums["org"], "weight": [0.0] * days, "cost_usd": [0.0] * days, "accounts": {}})
            s["weight"][day], s["cost_usd"][day] = sums["weight"], sums["cost_usd"]
            for account, weight in sums["accounts"].items():
                s["accounts"][account] = s["accounts"].get(account, 0.0) + weight
    # Every day's heaviest first, so that none of them loses its own to a busier day.
    keep: set[str] = set()
    ranked = [sorted((n for n in sessions if sessions[n][unit][day]), key=lambda n: -sessions[n][unit][day])
              for unit in ("weight", "cost_usd") for day in range(days)]
    for place in range(max(map(len, ranked), default=0)):
        for names in ranked:
            if place < len(names) and len(keep) < NAMED:
                keep.add(names[place])
    marks = ",".join("?" for _ in keep)
    labels = dict(conn.execute(f"SELECT tmux_name, label FROM tmux_sessions WHERE tmux_name IN ({marks})", sorted(keep))) if keep else {}
    named = [{**{k: v for k, v in s.items() if k != "accounts"}, "label": labels.get(n) or "",
              "account": max(s["accounts"], key=s["accounts"].get, default="") or None} for n, s in sessions.items() if n in keep]
    rest = [s for n, s in sessions.items() if n not in keep]
    return {
        "uses": list(uses.values()), "sessions": named,
        "others": {"n": len(rest), **{k: [sum(s[k][d] for s in rest) for d in range(days)] for k in ("weight", "cost_usd")}},
        "hits": use_gate.hits(since=bounds[0]), "plans": sorted(plans), "starts": use_gate.starts_by_hour(bounds),
        "openrouter": None if openrouter_at is None else ledger_read.recorded_at_openrouter(conn, openrouter_at),
        "read": {account: sum(_weight(model, counts) for model, *counts in conn.execute(
            f"SELECT model, {_SUMS} FROM token_usage WHERE kind = 'usage' AND paid_by = 'plan' AND account = ? AND at >= ? AND at < ? GROUP BY 1",
            (account, since, until))) for account, (since, until) in readings.items()},
    }


def readings_of(accounts: dict[str, dict[str, Any]], now: float) -> dict[str, tuple[float, float]]:
    """The time each plan's percentage is about."""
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
            out[account] = (float(ends - WEEK_S), read_at)
    return out


def one_week(accounts: dict[str, dict[str, Any]], read: dict[str, float]) -> float | None:
    """How much work one week of all plans together holds. A plan that can't be
    told yet counts as the average of the others of its provider."""
    own: dict[str, float] = {}
    for account, a in accounts.items():
        percent = (a.get("reading") or {}).get("weekly_used_percent")
        if read.get(account) and isinstance(percent, (int, float)) and percent >= ENOUGH_PERCENT:
            own[account] = read[account] / percent * 100
    if not own:
        return None
    week = 0.0
    for account, a in accounts.items():
        others = [size for other, size in own.items() if accounts[other]["harness"] == a["harness"]]
        week += own.get(account) or (sum(others) / len(others) if others else 0.0)
    return week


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
        out.append({"id": "openrouter", "kind": "money", "name": "OpenRouter", "left": max(0.0, min(ends)) if ends else None, "of": openrouter.get("limit"),
                    "per": openrouter.get("limit_reset"), "resets_at": openrouter.get("resets_at"), "read_at": openrouter.get("read_at"),
                    "today": openrouter.get("usage_daily"), "unexplained": openrouter.get("unexplained")})
    return out


def build(answers: list[dict[str, Any]], *, bounds: list[float], accounts: dict[str, dict[str, Any]],
          label_of: Callable[[str], str], controls: dict[str, list[dict[str, Any]]] | None = None) -> dict[str, Any]:
    """The seven days of the view state, from each machine's ``{label, data}``.
    *controls*: the limits and stops of each kind of work, by its use."""
    days = len(bounds) - 1
    read: dict[str, float] = {}
    for m in answers:
        for account, weight in m["data"]["read"].items():
            read[account] = read.get(account, 0.0) + weight
    week = one_week(accounts, read)
    share = lambda weights: [round(w / week * 100, 2) for w in weights] if week else None
    plus = lambda into, more: [a + b for a, b in zip(into, more)]
    none = [0.0] * days
    kinds: dict[tuple, dict[str, Any]] = {}
    where: dict[str, dict[str, list[int]]] = {}
    for m in answers:
        for u in m["data"]["uses"]:
            k = kinds.setdefault((u["use"], u["paid_by"]), {n: list(none) for n in ("weight", "runs", "cost_usd", "unknown", "ms")})
            for n in k:
                k[n] = plus(k[n], u[n])
            if u["use"]:
                at = where.setdefault(u["use"], {})
                at[m["label"]] = plus(at.get(m["label"], none), u["runs"])
    total = lambda chosen: [sum(k["weight"][d] for (use, paid_by), k in kinds.items() if paid_by == "plan" and chosen(use)) for d in range(days)]
    agents = []
    for use in sorted({use for use, paid_by in kinds if use and use not in SESSIONS and paid_by != "local" and not use.startswith("session.")}):
        plan, api = kinds.get((use, "plan")), kinds.get((use, "api"))
        agents.append({
            "id": use, "label": label_of(use), "runs": [int(r) for r in plus((plan or {}).get("runs", none), (api or {}).get("runs", none))],
            "used": share(plan["weight"]) if plan else None, "cost": [round(c, 4) for c in api["cost_usd"]] if api else None,
            **({"unknown": [int(n) for n in api["unknown"]]} if api and any(api["unknown"]) else {}),
            "hit": sorted({d for m in answers for at in m["data"].get("hits", {}).get(use, ()) for d in range(days) if bounds[d] <= at < bounds[d + 1]}),
            "controls": (controls or {}).get(use, []),
            "hours": [[sum(h) for h in zip([0] * 24, *(m["data"]["starts"][use][d] for m in answers if use in m["data"].get("starts", {})))] for d in range(days)],
            "where": {label: [int(n) for n in runs] for label, runs in where[use].items()}})
    sessions = [{"id": f"{s['session']}@{m['label']}", "session": f"{s['session']}@{m['label']}", "label": s["label"] or s["session"], "org": s["org"],
                 "plan": (accounts.get(s["account"] or "") or {}).get("alias"), "used": share(s["weight"]),
                 **({"cost": [round(c, 4) for c in s["cost_usd"]]} if any(s["cost_usd"]) else {})}
                for m in answers for s in m["data"]["sessions"]]
    others = [sum(m["data"]["others"]["weight"][d] for m in answers) for d in range(days)]
    sums = {"sessions": share(total(lambda use: use in SESSIONS)), "background": share(total(lambda use: use and use not in SESSIONS)), "unknown": share(total(lambda use: not use))}
    # If each kind ran up to its limit with its heaviest run of these days. The
    # limits hold for an organization on each machine by itself.
    most = 0.0
    for a in agents:
        plan = kinds.get((a["id"], "plan"))
        runs = max((plan["weight"][d] / plan["runs"][d] for d in range(days) if plan and plan["runs"][d]), default=0.0)
        most += runs * sum(c["per_day"] for c in a["controls"] if c["state"] != "stopped") * len(answers)
    return {
        "week": week, "estimated": True, "week_known": week is not None,
        "days": [{"at": bounds[d], **{n: v[d] if v else None for n, v in sums.items()}} for d in range(days)],
        "background": {"agents": agents, "most_in_a_day": round(most / week * 100, 1) if week else None},
        "sessions": sorted(sessions, key=lambda s: -sum(s["used"] or none)),
        "others": {"n": sum(m["data"]["others"]["n"] for m in answers), "used": share(others)},
        "local": [{"id": use, "label": label_of(use), "minutes": [round(ms / 60000, 1) for ms in k["ms"]]} for (use, paid_by), k in sorted(kinds.items(), key=lambda x: str(x[0])) if paid_by == "local" and use],
    }
