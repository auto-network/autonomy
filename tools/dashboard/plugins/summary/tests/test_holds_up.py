"""Which question comes first (OD-107): the one something stands still for,
said in words the operator can check, and never by how urgent it feels."""
import json
from types import SimpleNamespace

import pytest

from tools.dashboard.plugins.summary import asks, runtime
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, OPEN, Env
from tools.dashboard.plugins.summary.tests.test_projects import World

STILL = "Saturday's workshop can't be announced"


def ask(e, q, *, session="s1", section=None, **kw):
    raw = {**GOOD, "id": q, "ask": f"Should {q} go ahead now?", **({"section": section} if section else {}), **kw}
    out = e.svc.submit("autonomy", session, f"{session}@alpha", "B", raw, subject=f"{session}@tag")
    e.svc.tick("autonomy")
    return out


@pytest.fixture
def e(monkeypatch):
    e, clock = Env(), [0]
    e.now = asks._ts("2026-12-22T10:00:00Z")

    def now():
        clock[0] += 1
        return f"2026-12-22T10:{clock[0] // 60:02d}:{clock[0] % 60:02d}Z"
    monkeypatch.setattr(asks, "now_iso", now)
    monkeypatch.setattr(runtime, "_ASKS", e.svc)
    monkeypatch.setattr(runtime, "_overview_topic", lambda org, s: {})
    e.row = lambda q, s="s1": e.store.get("autonomy", f"{s}@tag:{q}")
    e.page = lambda: runtime.build_state()
    return e


@pytest.mark.parametrize("said,fit", [
    (STILL, True), ("Two members wait for their deposit", True), ("The van stays parked", True), ("", True),
    ("This is very urgent", False), ("High priority, please answer soon!", False), ("Blocking", False), ("It blocks all our work", False), ("Everything is stuck", False),
    ("Should it wait?", False), ("x" * 91, False), ("Work on auto-1222-000001 stands still", False)])
def test_it_says_what_stands_still_or_goes_back(said, fit):
    assert (asks.claim_problem(asks.normalize({**GOOD, "holds_up": said})) == "") is fit


def test_a_claim_that_only_presses_never_reaches_the_page_but_the_question_does(e):
    assert ask(e, "q1", holds_up="Very urgent")["status"] == "returned"
    assert ask(e, "q1", holds_up="Really important")["status"] == "returned"
    assert ask(e, "q1", holds_up="Top priority")["status"] == "shown"
    assert e.row("q1")["state"] == "shown" and e.row("q1")["holds_up"] == ""


def test_the_librarian_may_take_the_claim_away(e, monkeypatch):
    seen = []

    def review(a, renderer, **_kw):
        seen.append(a)
        return {"verdict": "return", "notes": ["You could go on with your default."], "cleaned": {"ask": a["ask"]}, "call": {}, "model": "m",
                "cost_usd": 0, "latency_ms": 1, "needs_operator": True, "risk": "none"}
    monkeypatch.setattr(asks, "librarian_review", review)
    e.svc.reviewer = lambda org: SimpleNamespace()
    for _ in range(3):
        ask(e, "q1", holds_up=STILL)
    assert seen[0]["holds_up"] == STILL and e.row("q1")["state"] == "shown" and e.row("q1")["holds_up"] == ""
    assert asks.apply_cleaned(asks.normalize({**GOOD, "holds_up": STILL}), {"holds_up": "Saturday's workshop waits"})["holds_up"] == "Saturday's workshop waits"
    assert asks.apply_cleaned(asks.normalize({**OPEN, "holds_up": STILL}), {})["holds_up"] == ""


def test_one_at_a_time_for_each_session(e):
    assert ask(e, "q1", holds_up=STILL)["status"] == "review"
    out = ask(e, "q2", holds_up="The van stays parked")
    assert out["status"] == "rejected" and "'q1'" in out["error"] and e.row("q2") is None
    assert ask(e, "q1", holds_up="Saturday's workshop still can't be announced")["status"] == "review"    # the same one, reworded
    assert ask(e, "q2")["status"] == "review" and ask(e, "q3", session="s2", holds_up="The van stays parked")["status"] == "review"
    e.svc.answer("autonomy", "s1@tag:q1", "coord", "", "op")
    assert ask(e, "q4", holds_up="The door stays locked")["status"] == "review"


def test_a_dismissed_one_frees_the_place(e):
    assert ask(e, "q1", holds_up=STILL)["status"] == "review"
    assert e.svc.dismiss("autonomy", "s1@tag:q1", "Should q1 go ahead now?", "op")["status"] == "dismissed"
    assert ask(e, "q2", holds_up="The van stays parked")["status"] == "review"


def test_what_holds_something_up_comes_first_oldest_first_and_so_does_its_section(e, monkeypatch):
    w = World()
    monkeypatch.setattr(runtime, "_STATUS", w.svc)
    w.on = "manual"
    w.svc.tick("autonomy")
    ask(e, "a1", section="Desk")
    ask(e, "a2", section="Desk")
    ask(e, "b1", session="s2", section="Van")
    ask(e, "b2", session="s2", section="Van", holds_up="The van stays parked")
    ask(e, "c1", session="s3", section="Desk", holds_up="The desk stays shut on Sundays")
    order = lambda: [(t["label"], [a["id"].split(":")[1] for a in t["asks"]]) for t in e.page()["orgs"][0]["topics"] if t["asks"]]  # noqa: E731
    assert order() == [("Van", ["b2", "b1"]), ("Desk", ["c1", "a1", "a2"])]
    st = e.page()
    assert st["selected"]["topic"] == st["orgs"][0]["topics"][0]["id"]                  # the page opens there
    assert st["orgs"][0]["topics"][0]["asks"][0]["holds_up"] == "The van stays parked"
    e.svc.answer("autonomy", "s2@tag:b2", "coord", "", "op")                            # answered: it holds nothing up now
    assert order()[0] == ("Desk", ["c1", "a1", "a2"]) and "holds_up" not in e.page()["orgs"][0]["topics"][1]["asks"][-1]


def test_the_section_a_question_names_wins_over_its_sessions_board_group(e, monkeypatch):
    w = World()
    monkeypatch.setattr(runtime, "_STATUS", w.svc)
    w.on = "manual"
    w.groups = [{"slug": "lending", "name": "Lending rules & returns", "members": [{"session": "s1@pub"}, {"session": "s2@pub"}]}]
    w.svc.tick("autonomy")
    ask(e, "q1", section="Lending")                                                     # its own project, in fewer words
    ask(e, "q2", section="Opening day")
    ask(e, "q3", session="s2", section="opening day")                                   # two sessions, one subject
    ask(e, "q4", session="s9", section="Returns")                                       # not in the group, but about it
    got = {t["label"]: sorted(a["id"].split(":")[1] for a in t["asks"]) for t in e.page()["orgs"][0]["topics"]}
    assert got == {"Lending rules & returns": ["q1", "q4"], "Opening day": ["q2", "q3"]}


def judged(e, monkeypatch, said, **says):
    """The state of a question the librarian calls unnecessary, sent once."""
    monkeypatch.setattr(asks, "librarian_review", lambda a, r, **_kw: {
        "verdict": "ok", "notes": [], "cleaned": {}, "call": {}, "model": "m", "cost_usd": 0, "latency_ms": 1, "needs_operator": False, "risk": "none",
        "answers_differ": False, "their_words": False, "reason": "Both answers lead to the same work.", **says})
    e.svc.reviewer = lambda org: SimpleNamespace()
    ask(e, asks.slug(said, 20), ask=said)
    return e.row(asks.slug(said, 20))


GOAL = "Launch goal: members lend from their phone by March?"


@pytest.mark.parametrize("said,their_words,theirs", [
    (GOAL, True, True), (GOAL, False, True),                                  # also when the librarian forgets to say that it is theirs
    ("Should the yard come before the shed?", True, True), ("Should the lamp be moved to the left?", False, False),
    ("Do you want tabs or spaces in this list?", False, False), ("Would you like the lamp lit?", False, False)])
def test_answers_that_change_nothing_keep_any_question_off_and_set_no_goal(e, monkeypatch, said, their_words, theirs):
    row = judged(e, monkeypatch, said, their_words=their_words)
    assert row["state"] == "decided"
    assert (row["decided"]["option"], row["decided"]["label"]) == (("", "Nothing was set") if theirs else ("coord", "Block them"))


@pytest.mark.parametrize("said", ["Can the letter go out in your name?", "Should the welcome text be signed by you?", "Is this quote in your own words?"])
def test_words_said_or_signed_in_their_name_always_reach_them(e, monkeypatch, said):
    assert judged(e, monkeypatch, said)["state"] == "shown"


@pytest.mark.parametrize("said,their_words", [("Launch goal: more members, or longer hours?", False), ("Should the yard come before the shed?", True)])
def test_a_goal_whose_answers_lead_to_different_work_is_decided_by_nobody_else(e, monkeypatch, said, their_words):
    assert judged(e, monkeypatch, said, answers_differ=True, their_words=their_words)["state"] == "shown"       # the first time it is sent
    assert judged(e, monkeypatch, "Should the lamp hang on the left?", answers_differ=True)["state"] == "decided"


def test_activity_says_what_it_claims_and_how_many_do(monkeypatch):
    told = []
    svc = asks.AskService(runtime.MemoryAskStore(), notify=lambda *a: True, deliver=lambda *a: True, on_review=lambda **kw: told.append(kw))
    for s in ("s1", "s2"):
        svc.submit("autonomy", s, f"{s}@alpha", "B", {**GOOD, "holds_up": STILL}, subject=f"{s}@tag")
        svc.tick("autonomy")
    svc.submit("autonomy", "s3", "s3@alpha", "B", GOOD, subject="s3@tag")
    svc.tick("autonomy")
    assert [k["notes"][-1] for k in told[:2]] == [f"Holds up: \u201c{STILL}\u201d (1 open question says so now).", f"Holds up: \u201c{STILL}\u201d (2 open questions say so now)."]
    assert "Holds up" not in json.dumps(told[2]["notes"])
