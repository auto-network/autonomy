"""What the OpenRouter key has spent, what is left and what caps it (auto-ks1kt).

The figures are read as those of every dollar account (tools.dashboard.billing).
Here is what follows from them for this one: its row for the menu and the
operator's cards.

A cap is whatever OpenRouter enforces for the key: its own credit limit or a
budget of its workspace. The operator gets one card when there is none, and
one when the balance is nearly gone; at most one of each in a month.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Callable

from tools.dashboard import billing, harness_usage_settings as hus

HARNESS = "openrouter"
IDENTITY = "api-key"
ROW_KEY = hus.make_harness_usage_key(HARNESS, IDENTITY)
CARD_ACTION = "openrouter-key"
LOW_BALANCE_USD = 2.0
#: A small limit is not low from the start: a fifth of it, at most the above.
LOW_LIMIT_SHARE = 0.2


def spend_of(reading: dict[str, Any]) -> dict[str, Any]:
    """A reading (billing.openrouter) in the words of the row the menu draws."""
    usd = billing.usd
    return {"usage_daily": usd(reading, "today"), "usage_monthly": usd(reading, "month"), "limit": usd(reading, "limit"),
            "limit_remaining": usd(reading, "left_of_limit"), "limit_reset": reading.get("every"), "resets_at": reading.get("resets_at"),
            "limit_by": reading.get("limit_by"), "balance": usd(reading, "balance")}


def stored() -> dict[str, Any] | None:
    from tools.graph import settings_ops
    members = settings_ops.read_set(hus.HARNESS_USAGE_SET_ID, org=hus.HARNESS_USAGE_ORG, peers=[]).members
    return next((m.payload for m in members if m.key == ROW_KEY and isinstance(m.payload, dict)), None)


def follow(reading: dict[str, Any], *, updated_at: str, upsert_by_key: Callable[..., Any]) -> None:
    """What a new reading changes: the menu's row, and the operator's cards."""
    spend = spend_of(reading)
    hus.publish_if_changed(ROW_KEY, {"harness": HARNESS, "identity_id": IDENTITY, "identity_label": "API key", "source": "key_api",
                                     "updated_at": updated_at, "windows": {}, "status": "ok", "spend": spend}, upsert_by_key=upsert_by_key)
    tell_operator(spend)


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
