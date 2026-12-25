"""OpenRouter: every figure is its own (auto-ks1kt).

Sessions hold this key and can call OpenRouter without passing through the
dashboard, so its figures are the only complete ones. The limit is whatever it
enforces for the key: the key's own credit limit or a budget of its workspace.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Callable

from tools.dashboard import billing

TIMEOUT_S = 15
ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="currentColor" d="M16.778 1.844v1.919q-.569-.026-1.138-.032-.708-.008-1.415.037c-1.93.126-4.023.728-6.149 2.237-2.911 2.066-2.731 1.95-4.14 2.75-.396.223-1.342.574-2.185.798-.841.225-1.753.333-1.751.333v4.229s.768.108 1.61.333c.842.224 1.789.575 2.185.799 1.41.798 1.228.683 4.14 2.75 2.126 1.509 4.22 2.11 6.148 2.236.88.058 1.716.041 2.555.005v1.918l7.222-4.168-7.222-4.17v2.176c-.86.038-1.611.065-2.278.021-1.364-.09-2.417-.357-3.979-1.465-2.244-1.593-2.866-2.027-3.68-2.508.889-.518 1.449-.906 3.822-2.59 1.56-1.109 2.614-1.377 3.978-1.466.667-.044 1.418-.017 2.278.02v2.176L24 6.014Z"/></svg>'


def describe() -> dict[str, str]:
    return {"name": "OpenRouter", "icon": ICON, "key": "an API key"}


def implied() -> str | None:
    """The key questions are checked with."""
    from tools.dashboard.plugins.summary import librarian
    return str(librarian.SettingsStore().config().get("credential") or "") or None


def _get(path: str, key: str, *, opener: Callable[..., Any] = urllib.request.urlopen) -> dict[str, Any]:
    from tools.inference.openrouter import BASE
    request = urllib.request.Request(BASE + path, headers={"Authorization": f"Bearer {key}"})
    try:
        with opener(request, timeout=TIMEOUT_S) as response:
            data = json.loads(response.read()).get("data")
    except urllib.error.HTTPError as exc:
        raise (billing.Refused if exc.code in (401, 403) else billing.Failed)(f"{path} answered HTTP {exc.code}") from None
    except (OSError, ValueError, AttributeError) as exc:
        raise billing.Failed(f"{path}: {type(exc).__name__}") from None
    if not isinstance(data, dict):
        raise billing.Failed(f"{path} answered without data")
    return data


def read(key: str, *, account: dict[str, Any], now: float, get: Callable[[str, str], dict[str, Any]] | None = None) -> dict[str, Any]:
    """From ``/key`` and ``/credits``. The limit is the one that would refuse a
    call first, as OpenRouter names it."""
    get = get or _get
    of_key, credits, figure = get("/key", key), get("/credits", key), billing.figure
    first = of_key.get("effective_budget")
    if isinstance(first, dict) and figure(first.get("limit_usd")):
        limit = {"limit": figure(first["limit_usd"]), "left_of_limit": figure(first.get("remaining_usd")), "every": first.get("reset_interval"),
                 "resets_at": first.get("resets_at"), "limit_by": str(first.get("scope") or "unnamed")}
    else:
        limit = {"limit": figure(of_key.get("limit")), "left_of_limit": figure(of_key.get("limit_remaining")), "every": of_key.get("limit_reset"),
                 "resets_at": None, "limit_by": None if of_key.get("limit") is None else "key"}
    bought, used = figure(credits.get("total_credits")), figure(credits.get("total_usage"))
    return {"today": figure(of_key.get("usage_daily")), "month": figure(of_key.get("usage_monthly")), **limit,
            "balance": figure(bought["usd"] - used["usd"]) if bought and used else None}


def before() -> dict[str, Any] | None:
    """The figures of the menu's row. It is there before the first reading after
    an update, and as long as the machine that reads has the older code."""
    from tools.dashboard import openrouter_usage
    row = openrouter_usage.stored() or {}
    spend, figure = row.get("spend"), billing.figure
    if not spend:
        return None
    return {"as_of": openrouter_usage.hus.reading_epoch(row), "today": figure(spend.get("usage_daily")), "month": figure(spend.get("usage_monthly")),
            "limit": figure(spend.get("limit")), "left_of_limit": figure(spend.get("limit_remaining")), "balance": figure(spend.get("balance")),
            "every": spend.get("limit_reset"), "resets_at": spend.get("resets_at"), "limit_by": spend.get("limit_by")}


def after(reading: dict[str, Any], *, updated_at: str, upsert_by_key: Callable[..., Any]) -> None:
    from tools.dashboard import openrouter_usage
    openrouter_usage.follow(reading, updated_at=updated_at, upsert_by_key=upsert_by_key)
