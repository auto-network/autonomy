"""Reviews on the Claude plan: the same verdicts by another road, never at the
price of a lost question, and never a secret where it can be read."""
import json
import subprocess
import sys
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


def said(reply=None):
    return json.dumps({"is_error": False, "result": json.dumps(OK), "session_id": "c1", "duration_ms": 4300,
                       "usage": {"input_tokens": 2, "cache_creation_input_tokens": 1289, "cache_read_input_tokens": 10, "output_tokens": 831},
                       **(reply or {})})


def renderer(reply=None, stdout=None, raises=None, has=("docker",), seen=None, **more):
    def run(cmd, **kw):
        if seen is not None:
            seen.append((cmd, kw))
        if raises and cmd[1] != "rm":
            raise raises
        each = {"code": 0, "out": said(reply), **more}
        return SimpleNamespace(stdout=json.dumps([each] * len(json.loads(kw["input"])["texts"])) if stdout is None and "input" in kw else stdout,
                               stderr=f"it broke {TOKEN}", returncode=1)
    return plan_review.PlanRenderer(sign_in=lambda: ("acct-1", TOKEN), run=run, which=lambda n: n if n in has else None)


def openrouter(verdict="ok", fail=False):
    def render(req):
        if fail:
            raise OSError("402")
        return RenderResult(output=json.dumps({**OK, "verdict": verdict}), renderer="or", model="haiku", provider="openrouter",
                            latency_ms=4900, cost_usd=0.0005)
    return SimpleNamespace(render=render)


def test_the_sign_in_is_on_no_command_line_and_in_no_setting_of_the_container():
    seen = []
    res = renderer(seen=seen).render(REQ)
    [(cmd, kw)] = seen
    assert cmd[:2] == ["docker", "run"] and cmd[cmd.index("--entrypoint") + 2] == "autonomy-session"
    assert TOKEN not in " ".join(cmd) and "env" not in kw and json.loads(kw["input"])["token"] == TOKEN
    assert {"--rm", "--read-only", "--pull=never", "-i"} <= set(cmd) and not {"-v", "--volume", "--mount", "-d", "--privileged"} & set(cmd)
    assert not [x for x in cmd if "docker.sock" in x] and cmd[cmd.index("--log-driver") + 1] == "none" and cmd[cmd.index("--cap-drop") + 1] == "ALL"
    call = asks.call_record(res, started=1.0)
    assert (call["paid_by"], call["account"], call["cost_usd"], call["duration_ms"]) == ("plan", "acct-1", None, 4300)
    assert (call["input_tokens"], call["cache_creation_tokens"], call["cache_read_tokens"], call["output_tokens"]) == (2, 1289, 10, 831)


FAKE = """#!{python}
import json, os, sys, time
text = sys.stdin.read()
if text == "slow":
    time.sleep(30)
if text == "broken":
    sys.exit("no")
print(json.dumps({{"result": json.dumps({{"text": text, "args": sys.argv[1:], "home": os.environ["HOME"], "cwd": os.getcwd(), "env": sorted(os.environ),
                                         "token": os.environ["CLAUDE_CODE_OAUTH_TOKEN"], "there": os.listdir(".")}}), "session_id": text}}))
"""


def test_each_text_is_one_plain_reply_in_an_empty_home(tmp_path, monkeypatch):
    """The program itself, beside a stand-in for claude."""
    fake = tmp_path / "claude"
    fake.write_text(FAKE.format(python=sys.executable))
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setenv("SECRET_OF_THE_DASHBOARD", "x")
    texts = [f"text {n}" for n in range(6)]
    plan = plan_review.PlanRenderer(sign_in=lambda: ("acct-1", TOKEN), model="m-1", timeout=3)
    got = plan.render_all("the rules", [*texts, "slow", "broken"])
    assert [g.call_id for g in got[:6]] == texts and "within 3 seconds" in str(got[6]) and "no readable reply" in str(got[7])
    one = json.loads(got[0].output)
    assert one["token"] == TOKEN and one["home"] == one["cwd"] and one["there"] == [] and "SECRET_OF_THE_DASHBOARD" not in one["env"]
    args = one["args"]
    assert args[args.index("--tools") + 1] == "" and args[args.index("--model") + 1] == "m-1" and args[args.index("--system-prompt") + 1] == "the rules"
    assert "--no-session-persistence" in args and TOKEN not in args


def test_a_container_that_takes_too_long_is_removed():
    seen = []
    with pytest.raises(plan_review.PlanUnavailable, match="no reply within"):
        renderer(raises=subprocess.TimeoutExpired("docker", 55), seen=seen).render(REQ)
    assert seen[1][0] == ["docker", "rm", "-f", seen[0][0][seen[0][0].index("--name") + 1]]


@pytest.mark.parametrize("kw", [{"has": ()}, {"late": True}, {"out": "[]"}, {"reply": {"is_error": True, "result": f"Not logged in {TOKEN}"}}, {"stdout": "Segfault"},
                                {"stdout": "[]"}, {"raises": subprocess.TimeoutExpired("claude", 25)}])
def test_when_the_plan_cannot_it_says_so_and_no_secret(kw, caplog):
    with pytest.raises(plan_review.PlanUnavailable) as e:
        renderer(**kw).render(REQ)
    assert TOKEN not in str(e.value)
    assert TOKEN not in caplog.text


def test_a_question_still_shows_when_the_plan_fails():
    e = Env(review=renderer(has=()))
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
    plan_review.SideBySide(openrouter(), renderer(has=()), lambda *a: (got.append(a), done.set())).render(REQ)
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
