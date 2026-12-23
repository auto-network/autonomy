"""What the OpenRouter key has spent, what is left and what caps it (auto-ks1kt).

Sessions hold this key and can call OpenRouter without passing through the
dashboard, so OpenRouter's own figures are the only complete ones. They are
read with the other usage readings, on the one machine that takes those, and
kept in the same set of rows. The key is never logged.

A cap is whatever OpenRouter enforces for the key: its own credit limit or a
budget of its workspace. The operator gets one card when there is none, and
one when the balance is nearly gone; at most one of each in a month.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import Any, Callable

from tools.dashboard import harness_usage_settings as hus

logger = logging.getLogger(__name__)

HARNESS = "openrouter"
IDENTITY = "api-key"
ROW_KEY = hus.make_harness_usage_key(HARNESS, IDENTITY)
CARD_ACTION = "openrouter-key"
LOW_BALANCE_USD = 2.0
#: A small limit is not low from the start: a fifth of it, at most the above.
LOW_LIMIT_SHARE = 0.2
TIMEOUT_S = 15


class ReadFailed(RuntimeError):
    """The figures could not be read; the message carries no secret."""


def _get(path: str, key: str, *, opener: Callable[..., Any] = urllib.request.urlopen) -> dict[str, Any]:
    from tools.inference.openrouter import BASE
    request = urllib.request.Request(BASE + path, headers={"Authorization": f"Bearer {key}"})
    try:
        with opener(request, timeout=TIMEOUT_S) as response:
            data = json.loads(response.read()).get("data")
    except urllib.error.HTTPError as exc:
        raise ReadFailed(f"{path} answered HTTP {exc.code}") from None
    except (OSError, ValueError, AttributeError) as exc:
        raise ReadFailed(f"{path}: {type(exc).__name__}") from None
    if not isinstance(data, dict):
        raise ReadFailed(f"{path} answered without data")
    return data


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def spend_of(key: dict[str, Any], credits: dict[str, Any]) -> dict[str, Any]:
    """The figures kept, from ``/key`` and ``/credits``. The cap is the one
    that would refuse a call first, as OpenRouter names it."""
    first = key.get("effective_budget")
    if isinstance(first, dict) and _number(first.get("limit_usd")) is not None:
        cap = {"limit": _number(first["limit_usd"]), "limit_remaining": _number(first.get("remaining_usd")),
               "limit_reset": first.get("reset_interval"), "resets_at": first.get("resets_at"),
               "limit_by": str(first.get("scope") or "unnamed")}
    else:
        cap = {"limit": _number(key.get("limit")), "limit_remaining": _number(key.get("limit_remaining")),
               "limit_reset": key.get("limit_reset"), "resets_at": None,
               "limit_by": None if key.get("limit") is None else "key"}
    bought, used = _number(credits.get("total_credits")), _number(credits.get("total_usage"))
    return {"usage_daily": _number(key.get("usage_daily")), "usage_monthly": _number(key.get("usage_monthly")), **cap,
            "balance": None if bought is None or used is None else round(bought - used, 6)}


def _credential() -> str | None:
    from agents.session_launcher import _resolve_credential
    from tools.dashboard.plugins.summary import librarian
    try:
        return _resolve_credential(str(librarian.SettingsStore().config().get("credential") or ""))
    except Exception as exc:  # noqa: BLE001 — never format it: it may name the value
        logger.warning("openrouter usage: the key could not be opened (%s)", type(exc).__name__)
        return None


def stored() -> dict[str, Any] | None:
    from tools.graph import settings_ops
    members = settings_ops.read_set(hus.HARNESS_USAGE_SET_ID, org=hus.HARNESS_USAGE_ORG, peers=[]).members
    return next((m.payload for m in members if m.key == ROW_KEY and isinstance(m.payload, dict)), None)


def refresh(*, updated_at: str, upsert_by_key: Callable[..., Any], credential: Callable[[], str | None] = _credential,
            get: Callable[[str, str], dict[str, Any]] = _get) -> dict[str, Any] | None:
    """Take one reading and keep it. A failed one leaves the last in place,
    which carries the time it was taken; with none, the row says why."""
    existing = stored()
    if hus.reading_is_fresh(existing, max_age_seconds=hus.HARNESS_USAGE_CACHE_TTL.total_seconds()):
        return None
    key = credential()
    if not key:
        return None
    row = {"harness": HARNESS, "identity_id": IDENTITY, "identity_label": "API key", "source": "key_api",
           "updated_at": updated_at, "windows": {}}
    try:
        spend = spend_of(get("/key", key), get("/credits", key))
    except ReadFailed as exc:
        logger.warning("openrouter usage: %s", exc)
        if existing is None:
            hus.publish_if_changed(ROW_KEY, {**row, "status": "unavailable", "note": str(exc)[:200]},
                                   upsert_by_key=upsert_by_key)
        return None
    hus.publish_if_changed(ROW_KEY, {**row, "status": "ok", "spend": spend}, upsert_by_key=upsert_by_key)
    return spend


# ── the operator's cards ────────────────────────────────────────

_LEAVE = {"id": "leave", "label": "Leave it as it is", "then": {"title": "Left as it is", "quiet": True}}


def _wanted(spend: dict[str, Any], now: float) -> dict[str, dict[str, Any]]:
    """The cards today's figures call for, by what they are about."""
    out = {}
    if spend["limit"] is None:
        out["no-limit"] = {
            "ask": "OpenRouter has no spending limit. Set one?",
            "why": "Any session can spend with this key, and only an empty balance would stop it.",
            "options": [_LEAVE, {"id": "done", "label": "I've set a limit", "then": {
                "title": "Checking the limit", "note": "The next reading shows it."}}],
            "detail": [{"type": "text", "id": "how", "title": "Where to set it", "body": [
                "openrouter.ai, Settings, Keys: edit the key and give it a credit limit that resets daily."]}]}
    limit, left = spend["limit"], spend["limit_remaining"]
    balance = spend["balance"]
    # Only what stops the calls first: more credit does not help against a
    # limit, nor a higher limit against an empty balance.
    limit_first = left is not None and (balance is None or left < balance)
    resets = datetime.fromisoformat(spend["resets_at"]) if spend.get("resets_at") else None
    # One that fills up by itself within the day is no question.
    fills_up = spend["limit_reset"] == "daily" or resets is not None and resets.timestamp() - now < 86400
    if limit_first and limit and not fills_up and left < min(LOW_BALANCE_USD, limit * LOW_LIMIT_SHARE):
        until = f" until {resets.day} {resets:%B}" if resets else ""
        every = f" {spend['limit_reset']}" if spend.get("limit_reset") else ""
        out["low-limit"] = {
            "ask": f"OpenRouter's ${limit:g}{every} limit has ${max(0.0, left):.2f} left. Raise it?",
            "why": f"At zero it refuses every call{until}. Questions still reach you, only unreviewed. More credit does not help.",
            "options": [_LEAVE, {"id": "done", "label": "I've raised it", "then": {
                "title": "Checking the limit", "note": "The next reading shows it."}}]}
    if not limit_first and balance is not None and balance < LOW_BALANCE_USD:
        out["low-balance"] = {
            "ask": f"OpenRouter has ${max(0.0, spend['balance']):.2f} left. Add credit?",
            "why": "At zero it refuses every call. Questions still reach you, only unreviewed.",
            "options": [_LEAVE, {"id": "done", "label": "I've added credit", "then": {
                "title": "Checking the balance", "note": "The next reading shows it."}}]}
    return out


def tell_operator(spend: dict[str, Any], *, now: float | None = None) -> None:
    """File what the figures call for, once a month at most, whichever machine
    took the reading; withdraw a card whose reason is gone."""
    from tools.dashboard.plugins.summary import librarian, runtime
    svc, org = runtime.ask_service(), runtime.own_place()
    if not org:
        return
    now = time.time() if now is None else now
    wanted, month = _wanted(spend, now), time.strftime("%Y-%m", time.gmtime(now))
    # Also where it was filed before their own space was on the page.
    rows = [(o, key, row) for o in runtime.shown_orgs() for key, row in svc.store.rows(o)]
    for about, card in wanted.items():
        ask_id = f"openrouter-{about}-{month}"
        if not any(r.get("ask_id") == ask_id for _o, _k, r in rows):
            svc.file_own(org, librarian.machine_tag(), runtime.machine_label(),
                         {"id": ask_id, "section": "Agent spend", "default": "leave", **card},
                         {"kind": CARD_ACTION, "about": about})
    for of, key, row in rows:
        action = (row.get("submitted") or {}).get("action") or {}
        if action.get("kind") == CARD_ACTION and row.get("state") == "shown" and action.get("about") not in wanted:
            svc.withdraw(of, key)


def tick(*, updated_at: str, upsert_by_key: Callable[..., Any]) -> None:
    """One reading and what follows from it. Never raises: the other usage
    readings are taken in the same pass."""
    try:
        spend = refresh(updated_at=updated_at, upsert_by_key=upsert_by_key)
        if spend is not None:
            tell_operator(spend)
    except Exception:  # noqa: BLE001
        logger.exception("openrouter usage: the reading was not taken")


# ── against the ledger ──────────────────────────────────────────

def report(row: dict[str, Any] | None, recorded: list[dict[str, Any] | None]) -> dict[str, Any] | None:
    """OpenRouter's figures beside what the ledger recorded on the same UTC
    day, up to the reading. ``unexplained`` is what no recorded call accounts
    for; None when a machine did not say what it recorded."""
    spend = (row or {}).get("spend")
    if not isinstance(spend, dict) or not spend:
        return None
    out = {**spend, "read_at": reading_epoch(row), "recorded_daily": None, "unpriced": None, "unexplained": None}
    if all(isinstance(r, dict) for r in recorded):
        out["recorded_daily"] = round(sum(r["cost_usd"] for r in recorded), 6)
        out["unpriced"] = sum(r["cost_unknown"] for r in recorded)
        if spend.get("usage_daily") is not None:
            out["unexplained"] = round(max(0.0, spend["usage_daily"] - out["recorded_daily"]), 6)
    return out


def reading_epoch(row: dict[str, Any] | None) -> float | None:
    return hus.reading_epoch(row) if row else None


def words(r: dict[str, Any]) -> str:
    """One line for a terminal."""
    money = lambda v: "unknown" if v is None else f"${v:.2f}"
    cap = "no cap" if r.get("limit") is None else (
        f"{money(r.get('limit_remaining'))} left of {money(r['limit'])} {r.get('limit_reset') or 'in total'} ({r.get('limit_by')})")
    out = f"OpenRouter: {money(r.get('usage_daily'))} today, {cap}, balance {money(r.get('balance'))}"
    if r.get("unexplained") is not None:
        out += f"; {money(r['unexplained'])} of today is not explained by a recorded call"
    if r.get("read_at"):
        out += f" (read {datetime.fromtimestamp(r['read_at'], tz=timezone.utc):%m-%d %H:%M}Z)"
    return out
