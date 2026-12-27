"""An open question that is good for now: hidden on both their
computers, nothing decided, and there again by itself when it needs them. And
the one order in which questions stand."""
from datetime import timedelta

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard.plugins.summary import asks, good, rank, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.tests.test_asks import GOOD
from tools.dashboard.plugins.summary.tests.test_holds_up import STILL, ask, e  # noqa: F401
from tools.dashboard.plugins.summary.tests.test_two_machines import KEY, World, told

N = "number-{:06d}".format


@pytest.fixture
def w(monkeypatch):
    w = World(monkeypatch)
    w.iso = lambda **kw: (w.t + timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%SZ")
    w.put = lambda on=True, m=None, **kw: good.put(w.at(m or w.home), "autonomy", KEY, on, **kw)
    w.page = lambda m: asks.page_ask(w.at(m).card("autonomy", KEY), KEY)
    w.both = lambda k="good": [w.page(m).get(k) for m in (w.home, w.sjc)]

    def again(**kw):
        w.at(w.sjc).submit("autonomy", "s1", "s1@SJC", "B", {**GOOD, **kw}, subject="s1@sjc")
        w.settle()
    w.again = again
    w.settle()
    w.n = len(told(w))
    return w


def test_hidden_on_both_open_and_its_session_hears_nothing(w):
    assert w.put() == {"status": "good"}
    w.settle()
    w.t += timedelta(days=6)
    w.settle()
    assert all(w.both()) and w.card(w.sjc)["state"] == "shown" and "answer" not in w.page(w.home) and len(told(w)) == w.n
    assert w.put(False, w.sjc) == {"status": "open"}                                    # shown again, on the other computer
    w.settle()
    assert w.both() == [None, None] == w.both("back") and len(told(w)) == w.n


def test_the_same_number_again_changes_nothing(w):
    assert w.put(n=N(1)) == {"status": "good"} and w.put(n=N(1)) == {"status": "good", "repeat": True}
    assert w.put(False, n=N(2)) == {"status": "open"}
    assert w.put(n=N(1)) == {"status": "open", "repeat": True} and w.both() == [None, None]         # a late copy
    assert w.put(n=N(2))["status"] == "rejected"


def test_another_question_comes_back_and_another_reason_does_not(w):
    w.put()
    w.settle()
    w.again(why="Another reason, the same question.")
    assert all(w.both())
    w.again(options=[{**GOOD["options"][0], "label": "Something else"}, *GOOD["options"][1:]])
    assert w.both() == [None, None] and w.both("back") == ["changed"] * 2
    w.put()                                                                             # and can be hidden again, as it is now
    w.settle()
    assert all(w.both()) and w.both("back") == [None, None]
    assert w.put(asked="What it said before")["changed"] and all(w.both())


def test_it_comes_back_when_work_comes_to_stand_still(w):
    w.put()
    w.settle()
    w.again(holds_up=STILL)
    assert w.both("back") == ["held"] * 2
    w.put()                                                                             # they know: that alone brings it back no more
    w.settle()
    assert all(w.both())


@pytest.mark.parametrize("hours,after", [(72, 48), (30, 15), (4, 2)])
def test_it_comes_back_a_day_before_it_is_needed_or_half_way(w, hours, after):
    w.again(needed_by=w.iso(hours=hours))
    w.put()
    w.settle()
    w.t += timedelta(hours=after, minutes=-20)
    assert all(w.both())
    w.t += timedelta(minutes=25)
    assert w.both("back") == ["due"] * 2
    w.put()
    assert w.page(w.home)["good"]                                                       # half of what is left now


def test_an_answer_ends_it_and_taken_back_the_question_stands_there(w):
    w.put()
    w.settle()
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op", n=N(1))
    w.settle()
    assert w.both() == [None, None] and w.card(w.sjc)["answer"]["option"] == "coord"
    assert w.put()["status"] == "other"
    w.at(w.home).revert("autonomy", KEY, only=N(1))
    w.settle()
    assert w.card(w.sjc)["state"] == "shown" and w.both() == [None, None]


def test_through_the_route(w, monkeypatch):
    monkeypatch.setattr(runtime, "_ASKS", w.at(w.sjc))
    monkeypatch.setattr(api, "MOCK", True)
    c = TestClient(Starlette(routes=api.routes))
    post = lambda **b: c.post("/api/summary/good", json=b)  # noqa: E731
    assert post(ask=KEY, on=True, asked=GOOD["ask"], said="", n=N(5)).json() == {"status": "good"}
    assert post(ask=KEY, on=False, n=N(6)).json() == {"status": "open"}
    assert [r.status_code for r in (post(ask=KEY), post(ask=KEY, on="yes"), post(on=True), post(ask="s9@sjc:none", on=True))] == [400, 400, 400, 404]


def line(who, at, text="I'll look into it."):
    return {"id": f"msg:{at}", "who": who, "text": text, "at": at}


@pytest.mark.parametrize("lines,done,then", [
    ([line("you", "3"), line("them", "4")], [], "seen"),
    ([line("them", "6")], [], "reply"),
    ([line("them", "6", "Which of the two did you mean?")], [], "asks"),
    ([line("them", "6", "It is at https://example.org/a?b=1 and /design/1?machine=A now.")], [], "reply"),
    ([line("them", "4", "Which one?"), line("you", "7")], [], "seen"),
    ([line("you", "3"), line("them", "6")], ["7"], "done"),
    ([line("you", "3")], ["4"], "seen"),                                                 # done before they hid it
])
def test_what_is_said_on_it_meanwhile(lines, done, then):
    a = {"good": "5", "talk": {"lines": lines}}
    good.heard(a, "4", done)
    assert {"seen": a.get("good") and "good_reply" not in a, "reply": a.get("good") and a.get("good_reply"),
            "asks": a.get("back") == "asks" and "good" not in a, "done": a.get("back") == "done" and "good" not in a}[then]


def test_the_page_gets_it_with_the_conversation_and_what_they_asked_for(e, monkeypatch):  # noqa: F811
    ask(e, "a1")
    said, wanted = [line("you", "2026-12-22T09:00:00Z")], []
    monkeypatch.setattr(runtime, "card_talks", lambda org, cards, seen: {k: {"lines": [dict(x) for x in said]} for k in cards})
    monkeypatch.setattr(runtime, "asked_for", lambda org: wanted)
    monkeypatch.setattr(runtime, "asked_is_away", lambda items, seen: True)
    card = lambda: e.page()["orgs"][0]["topics"][0]["asks"][0]  # noqa: E731
    good.put(e.svc, "autonomy", "s1@tag:a1", True)
    assert card()["good"] and "back" not in card()
    said.append(line("them", "2026-12-22T11:00:00Z"))
    assert card()["good"] and card()["good_reply"]
    wanted.append({"since": "2026-12-22T11:30:00Z", "state": "done", "message": "2026-12-22T09:00:00Z".rpartition(":")[2], "named_by": "", "ref": "s1@alpha"})
    assert card()["back"] == "done" and "good" not in card()


@pytest.mark.parametrize("by,fit", [("2026-12-25 15:00Z", True), ("2026-12-25T15:00:00+01:00", True), ("", True), ("tomorrow", False),
                                    ("2026-12-25 15:00", False), ("2026-12-21 15:00Z", False)])
def test_needed_by_is_a_time_to_come(e, by, fit):  # noqa: F811
    assert ask(e, "q1", needed_by=by)["status"] == ("review" if fit else "returned")


def test_the_order(e, monkeypatch):  # noqa: F811
    ask(e, "plain")
    ask(e, "look", options=[], default="", open=True, if_nothing="It stays as it is")
    ask(e, "later", needed_by="2026-12-28 10:00Z")
    ask(e, "sooner", needed_by="2026-12-25 10:00Z")
    ask(e, "replied")
    ask(e, "held", session="s2", holds_up=STILL)
    ask(e, "owed", session="s3", holds_up="The van stays parked")
    talk = {"s1@tag:replied": [line("you", "1"), line("them", "2")], "s3@tag:owed": [line("them", "1"), line("you", "2")]}
    monkeypatch.setattr(runtime, "card_talks", lambda org, cards, seen: {k: {"lines": v} for k, v in talk.items() if k in cards})
    order = lambda: [a["id"].split(":")[1] for t in e.page()["orgs"][0]["topics"] for a in t["asks"]]  # noqa: E731
    assert order() == ["held", "sooner", "later", "replied", "plain", "look", "owed"]
    good.put(e.svc, "autonomy", "s2@tag:held", True)
    assert order()[0] == "sooner" and "held" in order()                                 # a hidden one leads no section
    assert [rank.of(a) for a in ({"recheck": {"counts": False}}, {"better": {"state": "asked"}, "holds_up": STILL})] == [rank.UNSURE, rank.OWED]
