"""What one machine's token ledger says about a window of time.

Pure reads over ``token_usage`` (tools.dashboard.token_ledger is the writer).
Every machine answers for its own sessions; the summary route asks each one
and merges, because a session's calls are recorded only where it ran.
"""
from __future__ import annotations

import time
from typing import Any

from tools.dashboard.dao.dashboard_db import USAGE_COMPONENTS

#: The heaviest sessions a machine reports for one window.
TOP_SESSIONS = 100

_SUMS = ", ".join(f"SUM({c})" for c in USAGE_COMPONENTS)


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


def summarize(conn: Any, *, since: float, until: float, bucket: int,
              account: str | None = None, session: str | None = None,
              now: float | None = None) -> dict[str, Any]:
    """This machine's spend between *since* and *until*: totals, buckets of
    *bucket* seconds per account, breakdowns, the heaviest sessions, the
    refusals, and the ledger's own health."""
    now = now or time.time()
    where, args = _where(since, until, account, session)
    totals = _totals(conn.execute(
        f"SELECT {_SUMS}, COUNT(*) FROM token_usage{where}", args).fetchone())
    totals["sessions"] = int(conn.execute(
        f"SELECT COUNT(DISTINCT tmux_name) FROM token_usage{where}", args).fetchone()[0])

    buckets = [
        {"t": int(t), "account": acct, **_totals(rest)}
        for t, acct, *rest in conn.execute(
            f"SELECT CAST(at / ? AS INTEGER) * ?, account, {_SUMS}, COUNT(*) "
            f"FROM token_usage{where} GROUP BY 1, 2 ORDER BY 1, 2",
            [bucket, bucket, *args])
    ]

    def by(column: str) -> list[dict[str, Any]]:
        return [
            {"key": key, **({"harness": harness} if column == "account" else {}),
             **_totals(rest), "sessions": int(sessions)}
            for key, harness, sessions, *rest in conn.execute(
                f"SELECT {column}, MAX(harness), COUNT(DISTINCT tmux_name), {_SUMS}, COUNT(*) "
                f"FROM token_usage{where} GROUP BY 1 ORDER BY SUM(output_tokens) DESC", args)
        ]

    sessions = []
    for name, first, last, accounts, model, harness, *rest in conn.execute(
            f"SELECT tmux_name, MIN(at), MAX(at), GROUP_CONCAT(DISTINCT account), "
            f"MAX(model), MAX(harness), {_SUMS}, COUNT(*) FROM token_usage{where} "
            f"GROUP BY 1 ORDER BY SUM(output_tokens) DESC LIMIT ?",
            [*args, TOP_SESSIONS]):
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

    last_call = conn.execute("SELECT MAX(at) FROM token_usage WHERE kind = 'usage'").fetchone()[0]
    health = {
        "last_call_at": last_call,
        "calls_today": int(conn.execute(
            "SELECT COUNT(*) FROM token_usage WHERE kind = 'usage' AND at >= ?",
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
            "health": health}
