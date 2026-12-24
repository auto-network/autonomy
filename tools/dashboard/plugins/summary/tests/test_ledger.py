"""The librarian's own model calls reach the token ledger (auto-d531a)."""
from __future__ import annotations

import pytest

from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugins.summary import activity, librarian
from tools.summaryview.contract import RenderResult, Usage


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    from agents import dispatch_db
    dashboard_db.init_db(tmp_path / "dashboard.db")
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "dispatch.db")
    dispatch_db.init_db()
    monkeypatch.setattr("tools.data_paths.resolve_store", lambda name: tmp_path / name)
    monkeypatch.setattr(activity, "_machine", lambda: "SJC")

    def rows():
        return [dict(r) for r in dashboard_db.get_conn().execute("SELECT * FROM token_usage ORDER BY at, event_key")]
    yield rows
    dashboard_db.reset_conn()


class Priced:
    id = "fake"

    def __init__(self, output, cost=0.002):
        self.output, self.cost, self.n = output, cost, 0

    def render(self, req):
        self.n += 1
        return RenderResult(output=self.output, renderer=self.id, model="anthropic/claude-haiku-5.5", provider="openrouter",
                            latency_ms=5, usage=Usage(100, 20, 40), cost_usd=self.cost, call_id=f"{id(self)}-{self.n}")


def _pages(renderer):
    svc = librarian.SummaryService(librarian.MemoryStore({"min_interval_s": 0, "enabled": True}),
                                   renderers=(renderer, renderer))
    svc._write_revision("autonomy", "s1", "# One\n\n## Now\n- x", 1)
    return svc.render_once("autonomy", "s1")


def test_a_reviews_calls_are_in_the_ledger_under_its_run(ledger):
    call = {"call_id": "gen-9", "at": 5.0, "duration_ms": 9, "model": "m", "provider": "openrouter", "paid_by": "api",
            "account": "key", "input_tokens": 7, "cache_creation_tokens": 0, "cache_read_tokens": 3, "output_tokens": 2,
            "cost_usd": 0.0006}
    ask = {"ask": "Ship it?", "session_ref": "s1@SJC"}
    run_id = activity.record_review(org="autonomy", row=ask, verdict="ok", notes=[], by="librarian", calls=[call])
    row, = ledger()
    assert (row["use"], row["run_id"], row["org"], row["cost_usd"]) == (activity.USE, run_id, "autonomy", 0.0006)
    activity.record_review(org="autonomy", row=ask, verdict="ok", notes=[], by="fixed checks")   # no model call
    assert len(ledger()) == 1


def test_a_review_on_the_plan_is_a_plan_call(ledger):
    call = {"call_id": "s-1", "provider": "anthropic", "paid_by": "plan", "account": "acct", "output_tokens": 3,
            "cost_usd": None}
    activity.record_review(org="autonomy", row={"ask": "x"}, verdict="ok", notes=[], by="librarian", calls=[call])
    row, = ledger()
    assert (row["paid_by"], row["account"], row["cost_usd"]) == ("plan", "acct", None)


def test_a_page_whose_reply_is_unusable_was_billed_all_the_same(ledger):
    generation, = _pages(Priced("not a page at all"))
    assert generation["outcome"] == "rejected"
    row, = ledger()
    assert (row["use"], row["paid_by"], row["cost_usd"]) == ("summary.page", "api", 0.002)
    assert (row["input_tokens"], row["cache_read_tokens"], row["output_tokens"]) == (60, 40, 20)


def test_a_page_without_a_reported_cost_never_reads_as_free(ledger):
    generation, = _pages(Priced("nothing", cost=None))
    assert "cost_usd" not in generation and ledger()[0]["cost_usd"] is None


def test_a_renderer_that_calls_no_model_records_nothing(ledger):
    assert _pages(librarian.EchoRenderer())
    assert ledger() == []


def test_a_ledger_that_cannot_be_written_does_not_stop_a_page(ledger, monkeypatch):
    monkeypatch.setattr(dashboard_db, "record_usage_events", lambda events: 1 / 0)
    assert _pages(Priced("nothing"))[0]["outcome"] == "rejected"


def _service(renderer, store=None):
    from tools.dashboard.plugins.summary import asks
    from tools.dashboard.plugins.summary.runtime import MemoryAskStore
    return asks.AskService(store or MemoryAskStore(), notify=lambda *a: True, deliver=lambda *a: True,
                           reviewer=lambda org: renderer, on_review=activity.record_review, on_call=activity.record_call)


ASK = {"ask_id": "a", "section": "Lending", "ask": "Should late tools block checkouts?", "why": "Two members have late tools.",
       "options": [{"id": "y", "label": "Block", "then": {"title": "Blocking"}},
                   {"id": "n", "label": "Allow", "then": {"title": "Allowing"}}], "default": "y"}


def test_a_review_whose_card_cannot_be_written_is_still_recorded(ledger):
    svc = _service(Priced('{"verdict": "ok", "notes": []}'))
    svc.submit("autonomy", "s1", "s1@SJC", "", ASK, subject="s1")
    svc.store.write = lambda *a: 1 / 0
    for _ in range(3):
        svc.tick("autonomy")                    # it holds up no other card (messages.going_on)
    assert [r["use"] for r in ledger()] == [activity.USE] * 3


def test_a_finished_review_adds_its_run_to_the_call_and_counts_it_once(ledger):
    renderer = Priced('{"verdict": "ok", "notes": []}')
    svc = _service(renderer)
    svc.submit("autonomy", "s1", "s1@SJC", "", ASK, subject="s1")
    svc.tick("autonomy")
    row, = ledger()
    assert renderer.n == 1 and row["run_id"].startswith("ask-review-") and row["org"] == "autonomy"


def test_a_reply_without_an_id_is_counted_once_too(ledger):
    renderer = Priced('{"verdict": "ok", "notes": []}')
    real = renderer.render
    renderer.render = lambda req: (lambda res: (setattr(res, "call_id", ""), res)[1])(real(req))
    svc = _service(renderer)
    svc.submit("autonomy", "s1", "s1@SJC", "", ASK, subject="s1")
    svc.tick("autonomy")
    assert len(ledger()) == 1


def test_a_cleaned_version_of_the_wrong_shape_is_ignored():
    from tools.dashboard.plugins.summary import asks
    assert asks.apply_cleaned(ASK, {"options": 5}) == ASK


def test_the_plans_half_of_a_comparison_is_recorded_when_the_other_half_fails(ledger):
    import threading
    from tools.dashboard.plugins.summary import plan_review
    done = threading.Event()

    class Down:
        id = "down"

        def render(self, req):
            raise RuntimeError("down")

    def on_plan(res, **kw):
        activity.record_plan_call(res, **kw)
        done.set()
    with pytest.raises(RuntimeError):
        plan_review.SideBySide(Down(), Priced("x"), lambda *a: None, on_plan=on_plan).render(None)
    assert done.wait(5)
    row, = ledger()
    assert row["use"] == activity.COMPARE_USE


def test_a_review_refused_at_the_limit_is_a_stopped_run(ledger):
    from tools.summaryview.contract import SpendLimitReached

    class Capped:
        id, n = "capped", 0

        def render(self, req):
            self.n += 1
            raise SpendLimitReached("OpenRouter's spending limit of $5 is reached")
    renderer, seen = Capped(), []
    svc = _service(renderer)
    svc.on_review = lambda **kw: seen.append((kw["outcome"], kw["notes"], kw["state"]))
    svc.submit("autonomy", "s1", "s1@SJC", "", ASK, subject="s1")
    svc.tick("autonomy")
    svc.tick("autonomy")
    assert seen == [("stopped", ["OpenRouter's spending limit of $5 is reached; shown on the fixed checks"], "shown")]
    assert renderer.n == 1 and ledger() == []
