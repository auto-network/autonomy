"""The Spend screen's view state: everything it shows, and nothing it words.

The page renders this and only this. Each value is a number, a time, a name
the system already has, or one of the states listed here; the page owns the
labels. A figure nobody has is None.

    at            when this was put together
    since         where the period begins that uses, and openrouter's usage_daily and unexplained, cover:
                  midnight UTC, which is not the operator's
    machines      [{label, running, missing}]: missing lists the parts this machine
                  did not answer, running | spend; running is None when that is one of them
    running       agents at work now
    hours         [{t, n, estimated?}], oldest first; n is the most at once
    lined         [{state, use, label, n, at}], state: queued | stopped | delayed | approved
    accounts      [{alias, harness, used_percent, resets_at}]: each plan's week
    uses          [{use, label, paid_by, runs, share | cost_usd | minutes, unpriced?, controls}]
                  paid_by: plan | api | local. share is of the plans' use, estimated.
    controls      [{use, label, org, state, by, at, per_hour, per_day, machine, last_hour, last_day}]
                  state: on | stopped. by: limit | operator | session. The two counts are
                  those of machine alone: each machine enforces the limits on its own starts
    openrouter    {usage_daily, limit, limit_remaining, limit_reset, resets_at, balance, unexplained} or None
    stopped       the controls that are stopped, whether or not their use ran today
    complete      False when a machine did not answer either part, or a task tracker could not be read

Sources: ``kinds_of_call``, the accounts' own readings and the OpenRouter
reading (/api/tokens/summary, today), ``running.merge`` (/api/tokens/running),
``use_gate.overview`` (/api/use).
"""
from __future__ import annotations

from typing import Any, Callable

_PAYERS = ("plan", "api", "local")
_AMOUNT = {"plan": "share", "api": "cost_usd", "local": "minutes"}
_OPENROUTER = ("usage_daily", "limit", "limit_remaining", "limit_reset", "resets_at", "balance", "unexplained")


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


def build(summary: dict[str, Any], now_running: dict[str, Any], uses: list[dict[str, Any]],
          *, label_of: Callable[[str], str]) -> dict[str, Any]:
    """The view state, from the three answers it is made of."""
    controls = controls_of(uses, label_of=label_of, machine=next(m["label"] for m in now_running["machines"] if m["local"]))
    out = []
    for paid_by in _PAYERS:
        amount = _AMOUNT[paid_by]
        for row in summary[paid_by]["by_use"]:
            out.append({"use": row["use"], "label": label_of(row["use"]) if row["use"] else None, "paid_by": paid_by,
                        "runs": row["runs"], amount: row.get(amount),
                        **({"unpriced": row["cost_unknown"]} if row.get("cost_unknown") else {}),
                        "controls": controls.get(row["use"], [])})
    accounts = [{"alias": a.get("alias"), "harness": a["harness"], "used_percent": r.get("weekly_used_percent"),
                 "resets_at": r.get("weekly_resets_at")}
                for a in summary["accounts"].values() for r in [a.get("reading") or {}]]
    router = summary.get("openrouter")
    spent = {m["machine_pub"] for m in summary["machines"] if m["reachable"]}
    machines = [{"label": m["label"], "running": m["running"] if m["reachable"] else None,
                 "missing": [part for part, there in (("running", m["reachable"]), ("spend", m["machine_pub"] in spent))
                             if not there]} for m in now_running["machines"]]
    return {
        "at": now_running["at"], "since": summary["since"], "machines": machines,
        "complete": now_running["complete"] and not any(m["missing"] for m in machines),
        "running": now_running["running"], "hours": now_running["hours"],
        "lined": [{**row, "label": label_of(row["use"]) if row["use"] else row["label"]} for row in now_running["lined"]],
        "accounts": sorted(accounts, key=lambda a: -(a["used_percent"] or 0)),
        "uses": out,
        "stopped": [c for rows in controls.values() for c in rows if c["state"] == "stopped"],
        "openrouter": {k: router.get(k) for k in _OPENROUTER} if router else None,
    }
