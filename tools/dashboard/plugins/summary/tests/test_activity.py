"""Every question review appears on Activity as a librarian run, with the
session's own words when the librarian reworded them; the card never says so."""
import json
import sqlite3
import time

from tools.dashboard.plugins.summary import activity, asks
from tools.dashboard.plugins.summary.tests.test_asks import BAD, GOOD, Env


def test_a_review_becomes_a_librarian_row_with_results(tmp_path, monkeypatch):
    from agents import dispatch_db
    db = tmp_path / "dispatch.db"
    monkeypatch.setattr(dispatch_db, "DB_PATH", db)
    dispatch_db.init_db(db)
    monkeypatch.setenv("DASHBOARD_AGENT_RUNS_DIR", str(tmp_path / "runs"))
    row = {"ask": "Should overdue tools block new checkouts?", "session_ref": "s1@alpha", "returns": 1}
    call = {"call_id": "gen-9", "at": 0, "duration_ms": 2100, "model": "anthropic/claude-haiku-5.5",
            "provider": "openrouter", "paid_by": "api", "account": "", "input_tokens": 300,
            "cache_creation_tokens": 0, "cache_read_tokens": 0, "output_tokens": 40, "cost_usd": 0.0007}
    run_id = activity.record_review(row=row, verdict="return", notes=["Say what it unblocks."], by="librarian",
                                    calls=[call], state="returned", org="autonomy", key="s1@tag:q1")
    conn = sqlite3.connect(db)
    kind, lib, status, out = conn.execute(
        "SELECT kind, librarian_type, status, output_dir FROM dispatch_runs WHERE id=?", (run_id,)).fetchone()
    assert (kind, lib, status) == ("librarian", "ask_review", "DONE")
    res = json.loads((tmp_path / "runs" / run_id / "results.json").read_text())
    assert res["extracted"][0]["type"] == "pitfall" and "sent back" in res["extracted"][0]["description"]
    assert res["extracted"][0]["reason"] == "Say what it unblocks."
    assert res["calls"][0]["model"] == "anthropic/claude-haiku-5.5" and res["calls"][0]["cost_usd"] == 0.0007
    assert "openrouter" in res["notes"] and "$0.0007" in res["notes"] and "340 tokens" in res["notes"]
    assert "sent back" in res["notes"] and "Say what it unblocks." in res["notes"] and "s1@alpha" in res["notes"]
    assert out == str(tmp_path / "runs" / run_id)


def test_every_review_decision_is_recorded():
    seen = []
    e = Env()
    e.now = time.time()                             # nothing is overdue
    e.svc.on_review = lambda **kw: seen.append((kw["by"], kw["verdict"], kw["state"]))
    e.submit(BAD)                                   # fixed checks return it
    e.submit(GOOD)
    e.svc.tick("autonomy")                          # no reviewer: shown on the fixed checks
    assert seen == [("fixed checks", "return", "returned"), ("fixed checks", "ok", "shown")]


def test_librarian_return_and_rewrite_are_recorded_with_cost():
    seen = []

    class Reviewer:
        def __init__(self):
            self.n = 0

        def render(self, req):
            from tools.summaryview.contract import RenderResult
            self.n += 1
            out = {"verdict": "return", "notes": ["plainer, please"],
                   "cleaned": {"ask": "Block checkouts while tools are overdue?", "why": "x",
                               "options": [{"id": "coord", "label": "Block"}, {"id": "author", "label": "Allow"}]}}
            return RenderResult(output=json.dumps(out), renderer="r", model="m", latency_ms=5, cost_usd=0.001)
    rv = Reviewer()
    e = Env(review=rv)
    e.now = time.time()
    e.svc.on_review = lambda **kw: seen.append((kw["verdict"], kw["state"], kw.get("edited", False),
                                                (kw.get("calls") or [{}])[0].get("cost_usd")))
    for _ in range(3):
        e.submit(GOOD)
        e.svc.tick("autonomy")
    assert seen == [("return", "returned", False, 0.001), ("return", "returned", False, 0.001),
                    ("return", "shown", True, 0.001)]
    row = e.store.get("autonomy", "s1@tag:q1")
    shown = asks.page_ask(row, "s1@tag:q1")
    assert shown["ask"] == "Block checkouts while tools are overdue?"
    assert "Reworded" not in json.dumps(shown) and GOOD["ask"] not in json.dumps(shown)   # the card never says so


def test_past_the_daily_limit_asks_are_judged_on_fixed_checks_and_say_so():
    seen = []

    class Reviewer:
        def render(self, req):
            raise AssertionError("the model must not be called past the limit")
    e = Env(review=Reviewer())
    e.now = time.time()
    e.svc.reserve = activity.ReviewBudget(100, stored=lambda org: 100).reserve
    e.svc.on_review = lambda **kw: seen.append(kw)
    e.submit(GOOD)
    e.svc.tick("autonomy")
    assert e.store.get("autonomy", "s1@tag:q1")["state"] == "shown"
    assert seen[-1]["limited"] is True and seen[-1]["org"] == "autonomy"
    assert "daily review limit reached (100/100)" in seen[-1]["notes"][0]


def test_the_limit_fails_closed_when_recording_or_reading_fails():
    """Study coordinator's probe: 3 reviews recorded, then recording broke and
    5 more ran while the count stayed at 3. Counted before the call now."""
    b = activity.ReviewBudget(5, stored=lambda org: 3)
    assert [b.reserve("autonomy")[0] for _ in range(4)] == [True, True, False, False]   # 3 stored + 2 here
    b2 = activity.ReviewBudget(5, stored=lambda org: 0)                                  # recording fails: stays 0
    assert [b2.reserve("autonomy")[0] for _ in range(6)] == [True] * 5 + [False]

    def unreadable(org):
        raise activity.CountUnreadable("database is locked")
    ok, why = activity.ReviewBudget(5, stored=unreadable).reserve("autonomy")
    assert not ok and "could not be read" in why
    assert activity.ReviewBudget(5, stored=lambda org: 0).reserve("other")[0] is True    # per organization


def test_reviews_today_counts_only_model_reviews_of_the_org(tmp_path, monkeypatch):
    from agents import dispatch_db
    db = tmp_path / "dispatch.db"
    monkeypatch.setattr(dispatch_db, "DB_PATH", db)
    dispatch_db.init_db(db)
    monkeypatch.setenv("DASHBOARD_AGENT_RUNS_DIR", str(tmp_path / "runs"))
    row = {"ask": "q?", "session_ref": "s1@alpha"}
    call = {"call_id": "gen-1", "model": "m", "provider": "openrouter", "input_tokens": 10,
            "cache_read_tokens": 0, "output_tokens": 5, "cost_usd": 0.001}
    activity.record_review(org="autonomy", row=row, verdict="ok", notes=[], by="librarian", calls=[call],
                           state="shown", key="s1@tag:q")
    activity.record_review(org="autonomy", row=row, verdict="ok", notes=[], by="fixed checks", state="shown")
    activity.record_review(org="other", row=row, verdict="ok", notes=[], by="librarian", calls=[call],
                           state="shown")
    assert activity.reviews_today("autonomy") == 1
    activity.record_review(org="autonomy", row=row, verdict="ok", notes=[], by="fixed checks", state="shown",
                           limited=True)
    activity.record_review(org="autonomy", row=row, verdict="ok", notes=[], by="fixed checks", state="shown",
                           limited=True)
    runs = activity._today_runs()
    assert sum(1 for r in runs if r.get("outcome") == "stopped" and r["org"] == "autonomy") == 1   # once a day
    r = next(r for r in runs if r.get("calls") and r["org"] == "autonomy")
    assert r["use"] == "summary.question-review" and r["trigger"] == {"kind": "ask", "ref": "s1@tag:q"}
    assert r["calls"][0]["call_id"] == "gen-1" and r["for_session"] == "s1@alpha"
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "nope" / "x" / "dispatch.db")
    import pytest
    with pytest.raises(activity.CountUnreadable):
        activity.reviews_today("autonomy")


def test_reviews_from_other_machines_are_merged_and_labelled(monkeypatch):
    """Activity on Home must show the reviews SJC made: the fleet route asks
    each other machine for its local review runs and tags them."""
    import asyncio
    from types import SimpleNamespace

    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, fleet_machines, remote_api
    from tools.dashboard.plugins.summary.entrypoints import api

    monkeypatch.setattr(api, "MOCK", False)
    op = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid")
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: op)
    monkeypatch.setattr(fleet_machines, "_context", lambda: (SimpleNamespace(machine_pub="home"),
                                                             {"home": {}, "sjc": {}, "gone": {}}, {}, None))
    monkeypatch.setattr(fleet_machines, "_label", lambda pub, roster, names: pub.upper())
    entry = {"run_id": "ask-review-1", "kind": "librarian", "librarian_type": "ask_review",
             "reason": "\u201cQ?\u201d \u2014 shown", "completed_at": "2026-12-22 21:00:00",
             "librarian_review": {"notes": "Q? shown"}}

    async def call_json(target, method, path, query="", timeout=0):
        assert path == "/api/summary/reviews/local" and "range=1d" in query
        if target[1] == "gone":
            return None, None, {"refusal": "unreachable"}
        return 200, {"entries": [dict(entry, librarian_review=dict(entry["librarian_review"]))]}, {}
    monkeypatch.setattr(remote_api, "call_json", call_json)
    c = TestClient(Starlette(routes=api.routes))
    body = c.get("/api/summary/reviews?range=1d").json()
    assert sorted(e["run_id"] for e in body["entries"]) == ["ask-review-1@SJC", "unreachable@GONE"]
    gone = next(e for e in body["entries"] if e["run_id"] == "unreachable@GONE")
    assert gone["reason"].startswith("GONE isn't answering") and gone["status"] == "FAILED"
    body["entries"] = [e for e in body["entries"] if e["run_id"] != "unreachable@GONE"]
    assert body["entries"][0]["reason"].endswith("(on SJC)")
    assert body["entries"][0]["librarian_review"]["notes"].startswith("On SJC.")
    assert {m["label"]: m["reachable"] for m in body["machines"]} == {"GONE": False, "SJC": True}
    session = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="s1", org="autonomy")
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: session)
    assert c.get("/api/summary/reviews").status_code == 403
    assert c.get("/api/summary/reviews/local").status_code == 403


def _reviewer(**verdict):
    from tools.summaryview.contract import RenderResult

    class R:
        def render(self, req):
            out = {"verdict": "ok", "notes": [], "cleaned": {}, **verdict}
            return RenderResult(output=json.dumps(out), renderer="r", model="m", latency_ms=3, cost_usd=0.0002)
    return R()


def test_worth_test_keeps_a_reversible_default_from_the_operator_once():
    e = Env(review=_reviewer(needs_operator=False, risk="none", notes=["it can be undone"]))
    e.now = time.time()
    seen = []
    e.svc.on_review = lambda **kw: seen.append(kw["verdict"])
    e.submit(GOOD)
    e.svc.tick("autonomy")
    row = e.store.get("autonomy", "s1@tag:q1")
    assert row["state"] == "decided" and row["decided"]["option"] == "coord" and row["worth_returned"]
    assert "Go with your default" in e.notes[-1] and seen == ["decided"]
    e.submit(GOOD)                                  # the session resends: it goes through
    e.svc.tick("autonomy")
    assert e.store.get("autonomy", "s1@tag:q1")["state"] == "shown"


def test_high_stakes_questions_always_reach_the_operator():
    for risk in ("security", "money", "public", "irreversible"):
        e = Env(review=_reviewer(needs_operator=False, risk=risk))
        e.now = time.time()
        e.submit(GOOD)
        e.svc.tick("autonomy")
        assert e.store.get("autonomy", "s1@tag:q1")["state"] == "shown", risk


def test_the_review_primer_allows_product_names_and_catches_bare_this():
    assert "Autonomy, and the names of organizations are fine" in asks.REVIEW_PRIMER
    assert 'never "this" or "it" without saying what' in asks.REVIEW_PRIMER



def test_local_reviews_route_is_open_to_the_fleet_and_closed_to_org_members():
    """Review finding: the remote API is opt-in per route; without the marker
    Home's request to SJC is refused and Activity silently shows Home alone.
    Ask the remote registry itself."""
    import asyncio

    from tools.dashboard import remote_api
    from tools.dashboard.plugins.summary.entrypoints import api

    rule = remote_api.rule_of(api.get_reviews_local)
    assert rule is not None and rule.kinds == (remote_api.FLEET,)
    fleet = remote_api.RemoteCaller(kind=remote_api.FLEET, machine_pub="sjc")
    assert asyncio.run(remote_api.enforce(rule, None, fleet)) is None
    member = remote_api.RemoteCaller(kind=remote_api.ORG, machine_pub="other", persona="p", org="autonomy")
    refused = asyncio.run(remote_api.enforce(rule, None, member))
    assert refused is not None and refused.status_code == 403


def test_the_sessions_own_words_are_kept_on_activity(tmp_path, monkeypatch):
    from agents import dispatch_db
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "d.db")
    dispatch_db.init_db(tmp_path / "d.db")
    monkeypatch.setenv("DASHBOARD_AGENT_RUNS_DIR", str(tmp_path / "runs"))
    row = {"ask": "Block checkouts while tools are overdue?", "session_ref": "s1@alpha",
           "submitted": {"ask": GOOD["ask"], "why": GOOD["why"], "options": GOOD["options"]}}
    activity.record_review(org="autonomy", row=row, verdict="return", notes=["plainer"], by="librarian", state="shown",
                           edited=True, key="k", calls=[])
    r = activity._today_runs()[0]["reason"]
    assert GOOD["ask"] in r and GOOD["why"] in r and "Block them / Allow them" in r


def test_the_worth_test_never_takes_back_a_shown_card_or_a_design():
    """spend-screen, 2026-12-22: shown, resent shorter on request, and gone."""
    e = Env()                                       # shown while there was no librarian
    e.now = time.time()
    e.submit(GOOD)
    e.svc.tick("autonomy")
    e.svc.reviewer = lambda: _reviewer(needs_operator=False, risk="none")
    e.submit({**GOOD, "why": "Shorter now."})
    e.svc.tick("autonomy")
    row = e.store.get("autonomy", "s1@tag:q1")
    assert row["state"] == "shown" and row["why"] == "Shorter now."
    design = "4ef54226-e2ee-4ba0-899d-a183d231babe"
    for n, more in enumerate(({"design": design}, {"link": {"label": "See it", "href": f"/design/{design}?machine=SJC"}})):
        e.submit({**GOOD, "id": f"d{n}", **more})
        e.svc.tick("autonomy")
        assert e.store.get("autonomy", f"s1@tag:d{n}")["state"] == "shown", more
    e.submit({**GOOD, "id": "plain"})
    e.svc.tick("autonomy")
    assert e.store.get("autonomy", "s1@tag:plain")["state"] == "decided"        # the test itself still works
