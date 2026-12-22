import json
from pathlib import Path

import pytest

from tools.dashboard.plugins.summary import asks, runtime
from tools.dashboard.plugins.summary.page import integrate

GOOD = {"id": "q1", "section": "Lending rules", "ask": "Should overdue tools block new checkouts?", "why": "Four members have overdue tools.",
        "default": "coord",
        "options": [{"id": "coord", "label": "Block them", "then": {"title": "Turning the block on", "steps": ["a", "b"]}},
                    {"id": "author", "label": "Allow them", "then": {"title": "Leaving checkouts open", "quiet": True}}],
        "detail": [{"type": "facts", "id": "f", "title": "Facts", "items": [{"label": "x", "value": "y"}]}],
        "peek": {"label": "See", "block": "f"}}
BAD = {"id": "q2", "ask": "Check auto-abc12? And more?", "options": [{"id": "y", "label": "Yes"}], "default": "y"}


class Env:
    def __init__(self, live=True, review=None):
        self.store = runtime.MemoryAskStore()
        self.sent, self.notes, self.live, self.now = [], [], live, 1_800_000_000.0
        self.svc = asks.AskService(self.store, notify=lambda ref, t: self.notes.append(t) or True,
                                   deliver=self._deliver, reviewer=(lambda: review) if review else None,
                                   clock=lambda: self.now)

    def _deliver(self, ref, msg, cid):
        if self.live:
            self.sent.append(msg)
        return self.live

    def submit(self, raw):
        return self.svc.submit("autonomy", "s1", "s1@alpha", "Builder", raw, subject="s1@tag")


def test_fixed_checks_return_with_reasons_then_show_after_two():
    e = Env()
    r = e.submit(BAD)
    assert r["status"] == "returned" and r["returns"] == 1
    joined = " ".join(r["notes"])
    assert "one question" in joined and "--why" in joined and "'then'" in joined and "bead id" in joined
    assert e.notes and "sent back for another try (1/2)" in e.notes[0]
    assert e.submit(BAD)["returns"] == 2
    third = e.submit(BAD)                       # never lost: shown after two returns
    assert third["status"] == "shown"
    row = e.store.get("autonomy", "s1@tag:q2")
    assert row["state"] == "shown" and [h["state"] for h in row["history"]] == ["returned", "returned", "shown"]


def test_review_never_hides_an_ask():
    e = Env()
    assert e.submit(GOOD)["status"] == "review"
    e.svc.tick("autonomy")                      # no reviewer: shown on the fixed checks alone
    assert e.store.get("autonomy", "s1@tag:q1")["state"] == "shown"

    class Slow:
        def render(self, req):
            raise TimeoutError("slow")
    e2 = Env(review=Slow())
    e2.submit(GOOD)
    e2.svc.tick("autonomy")
    assert e2.store.get("autonomy", "s1@tag:q1")["state"] == "shown"


def test_owner_filter_keeps_other_machines_hands_off():
    e = Env()
    e.submit(GOOD)
    e.svc.tick("autonomy", owner="@other:")
    assert e.store.get("autonomy", "s1@tag:q1")["state"] == "review"


def test_answer_to_ended_session_waits_then_delivers_on_resume():
    e = Env(live=False)
    e.submit(GOOD)
    e.svc.tick("autonomy")
    out = e.svc.answer("autonomy", "s1@tag:q1", "coord", "", "op")
    assert out == {"status": "answered", "delivery": "waiting"}
    w = asks.shown_work(e.store.get("autonomy", "s1@tag:q1"), now=e.now)
    assert w["by"].startswith("Not delivered") and "isn't running" in w["note"] and w["state"] == "queued"
    e.live, e.now = True, e.now + 10_000
    e.svc.tick("autonomy")
    row = e.store.get("autonomy", "s1@tag:q1")
    assert row["answer"]["delivery"] == "delivered" and "graph ask progress q1" in e.sent[0]


def test_successor_adopts_and_receives_waiting_answer():
    e = Env(live=False)
    e.submit(GOOD)
    e.svc.tick("autonomy")
    e.svc.answer("autonomy", "s1@tag:q1", "coord", "", "op")
    e.live = True
    out = e.svc.adopt("autonomy", "s1@tag", "s2@alpha", "s2", allowed=lambda: True)   # s1 has ended
    assert out == {"status": "ok", "moved": 1, "delivered": 1}
    assert e.store.get("autonomy", "s1@tag:q1")["answer"]["to"] == "s2@alpha"


def test_receipt_moves_only_on_the_sessions_word_and_says_when_quiet():
    e = Env()
    e.submit(GOOD)
    e.svc.tick("autonomy")
    e.svc.answer("autonomy", "s1@tag:q1", "coord", "", "op")
    row = e.store.get("autonomy", "s1@tag:q1")
    assert asks.shown_work(row, now=e.now)["state"] == "queued"
    later = asks._ts(row["answer"]["delivered_at"]) + 11 * 60
    assert "hasn't said it started" in asks.shown_work(row, now=later)["note"]
    e.svc.progress("autonomy", "s1@tag:q1", step=2, by="Builder")
    w = e.store.get("autonomy", "s1@tag:q1")["answer"]["work"]
    assert w["state"] == "working" and [s["state"] for s in w["steps"]] == ["done", "active"]
    e.svc.progress("autonomy", "s1@tag:q1", failed="tests fail")
    w = e.store.get("autonomy", "s1@tag:q1")["answer"]["work"]
    assert w["state"] == "failed" and w["note"] == "Stopped: tests fail"
    e.svc.progress("autonomy", "s1@tag:q1", done=True)
    assert e.store.get("autonomy", "s1@tag:q1")["answer"]["work"]["state"] == "done"


def test_quiet_answer_is_done_at_once_and_revert_reopens():
    e = Env()
    e.submit(GOOD)
    e.svc.tick("autonomy")
    e.svc.answer("autonomy", "s1@tag:q1", "author", "", "op")
    assert e.store.get("autonomy", "s1@tag:q1")["answer"]["work"]["state"] == "done"
    out = e.svc.revert("autonomy", "s1@tag:q1")
    assert out == {"status": "reverted", "told_session": True} and "took back" in e.sent[-1]
    assert e.store.get("autonomy", "s1@tag:q1")["state"] == "shown"


def test_state_shows_questions_and_receipts_until_dismissed(monkeypatch):
    e = Env()
    monkeypatch.setattr(runtime, "_ASKS", e.svc)
    monkeypatch.setattr(runtime, "_overview_topic", lambda org, s: {})
    e.submit(GOOD)
    e.svc.tick("autonomy")
    s = runtime.build_state()
    t = s["orgs"][0]["topics"][0]
    assert s["version"] == "summary-view/6" and t["source"]["ref"] == "s1@alpha" and t["label"] == "Lending rules"
    a = t["asks"][0]
    assert a["id"] == "s1@tag:q1" and a["peek"]["block"] == "f" and a["options"][0]["then"]["title"]
    e.svc.answer("autonomy", "s1@tag:q1", "coord", "", "op")
    a = runtime.build_state()["orgs"][0]["topics"][0]["asks"][0]
    assert a["answer"]["option"] == "coord" and a["answer"]["work"]["title"] == "Turning the block on"
    e.svc.dismiss("autonomy", "s1@tag:q1")
    assert runtime.build_state()["orgs"][0]["topics"][0]["id"] == "quiet"


def test_integrate_refuses_unexpected_shapes_and_applies_the_three_edits():
    page = (Path(integrate.__file__).parent / "summary-view.html").read_text()
    assert page.count("<script>") == 1 and "dragging=true" in page and "function busy()" in page
    with pytest.raises(SystemExit):
        integrate.integrate("<div></div><script>nothing</script>", "x")


def test_a_step_waiting_on_the_operator_never_names_someone_else():
    e = Env()
    e.submit(GOOD)
    e.svc.tick("autonomy")
    e.svc.answer("autonomy", "s1@tag:q1", "coord", "", "op")
    e.svc.progress("autonomy", "s1@tag:q1", step=2, by="Builder", yours=True)
    row = e.store.get("autonomy", "s1@tag:q1")
    assert asks.shown_work(row, now=e.now + 3 * 3600)["by"] == "Waiting on you"
    e.svc.progress("autonomy", "s1@tag:q1", step=2)
    assert e.store.get("autonomy", "s1@tag:q1")["answer"]["work"]["by"] == ""


def test_adopt_needs_an_ended_session_or_a_handover():
    e = Env()
    e.submit(GOOD)
    out = e.svc.adopt("autonomy", "s1@tag", "s3@alpha", "s3", allowed=lambda: False)
    assert out["status"] == "refused" and e.store.get("autonomy", "s1@tag:q1")["session_ref"] == "s1@alpha"
    e.svc.handover("autonomy", "s1@tag", "s3")
    assert e.svc.adopt("autonomy", "s1@tag", "s3@alpha", "s3", allowed=lambda: False)["moved"] == 1
    assert e.svc.adopt("autonomy", "s1@tag", "s4@alpha", "s4", allowed=lambda: True)["moved"] == 1


def test_section_names_are_never_session_ids(monkeypatch):
    e = Env()
    monkeypatch.setattr(runtime, "_ASKS", e.svc)
    monkeypatch.setattr(runtime, "_overview_topic", lambda org, s: {})
    no_section = {k: v for k, v in GOOD.items() if k != "section"}
    e.svc.submit("autonomy", "auto-0101-000000", "auto-0101-000000@alpha", "auto-0101-000000", no_section,
                 subject="auto-0101-000000@tag")
    e.svc.submit("autonomy", "auto-0101-000000", "auto-0101-000000@alpha", "auto-0101-000000", no_section,
                 subject="auto-0101-000000@tag")
    e.svc.submit("autonomy", "auto-0101-000000", "auto-0101-000000@alpha", "auto-0101-000000", no_section,
                 subject="auto-0101-000000@tag")          # shown after two returns, still without a section
    e.svc.tick("autonomy")
    t = runtime.build_state()["orgs"][0]["topics"][0]
    assert (t["label"], t["title"]) == ("Untitled work", "Untitled work")
    monkeypatch.setattr(runtime, "_overview_topic", lambda org, s: {"_title": "Session summary surface: build"})
    t = runtime.build_state()["orgs"][0]["topics"][0]
    assert t["label"] == "Session summary surface" and "_title" not in t


def test_operator_phone_review_checks():
    """From the operator's phone (2026-12-22): a why over two lines, a missing
    or jargon-length section name, and a card with detail but no way in."""
    e = Env()
    long_why = dict(GOOD, id="q7", why="x " * 80)
    r = e.submit(long_why)
    assert r["status"] == "returned" and any("140 characters" in n for n in r["notes"])
    no_section = {k: v for k, v in GOOD.items() if k != "section"}
    r = e.submit(dict(no_section, id="q8"))
    assert any("--section" in n for n in r["notes"])
    r = e.submit(dict(GOOD, id="q9", section="The session summary surface project"))
    assert any("two or three plain words" in n for n in r["notes"])
    no_peek = {k: v for k, v in GOOD.items() if k != "peek"}
    e.submit(dict(no_peek, id="q10"))
    e.svc.tick("autonomy")
    shown = asks.page_ask(e.store.get("autonomy", "s1@tag:q10"), "s1@tag:q10")
    assert shown["peek"] == {"label": "More about this", "block": "f"}


def test_section_name_names_the_topic(monkeypatch):
    e = Env()
    monkeypatch.setattr(runtime, "_ASKS", e.svc)
    monkeypatch.setattr(runtime, "_overview_topic", lambda org, s: {"_title": "Something internal: build"})
    e.submit(GOOD)
    e.svc.tick("autonomy")
    t = runtime.build_state()["orgs"][0]["topics"][0]
    assert (t["label"], t["title"]) == ("Lending rules", "Lending rules")


OPEN = {"id": "feel", "section": "Lending desk", "ask": "How does the new checkout screen feel on your phone?",
        "why": "I'm holding the other two screens until you've tried it.", "open": True,
        "link": {"label": "Try the screen", "href": "/design/abc?machine=SJC"}}


def test_an_open_question_with_a_link_is_answered_in_their_own_words():
    from tools.dashboard.plugins.summary.tests.test_activity import _reviewer
    e = Env(review=_reviewer(needs_operator=False, risk="none"))      # never decided without them: there is no default
    import time
    e.now = time.time()
    assert e.submit(OPEN)["status"] == "review"
    e.svc.tick("autonomy")
    row = e.store.get("autonomy", "s1@tag:feel")
    assert row["state"] == "shown"
    card = asks.page_ask(row, "s1@tag:feel")
    assert card["open"] is True and card["options"] == [] and card["link"] == OPEN["link"]
    e.svc.answer("autonomy", "s1@tag:feel", "own-words", "Too many taps.", "op")
    assert "Too many taps." in e.sent[-1] and "--title" in e.sent[-1]


@pytest.mark.parametrize("change,why", [
    ({"options": GOOD["options"]}, "leave the options out"),
    ({"open": False}, "--open"),
    ({"link": {"label": "Try it", "href": "javascript:alert(1)"}}, "The link needs"),
    ({"link": {"label": "", "href": "/design/abc"}}, "The link needs"),
    ({"link": {"label": "See auto-abc12", "href": "/design/abc"}}, "bead id"),
])
def test_open_questions_and_links_are_checked(change, why):
    e = Env()
    r = e.submit({**OPEN, **change})
    assert r["status"] == "returned" and any(why in n for n in r["notes"]), r


def test_an_unsafe_link_never_reaches_the_page_even_after_the_last_return():
    e = Env()
    bad = {**OPEN, "link": {"label": "Try it", "href": "javascript:alert(1)"}}
    for _ in range(3):
        e.submit(bad)
    row = e.store.get("autonomy", "s1@tag:feel")
    assert row["state"] == "shown" and "link" not in asks.page_ask(row, "s1@tag:feel")


def test_an_open_question_is_never_reworded():
    import json
    import time

    from tools.summaryview.contract import RenderResult

    class Rewriter:
        def render(self, req):
            out = {"verdict": "return", "notes": ["name the page"], "needs_operator": True,
                   "cleaned": {"ask": "Should the screen stay as it is, or be rewritten?", "why": "changed", "options": []}}
            return RenderResult(output=json.dumps(out), renderer="r", model="m", latency_ms=3, cost_usd=0.0)
    e = Env(review=Rewriter())
    e.now = time.time()
    for _ in range(3):
        e.submit(OPEN)
        e.svc.tick("autonomy")
    row = e.store.get("autonomy", "s1@tag:feel")
    card = asks.page_ask(row, "s1@tag:feel")
    assert row["state"] == "shown" and card["ask"] == OPEN["ask"] and card["why"] == OPEN["why"]
    assert not row["review"]["edited"] and card["link"] == OPEN["link"]
    assert all(b["id"] != "original-wording" for b in card["detail"])
    assert "in your own words" in e.notes[0] and "cleaned-up" not in "".join(e.notes)


LONG = "Should the Tokens app open on a new Spend screen that shows what is running, what it costs, and has a stop button?"


def test_a_title_longer_than_80_comes_back_and_is_never_shown_longer():
    """The operator, about a seven-line title: "offensive to the reader"."""
    e = Env()
    r = e.submit({**GOOD, "ask": LONG})
    assert r["status"] == "returned" and any("never more than 80" in n for n in r["notes"])
    for _ in range(2):
        e.submit({**GOOD, "ask": LONG})
    card = asks.page_ask(e.store.get("autonomy", "s1@tag:q1"), "s1@tag:q1")
    assert len(card["ask"]) <= 80 and card["ask"].endswith("\u2026") and LONG.startswith(card["ask"][:-1])
    assert card["detail"][0]["body"] == [LONG]                      # nothing is lost


def test_the_librarians_own_version_obeys_the_same_rule():
    a = asks.normalize(GOOD)
    assert asks.apply_cleaned(a, {"ask": LONG, "why": "short"})["ask"] == GOOD["ask"]
    assert asks.apply_cleaned(a, {"ask": "Block overdue tools?"})["ask"] == "Block overdue tools?"


def test_what_a_card_says_after_an_answer_is_a_title_too():
    e = Env()
    opts = [{**GOOD["options"][0], "then": {"title": "x" * 81}}, GOOD["options"][1]]
    assert any("too long for a title" in n for n in e.submit({**GOOD, "options": opts})["notes"])
    opts[0]["then"] = {"title": "Turning it on", "done": "y" * 81}
    assert any("too long for a title" in n for n in e.submit({**GOOD, "options": opts})["notes"])
