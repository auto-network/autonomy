"""What the OpenRouter key has spent, what caps it, and who is told (auto-ks1kt)."""
from __future__ import annotations

import json

import pytest

from tools.dashboard import harness_usage_settings as hus, openrouter_usage as oru
from tools.dashboard.billing import openrouter
from tools.graph import ops
from tools.graph.schemas.registry import SchemaValidationError
from tools.dashboard.tests.test_harness_usage_settings import graph_db_env  # noqa: F401

AT = "2026-03-05T12:30:00+00:00"
MONTHLY = {"scope": "workspace", "limit_usd": 40, "remaining_usd": 37.5, "reset_interval": "monthly",
           "resets_at": "2026-04-01T00:00:00.000Z", "spend_usd": 2.5}
KEY = {"limit": None, "limit_remaining": None, "limit_reset": None, "usage_daily": 0.25, "usage_monthly": 2.5,
       "effective_budget": MONTHLY, "label": "sk-or-v1-abc...def"}
CREDITS = {"total_credits": 100, "total_usage": 40}
OWN = {**KEY, "effective_budget": None, "limit": 5, "limit_remaining": 4.75, "limit_reset": "daily"}
NONE = {**KEY, "effective_budget": None}


@pytest.fixture(autouse=True)
def _fresh():
    hus.clear_published_payload_cache()
    yield
    hus.clear_published_payload_cache()


def _read(key, credits=CREDITS):
    return openrouter.read("sk-secret", account={}, now=0, get=lambda path, secret: key if path == "/key" else credits)


def _spend_of(key, credits=CREDITS):
    return oru.spend_of(_read(key, credits))


@pytest.mark.parametrize("key, cap", [
    (KEY, (40.0, 37.5, "monthly", "workspace")), (OWN, (5.0, 4.75, "daily", "key")), (NONE, (None, None, None, None))])
def test_the_cap_is_the_one_that_refuses_first_and_is_named(graph_db_env, monkeypatch, key, cap):  # noqa: F811
    told = []
    monkeypatch.setattr(oru, "tell_operator", told.append)
    openrouter.after(_read(key), updated_at=AT, upsert_by_key=ops.upsert_by_key)
    row = oru.stored()
    s = row["spend"]
    assert (s["limit"], s["limit_remaining"], s["limit_reset"], s["limit_by"]) == cap
    assert (s["usage_daily"], s["usage_monthly"], s["balance"], row["status"]) == (0.25, 2.5, 60.0, "ok") and told == [s]
    assert "sk-" not in json.dumps(row)


def test_the_row_refuses_what_it_does_not_know():
    row = {"harness": "openrouter", "identity_id": "api-key", "identity_label": "API key", "source": "key_api",
           "updated_at": AT, "status": "ok", "windows": {}}
    hus.DashboardHarnessUsageV1.validate({**row, "spend": _spend_of(KEY, CREDITS)})
    for bad in ({"limit": "5"}, {"made_up": 1}, {"limit_by": 3}, []):
        with pytest.raises(SchemaValidationError):
            hus.DashboardHarnessUsageV1.validate({**row, "spend": bad})


# ── the cards ──────────────────────────────────────────────────

@pytest.fixture
def page(monkeypatch):
    from tools.dashboard.plugins.summary import asks, librarian, runtime
    monkeypatch.setattr(runtime, "orgs_now", lambda: runtime.page_orgs.Orgs(shown=("alpha",), members=("alpha",)))
    svc = asks.AskService(runtime.MemoryAskStore(), notify=lambda *a: True, deliver=lambda *a: True, act=runtime._act_on_answer)
    monkeypatch.setattr(runtime, "_ASKS", svc)
    monkeypatch.setattr(librarian, "machine_tag", lambda: "tag")
    monkeypatch.setattr(runtime, "machine_label", lambda: "Home")
    svc.shown = lambda: [r["ask"] for _k, r in svc.store.rows(runtime.own_place()) if r["state"] == "shown"]
    svc.org = runtime.own_place()
    return svc


def test_a_capped_key_with_a_balance_asks_nothing(page):
    oru.tell_operator(_spend_of(KEY, CREDITS), now=0)
    oru.tell_operator(_spend_of(OWN, CREDITS), now=0)
    assert page.shown() == []


def test_no_cap_of_any_kind_is_one_card_until_there_is_one(page, monkeypatch):
    from tools.dashboard.plugins.summary import librarian
    for _ in range(3):
        oru.tell_operator(_spend_of(NONE, CREDITS), now=0)
    monkeypatch.setattr(librarian, "machine_tag", lambda: "other")     # another machine takes the readings now
    oru.tell_operator(_spend_of(NONE, CREDITS), now=0)
    assert page.shown() == ["OpenRouter has no spending limit. Set one?"]
    oru.tell_operator(_spend_of(KEY, CREDITS), now=0)
    assert page.shown() == []
    oru.tell_operator(_spend_of(NONE, CREDITS), now=0)
    assert page.shown() == []                                           # said once this month
    oru.tell_operator(_spend_of(NONE, CREDITS), now=40 * 86400)
    assert len(page.shown()) == 1


def test_a_low_balance_is_a_card_and_an_answer_needs_nothing_done(page):
    oru.tell_operator(_spend_of(KEY, {"total_credits": 50, "total_usage": 49.25}), now=0)
    assert page.shown() == ["OpenRouter has $0.75 left. Add credit?"]
    (key, _row), = page.store.rows(page.org)
    page.answer(page.org, key, "done", "", "operator")
    assert page.card(page.org, key)["state"] == "answered"


def _spend(left, balance, limit=10.0, reset="monthly", at="2026-04-01T00:00:00.000Z"):
    return {"limit": limit, "limit_remaining": left, "limit_reset": reset, "resets_at": at,
            "limit_by": "workspace", "balance": balance}


LIMIT, CREDIT = "OpenRouter's $10 monthly limit has $1.50 left. Raise it?", "OpenRouter has $1.40 left. Add credit?"


@pytest.mark.parametrize("spend, wanted", [
    (_spend(5, 6), []),
    (_spend(1.50, 2.60), [LIMIT]),
    (_spend(1.50, 1.60), [LIMIT]),                  # both low: the one that stops first
    (_spend(1.50, 1.40), [CREDIT]),
    (_spend(1.50, None), [LIMIT]),
    (_spend(0.90, 5, limit=1.0), []),               # small, not low
    (_spend(0.15, 5, reset="daily", at=None), []),  # fills up by itself at midnight
    (_spend(0.15, 5, at="1970-01-01T20:00:00.000Z"), []),       # so does a monthly one on its last day
    (_spend(0.15, 5, reset=None, at=None), ["OpenRouter's $10 limit has $0.15 left. Raise it?"]),
])
def test_the_card_names_what_runs_out_first(page, spend, wanted):
    oru.tell_operator(spend, now=0)
    assert page.shown() == wanted


def test_the_other_one_follows_once_the_first_is_dealt_with(page):
    oru.tell_operator(_spend(1.50, 1.60), now=0)
    (_key, row), = page.store.rows(page.org)
    assert "until 1 April." in row["why"] and "More credit does not help" in row["why"] and len(row["why"]) <= 140
    oru.tell_operator(_spend(91.50, 1.40, limit=100.0), now=0)
    assert page.shown() == [CREDIT]
