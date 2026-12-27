"""`graph ask check`: what the librarian says of a question that gets no card.
Every question here is invented."""
from __future__ import annotations

import argparse
import json
import time

import pytest

from tools.dashboard.plugins.summary import asks, updates
from tools.dashboard.plugins.summary.entrypoints import api, cli
from tools.dashboard.plugins.summary.tests.test_asks import Env
from tools.dashboard.plugins.summary.tests.test_authz import OPERATOR, SESSION, client
from tools.summaryview.contract import RenderResult

OPTIONS = [{"id": "red", "label": "Red", "then": {"title": "Painting the shed red"}}, {"id": "blue", "label": "Blue", "then": {"title": "Painting it blue"}}]
Q = {"ask": "Which color should the shed get?", "why": "The paint is ordered on Monday.", "options": OPTIONS}


class Reader:
    def __init__(self, *replies):
        self.replies, self.got = list(replies) or [{}], []

    def render(self, req):
        self.got.append(req)
        said = self.replies[min(len(self.got), len(self.replies)) - 1]
        if isinstance(said, Exception):
            raise said
        out = said if isinstance(said, str) else json.dumps({"verdict": "ok", "needs_operator": True, "answers_differ": True, "risk": "none", **said})
        return RenderResult(output=out, renderer="r", model="m", latency_ms=1, cost_usd=0.0)


def env(*replies):
    r = Reader(*replies)
    e = Env(review=r)
    e.now = time.time()
    e.reader, e.seen = r, []
    e.svc.on_review = lambda **kw: e.seen.append(kw)
    return e


def test_a_clear_question_is_read_once_and_leaves_no_trace():
    e = env()
    assert e.svc.check("autonomy", Q) == {"status": "clear", "notes": []}
    assert len(e.reader.got) == 1 and not e.notes and not e.seen and not e.svc.current("autonomy")
    card = json.loads(e.reader.got[0].new_markdown)
    assert "section" not in card and "default" not in card and [o["then"] for o in card["options"]] == ["Painting the shed red", "Painting it blue"]
    assert e.reader.got[0].primer == asks.REVIEW_PRIMER + asks.NO_CARD


def test_without_answers_it_is_an_open_question():
    e = env()
    assert e.svc.check("autonomy", {"ask": "What would you change in the shed?", "if_nothing": "It is painted as drawn."})["status"] == "clear"
    assert json.loads(e.reader.got[0].new_markdown)["open"] is True


def test_an_open_question_says_what_happens_when_the_answer_is_nothing():
    e = env()
    said = e.svc.check("autonomy", {"ask": "What would you change in the shed?"})
    assert said["status"] == "unclear" and "--if-nothing" in said["notes"][0] and not e.reader.got
    out = e.submit({"id": "o", "section": "Shed", "ask": "What would you change in the shed?", "why": "It is the drawing.", "open": True})
    assert out["status"] == "returned" and "--if-nothing" in out["notes"][0]


SAME = [OPTIONS[0], {"id": "dark", "label": "Dark red", "then": {"title": "Painting the shed, red."}}]


def test_two_answers_that_lead_to_the_same_are_returned_without_a_reading():
    e = env()
    said = e.svc.check("autonomy", {**Q, "options": SAME})
    assert said["status"] == "unclear" and "'Red' and 'Dark red' lead to the same" in said["notes"][0] and not e.reader.got
    out = e.submit({**Q, "id": "s", "section": "Shed", "default": "red", "options": SAME})
    assert out["status"] == "returned" and "lead to the same" in out["notes"][0]
    steps = [{**SAME[0], "then": {**SAME[0]["then"], "steps": ["Buy red paint"]}}, {**SAME[1], "then": {**SAME[1]["then"], "steps": ["Buy dark paint"]}}]
    assert e.svc.check("autonomy", {**Q, "options": steps})["status"] == "clear"


def test_the_two_checks_never_hold_back_what_only_they_decide():
    e = env()
    assert e.svc.check("autonomy", {**Q, "ask": "Delete the old loans?", "options": SAME})["status"] == "clear"
    assert e.svc.check("autonomy", {"ask": "Who should get access to the shed?"})["status"] == "clear"


def test_what_is_wrong_comes_back_in_at_most_two_sentences():
    said = env({"verdict": "return", "notes": ["Name the shed.", "Say what a yes changes.", "Third."]}).svc.check("autonomy", Q)
    assert said == {"status": "unclear", "notes": ["Name the shed.", "Say what a yes changes."]}


def test_an_answer_that_leads_to_nothing_is_named_without_a_reading():
    e = env()
    said = e.svc.check("autonomy", {**Q, "options": [OPTIONS[0], {"id": "blue", "label": "Blue"}]})
    assert said["status"] == "unclear" and "'Blue'" in said["notes"][0] and not e.reader.got


NOT_NEEDED = {"needs_operator": False, "answers_differ": False, "reason": "Both answers lead to the same work."}


def test_not_needed_takes_two_readings_as_for_a_card():
    e = env(NOT_NEEDED)
    said = e.svc.check("autonomy", Q)
    assert said["status"] == "unclear" and "Both answers lead to the same work." in said["notes"][0] and len(e.reader.got) == 2
    assert e.reader.got[1].primer.endswith(asks.NO_CARD)
    assert env(NOT_NEEDED, {}).svc.check("autonomy", Q)["status"] == "clear"


@pytest.mark.parametrize("ask, why", [
    ("Move the shed to the larger plot?", "It costs $40 more a month."), ("Publish the shed's opening hours?", "They are listed nowhere."),
    ("Delete the loans older than five years?", "There are 4,000."), ("Give volunteers access to the shed at night?", "Today only two have it.")],
    ids=["money", "publishing", "deleting", "access"])
def test_what_only_they_decide_is_never_called_unnecessary(ask, why):
    assert env(NOT_NEEDED).svc.check("autonomy", {**Q, "ask": ask, "why": why})["status"] == "clear"


@pytest.mark.parametrize("reply", [TimeoutError("slow"), "not json"])
def test_a_librarian_that_fails_says_that_nothing_was_checked(reply):
    said = env(reply).svc.check("autonomy", Q)
    assert said["status"] == "away" and said["notes"]


def test_without_a_librarian_or_past_the_limit_it_says_so_and_cards_keep_their_readings():
    assert Env().svc.check("autonomy", Q)["status"] == "away"
    e, kept = env(), []
    e.svc.reserve = lambda org, **kw: kept.append(kw) or (False, "today's last 30 reviews are kept for questions")
    said = e.svc.check("autonomy", Q)
    assert said == {"status": "away", "notes": ["today's last 30 reviews are kept for questions"]} and not e.reader.got
    assert kept == [{"keep": updates.QUESTIONS_KEEP}]


def test_the_route_answers_only_a_session_of_an_organization_on_the_page(monkeypatch):
    c, e = client(SESSION, monkeypatch)
    assert c.post("/api/summary/ask/check", json=Q).status_code == 401      # no bearer of a session
    monkeypatch.setattr(api, "_caller_session", lambda request: ("s1", "autonomy"))
    e.svc.reviewer = lambda org: Reader()
    r = c.post("/api/summary/ask/check", json=Q)
    assert r.status_code == 200 and r.json() == {"status": "clear", "notes": []}
    assert c.post("/api/summary/ask/check", json=[]).status_code == 400
    monkeypatch.setattr(api, "_caller_session", lambda request: ("s9", "otherorg"))
    assert c.post("/api/summary/ask/check", json=Q).status_code == 403


def test_the_operator_has_no_use_for_it(monkeypatch):
    c, _ = client(OPERATOR, monkeypatch)
    assert c.post("/api/summary/ask/check", json=Q).status_code in (401, 403)


def test_a_slow_librarian_is_not_waited_for(monkeypatch):
    c, e = client(SESSION, monkeypatch)
    monkeypatch.setattr(api, "_caller_session", lambda request: ("s1", "autonomy"))
    monkeypatch.setattr(api, "CHECK_WAIT_S", 0.05)
    e.svc.check = lambda org, raw: time.sleep(0.3) or {"status": "clear", "notes": []}
    said = c.post("/api/summary/ask/check", json=Q).json()
    assert said["status"] == "away" and "did not answer" in said["notes"][0]


def run(monkeypatch, capsys, reply, *argv):
    sent = []
    monkeypatch.setattr(cli, "_api", lambda: lambda m, p, b=None: sent.append((m, p, b)) or reply)
    p = argparse.ArgumentParser()
    cli.register(p.add_subparsers())
    a = p.parse_args(["ask", *argv])
    a.func(a)
    return sent, capsys.readouterr().out


def test_the_command_sends_the_question_and_prints_the_answer(monkeypatch, capsys):
    sent, out = run(monkeypatch, capsys, {"status": "unclear", "notes": ["Name the shed."]}, "check", "Paint it?", "--why", "Monday", "--option", "y=Yes",
                    "--then", "y=Painting it")
    assert sent[0][:2] == ("POST", "/api/summary/ask/check") and sent[0][2]["ask"] == "Paint it?" and sent[0][2]["options"][0]["then"]["title"] == "Painting it"
    assert "not clear" in out and "Name the shed." in out
    assert "NOT CHECKED" in run(monkeypatch, capsys, {"status": "away", "notes": ["the daily limit"]}, "check", "Paint it?")[1]
    assert run(monkeypatch, capsys, {"status": "clear", "notes": []}, "check", "Paint it?")[1].startswith("clear")


def test_an_older_command_that_sends_it_as_a_card_puts_none_up():
    e = env()
    for raw in ({**Q, "section": "Shed", "default": "red"}, {"open": True, "section": "Shed"}):
        out = e.submit({"id": "c", "why": "x", **raw, "ask": "check Which color should the shed get?"})
        assert out["status"] == "rejected" and "worktree sync" in out["error"]
    assert not e.svc.current("autonomy")
