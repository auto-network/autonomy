"""The choices of an open question don't fit: one tap asks its session for
better ones on the same card (OD-165)."""
from datetime import timedelta

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard.plugins.summary import answers, asks, better, messages, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.tests.test_two_machines import GOOD, KEY, SKEWS, World

ORG = "autonomy"
NEW = [{**o, "label": x} for o, x in zip(GOOD["options"], ("After three days", "After a fortnight"))]       # the same ids


def n(i):
    return f"1766500000000.{i}.a7c3e1"


def wire(w):
    for m in (w.home, w.sjc):
        m.mail.compose[better.KIND], m.mail.remind[better.KIND] = better.compose(m.svc), (better.REMIND_S, better.remind(m.svc))
        m.svc.better_asked = lambda org, key, m=m: [r["id"] for r in better.requests(m.mail, org).get(key, [])]
    return w


@pytest.fixture
def w(monkeypatch):
    return wire(World(monkeypatch))


def ask(w, m, i=1, wrote="", asked=GOOD["ask"]):
    w.at(m)
    return better.ask(m.svc, m.mail, ORG, KEY, asked=asked, wrote=wrote, by="op", machine_tag=m.name, n=n(i))


def says(w, m, seen=None):
    return better.for_page(w.card(m), better.requests(m.mail, ORG).get(KEY, []), seen, now=w.t.timestamp())


def again(w, tick=True, **kw):
    out = w.at(w.sjc).submit(ORG, "s1", "s1@SJC", "B", {**GOOD, "options": NEW, **kw}, subject="s1@sjc")
    if tick:
        w.at(w.sjc).tick(ORG)
    return out


def told(w):
    return [t for _r, t in w.heard if "these choices don't fit" in t]


@pytest.mark.parametrize("home,sjc", SKEWS)
@pytest.mark.parametrize("where", ["home", "sjc"])
def test_one_tap_one_message_and_the_new_choices_on_the_same_card(monkeypatch, home, sjc, where):
    w = wire(World(monkeypatch, home, sjc))
    m = getattr(w, where)
    assert says(w, m) is None
    assert ask(w, m) == {"status": "asked", "better": {"state": "asked"}} and says(w, m) == {"state": "asked"}
    assert ask(w, m)["better"] == {"state": "asked"} and ask(w, m, 2)["better"] == {"state": "asked"}       # sent again, or tapped twice
    w.settle()
    [said] = told(w)
    assert GOOD["ask"] in said and f"--id {GOOD['ask_id'] if 'ask_id' in GOOD else asks.id_for(w.card(m))}" in said and "neither an answer nor a No" in said \
        and "don't act on your default" in said and "They wrote" not in said
    assert w.card(m)["state"] == "shown" and not w.card(m).get("answer")
    again(w)
    w.settle()
    for x in (w.home, w.sjc):
        c = w.card(x)
        assert [o["label"] for o in c["options"]] == ["After three days", "After a fortnight"] and says(w, x) == {"fresh": True}
        assert says(w, x, asks.updated_at(c)) is None and asks.updated_at(c) > c["created_at"]            # looked at: said once
    assert len(told(w)) == 1 and w.one_writer_each()


def reminded(w):
    return [t for _r, t in w.heard if "still waits for better choices" in t]


def later(w, minutes, rounds=2):
    w.t += timedelta(minutes=minutes)
    for _ in range(rounds):
        w.settle()


@pytest.mark.parametrize("where", ["home", "sjc"])
def test_nothing_comes_the_session_is_reminded_once(w, where):
    ask(w, getattr(w, where))
    later(w, 15)
    assert not reminded(w)
    later(w, 15)
    assert len(reminded(w)) == 1 and "--id" in reminded(w)[0] and says(w, w.home) == {"state": "asked"}
    later(w, 60)
    assert len(reminded(w)) == 1 and len(told(w)) == 1 and w.one_writer_each()


def test_no_reminder_while_its_machine_is_away_nor_when_there_is_nothing_to_remind_of(w):
    ask(w, w.home)
    w.session_runs = False
    later(w, 40)
    assert not reminded(w)
    w.session_runs = True
    later(w, 1)
    assert len(reminded(w)) == 1
    again(w)
    w.settle()
    ask(w, w.home, 2)
    w.at(w.home).answer(ORG, KEY, NEW[0]["id"], NEW[0]["label"], "op", asked=GOOD["ask"], n=n(3))
    later(w, 40)
    assert len(reminded(w)) == 1


def test_after_two_hours_the_card_says_so_and_they_can_ask_again(w):
    ask(w, w.home)
    later(w, 100)
    assert says(w, w.home) == {"state": "asked"}
    later(w, 20)
    assert says(w, w.home) == says(w, w.sjc) == {"late": True}
    assert ask(w, w.home, 2)["better"] == {"state": "asked"}
    w.settle()
    assert len(told(w)) == 2 and says(w, w.home) == {"state": "asked"}
    later(w, 121)
    assert says(w, w.home) == {"late": True} and ask(w, w.home, 3)["better"] == {"state": "asked"}
    w.settle()
    again(w)
    w.settle()
    assert says(w, w.home) == {"fresh": True} and w.card(w.sjc)["better"]["rounds"] == 1       # three requests, one round


def test_a_new_version_that_was_sent_back_and_left_there_is_shown_all_the_same(w):
    ask(w, w.sjc)
    w.settle()
    out = again(w, tick=False, ask="Check auto-abc12? And more?")
    assert out["status"] == "returned" and says(w, w.sjc) == {"state": "asked"} and runtime.on_page(w.card(w.sjc), w.t.timestamp())
    later(w, 121)
    assert says(w, w.sjc) == {"fresh": True} and w.card(w.sjc)["state"] == "shown"


def test_after_two_rounds_only_their_own_words_help(w):
    for i in (1, 2):
        assert ask(w, w.home, i)["status"] == "asked"
        w.settle()
        again(w)
        w.settle()
    assert says(w, w.home) == {"over": True, "fresh": True}
    assert ask(w, w.home, 3)["status"] == "over" and len(told(w)) == 2


def test_it_asks_again_by_itself_without_being_asked_that_is_no_round(w):
    again(w)
    w.settle()
    assert "better" not in w.card(w.sjc) and says(w, w.home) is None


def test_what_they_had_written_goes_along(w):
    ask(w, w.home, wrote="None of these: it depends on the tool.")
    w.settle()
    assert "They wrote: \u201cNone of these: it depends on the tool.\u201d" in told(w)[0]


def test_the_session_isn_t_running_and_whoever_carries_on_its_work_gets_it(w):
    w.session_runs = False
    assert ask(w, w.home)["better"] == {"state": "waiting"} and says(w, w.home) == {"state": "waiting"}
    w.session_runs = True
    w.settle()
    assert len(told(w)) == 1 and says(w, w.home) == {"state": "asked"}


def test_answered_before_it_arrived_the_session_hears_only_the_answer(w):
    w.session_runs = False
    ask(w, w.home)
    w.at(w.home).answer(ORG, KEY, "coord", "", "op", n=n(2))
    w.session_runs = True
    w.settle()
    w.settle()
    assert not told(w) and sum("Answer from the operator" in t for _r, t in w.heard) == 1
    assert ask(w, w.home, 3)["status"] == "changed"


def test_while_the_new_version_is_read_the_old_card_stays(w):
    ask(w, w.sjc)
    again(w, tick=False)
    row = w.card(w.sjc)
    assert row["state"] == "review" and runtime.on_page(row, w.t.timestamp()) and says(w, w.sjc) == {"state": "asked"}
    assert asks.page_ask(better.face(row), KEY)["options"][0]["label"] == GOOD["options"][0]["label"] and asks.page_ask(better.face(row), KEY)["state"] == "ask"
    assert ask(w, w.sjc, 2)["better"] == {"state": "asked"}


@pytest.mark.parametrize("read", [False, True])
def test_a_tap_on_an_old_button_means_what_it_said(w, read):
    """The new choices have the ids of the old ones, and the question reads the same."""
    ask(w, w.sjc)
    again(w, tick=read)
    old = GOOD["options"][0]
    out = w.at(w.sjc).answer(ORG, KEY, old["id"], old["label"], "op", asked=GOOD["ask"], n=n(2))
    assert out["status"] == "answered"
    w.settle()
    for m in (w.home, w.sjc):
        assert w.card(m)["answer"]["label"] == old["label"]
    heard = [t for _r, t in w.heard if "Answer from the operator" in t]
    assert len(heard) == 1 and old["label"] in heard[0] and "After three days" not in heard[0]


def test_a_tap_on_a_new_button_means_the_new_one(w):
    ask(w, w.sjc)
    again(w)
    w.at(w.sjc).answer(ORG, KEY, NEW[0]["id"], NEW[0]["label"], "op", asked=GOOD["ask"], n=n(2))
    assert w.card(w.sjc)["answer"]["label"] == "After three days" and "late" not in w.card(w.sjc)["answer"]


def test_it_crosses_with_a_new_wording_of_the_session_s_own(w):
    """They saw the old one; the request still gets its answer, and the card isn't left waiting."""
    w.at(w.sjc).submit(ORG, "s1", "s1@SJC", "B", {**GOOD, "why": "Reworded."}, subject="s1@sjc")
    ask(w, w.home)
    w.settle()
    assert len(told(w)) == 1
    again(w)
    w.settle()
    assert says(w, w.home) == {"fresh": True}


@pytest.mark.parametrize("change", [
    {"options": [], "open_question": True, "default": ""},
    {"options": [{**GOOD["options"][0], "then": {**(GOOD["options"][0].get("then") or {}), "title": "Going", "final": True}}, GOOD["options"][1]]},
    {"ask": "Should we pay for the new shed?"}])
def test_never_without_choices_nor_on_what_cannot_be_undone(w, change):
    row = {**w.sjc.asks.get(ORG, KEY), **change}
    w.at(w.sjc)
    w.sjc.asks.write(ORG, KEY, row)
    assert says(w, w.sjc) == {"over": True} and ask(w, w.sjc, asked=row["ask"])["status"] == "over" and not told(w)


def test_the_librarian_doesn_t_keep_off_what_they_asked_for(w):
    ask(w, w.sjc)
    again(w, tick=False)
    row = {**w.card(w.sjc), "history": []}
    assert w.sjc.svc._kept_off(ORG, row, {"needs_operator": False, "answers_differ": False, "their_words": False}) == (False, [])


def test_it_is_no_line_of_a_conversation_and_waits_for_no_reply(w):
    ask(w, w.sjc)
    assert w.sjc.mail.for_page(ORG, {}, str) == [] and w.sjc.mail.unanswered(ORG, "s1@SJC") == []


def test_through_the_route_and_on_the_page(w, monkeypatch):
    monkeypatch.setattr(api, "MOCK", True)
    monkeypatch.setattr(runtime, "_ASKS", w.at(w.sjc))
    monkeypatch.setattr(runtime, "_MESSAGES", w.sjc.mail)
    monkeypatch.setattr("time.time", lambda: w.t.timestamp())
    c = TestClient(Starlette(routes=api.routes))
    page = lambda: next(a for o in runtime.build_state()["orgs"] for t in o["topics"] for a in t["asks"] if a["id"] == KEY)       # noqa: E731
    assert "better" not in page()
    r = c.post("/api/summary/better", json={"ask": KEY, "asked": GOOD["ask"], "n": n(1)})
    assert r.status_code == 200 and r.json() == {"status": "asked", "better": {"state": "asked"}} and page()["better"] == {"state": "asked"}
    again(w, tick=False)
    assert page()["better"] == {"state": "asked"} and page()["options"][0]["label"] == GOOD["options"][0]["label"] and page()["state"] == "ask"
    w.at(w.sjc).tick(ORG)
    assert page()["better"] == {"fresh": True} and page()["options"][0]["label"] == "After three days"
    assert c.post("/api/summary/better", json={}).status_code == 400 and c.post("/api/summary/better", json={"ask": "s1@sjc:none"}).status_code == 404
