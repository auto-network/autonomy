"""The Tokens plugin's reads: one machine's window, the fleet merge, and who
may see it.

Spend crosses every organization, so the routes are the operator's only; an
organization-bound bearer must get a refusal, not a filtered view. A session's
calls live only on its own machine, so the merge must keep every machine's
sessions and list a machine that did not answer instead of dropping it.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugins.tokens import ledger_read
from tools.dashboard.plugins.tokens.entrypoints import api

HOUR = 3600
T0 = 1_793_750_400  # 2026-11-04T00:00:00Z


@pytest.fixture
def db(tmp_path):
    dashboard_db.init_db(tmp_path / "dashboard.db")
    yield dashboard_db.get_conn()
    dashboard_db.reset_conn()


def _call(key, *, at, session="s1", account="acct-A", out=10, cr=1000, kind="usage",
          detail=None, org="anchore", model="claude-opus-5-5"):
    dashboard_db.record_usage_events([{
        "event_key": key, "tmux_name": session, "at": at, "kind": kind,
        "harness": "claude", "account": account, "org": org, "model": model,
        "input_tokens": 1, "cache_creation_tokens": 2, "cache_read_tokens": cr,
        "output_tokens": out, "detail": detail}])


def _request(query: bytes = b"") -> Request:
    scope = {"type": "http", "method": "GET", "query_string": query, "headers": []}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}
    return Request(scope, receive)


# ── one machine's window ──────────────────────────────────────

def test_a_window_buckets_each_accounts_spend_by_hour(db):
    _call("a", at=T0 + 10)
    _call("b", at=T0 + 20, account="acct-B")
    _call("c", at=T0 + HOUR + 5)

    out = ledger_read.summarize(db, since=T0, until=T0 + 2 * HOUR, bucket=HOUR, now=T0)

    assert [(b["t"], b["account"], b["output_tokens"]) for b in out["buckets"]] == [
        (T0, "acct-A", 10), (T0, "acct-B", 10), (T0 + HOUR, "acct-A", 10)]
    assert out["totals"]["calls"] == 3 and out["totals"]["sessions"] == 1


def test_a_window_excludes_calls_outside_it(db):
    _call("before", at=T0 - 1)
    _call("inside", at=T0)
    _call("after", at=T0 + HOUR)

    out = ledger_read.summarize(db, since=T0, until=T0 + HOUR, bucket=HOUR, now=T0)

    assert out["totals"]["calls"] == 1


def test_the_unattributed_bucket_can_be_selected(db):
    _call("a", at=T0, account=None)
    _call("b", at=T0, account="acct-A")

    out = ledger_read.summarize(db, since=T0, until=T0 + HOUR, bucket=HOUR,
                                account="unattributed", now=T0)

    assert out["totals"]["calls"] == 1


def test_refusals_are_listed_and_not_counted_as_spend(db):
    _call("a", at=T0)
    _call("limit", at=T0 + 60, kind="limit", out=0, cr=0,
          detail="You're out of usage credits.")

    out = ledger_read.summarize(db, since=T0, until=T0 + HOUR, bucket=HOUR, now=T0)

    assert out["totals"]["calls"] == 1
    assert [l["detail"] for l in out["limits"]] == ["You're out of usage credits."]


def test_sessions_carry_their_label_and_every_account_they_spent_on(db):
    db.execute("INSERT INTO tmux_sessions (tmux_name, type, project, created_at, label) "
               "VALUES ('s1', 'container', 'enterprise', 0, 'PROJ-9984')")
    db.commit()
    _call("a", at=T0, account="acct-A")
    _call("b", at=T0 + 60, account="acct-B")

    session = ledger_read.summarize(db, since=T0, until=T0 + HOUR, bucket=HOUR,
                                    now=T0)["sessions"][0]

    assert session["label"] == "PROJ-9984"
    assert sorted(session["accounts"]) == ["acct-A", "acct-B"]
    assert session["org"] == "anchore"


# ── the fleet merge ───────────────────────────────────────────

def _answer(db, label, pub, *, local=False):
    return {"label": label, "machine_pub": pub, "local": local,
            "data": ledger_read.summarize(db, since=T0, until=T0 + HOUR, bucket=HOUR, now=T0)}


def test_the_merge_sums_machines_and_keeps_each_ones_sessions(db):
    _call("a", at=T0, session="home-1")
    home = _answer(db, "Home", "pub-home", local=True)
    db.execute("DELETE FROM token_usage")
    _call("b", at=T0, session="sjc-1", out=30)
    sjc = _answer(db, "SJC-2", "pub-sjc")

    merged = api.merge([home, sjc])

    assert merged["totals"]["output_tokens"] == 40
    assert [(s["tmux_name"], s["machine"]) for s in merged["sessions"]] == [
        ("sjc-1", "SJC-2"), ("home-1", "Home")]
    assert merged["buckets"] == [{"t": T0, "account": "acct-A", "input_tokens": 2,
                                  "cache_creation_tokens": 4, "cache_read_tokens": 2000,
                                  "output_tokens": 40, "calls": 2}]


def test_a_machine_that_did_not_answer_is_listed_not_dropped(db):
    _call("a", at=T0)
    merged = api.merge([_answer(db, "Home", "pub-home", local=True),
                        {"label": "SJC-2", "machine_pub": "pub-sjc", "local": False,
                         "data": None, "error": "timed out"}])

    assert [(m["label"], m["reachable"], m["error"]) for m in merged["machines"]] == [
        ("Home", True, None), ("SJC-2", False, "timed out")]


# ── who may read it ───────────────────────────────────────────

@pytest.mark.parametrize("route", [api.get_summary, api.get_local])
def test_an_organization_session_is_refused(route, monkeypatch):
    monkeypatch.setattr(api, "principal_from_request",
                        lambda r: SimpleNamespace(global_authority=False))

    response = asyncio.run(route(_request(b"range=today&since=0&until=1&bucket=3600")))

    assert response.status_code == 403


def test_an_unknown_range_is_refused(monkeypatch):
    monkeypatch.setattr(api, "principal_from_request",
                        lambda r: SimpleNamespace(global_authority=True))

    response = asyncio.run(api.get_summary(_request(b"range=1y")))

    assert response.status_code == 400


def test_the_summary_asks_every_machine(db, monkeypatch):
    monkeypatch.setattr(api, "principal_from_request",
                        lambda r: SimpleNamespace(global_authority=True))
    _call("a", at=api.time.time() - 60)

    async def machines():
        return [{"machine_pub": "pub-home", "local": True, "label": "Home"},
                {"machine_pub": "pub-sjc", "local": False, "label": "SJC-2"}]
    asked = []

    async def call_json(target, method, path, *, query="", timeout=0):
        asked.append((target, path))
        return None, None, {"ok": False, "refusal": "peer-unreachable"}
    monkeypatch.setattr(api, "_machines", machines)
    monkeypatch.setattr(api.remote_api, "call_json", call_json)
    monkeypatch.setattr(api, "_accounts", lambda: {})

    body = json.loads(asyncio.run(api.get_summary(_request(b"range=today"))).body)

    assert asked == [(("fleet", "pub-sjc"), "/api/tokens/local")]
    assert body["totals"]["calls"] == 1
    assert [m["reachable"] for m in body["machines"]] == [True, False]


# ── plan, priced and local calls (auto-d531a) ──────────────────


def _kind(key, *, paid_by="plan", use=None, model="claude-opus-5-6", out=10, cost=None, ms=0, run="", session=""):
    dashboard_db.record_usage_events([{
        "event_key": key, "tmux_name": session, "at": T0 + 5, "account": "acct-A", "org": "autonomy", "model": model,
        "input_tokens": 0, "cache_creation_tokens": 0, "cache_read_tokens": 0, "output_tokens": out, "use": use,
        "paid_by": paid_by, "cost_usd": cost, "duration_ms": ms, "run_id": run or None}])


def _summary(db):
    return ledger_read.summarize(db, since=T0, until=T0 + HOUR, bucket=HOUR, now=T0)


def test_priced_and_local_calls_leave_every_plan_figure_as_it_was(db):
    _call("p", at=T0 + 5)
    before = _summary(db)
    _kind("a", paid_by="api", use="summary.page", cost=0.5)
    _kind("l", paid_by="local", use="voice.dictation", ms=60_000)
    after = _summary(db)
    old = ("totals", "buckets", "by_account", "by_org", "by_model", "sessions", "limits")
    assert {k: after[k] for k in old} == {k: before[k] for k in old}
    assert after["plan"] == before["plan"]


def test_a_direct_call_does_not_make_transcript_tracking_look_alive(db):
    _kind("a", paid_by="api", use="summary.page", cost=0.5)
    _kind("p", paid_by="plan", use="summary.question-review")
    health = _summary(db)["health"]
    assert (health["last_call_at"], health["calls_today"]) == (None, 0)
    _kind("g", paid_by="api", use="session.work", session="grok-1")      # a priced call, from a transcript
    health = _summary(db)["health"]
    assert (health["last_call_at"], health["calls_today"]) == (T0 + 5, 1)


def test_a_summary_leaves_nothing_behind_even_when_it_fails(db, monkeypatch):
    _call("p", at=T0 + 5)
    monkeypatch.setattr(ledger_read, "_by_use", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        _summary(db)
    assert db.execute("SELECT COUNT(*) FROM sqlite_temp_master").fetchone()[0] == 0 and not db.in_transaction


def test_each_kind_is_told_on_its_own_terms(db):
    _kind("p1", use="session.work", session="s1", out=300)
    _kind("p2", use="session.work", session="s1", out=100, model="claude-sonnet-5-6")   # half the price of Opus
    _kind("p3", use="bead.review", session="s2", out=50)
    _kind("p4", use="bead.review", session="s2", model="never-heard-of-it")
    _kind("a1", paid_by="api", use="summary.question-review", cost=0.25, run="r1")
    _kind("a2", paid_by="api", use="summary.question-review", run="r1")
    _kind("l1", paid_by="local", use="voice.dictation", ms=90_000, run="d1")
    out = api.merge([_answer(db, "Home", "pub-home", local=True)])
    work, review = out["plan"]["by_use"]
    assert (work["use"], work["runs"], work["calls"], work["share"]) == ("session.work", 1, 2, 0.875)
    assert (review["share"], review["unweighted"]) == (0.125, 1) and out["plan"]["estimated"] is True
    priced, = out["api"]["by_use"]
    assert (priced["cost_usd"], priced["cost_unknown"], priced["runs"], priced["calls"]) == (0.25, 1, 1, 2)
    assert out["local"]["by_use"][0]["duration_ms"] == out["local"]["duration_ms"] == 90_000
    assert "cost_usd" not in out["plan"] and "cost_usd" not in work and "share" not in out["api"]


def test_shares_are_worked_out_after_the_machines_are_added(db):
    _kind("p1", use="session.work", session="s1", out=100)
    home = _answer(db, "Home", "pub-home", local=True)
    db.execute("DELETE FROM token_usage")
    _kind("p2", use="bead.review", session="s2", out=300)
    older = {"label": "Old", "machine_pub": "pub-old", "local": False,
             "data": {k: v for k, v in _summary(db).items() if k not in ("plan", "api", "local")}}
    out = api.merge([home, _answer(db, "SJC", "pub-sjc"), older])       # one still runs older code
    assert [(r["use"], r["share"]) for r in out["plan"]["by_use"]] == [("bead.review", 0.75), ("session.work", 0.25)]


def test_a_model_id_finds_its_price_however_it_is_written():
    from tools.dashboard.model_prices import model_key, weight
    for name in ("claude-opus-5-6[1m]", "anthropic/claude-opus-5.6", "claude-opus-5-6", "claude-opus-5-6-20261220"):
        assert model_key(name) == "claude-opus-5-6"
    assert weight("claude-opus-5-6", (0, 0, 0, 1_000_000)) == 20.0 and weight("x", (1, 1, 1, 1)) is None


def test_a_companys_calls_are_summed_for_the_day_of_its_reading(db):
    def call(key, at, cost, provider="openrouter"):
        dashboard_db.record_usage_events([{"event_key": key, "tmux_name": "", "at": at, "use": "summary.page",
                                           "paid_by": "api", "provider": provider, "cost_usd": cost}])
    for key, at, cost in (("before", T0 - 1, 9), ("a", T0, 0.1), ("b", T0 + 60, 0.2), ("c", T0 + 70, None), ("after", T0 + 101, 9)):
        call(key, at, cost)
    call("else", T0 + 5, 9, provider="other")
    out = ledger_read.summarize(db, since=T0, until=T0 + HOUR, bucket=HOUR, now=T0, paid_at={"openrouter": T0 + 100, "none": T0})
    assert out["recorded"] == {"openrouter": {"cost_usd": pytest.approx(0.3), "cost_unknown": 1}, "none": {"cost_usd": 0.0, "cost_unknown": 0}}
    assert "recorded" not in _summary(db)


def test_a_computer_that_joined_no_fleet_is_alone_and_has_its_page(monkeypatch):
    """As every new installation begins."""
    from tools.dashboard import fleet_machines
    from tools.dashboard.plugins.tokens import week
    monkeypatch.setattr(fleet_machines, "_context", lambda: (None, {}, {}, {}))
    [alone] = asyncio.run(api._machines())
    assert alone == {"machine_pub": "", "local": True, "label": "This machine"}
    assert week.address("auto-1", alone) == "auto-1" and week.address("auto-1", {"label": "Desk", "machine_pub": "ab"}) == "auto-1@ab"
