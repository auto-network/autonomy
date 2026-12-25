"""The month and the year of the Spend screen, from the settled days."""
from datetime import date

import pytest

from agents import use_gate
from tools.dashboard import model_prices, tokens_rollup
from tools.dashboard.plugins.tokens import history

TODAY, MODEL = date(2026, 12, 23), "claude-haiku-5-5"
ONE = model_prices.weight(MODEL, (0, 0, 0, 1_000_000))


def _entry(millions=1, *, use=use_gate.SESSION_USE, org="acme", account="a1", model=MODEL, **more):
    e = {"org": org, "account": account, "model": model, "input_tokens": 0, "cache_creation_tokens": 0, "cache_read_tokens": 0,
         "output_tokens": millions * 1_000_000, "turns": 1, **({"use": use} if use else {}), **more}
    tokens_rollup.DashboardTokensRollupV1.validate({"flushed_at": "x", "entries": [e]})
    return e


def _build(rows, week=10 * ONE):
    return history.build(rows, today=TODAY, week=week, plan_of={"a1": "Work", "a2": "Personal"}.get)


def test_the_last_twelve_months_over_new_year():
    assert history.months_of(date(2027, 2, 3))[0] == "2026-03" and history.months_of(date(2027, 2, 3))[-3:] == ["2026-12", "2027-01", "2027-02"]


def test_days_and_months_add_up_over_the_machines():
    got = _build([("2026-12-22", "m", [_entry(), _entry(2, use="librarian.x")]), ("2026-12-22", "m", [_entry()]), ("2026-11-23", "m", [_entry(3)]), ("2026-11-01", "m", [_entry(5)]), ("2025-12-31", "m", [_entry(9)])])
    month, year = got["month"]["bars"], got["year"]["bars"]
    assert len(month) == 30 and month[-1] == {"at": 1797897600.0, "sessions": 20, "background": 20, "unknown": 0} and month[0]["sessions"] == 30
    assert len(year) == 12 and (year[-1]["sessions"], year[-2]["sessions"]) == (20, 80) and sum(b["sessions"] for b in year) == 100


def test_before_calls_said_what_they_were_for_it_is_unknown():
    old = _entry(use=None)
    assert "paid_by" not in old
    assert _build([("2026-12-20", "m", [old])])["month"]["bars"][-3] == {"at": 1797724800.0, "sessions": 0, "background": 0, "unknown": 10}


def test_only_what_a_plan_covers():
    got = _build([("2026-12-22", "m", [_entry(paid_by="api", cost_usd=3.0), _entry(paid_by="local"), _entry(paid_by="plan")])])
    assert got["month"]["bars"][-1]["sessions"] == 10


def test_the_parts_by_organization_model_and_plan():
    got = _build([("2026-12-22", "m", [_entry(3), _entry(1, org="birch", account="a2"), _entry(1, org="birch", account="unattributed", model="claude-haiku-5.5")])], week=None)
    assert got["month"]["bars"][-1]["sessions"] is None         # no week can be told; the parts can
    by = got["month"]["by"]
    assert by["org"] == [{"label": "acme", "part": 0.6}, {"label": "birch", "part": 0.4}] and by["model"] == [{"label": MODEL, "part": 1.0}]
    assert [(p["label"], p["part"]) for p in by["plan"]] == [("Work", 0.6), ("Personal", 0.2), (None, 0.2)]


def test_the_settled_days_are_read_by_their_month(monkeypatch):
    from types import SimpleNamespace

    from tools.graph import settings_ops
    asked = []

    def read_set(set_id, *, org, peers, key_prefix):
        asked.append((set_id, org, key_prefix))
        return SimpleNamespace(members=[SimpleNamespace(key=f"{key_prefix}05:{'ab' * 32}", payload={"entries": [_entry()]})])
    monkeypatch.setattr(settings_ops, "read_set", read_set)
    monkeypatch.setattr(history, "_kept", (0.0, [], []))
    clock = [5000.0]
    monkeypatch.setattr(history.time, "monotonic", lambda: clock[0])
    rows = history.settled(["2026-11", "2026-12"])
    assert [(d, m) for d, m, _e in rows] == [("2026-11-05", "ab" * 32), ("2026-12-05", "ab" * 32)] and asked[0] == ("dashboard.tokens.rollup", "personal", "2026-11-")
    assert _build(rows)["year"]["bars"][-1]["sessions"] == 10
    clock[0] += history.KEPT_S - 1
    assert history.settled(["2026-11", "2026-12"]) is rows and len(asked) == 2                  # the page asks every minute
    assert history.settled(["2026-12", "2027-01"]) is not rows and len(asked) == 4
    clock[0] += history.KEPT_S
    history.settled(["2026-12", "2027-01"])
    assert len(asked) == 6


def test_a_plan_whose_week_nobody_knows_is_in_the_parts_and_not_in_the_bars():
    rows = [("2026-12-22", "m", [_entry(1), _entry(1, account="x1", model="gpt-6-sol"), _entry(1, account="unattributed")])]
    got = history.build(rows, today=TODAY, week=10 * ONE, plan_of={"a1": "Work"}.get, sizes={"a1": 10 * ONE, "?claude": 10 * ONE})
    assert got["month"]["bars"][-1]["sessions"] == 20 and len(got["month"]["by"]["model"]) == 2


def test_nothing_recorded_yet():
    got = _build([], week=None)
    assert got["year"]["by"]["org"] == [] and all(b["sessions"] is None for b in got["month"]["bars"])
