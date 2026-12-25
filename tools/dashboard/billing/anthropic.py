"""Anthropic's API, paid by the call: what its cost report says.

The report takes an Admin key and no other. It gives cost after discounts and
before credits, a few hours late: ``data_refreshed_at`` says up to when it is
complete, and that is what a reading is about. It tells no balance. Where a
credit is given anew each month, what is left of it is worked out here and
marked as an estimate. What Claude Code uses on a plan is not in it.

https://platform.claude.com/docs/en/manage-claude/usage-cost-analytics-api
"""
from __future__ import annotations

import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any

from tools.dashboard import billing

BASE = "https://api.anthropic.com"
HEADERS = {"anthropic-version": "2023-06-01", "anthropic-beta": "analytics-usage-cost-2026-08-24"}
ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M17.3041 3.541h-3.6718l6.696 16.918H24Zm-10.6082 0L0 20.459h3.7442l1.3693-3.5527h7.0052l1.3693 3.5528h3.7442L10.5363 3.5409Zm-.3712 10.2232 2.2914-5.9456 2.2914 5.9456Z"/></svg>'


def describe() -> dict[str, str]:
    return {"name": "Anthropic", "icon": ICON, "key": "an Admin key of the Console organization"}


def _z(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _get(key: str, since: datetime, until: datetime) -> dict[str, Any]:
    """One row for each day that cost something. Both ends are days' beginnings:
    any other end is rounded down to one, and today would be missing."""
    query = urllib.parse.urlencode({"starting_at": _z(since), "ending_at": _z(until), "time_bucket_width": "1d", "order_by": "time", "limit": 100})
    got = billing.ask(f"{BASE}/v1/organizations/analytics/cost?{query}", {**HEADERS, "x-api-key": key}, what="the cost report")
    if not isinstance(got, dict) or not isinstance(got.get("data"), list) or got.get("has_more"):
        raise billing.Failed("the cost report answered in another form")
    return got


def _credit_since(day: int, today: datetime) -> tuple[datetime, datetime]:
    """When the credit was last given anew, and when it is next."""
    this = today.replace(day=day)
    if this > today:
        this = (today.replace(day=1) - timedelta(days=1)).replace(day=day)
    return this, (this.replace(day=1) + timedelta(days=32)).replace(day=day)


def read(key: str, *, account: dict[str, Any], now: float) -> dict[str, Any]:
    today = datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    month, credit = today.replace(day=1), account.get("credit_usd")
    since, anew = _credit_since(account["credit_day"], today) if credit else (month, None)
    got = _get(key, min(month, since), today + timedelta(days=1))
    if not got.get("data_refreshed_at"):
        return {}                               # nothing has arrived yet for any of these days: that is not nothing spent
    try:
        complete = datetime.fromisoformat(str(got["data_refreshed_at"]).replace("Z", "+00:00"))
        # Decimal text, in cents.
        days = [(datetime.fromisoformat(row["starting_at"].replace("Z", "+00:00")), float(row["cost"]["amount"]) / 100) for row in got["data"]]
    except (KeyError, TypeError, ValueError):
        raise billing.Failed("the cost report answered in another form") from None
    spent = lambda first: sum(usd for day, usd in days if day >= first)         # noqa: E731
    return {"as_of": int(min(complete.timestamp(), now)),
            "today": billing.figure(spent(today)) if complete > today else None, "month": billing.figure(spent(month)) if complete > month else None,
            **({"balance": billing.figure(max(0.0, credit - spent(since)), billing.ESTIMATED), "every": "monthly", "resets_at": _z(anew)} if credit else {})}
