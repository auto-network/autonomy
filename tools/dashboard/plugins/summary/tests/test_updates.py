"""Progress worth reading (operator, 2026-12-22, about a card that only said
"Reading your answer"): every report says something, generic words come back
once, and the words never hold the state."""
import json
import time

import pytest

from tools.dashboard.plugins.summary import activity, asks, updates
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, Env
from tools.summaryview.contract import RenderResult

KEY = "s1@tag:q1"
WORDS = {k: v for k, v in updates.EXAMPLE["working"].items()}
DONE = dict(updates.EXAMPLE["done"])


class Reviewer:
    """Replies "ok" to the question's review, then *verdict* to updates."""

    def __init__(self, verdict="ok", during=None, **more):
        self.reply, self.during, self.seen = {"verdict": verdict, "notes": ["say what you found"], **more}, during, []

    def render(self, req):
        out = {"verdict": "ok", "notes": []}
        if req.primer == updates.PRIMER:
            self.seen.append(json.loads(req.new_markdown))
            out = self.reply
            if self.during:
                self.during()
        return RenderResult(output=out if isinstance(out, str) else json.dumps(out), renderer="r", model="m",
                            latency_ms=3, cost_usd=0.0002)


def answered(review=None, option="coord", text=""):
    e = Env(review=review)
    e.now = time.time()
    e.records = []
    e.svc.on_review = lambda **kw: e.records.append(kw)
    e.submit(GOOD)
    e.svc.tick("autonomy")
    e.svc.answer("autonomy", KEY, option, text, "op")
    e.records.clear()
    e.notes.clear()
    return e


def work(e):
    return e.store.get("autonomy", KEY)["answer"]["work"]


def report(e, **kw):
    return e.svc.progress("autonomy", KEY, **kw)


def test_the_examples_we_send_pass_our_own_checks():
    for state, ex in updates.EXAMPLE.items():
        assert updates.checks(updates.normalize(**ex), work={"state": state}) == [], state


def test_good_words_show_after_the_review_and_the_state_moves_before_it():
    rv = Reviewer()
    e = answered(rv)
    out = report(e, step=1, **WORDS)
    assert out["words"] == {"status": "review"} and "pending" not in out["work"]
    assert work(e)["state"] == "working" and "update" not in work(e)
    e.svc.tick("autonomy")
    w = work(e)
    assert w["update"]["headline"] == WORDS["headline"] and w["update"]["detail"] == WORDS["detail"]
    assert "pending" not in w and rv.seen[0]["update"]["headline"] == WORDS["headline"]
    assert e.records[-1]["update"] == WORDS["headline"] and e.records[-1]["calls"] and not e.notes


@pytest.mark.parametrize("words,why", [
    ({}, "--headline"),
    ({"headline": "Working on it."}, "true of any work"),
    ({"headline": "I'm still working on it", "detail": WORDS["detail"]}, "true of any work"),
    ({"headline": "Turning the block on", "detail": WORDS["detail"]}, "repeats"),
    ({"headline": WORDS["headline"], "detail": "Checked."}, "thin"),
    ({"headline": "x" * 121, "detail": WORDS["detail"]}, "120 characters"),
    ({"headline": "Fixed in auto-abc12 for everyone", "detail": WORDS["detail"]}, "bead id"),
    ({**WORDS, "link": {"label": "Open", "href": "javascript:alert(1)"}}, "link"),
    ({"headline": WORDS["headline"], "detail": WORDS["detail"] + " See /graph/abc-1."}, "a path"),
])
def test_words_that_say_nothing_come_back_once_with_an_example(words, why):
    e = answered()
    out = report(e, step=2, **words)
    assert out["status"] == "ok" and out["words"]["status"] == "returned"
    assert any(why in n for n in out["words"]["notes"]) and out["words"]["example"]["headline"]
    assert [s["state"] for s in work(e)["steps"]] == ["done", "active"]          # the state moved regardless
    assert "update" not in work(e)
    again = report(e, **words)                                                    # once only
    assert again["words"]["status"] == ("shown" if words else "none")
    assert work(e).get("update", {}).get("headline", "")[:20] == words.get("headline", "")[:20]
    assert "link" not in work(e).get("update", {})
    assert [s["state"] for s in work(e)["steps"]] == ["done", "active"]


def test_done_needs_a_result_and_resent_words_keep_the_card_green():
    e = answered()
    out = report(e, done=True, headline=DONE["headline"], detail=DONE["detail"])
    assert any("--result" in n for n in out["words"]["notes"]) and work(e)["state"] == "done"
    link = {"label": "See the rule", "href": "/graph/abc"}
    report(e, link=link, **DONE)                                  # words alone, no --done
    w = work(e)
    assert w["state"] == "done" and w["done_title"] == DONE["result"] and w["update"]["link"] == link
    assert w["yours"] is False


def test_the_librarian_returns_an_update_once_with_an_example_then_it_shows():
    ex = {"headline": "[Number] members have overdue tools.", "detail": "You said ..."}
    e = answered(Reviewer("return", example=ex))
    report(e, step=1, **WORDS)
    e.svc.tick("autonomy")
    assert "sent back once" in e.notes[0] and ex["headline"] in e.notes[0] and "say what you found" in e.notes[0]
    assert work(e)["state"] == "working" and "update" not in work(e)
    e.svc.tick("autonomy")
    assert len(e.notes) == 1 and "update" not in work(e)           # waiting for the resend, not asked twice
    assert report(e, **WORDS)["words"]["status"] == "shown"
    assert work(e)["update"]["headline"] == WORDS["headline"]
    assert [r["state"] for r in e.records] == ["returned", "shown"]


def test_returned_words_nobody_resends_show_as_they_were():
    e = answered(Reviewer("return"))
    report(e, step=1, **WORDS)
    e.svc.tick("autonomy")
    e.now += updates.RETURN_GRACE_S + 5
    e.svc.tick("autonomy")
    assert work(e)["update"]["headline"] == WORDS["headline"]


@pytest.mark.parametrize("review", [None, Reviewer("not json at all {")])
def test_no_librarian_or_a_failed_one_never_hides_the_words(review):
    if review:
        review.reply = "not json at all"
    e = answered(review)
    report(e, step=1, **WORDS)
    e.svc.tick("autonomy")
    assert work(e)["update"]["headline"] == WORDS["headline"]
    assert e.records[-1]["by"] == "fixed checks" and e.records[-1]["state"] == "shown"


def test_a_report_during_the_review_is_not_overwritten():
    """The model takes seconds; what the session or the operator did meanwhile stays."""
    second = {"headline": "The block is on at the desk.", "detail": DONE["detail"]}
    e = answered()
    rv = Reviewer(during=lambda: report(e, step=2, **second) if len(rv.seen) == 1 else None)
    e.svc.reviewer = lambda org: rv
    report(e, step=1, **WORDS)
    e.svc.tick("autonomy")
    assert [s["state"] for s in work(e)["steps"]] == ["done", "active"] and "update" not in work(e)
    e.svc.tick("autonomy")
    assert work(e)["update"]["headline"] == second["headline"]

    rv2 = Reviewer(during=lambda: e.svc.revert("autonomy", KEY))
    e.svc.reviewer = lambda org: rv2
    report(e, step=2, headline="Two checkouts were stopped so far.", detail=DONE["detail"])
    e.svc.tick("autonomy")
    row = e.store.get("autonomy", KEY)
    assert row["state"] == "shown" and row["answer"] == {}


def test_a_report_during_delivery_is_not_overwritten():
    e = answered()
    e.svc.revert("autonomy", KEY)
    e.svc.deliver = lambda ref, msg, cid: bool(report(e, step=2, **WORDS))
    e.svc.answer("autonomy", KEY, "coord", "", "op")
    row = e.store.get("autonomy", KEY)
    assert row["answer"]["delivery"] == "delivered" and row["answer"]["work"]["state"] == "working"


def test_own_words_are_kept_whole_and_wait_for_a_real_plan():
    said = "Look into why the rule exists first. " * 40
    e = answered(option="own-words", text=said)
    a = asks.page_ask(e.store.get("autonomy", KEY), KEY)["answer"]
    assert a["text"] == said.strip() and said.strip() in e.sent[-1]
    assert len(a["label"]) <= 300 and a["label"].endswith("\u2026") and a["label"][:-1] in said
    assert a["work"]["title"] == updates.WAITING_TITLE and a["work"]["steps"] == [] and "plan_needed" not in a["work"]
    assert "--title" in e.sent[-1] and "own words" in e.sent[-1]
    out = report(e, **WORDS)
    assert any("--plan" in n for n in out["words"]["notes"]) and work(e)["title"] == updates.READ_TITLE
    report(e, title="Finding out why the rule exists", steps=["Read the minutes", "Ask the volunteers"], **WORDS)
    w = work(e)
    assert w["title"] == "Finding out why the rule exists" and w["plan_needed"] is False
    assert [s["state"] for s in w["steps"]] == ["active", "next"] and w["update"]["headline"] == WORDS["headline"]
    too_long = e.svc.revert("autonomy", KEY) and e.svc.answer("autonomy", KEY, "own-words", "x" * 20_001, "op")
    assert too_long["status"] == "rejected" and e.store.get("autonomy", KEY)["state"] == "shown"


def test_the_trail_keeps_the_last_few():
    e = answered()
    for i in range(updates.KEPT + 2):
        report(e, step=1, headline=f"{i + 3} members have returned their tools.", detail=WORDS["detail"])
        e.svc.tick("autonomy")
    w = work(e)
    assert len(w["updates"]) == updates.KEPT and w["updates"][-1] == w["update"]
    assert w["update"]["headline"].startswith(str(updates.KEPT + 4))


def test_a_failed_card_says_so_and_can_resume():
    e = answered()
    report(e, step=2, failed="two returns were never scanned", **updates.EXAMPLE["failed"])
    assert work(e)["state"] == "failed" and work(e)["note"] == "Stopped: two returns were never scanned"
    report(e, step=2, **WORDS)
    assert work(e)["state"] == "working" and work(e)["note"] == ""


@pytest.mark.parametrize("href,ok", [
    ("/session/x@SJC", True), ("/graph/abc?x=1#y", True), ("https://auto.network/x", True),
    ("//evil.example/x", False), ("/\\evil.example", False), ("javascript:alert(1)", False),
    ("java\nscript:alert(1)", False), ("http://x.example", False), ("https://a@b.example", False),
    ("data:text/html,x", False), ("", False), ("relative", False)])
def test_only_dashboard_paths_and_https_become_links(href, ok):
    assert updates.safe_href(href) is ok


def test_updates_leave_reviews_for_questions():
    b = activity.ReviewBudget(100, stored=lambda org: 70)
    ok, why = b.reserve("autonomy", keep=30)
    assert not ok and "kept for questions" in why
    assert b.reserve("autonomy")[0] is True


def test_an_update_review_is_one_activity_row_with_its_own_use(tmp_path, monkeypatch):
    from agents import dispatch_db
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "d.db")
    dispatch_db.init_db(tmp_path / "d.db")
    monkeypatch.setenv("DASHBOARD_AGENT_RUNS_DIR", str(tmp_path / "runs"))
    activity.record_review(org="autonomy", row={"ask": "Ship it?", "session_ref": "s1@alpha"}, verdict="return",
                           notes=["say what"], by="librarian", state="returned", update="Working on it",
                           calls=[{"model": "m", "cost_usd": 0.0, "input_tokens": 1}], key=KEY)
    run = activity._today_runs()[0]
    assert run["use"] == "summary.update-review" and activity.reviews_today("autonomy") == 1
    assert "Update on \u201cShip it?\u201d: \u201cWorking on it\u201d \u2014 sent back" in run["reason"]


def test_the_cli_sends_a_report_and_prints_what_came_back(monkeypatch, capsys):
    import argparse

    from tools.dashboard.plugins.summary.entrypoints import cli
    calls = []

    def api(method, path, body=None):
        calls.append((path, body))
        return {"work": {"state": "working", "title": "T", "steps": [{"text": "a", "state": "active"}]},
                "words": {"status": "returned", "notes": ["say what"], "example": {"headline": "H"}}}
    monkeypatch.setattr(cli, "_api", lambda: api)
    p = argparse.ArgumentParser()
    cli.register(p.add_subparsers())
    a = p.parse_args(["ask", "progress", "q1", "--title", "T", "--plan", "a", "--plan", "b", "--headline", "h",
                      "--detail", "d", "--link", "See=/graph/x?a=b"])
    a.func(a)
    path, body = calls[0]
    assert path.endswith("/ask/q1/progress") and body["steps"] == ["a", "b"] and body["detail"] == "d"
    assert body["link"] == {"label": "See", "href": "/graph/x?a=b"} and body["title"] == "T"
    out = capsys.readouterr().out
    assert "sent back (once)" in out and "say what" in out and '--headline "H"' in out


def test_result_and_title_of_the_work_are_titles():
    e = answered()
    out = report(e, done=True, **{**DONE, "result": "z" * 81})
    assert any("never more than 80" in n for n in out["words"]["notes"])
    e = answered(option="own-words", text="Look into it")
    assert asks.shown_work(e.store.get("autonomy", KEY))["title_ours"] is True
    report(e, title="Sent the invitations to all members", steps=["a"], **WORDS)          # begins like ours, and isn't
    assert asks.shown_work(e.store.get("autonomy", KEY))["title_ours"] is False
    out = report(e, title="t" * 81, steps=["a"], **WORDS)
    assert any("The title is the card" in n for n in out["words"]["notes"]) and len(work(e)["title"]) <= 80


REAL = "Coming back to the page now returns you to the exact card you left."
LIVE = "# Page\n## Done\n- Live, after one app restart: coming back to the exact card you left.\n"
TRIED = ("# Page\n## Done\n- ✅ Tried:  the session's back button returns to the card,  on a phone\n* tried: the row drags\n"
         "- **Tried:** the box grows\n- **Tried**: it shrinks\n- We tried: nothing\n")


def test_what_a_session_says_somebody_tried():
    assert updates.tried_lines(TRIED) == ["the session's back button returns to the card, on a phone", "the row drags", "the box grows", "it shrinks"]
    assert updates.tried_lines(LIVE) == [] == updates.tried_lines("")


@pytest.mark.parametrize("text", [REAL, "Back button goes to the card you opened", "You keep your place when you come back", "Swipe a card down to close it",
                                  "Your phone remembers the card you left", "The page opens where you were", "Repaired the scales", "Built to last: you can come back"])
def test_every_finished_line_is_built_unless_its_session_says_somebody_tried_it(text):
    """No word decides it. The first is the stored line of 2026-12-23, with the
    commit and the session it really cited; that session said "live"."""
    from tools.dashboard.plugins.summary import overview, projects
    seen = lambda kind, ref, **kw: (kind, "/" + ref)  # noqa: E731
    quote, where = "the session's back button returns to the card, on a phone", {"text": "The desk is open.", "refs": [{"kind": "ask", "ref": "k"}]}

    def shown(markdown, session="auto-1222-192551@SJC", text=text, **more):
        refs = [{"kind": "commit", "ref": "f19d81fed639"}, {"kind": "session", "ref": session}]
        kw = dict(org="o", asks=set(), sessions=set(), resolve=seen, tried={"auto-1222-192551": updates.tried_lines(markdown)})
        a, _ = projects.check_status({"where": where, "changed": [{"text": text, "refs": refs, **more}], "next": [{"text": text, "refs": refs}]}, **kw)
        b, _ = overview.check({"where": where, "done": [{"text": text[:59], "refs": refs, **more}]}, topics=set, changed=dict, when=lambda *x: "", **kw)
        page = projects.page_status({"status": a})
        assert page["next"][0]["text"] == text                                                          # what comes next has no proof to give
        return [page["changed"][0], overview.for_page({"status": b}, aim="", run=None)["done"][0]]
    for lines in (shown(LIVE), shown(LIVE, tried="coming back to the exact card you left"), shown(TRIED), shown(TRIED, tried="it works"),
                  shown(TRIED, tried=7), shown(TRIED, session="auto-1222-000009", tried=quote)):         # another session's word is not this one's
        assert [x["text"] for x in lines] == ["Built: " + text, "Built: " + text[:59]] and not any("proof" in x for x in lines)
    assert shown(LIVE, text="**Built:** the desk opens")[0]["text"] == "Built: The desk opens"             # said once
    for q in (quote, "Tried: " + quote):
        assert [x["text"] for x in shown(TRIED, tried=q)] == [text, text[:59]]


def test_a_line_stored_before_there_was_a_proof_is_built():
    from tools.dashboard.plugins.summary import projects
    assert projects.page_status({"status": {"where": "x", "changed": [{"text": REAL, "refs": []}]}})["changed"][0]["text"] == "Built: " + REAL


def test_both_writers_are_told():
    from tools.dashboard.plugins.summary import overview, projects
    for w in (projects, overview):
        assert "They will try what you promise" in w.ACTION["prompt_template"] and '"tried"' in w.ACTION["prompt_template"]


@pytest.mark.parametrize("out,said,unsaid", [
    ({"words": {"status": "shown"}}, "words: on the card", "dismissed"),
    ({"words": {"status": "unseen"}, "note": asks.GONE_NOTES["dismissed"]}, "nobody sees these words", "on the card"),
    ({"words": {"status": "review"}, "note": asks.GONE_NOTES["dismissed"]}, "nobody sees these words", "they show in a moment"),
    ({"words": {"status": "review"}}, "with the librarian", "dismissed")])
def test_the_command_never_says_on_the_card_of_a_dismissed_one(capsys, out, said, unsaid):
    from tools.dashboard.plugins.summary.entrypoints import cli
    cli._print_progress("q1", {"work": {"state": "working", "title": "T"}, **out})
    text = capsys.readouterr().out
    assert said in text and unsaid not in text
    assert set(cli.GONE) == set(asks.GONE_NOTES)
