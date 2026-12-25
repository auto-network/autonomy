"""What one machine's token ledger says about a window of time.

A window is read from ``token_usage`` once, into a temporary table of sums
that every block of the answer is then worked out from: reading the calls
again for each block took most of the time another machine waits for us.

Pure reads over ``token_usage`` (tools.dashboard.token_ledger is the writer).
Every machine answers for its own sessions; the summary route asks each one
and merges, because a session's calls are recorded only where it ran.

Three kinds of call are kept apart and never added into one number: those a
``plan`` covers, those an ``api`` account is charged for, and those of a
``local`` model. Everything outside the last two blocks of the answer is about
plan calls, as it was before the other kinds were recorded.
"""
from __future__ import annotations

import time
from typing import Any

from tools.dashboard import model_prices
from tools.dashboard.dao.dashboard_db import USAGE_COMPONENTS

#: The heaviest sessions a machine reports for one window.
TOP_SESSIONS = 100

_SUMS = ", ".join(f"SUM({c})" for c in USAGE_COMPONENTS)

#: The calls of the window, summed as finely as any block needs. A run is one
#: piece of work: a session, or a run of direct calls.
_WINDOW = f"""CREATE TEMP TABLE ledger_window AS
SELECT CAST(at / ? AS INTEGER) * ? AS t, account, org, model, harness, tmux_name, use, paid_by,
       COALESCE(NULLIF(run_id, ''), NULLIF(tmux_name, ''), event_key) AS run,
       {", ".join(f"SUM({c}) AS {c}" for c in USAGE_COMPONENTS)}, COUNT(*) AS calls,
       MIN(at) AS first_at, MAX(at) AS last_at, SUM(cost_usd) AS cost_usd,
       SUM(cost_usd IS NULL) AS cost_unknown, SUM(duration_ms) AS duration_ms
  FROM token_usage"""


def _totals(row) -> dict[str, int]:
    values = list(row)
    return {**{c: int(values[i] or 0) for i, c in enumerate(USAGE_COMPONENTS)},
            "calls": int(values[len(USAGE_COMPONENTS)] or 0)}


def _where(since: float, until: float, account: str | None, session: str | None,
           kind: str = "usage") -> tuple[str, list[Any]]:
    clauses = ["kind = ?", "at >= ?", "at < ?"]
    args: list[Any] = [kind, since, until]
    if account is not None:
        if account == "unattributed":
            clauses.append("account IS NULL")
        else:
            clauses.append("account = ?")
            args.append(account)
    if session is not None:
        clauses.append("tmux_name = ?")
        args.append(session)
    return " WHERE " + " AND ".join(clauses), args


def _by_use(conn: Any, paid_by: str) -> list[dict[str, Any]]:
    """What each kind of work used, heaviest first. ``use`` is None for calls
    recorded before calls named their use, whose session did not tell either.

    A plan call adds to ``weight``, the scale plan shares are worked out on
    (tools.dashboard.model_prices); a model with no price there is counted in
    ``unweighted`` instead. A priced call adds to ``cost_usd``, what the
    provider reported; one it reported no cost for is in ``cost_unknown``."""
    # A run that used two models is still one, so runs are counted apart.
    uses: dict[Any, dict[str, Any]] = {
        use: {"use": use, "runs": int(runs), "calls": 0, **dict.fromkeys(USAGE_COMPONENTS, 0)}
        for use, runs in conn.execute(
            "SELECT use, COUNT(DISTINCT run) FROM ledger_window WHERE paid_by = ? GROUP BY 1", (paid_by,))}
    for use, model, cost, unknown, ms, *rest in conn.execute(
            f"SELECT use, model, SUM(cost_usd), SUM(cost_unknown), SUM(duration_ms), {_SUMS}, SUM(calls) "
            f"FROM ledger_window WHERE paid_by = ? GROUP BY 1, 2", (paid_by,)):
        counts = _totals(rest)
        into = uses[use]
        for name, value in counts.items():
            into[name] += value
        if paid_by == "plan":
            weight = model_prices.weight(model, tuple(counts[c] for c in USAGE_COMPONENTS))
            into["weight"] = into.get("weight", 0.0) + (weight or 0.0)
            into["unweighted"] = into.get("unweighted", 0) + (counts["calls"] if weight is None else 0)
        elif paid_by == "api":
            into["cost_usd"] = into.get("cost_usd", 0.0) + float(cost or 0.0)
            into["cost_unknown"] = into.get("cost_unknown", 0) + int(unknown or 0)
        else:
            into["duration_ms"] = into.get("duration_ms", 0) + int(ms or 0)
    return list(uses.values())


def summarize(conn: Any, *, since: float, until: float, bucket: int,
              account: str | None = None, session: str | None = None,
              now: float | None = None, paid_at: dict[str, float] | None = None) -> dict[str, Any]:
    """This machine's spend between *since* and *until*: totals, buckets of
    *bucket* seconds per account, breakdowns, the heaviest sessions, the
    refusals, and the ledger's own health."""
    where, args = _where(since, until, account, session)
    conn.execute("DROP TABLE IF EXISTS temp.ledger_window")
    try:
        conn.execute(_WINDOW + where + " GROUP BY 1, 2, 3, 4, 5, 6, 7, 8, 9", [bucket, bucket, *args])
        out = _answer(conn, since=since, until=until, bucket=bucket, account=account, session=session,
                      now=now or time.time())
        if paid_at is not None:
            out["recorded"] = recorded(conn, paid_at)
        return out
    finally:
        conn.execute("DROP TABLE IF EXISTS temp.ledger_window")


def recorded(conn: Any, paid_at: dict[str, float]) -> dict[str, dict[str, Any]]:
    """For each company, what this machine's calls to it cost on the UTC day of
    the moment given for it, up to then: to set beside its own figure."""
    out = {}
    for company, at in paid_at.items():
        cost, unknown = conn.execute(
            "SELECT SUM(cost_usd), SUM(cost_usd IS NULL) FROM token_usage WHERE kind = 'usage' AND paid_by = 'api' "
            "AND provider = ? AND at >= ? AND at <= ?", (company, at // 86400 * 86400, at)).fetchone()
        out[company] = {"cost_usd": float(cost or 0.0), "cost_unknown": int(unknown or 0)}
    return out


def _answer(conn: Any, *, since: float, until: float, bucket: int, account: str | None, session: str | None,
            now: float) -> dict[str, Any]:
    where = " FROM ledger_window WHERE paid_by = 'plan'"
    totals = _totals(conn.execute(
        f"SELECT {_SUMS}, SUM(calls){where}").fetchone())
    totals["sessions"] = int(conn.execute(
        f"SELECT COUNT(DISTINCT NULLIF(tmux_name, '')){where}").fetchone()[0])

    buckets = [
        {"t": int(t), "account": acct, **_totals(rest)}
        for t, acct, *rest in conn.execute(
            f"SELECT t, account, {_SUMS}, SUM(calls){where} GROUP BY 1, 2 ORDER BY 1, 2")
    ]

    def by(column: str) -> list[dict[str, Any]]:
        return [
            {"key": key, **({"harness": harness} if column == "account" else {}),
             **_totals(rest), "sessions": int(sessions)}
            for key, harness, sessions, *rest in conn.execute(
                f"SELECT {column}, MAX(harness), COUNT(DISTINCT NULLIF(tmux_name, '')), {_SUMS}, SUM(calls)"
                f"{where} GROUP BY 1 ORDER BY SUM(output_tokens) DESC")
        ]

    sessions = []
    for name, first, last, accounts, model, harness, *rest in conn.execute(
            f"SELECT tmux_name, MIN(first_at), MAX(last_at), GROUP_CONCAT(DISTINCT account), "
            f"MAX(model), MAX(harness), {_SUMS}, SUM(calls){where} AND tmux_name != '' "
            f"GROUP BY 1 ORDER BY SUM(output_tokens) DESC LIMIT ?",
            (TOP_SESSIONS,)):
        sessions.append({"tmux_name": name, "first_at": first, "last_at": last,
                         "accounts": accounts.split(",") if accounts else [],
                         "model": model, "harness": harness, **_totals(rest)})
    if sessions:
        marks = ",".join("?" for _ in sessions)
        meta = {r[0]: r[1:] for r in conn.execute(
            f"SELECT tmux_name, label, project, type FROM tmux_sessions "
            f"WHERE tmux_name IN ({marks})", [s["tmux_name"] for s in sessions])}
        orgs = dict(conn.execute(
            f"SELECT tmux_name, MAX(org) FROM token_usage WHERE tmux_name IN ({marks}) "
            f"GROUP BY 1", [s["tmux_name"] for s in sessions]))
        for s in sessions:
            label, _project, kind = meta.get(s["tmux_name"], ("", None, None))
            s.update({"label": label or "", "type": kind, "org": orgs.get(s["tmux_name"])})

    limit_where, limit_args = _where(since, until, account, session, kind="limit")
    limits = [
        {"at": at, "tmux_name": name, "account": acct, "model": model, "detail": detail}
        for at, name, acct, model, detail in conn.execute(
            f"SELECT at, tmux_name, account, model, detail FROM token_usage{limit_where} "
            f"ORDER BY at", limit_args)
    ]

    kinds = {kind: {"by_use": _by_use(conn, kind)} for kind in ("plan", "api", "local")}

    # Whether transcripts are being read. A direct call is recorded where it is
    # made and says nothing about that, whoever pays for it.
    last_call = conn.execute(
        "SELECT MAX(at) FROM token_usage WHERE kind = 'usage' AND tmux_name != ''").fetchone()[0]
    health = {
        "last_call_at": last_call,
        "calls_today": int(conn.execute(
            "SELECT COUNT(*) FROM token_usage WHERE kind = 'usage' AND tmux_name != '' AND at >= ?",
            ((int(now) // 86400) * 86400,)).fetchone()[0]),
        "files": int(conn.execute(
            "SELECT COUNT(*) FROM token_usage_files WHERE tmux_name != ''").fetchone()[0]),
        "backfilled": conn.execute(
            "SELECT 1 FROM token_usage_files WHERE tmux_name = ''").fetchone() is not None,
    }
    # A session's launches, so its page can show when it changed accounts.
    account_history = [
        {"since": since_at, "account": acct}
        for since_at, acct in conn.execute(
            "SELECT since, account FROM session_accounts WHERE tmux_name = ? ORDER BY since",
            (session,))
    ] if session is not None else []
    return {"since": since, "until": until, "bucket": bucket, "totals": totals,
            "account_history": account_history,
            "buckets": buckets, "by_account": by("account"), "by_org": by("org"),
            "by_model": by("model"), "sessions": sessions, "limits": limits,
            "health": health, **kinds}
