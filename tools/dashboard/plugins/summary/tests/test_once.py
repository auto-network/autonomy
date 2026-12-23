"""What didn't seem to go out can be sent again, and never arrives twice (auto-5459p).

Every thing the operator does has a number from their page; the same number
again gets the first result."""
import threading
import time

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard.plugins.summary import answers, asks, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.tests.test_asks import GOOD
from tools.dashboard.plugins.summary.tests.test_two_machines import KEY, World, pass_time, told



def n(i):
    return f"1766500000000.{i}.a7c3e1"


@pytest.fixture
def w(monkeypatch):
    return World(monkeypatch)


def on_page(w, m):
    return runtime.on_page(w.card(m), m.now().timestamp())


@pytest.mark.parametrize("where", ["home", "sjc"])
def test_an_answer_sent_again_is_one_answer(w, where):
    m = getattr(w, where)
    first = w.at(m).answer("autonomy", KEY, "coord", "", "op", n=n(1))
    again = w.at(m).answer("autonomy", KEY, "coord", "", "op", n=n(1))
    assert first["status"] == again["status"] == "answered" and again["repeat"] is True and "op" not in again
    at = m.ops.get("autonomy", KEY)["at"]
    assert first["at"] == again["at"] == at == asks.page_ask(w.card(m), KEY)["answer"]["at"]          # the name the page goes by
    w.settle()
    assert len(told(w)) == 1 and m.ops.get("autonomy", KEY)["at"] == at and w.one_writer_each()


def test_an_answer_that_was_taken_back_does_not_come_back_with_a_late_second_try(w):
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op", n=n(1))
    w.at(w.home).revert("autonomy", KEY, n=n(2))
    assert w.at(w.home).answer("autonomy", KEY, "coord", "", "op", n=n(1))["repeat"] is True
    assert w.card(w.home)["state"] == "shown"
    w.at(w.home).answer("autonomy", KEY, "author", "", "op", n=n(3))
    assert w.at(w.home).revert("autonomy", KEY, n=n(2)) == {"status": "reverted", "repeat": True}          # nor does the taking back
    assert w.card(w.home)["answer"]["option"] == "author"
    w.settle()
    assert w.card(w.sjc)["answer"]["option"] == "author" and len(told(w)) == 1


def test_taking_back_is_meant_for_one_answer_only(w):
    """It went out late: meanwhile they may have answered anew, on another device."""
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op", n=n(1))
    w.at(w.home).revert("autonomy", KEY)
    w.at(w.home).answer("autonomy", KEY, "author", "", "op", n=n(2))
    assert w.at(w.home).revert("autonomy", KEY, n=n(3), only=n(1))["status"] == "changed"
    assert w.card(w.home)["answer"]["option"] == "author"
    assert w.at(w.home).revert("autonomy", KEY, n=n(4), only=n(2))["status"] == "reverted" and w.card(w.home)["state"] == "shown"
    assert w.at(w.home).revert("autonomy", KEY, n=n(4), only=n(2))["repeat"] is True
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op")                             # one without a number is none of those
    assert w.at(w.home).revert("autonomy", KEY, only=n(2))["status"] == "changed"
    w.at(w.home).dismiss("autonomy", KEY, n=n(5))
    assert w.at(w.home).revert("autonomy", KEY)["status"] == "reverted"


@pytest.mark.parametrize("before", ["with a number", "without one", "of the old kind"])
def test_a_taking_back_that_comes_late_leaves_what_they_answered_elsewhere_since(w, before):
    """Phone without a connection, 10:00: "Yes", which it had from the server, is
    taken back, and No. 10:30 on the desk: Maybe. 10:50 the phone is back."""
    if before == "of the old kind":
        row = w.sjc.asks.get("autonomy", KEY)
        w.at(w.sjc)
        w.sjc.asks.write("autonomy", KEY, {**row, "state": "answered", "answer": {**answers.first_answer(row, {
            "option": "coord", "label": "Block them", "text": "Block them", "at": "2026-12-22T20:00:30Z", "by": "op"}), "delivery": "delivered"}})
    else:
        w.at(w.home).answer("autonomy", KEY, "coord", "", "op", n=n(1) if before == "with a number" else "")
    w.settle()
    at = asks.page_ask(w.card(w.home), KEY)["answer"]["at"]                              # what the phone's page has
    pass_time(w, 1800)
    w.at(w.sjc).revert("autonomy", KEY, n=n(2), at=asks.page_ask(w.card(w.sjc), KEY)["answer"]["at"])
    w.at(w.sjc).answer("autonomy", KEY, "own-words", "Maybe.", "op", n=n(3))
    w.settle()
    pass_time(w, 1200)
    late = w.at(w.home).revert("autonomy", KEY, n=n(4), at=at)
    assert late["status"] == "changed" and late["answer"]["text"] == "Maybe."
    assert w.at(w.home).dismiss("autonomy", KEY, n=n(7), at=at)["answer"]["text"] == "Maybe." and on_page(w, w.home)    # nor is that one put away
    out = w.at(w.home).answer("autonomy", KEY, "author", "", "op", n=n(5))
    assert out["status"] == "other" and out["answer"]["text"] == "Maybe."
    w.settle()
    assert w.card(w.home)["answer"]["text"] == w.card(w.sjc)["answer"]["text"] == "Maybe."
    now = asks.page_ask(w.card(w.home), KEY)["answer"]["at"]
    assert w.at(w.home).revert("autonomy", KEY, n=n(6), at=now)["status"] == "reverted"  # and meant for this one, it is


def test_the_undo_of_a_dismissal_is_meant_for_that_dismissal(w):
    out = w.at(w.sjc).dismiss("autonomy", KEY, GOOD["ask"], "op", n=n(1))
    assert out["at"] and w.at(w.sjc).dismiss("autonomy", KEY, GOOD["ask"], "op", n=n(1))["at"] == out["at"]
    w.at(w.sjc).revert("autonomy", KEY)
    w.at(w.sjc).answer("autonomy", KEY, "coord", "", "op")
    assert w.at(w.sjc).revert("autonomy", KEY, at=out["at"])["status"] == "changed" and w.card(w.sjc)["answer"]["option"] == "coord"


@pytest.mark.parametrize("where", ["home", "sjc"])
def test_what_finds_another_answer_standing_is_no_success(w, where):
    """Yes, taken back, No, without a connection: when the taking back got lost,
    Yes stood, and No was told as answered (2026-12-23)."""
    m = getattr(w, where)
    w.at(m).answer("autonomy", KEY, "coord", "", "op", n=n(1))
    for i, (option, text) in enumerate([("author", ""), ("own-words", "Only on Saturdays.")]):
        out = w.at(m).answer("autonomy", KEY, option, text, "op", n=n(2 + i))
        assert out["status"] == "other" and (out["answer"]["option"], out["answer"]["label"]) == ("coord", "Block them") and out["answer"]["work"]
    out = w.at(m).dismiss("autonomy", KEY, GOOD["ask"], "op", n=n(4))                    # an open question, as they saw it
    assert out["status"] == "other" and out["answer"]["option"] == "coord" and on_page(w, m)
    assert w.at(m).answer("autonomy", KEY, "coord", "", "op", n=n(5)) == {
        "status": "answered", "delivery": w.card(m)["answer"]["delivery"], "at": w.card(m)["answer"]["at"]}         # the same once more is one, by its name
    assert [x["n"] for x in m.ops.get("autonomy", KEY)["did"]] == [n(1)]                  # nothing was done under the others
    assert w.at(m).dismiss("autonomy", KEY, n=n(6)) == {"status": "dismissed", "undo_s": asks.UNDO_S}           # the receipt, put away as ever
    w.settle()
    assert len(told(w)) == 1 and w.card(w.sjc)["answer"]["option"] == "coord"


def test_the_same_words_once_more_are_the_same_answer_and_others_are_not(w):
    w.at(w.home).answer("autonomy", KEY, "own-words", "Only on Saturdays.", "op", n=n(1))
    assert w.at(w.home).answer("autonomy", KEY, "own-words", " Only on Saturdays. ", "op", n=n(2))["status"] == "answered"
    assert w.at(w.home).answer("autonomy", KEY, "own-words", "Never.", "op", n=n(3))["answer"]["text"] == "Only on Saturdays."
    w.at(w.home).revert("autonomy", KEY)
    w.at(w.home).dismiss("autonomy", KEY, GOOD["ask"], "op", n=n(4))
    assert w.at(w.sjc).dismiss("autonomy", KEY, GOOD["ask"], "op", n=n(5))["status"] in ("dismissed", "other")
    w.settle()
    assert w.at(w.sjc).dismiss("autonomy", KEY, GOOD["ask"], "op", n=n(6))["status"] == "dismissed"       # twice put away is no quarrel


def test_a_dismissal_sent_again_after_the_undo_changes_nothing(w):
    assert w.at(w.home).dismiss("autonomy", KEY, GOOD["ask"], "op", n=n(1))["undo_s"]
    w.at(w.home).revert("autonomy", KEY, n=n(2))
    assert w.at(w.home).dismiss("autonomy", KEY, GOOD["ask"], "op", n=n(1)) == {"status": "dismissed", "repeat": True}
    assert on_page(w, w.home) and w.card(w.home)["state"] == "shown"
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op", n=n(3))          # an answered card, put away twice
    w.at(w.home).dismiss("autonomy", KEY, n=n(4))
    was = w.home.ops.get("autonomy", KEY)
    assert w.at(w.home).dismiss("autonomy", KEY, n=n(4))["repeat"] is True and w.home.ops.get("autonomy", KEY) == was
    w.settle()
    assert len(told(w)) == 1


def test_a_number_belongs_to_one_thing(w):
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op", n=n(1))
    for other in (lambda: w.at(w.home).answer("autonomy", KEY, "author", "", "op", n=n(1)), lambda: w.at(w.home).revert("autonomy", KEY, n=n(1)),
                  lambda: w.at(w.home).dismiss("autonomy", KEY, n=n(1))):
        assert other()["status"] == "rejected"
    assert w.card(w.home)["answer"]["option"] == "coord" and on_page(w, w.home)


def test_numbers_are_kept_for_two_days_and_not_for_ever(w):
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op", n=n(1))
    pass_time(w, 36 * 3600)
    w.at(w.home).revert("autonomy", KEY, n=n(2))
    assert w.at(w.home).answer("autonomy", KEY, "coord", "", "op", n=n(1))["repeat"] is True
    pass_time(w, 36 * 3600)
    w.at(w.home).answer("autonomy", KEY, "author", "", "op", n=n(3))
    assert [x["n"] for x in w.home.ops.get("autonomy", KEY)["did"]] == [n(2), n(3)]
    for i in range(4, 80):
        (w.at(w.home).revert if i % 2 == 0 else lambda o, k, n: w.at(w.home).answer(o, k, "coord", "", "op", n=n))("autonomy", KEY, n=n(i))
    assert len(w.home.ops.get("autonomy", KEY)["did"]) == answers.DID_MAX


def test_without_a_number_everything_is_as_before(w):
    w.at(w.home).answer("autonomy", KEY, "coord", "", "op")
    w.at(w.home).revert("autonomy", KEY)
    w.at(w.home).dismiss("autonomy", KEY, GOOD["ask"], "op")
    assert "did" not in w.home.ops.get("autonomy", KEY)


@pytest.mark.parametrize("meanwhile,goes", [("nothing", True), ("reworded", False), ("answered", False), ("dismissed", False), ("withdrawn", False)])
def test_an_answer_that_waited_counts_only_for_what_they_saw(w, meanwhile, goes):
    if meanwhile == "reworded":
        w.at(w.sjc).submit("autonomy", "s1", "s1@SJC", "B", {**GOOD, "ask": "Should overdue drills be blocked at the desk?"}, subject="s1@sjc")
        w.settle()
    elif meanwhile == "answered":
        w.at(w.sjc).answer("autonomy", KEY, "author", "", "op", n=n(1))
    elif meanwhile == "dismissed":
        w.at(w.sjc).dismiss("autonomy", KEY, GOOD["ask"], "op", n=n(1))
    elif meanwhile == "withdrawn":
        w.at(w.sjc).withdraw("autonomy", KEY)
    w.settle()
    out = w.at(w.home).answer("autonomy", KEY, "coord", "", "op", GOOD["ask"], n=n(2), waited=True)
    assert out["status"] == ("answered" if goes else "changed")
    w.settle()
    assert (w.card(w.home).get("answer") or {}).get("option") == {"nothing": "coord", "answered": "author", "dismissed": answers.DISMISSED}.get(meanwhile)
    if goes:                                    # and its second try still gets the first result
        assert w.at(w.home).answer("autonomy", KEY, "coord", "", "op", GOOD["ask"], n=n(2), waited=True)["repeat"] is True


def test_an_answer_that_waited_without_saying_for_which_question_does_not_go(w):
    assert w.at(w.home).answer("autonomy", KEY, "coord", "", "op", n=n(1), waited=True)["status"] == "changed"


@pytest.mark.parametrize("why", ["final", "theirs"])
def test_what_cannot_be_undone_never_goes_by_itself(w, why):
    row = w.sjc.asks.get("autonomy", KEY)
    first, *rest = row["options"]
    change = {"options": [{**first, "then": {**first["then"], "final": True}}, *rest]} if why == "final" else {"why": "It would delete the old loans."}
    w.at(w.sjc)
    w.sjc.asks.write("autonomy", KEY, {**row, **change})
    w.sync()
    assert asks.high_stakes(w.card(w.home))
    for option in ("coord", "author"):
        assert w.at(w.home).answer("autonomy", KEY, option, "", "op", GOOD["ask"], n=n(1), waited=True) == {"status": "ask"}
    assert w.card(w.home)["state"] == "shown" and not w.home.ops.get("autonomy", KEY)
    assert w.at(w.home).answer("autonomy", KEY, "coord", "", "op", GOOD["ask"], n=n(1))["status"] == "answered"     # their tap


def test_a_message_they_dismissed_meanwhile_does_not_go_out_again(w, monkeypatch):
    from tools.dashboard.plugins.summary import seen
    monkeypatch.setattr(runtime, "_MESSAGES", w.sjc.mail)
    monkeypatch.setattr(runtime, "_SEEN", seen.SeenBook(seen.MemorySeenStore()))
    w.at(w.sjc)
    send = lambda: w.sjc.mail.send("autonomy", to="s1@SJC", text="When?", place={"kind": "section", "ref": "a", "about": ""}, by="op", machine_tag="sjc", n=n(1))  # noqa: E731
    first = send()
    assert runtime.put_message_away("autonomy", first["key"])
    assert w.sjc.mail.for_page("autonomy", {}, str, away=runtime.seen_book().all()) == []
    assert send()["repeat"] is True and len(told(w)) == 1


def both_at_once(do):
    out, go = [], threading.Barrier(2)

    def one():
        go.wait()
        out.append(do())
    threads = [threading.Thread(target=one) for _ in range(2)]
    [t.start() for t in threads], [t.join(10) for t in threads]
    return sorted(bool(x.get("repeat")) for x in out)


def test_two_tries_at_the_same_moment_are_one(w, monkeypatch):
    svc = w.at(w.sjc)
    for store in (w.sjc.ops, w.sjc.msgs):       # a real write takes a moment, and that is when the second one comes
        monkeypatch.setattr(store, "write", lambda *a, write=store.write: (time.sleep(0.1), write(*a)))
    assert both_at_once(lambda: svc.answer("autonomy", KEY, "coord", "", "op", n=n(1))) == [False, True]
    say = lambda: w.sjc.mail.send("autonomy", to="s1@SJC", text="When?", place={"kind": "section", "ref": "a", "about": ""}, by="op", machine_tag="sjc", n=n(2))  # noqa: E731
    assert both_at_once(say) == [False, True]
    assert len(told(w)) == 2 and len(w.sjc.msgs.rows("autonomy")) == 1


def test_a_message_sent_again_is_one_message(w):
    w.at(w.home)
    send = lambda text="When does it start?", to="s1@SJC", i=1: w.home.mail.send(  # noqa: E731
        "autonomy", to=to, text=text, place={"kind": "section", "ref": "a", "about": ""}, by="op", machine_tag="home", n=n(i))
    first, again = send(), send()
    assert again == {**first, "repeat": True} and len(told(w)) == 1
    assert send(to="s2@SJC")["key"] == first["key"] and len(told(w)) == 1            # its session was handed over meanwhile
    assert send(text="Something else")["status"] == "rejected"
    assert send(i=2)["key"] != first["key"] and len(told(w)) == 2                     # the same words, meant twice
    w.session_runs = False
    held = send("And where?", i=3)
    assert held["delivered"] is False and send("And where?", i=3)["delivered"] is False and len(told(w)) == 2      # the loop tries it, not this
    w.session_runs = True
    w.settle()
    assert len(told(w)) == 3 and send("And where?", i=3)["delivered"] is True


def test_the_page_names_the_number_and_a_wrong_one_is_none(monkeypatch, w):
    monkeypatch.setattr(api, "MOCK", True)
    monkeypatch.setattr(runtime, "_ASKS", w.at(w.sjc))
    monkeypatch.setattr(runtime, "_MESSAGES", w.sjc.mail)
    monkeypatch.setattr(runtime, "writable_sessions", lambda page: {"s1@SJC": "autonomy"})
    monkeypatch.setattr(runtime, "build_state", lambda *_a: {"orgs": []})
    c = TestClient(Starlette(routes=api.routes))
    body = {"to": {"ref": "s1@SJC"}, "text": "When?", "topic": "a", "n": n(1)}
    first = c.post("/api/summary/message", json=body).json()
    monkeypatch.setattr(runtime, "writable_sessions", lambda page: {})               # its session is gone from the page since
    assert c.post("/api/summary/message", json=body).json() == {**first, "repeat": True}
    assert c.post("/api/summary/message", json={**body, "n": n(2)}).status_code == 404
    assert c.post("/api/summary/message", json={**body, "text": "Other"}).status_code == 400
    ans = {"ask": KEY, "option": "coord", "asked": GOOD["ask"], "n": n(3)}
    assert "repeat" not in c.post("/api/summary/answer", json=ans).json() and c.post("/api/summary/answer", json=ans).json()["repeat"] is True
    assert c.post("/api/summary/revert", json={"ask": KEY, "n": n(4)}).status_code == 400            # which answer?
    assert c.post("/api/summary/revert", json={"ask": KEY, "n": n(4), "only": n(3)}).json()["status"] == "reverted"
    assert c.post("/api/summary/revert", json={"ask": KEY, "n": n(4), "only": n(3)}).json()["repeat"] is True
    c.post("/api/summary/answer", json={**ans, "n": n(6)})
    assert c.post("/api/summary/answer", json={**ans, "option": "author", "n": n(9)}).json()["answer"]["label"] == "Block them"
    assert c.post("/api/summary/revert", json={"ask": KEY, "n": n(7), "only": n(3)}).json()["status"] == "changed"
    assert c.post("/api/summary/revert", json={"ask": KEY, "n": n(8), "at": "2020-01-01T00:00:00Z"}).json()["status"] == "changed"
    assert c.post("/api/summary/revert", json={"ask": KEY, "n": n(10), "only": n(6)}).json()["status"] == "reverted"
    c.post("/api/summary/answer", json={**ans, "n": n(11)})
    assert c.post("/api/summary/dismiss", json={"ask": KEY, "n": n(12), "at": "2020-01-01T00:00:00Z"}).json()["status"] == "other"
    assert c.post("/api/summary/dismiss", json={"ask": KEY, "n": n(13), "only": n(11)}).json()["status"] == "dismissed"
    assert c.post("/api/summary/revert", json={"ask": KEY}).json()["status"] == "reverted"            # a page of before, which sends once and at once
    assert answers.number({"n": n(1)}) == n(1) and answers.number({}) == answers.number({"n": None}) == ""
    was, rows = w.sjc.ops.get("autonomy", KEY), w.sjc.msgs.rows("autonomy")
    monkeypatch.setattr(runtime, "writable_sessions", lambda page: {"s1@SJC": "autonomy"})
    for bad in (7, "", "short", "x" * 65, "has a space in it", "../../../../etc", [n(1)]):       # sent, and none: nothing is done
        for path, b in (("message", {**body, "n": bad}), ("answer", {**ans, "n": bad}), ("revert", {"ask": KEY, "n": bad}), ("dismiss", {"ask": KEY, "n": bad})):
            r = c.post("/api/summary/" + path, json=b)
            assert r.status_code == 400 and "nothing was done" in r.json()["error"], (path, bad)
    assert (w.sjc.ops.get("autonomy", KEY), w.sjc.msgs.rows("autonomy")) == (was, rows)
