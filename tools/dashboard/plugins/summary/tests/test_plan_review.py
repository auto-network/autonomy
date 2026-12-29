"""Reviews on the Claude plan: the same verdicts by another road, never at the
price of a lost question, and never a secret where it can be read."""
import json
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from tools.dashboard.plugins.summary import activity, asks, plan_review, runtime
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, Env
from tools.summaryview.contract import RenderResult

TOKEN = "sk-ant-oat-secret"
OK = {"verdict": "ok", "notes": [], "needs_operator": True}
REQ = SimpleNamespace(primer="the rules", new_markdown=json.dumps({"ask": "Ship it?"}))


def renderer(reply=None, stdout=None, raises=None, which="/usr/bin/claude", seen=None):
    def run(cmd, **kw):
        if seen is not None:
            seen.append((cmd, kw))
        if raises:
            raise raises
        out = {"is_error": False, "result": json.dumps(OK), "session_id": "c1",
               "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1289, "cache_read_input_tokens": 10, "output_tokens": 831},
               **(reply or {})}
        return SimpleNamespace(stdout=json.dumps(out) if stdout is None else stdout, returncode=0)
    return plan_review.PlanRenderer(sign_in=lambda: ("acct-1", TOKEN), run=run, which=lambda n: which)


def openrouter(verdict="ok", fail=False):
    def render(req):
        if fail:
            raise OSError("402")
        return RenderResult(output=json.dumps({**OK, "verdict": verdict}), renderer="or", model="haiku", provider="openrouter",
                            latency_ms=4900, cost_usd=0.0005)
    return SimpleNamespace(render=render)


def test_one_call_without_tools_settings_or_a_secret_in_its_arguments():
    seen = []
    res = renderer(seen=seen).render(REQ)
    cmd, kw = seen[0]
    assert TOKEN not in " ".join(cmd) and kw["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == TOKEN
    assert set(kw["env"]) == {"PATH", "HOME", "CLAUDE_CODE_OAUTH_TOKEN"} and kw["env"]["HOME"] == kw["cwd"]
    assert cmd[cmd.index("--tools") + 1] == "" and "--no-session-persistence" in cmd and kw["input"] == REQ.new_markdown
    call = asks.call_record(res, started=1.0)
    assert (call["paid_by"], call["account"], call["cost_usd"]) == ("plan", "acct-1", None)
    assert (call["input_tokens"], call["cache_creation_tokens"], call["cache_read_tokens"], call["output_tokens"]) == (2, 1289, 10, 831)


@pytest.mark.parametrize("kw", [{"which": None}, {"reply": {"is_error": True, "result": f"Not logged in {TOKEN}"}}, {"stdout": "Segfault"},
                                {"stdout": "[]"}, {"raises": subprocess.TimeoutExpired("claude", 25)}])
def test_when_the_plan_cannot_it_says_so_and_no_secret(kw, caplog):
    with pytest.raises(plan_review.PlanUnavailable) as e:
        renderer(**kw).render(REQ)
    assert TOKEN not in str(e.value)
    assert TOKEN not in caplog.text


def test_a_question_still_shows_when_the_plan_fails():
    e = Env(review=renderer(which=None))
    e.now = time.time()
    e.submit(GOOD)
    e.svc.tick("autonomy")
    row = e.store.get("autonomy", "s1@tag:q1")
    assert row["state"] == "shown" and row["review"]["by"] == "fixed checks"


def test_side_by_side_openrouter_decides_and_does_not_wait():
    got, done, slow = [], threading.Event(), threading.Event()

    class Plan:
        def render(self, req):
            slow.wait(5)
            return RenderResult(output=json.dumps({**OK, "verdict": "return"}), renderer="p", latency_ms=4300)
    both = plan_review.SideBySide(openrouter(), Plan(), lambda *a: (got.append(a), done.set()))
    assert both.render(REQ).provider == "openrouter" and not got
    slow.set()
    assert done.wait(5)
    _req, decided, plan, problem = got[0]
    assert (plan_review.verdict_of(decided), plan_review.verdict_of(plan), problem) == ("ok", "sent back", "")


def test_side_by_side_a_failure_of_either_changes_nothing_else():
    got, done = [], threading.Event()
    plan_review.SideBySide(openrouter(), renderer(which=None), lambda *a: (got.append(a), done.set())).render(REQ)
    assert done.wait(5) and got[0][2] is None and "not installed" in got[0][3]
    with pytest.raises(OSError):
        plan_review.SideBySide(openrouter(fail=True), renderer(), lambda *a: got.append("no")).render(REQ)
    time.sleep(0.1)
    assert len(got) == 1


def test_a_comparison_is_on_activity_and_does_not_use_up_the_days_reviews(tmp_path, monkeypatch):
    from agents import dispatch_db
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "d.db")
    dispatch_db.init_db(tmp_path / "d.db")
    monkeypatch.setenv("DASHBOARD_AGENT_RUNS_DIR", str(tmp_path / "runs"))
    activity.record_comparison(REQ, openrouter("return").render(REQ), renderer().render(REQ), "")
    activity.record_comparison(REQ, openrouter().render(REQ), None, "claude is not installed")
    runs = {r["outcome"]: r for r in activity._today_runs()}
    assert runs["ok"]["compared"]["same"] is False and "OpenRouter sent back in 4.9 s; the Claude plan ok" in runs["ok"]["reason"]
    assert "gave no verdict (claude is not installed)" in runs["failed"]["reason"]
    assert runs["ok"]["calls"][0]["paid_by"] == "plan" and activity.reviews_today("") == 0


@pytest.mark.parametrize("on,kind", [(None, "openrouter"), ("openrouter", "openrouter"), ("compare", "SideBySide"), ("plan", "PlanRenderer")])
def test_the_setting_chooses(monkeypatch, on, kind):
    cfg = {"delta_model": "m", "delta_endpoint": "e", "review_on": on}
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime.librarian, "service", lambda: SimpleNamespace(store=SimpleNamespace(config=lambda strict: cfg)))
    monkeypatch.setattr(runtime.librarian, "build_renderer", lambda *a: "openrouter")
    got = runtime.reviewer("alpha")
    assert (got if isinstance(got, str) else type(got).__name__) == kind


def test_the_account_is_the_dashboards_own_choice(monkeypatch):
    from agents import session_launcher
    monkeypatch.setattr(session_launcher, "choose", lambda harness: (SimpleNamespace(id="acct-7"), {}))
    monkeypatch.setattr(session_launcher, "open_launch_signins", lambda h, a: {plan_review.TOKEN_FILE: b" tok \n"})
    assert plan_review.sign_in() == ("acct-7", "tok")
    monkeypatch.setattr(session_launcher, "open_launch_signins", lambda h, a: "could not be opened")
    with pytest.raises(plan_review.PlanUnavailable, match="acct-7"):
        plan_review.sign_in()
    monkeypatch.setattr(session_launcher, "choose", lambda harness: (None, None))
    with pytest.raises(plan_review.PlanUnavailable, match="no Claude account"):
        plan_review.sign_in()


def test_the_plan_reads_for_an_organization_with_a_key_and_never_uses_it(monkeypatch):
    from tools.dashboard.plugins.summary import librarian
    cfg = {"delta_model": "m", "delta_endpoint": "https://openrouter.ai/api/v1", "review_on": "plan", "credential": "alpha:openrouter.api-key"}
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(librarian, "service", lambda: SimpleNamespace(store=SimpleNamespace(config=lambda strict=False: cfg)))
    monkeypatch.setattr("agents.session_launcher._resolve_credential", {"alpha:openrouter.api-key": "sk-alpha"}.get)
    got = runtime.reviewer("alpha")
    assert type(got) is plan_review.PlanRenderer and "sk-alpha" not in repr(vars(got))
    assert runtime.reviewer("beta") is None


@pytest.mark.parametrize("on", ["openrouter", "compare"])
def test_each_organization_pays_with_its_own_key_or_nothing_is_sent(monkeypatch, on):
    from tools.dashboard.plugins.summary import librarian
    vault = {"alpha:openrouter.api-key": "sk-alpha", "openrouter.api-key": "sk-own"}
    cfg = {"delta_model": "m", "delta_endpoint": "https://openrouter.ai/api/v1", "review_on": on, "credential": "alpha:openrouter.api-key"}
    asked = []
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(librarian, "service", lambda: SimpleNamespace(store=SimpleNamespace(config=lambda strict=False: cfg)))
    monkeypatch.setattr("agents.session_launcher._resolve_credential", lambda key: asked.append(key) or vault.get(key))

    def key(org):
        r = runtime.reviewer(org)
        return getattr(r, {"openrouter": "", "compare": "decides"}[on], r)._api_key()
    assert (key("alpha"), key("personal")) == ("sk-alpha", "sk-own")
    asked.clear()
    assert runtime.reviewer("beta") is None and asked == ["beta:openrouter.api-key"]
    with monkeypatch.context() as m:                            # a locked vault that raises: like no key
        m.setattr(librarian, "_credential_fn", lambda name: lambda: 1 / 0)
        assert runtime.reviewer("alpha") is None
    cfg.update(credential="", delta_endpoint="http://localhost:8080/v1")        # one on this machine takes no key
    assert runtime.reviewer("beta") is not None and key("beta") is None


def test_the_session_pages_use_the_same_key(monkeypatch):
    from tools.dashboard.plugins.summary import librarian
    monkeypatch.setattr("agents.session_launcher._resolve_credential", lambda key: f"value of {key}")
    svc = librarian.SummaryService(librarian.MemoryStore())
    for org, name in (("beta", "beta:openrouter.api-key"), ("personal", "openrouter.api-key")):
        assert {r._api_key() for r in svc._tiers(librarian.config_defaults(), org)} == {f"value of {name}"}
