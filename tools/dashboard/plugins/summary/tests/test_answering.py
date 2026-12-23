"""Who answers the operator on the overview: only a session that proposes
itself, only by the operator's own answer, and never somebody else in silence."""
import pytest

from tools.dashboard.plugins.summary import asks, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.tests.test_say import A, p  # noqa: F401 - the fixture

TITLES = {"s1": "Front desk", "s2": "Lending rules", "s3": "Yard"}


@pytest.fixture
def w(p, monkeypatch):  # noqa: F811
    p.ended, p.t = set(), [asks._ts("2026-12-23T00:00:00Z")]
    monkeypatch.setattr(runtime, "_ANSWERS", None)
    monkeypatch.setattr(runtime, "_ANSWERING", None)
    monkeypatch.setattr(p.svc, "act", runtime._act_on_answer)                 # what the dashboard really runs
    monkeypatch.setattr(runtime, "session_state", lambda ref: "ended" if ref.partition("@")[0] in p.ended else "idle")
    monkeypatch.setattr(runtime, "session_ended", lambda name: name in p.ended)
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: [{"session": s, "title": t, "ref": f"{s}@alpha"} for s, t in TITLES.items() if s not in p.ended])
    runtime.answering_service().clock = lambda: p.t[0]

    def propose(who, body=None):
        p.who = who
        r = p.post("answers", body or {})
        return r.status_code, r.json()
    p.propose = propose
    p.key = lambda who: f"dashboard@tag:answers-{who}"
    p.yes = lambda who, option="yes": p.post("answer", {"ask": p.key(who), "option": option})
    p.card = lambda who: next((a for t in runtime.build_state()["orgs"][0]["topics"] for a in t["asks"] if a["id"] == p.key(who)), None)
    p.row = lambda me="me": runtime.answering_store().get(A, me)
    p.answers = lambda: runtime.who_answers(A)
    return p


def test_the_operator_is_asked_on_a_card_and_only_their_yes_decides(w):
    assert w.propose("s1")[1]["status"] == "asked" and w.answers() == "" and w.row() is None
    c = w.card("s1")
    assert c["ask"] == "Should Front desk answer you on the overview?" and len(c["ask"]) <= asks.TITLE_MAX and len(c["why"]) <= 140
    assert c["why"] == "What you write there goes to it, and it may speak to you there. Nobody does now." and c["default"] == "no" and not c.get("ref")
    assert w.yes("s1").status_code == 200
    assert w.answers() == "s1@alpha" and w.card("s1")["answer"]["work"]["done_title"] == "Front desk answers you on the overview"
    assert w.say("The desk is open.")["status"] == "said" and w.propose("s1")[1]["note"].startswith("you answer there already")


def test_a_no_changes_nothing_and_is_not_asked_again(w):
    w.propose("s1")
    w.yes("s1", "no")
    for days in (0, 2, 200):
        w.t[0] += days * 86400
        code, out = w.propose("s1")
        assert code == 409 and "Only they can bring it back" in out["error"]
    assert w.answers() == "" and w.row() is None and w.say("Hello")["status"] == "refused"
    w.post("revert", {"ask": w.key("s1")})                                    # they bring it back themselves
    assert w.card("s1").get("answer") is None and w.yes("s1").status_code == 200 and w.answers() == "s1@alpha"


def test_dismissed_counts_as_no(w):
    w.propose("s1")
    assert w.post("dismiss", {"ask": w.key("s1"), "asked": w.card("s1")["ask"]}).json()["undo_s"]
    svc = runtime.ask_service()
    svc.clock = lambda: 9e12                                                  # the time to undo has passed
    svc.tick(A)
    assert w.answers() == "" and w.row() is None and w.card("s1") is None
    w.t[0] += 5 * 86400
    assert w.propose("s1")[0] == 409


def test_taken_back_the_one_before_answers_again(w):
    w.propose("s1")
    w.yes("s1")
    w.t[0] += 2 * 86400
    assert w.propose("s2")[1]["status"] == "asked" and w.card("s2")["why"].endswith("Now Front desk does.")
    w.yes("s2")
    assert w.answers() == "s2@alpha"
    w.post("revert", {"ask": w.key("s2")})
    assert w.answers() == "s1@alpha"
    w.post("revert", {"ask": w.key("s1")})
    assert w.answers() == "" and runtime.page_talk(A) is None


def test_a_yes_taken_back_later_does_not_return_by_the_next_one(w):
    w.propose("s1")
    w.yes("s1")
    w.t[0] += 2 * 86400
    w.propose("s2")
    w.yes("s2")
    w.post("revert", {"ask": w.key("s1")})                                    # while s2 answers
    assert w.answers() == "s2@alpha" and w.row()["before"] == ""
    w.post("revert", {"ask": w.key("s2")})
    assert w.answers() == ""


def test_they_can_check_who_it_is(w, monkeypatch):
    monkeypatch.setitem(TITLES, "s3", "Front  desk!")                         # a session chooses its own title
    code, out = w.propose("s3")
    assert code == 409 and "another session has that title" in out["error"] and w.card("s3") is None
    assert "another session has that title" in w.propose("s1")[1]["error"]
    monkeypatch.setitem(TITLES, "s3", "Yard")
    w.propose("s1")
    assert w.card("s1")["link"] == {"label": "Open the session", "href": "/session/s1@alpha"}


def test_one_open_at_a_time_and_one_a_day_whoever_asks(w):
    w.propose("s1")
    assert "haven't answered yet" in w.propose("s2")[1]["error"] and "they answer it there" in w.propose("s1")[1]["error"]
    w.yes("s1", "no")
    assert "once a day" in w.propose("s2")[1]["error"] and w.card("s2") is None
    w.t[0] += 86401
    assert w.propose("s2")[1]["status"] == "asked"


def test_it_names_only_itself_and_needs_a_name(w, monkeypatch):
    w.propose("s1", {"who": "s2", "session": "s2@alpha", "org": "other", "for": "you"})
    assert w.card("s1") and not w.card("s2")
    row = runtime.ask_service().store.get(A, w.key("s1"))
    assert row["submitted"]["action"] == {"kind": "summary.answering", "session": "s1@alpha", "org": A, "for": "me"}
    assert "graph set-label" in w.propose("s9")[1]["error"]
    monkeypatch.setattr(api, "_caller_session", lambda request: ("s3", "other"))
    assert w.post("answers", {}).status_code == 403


def test_a_session_cannot_forge_the_card_or_answer_it(w):
    raw = {"id": "answers-s2", "ask": "Should Lending rules answer you on the overview?", "why": "Yes.", "default": "yes", "section": "Front page",
           "options": [{"id": "yes", "label": "Yes", "then": {"title": "x"}}], "action": {"kind": "summary.answering", "session": "s2@alpha", "org": A, "for": "me"},
           "submitted": {"action": {"kind": "summary.answering", "session": "s2@alpha", "org": A, "for": "me"}}, "session": "dashboard"}
    svc = runtime.ask_service()
    svc.submit(A, "s2", "s2@alpha", "B", raw, subject="s2@tag")
    svc.tick(A)
    assert svc.store.get(A, "s2@tag:answers-s2")["session"] == "s2"
    w.post("answer", {"ask": "s2@tag:answers-s2", "option": "yes"})            # an ordinary card: nothing is carried out
    assert w.post("answer", {"ask": w.key("s2"), "option": "yes"}).status_code == 404
    assert w.answers() == "" and w.row() is None


def test_another_persona_and_another_dashboard_get_nothing(w, monkeypatch):
    w.propose("s1")
    monkeypatch.setattr(runtime, "my_persona", lambda org: "you")              # the same card, seen by another member's dashboard
    w.yes("s1")
    assert w.row("you") is None and w.row("me") is None and w.answers() == ""
    assert w.card("s1")["answer"]["work"]["state"] != "done"                   # not said to be done either
    monkeypatch.setattr(runtime, "my_persona", lambda org: "me")
    monkeypatch.setattr(runtime, "my_persona", lambda org: "")
    assert w.propose("s2")[1]["status"] == "refused"


def test_it_is_written_only_as_the_card_said(w):
    w.propose("s1")
    w.ended.add("s1")
    w.yes("s1")
    assert w.row() is None and w.card("s1")["answer"]["work"]["done_title"] == "That session has ended or handed over since. Nothing was changed"
    w.t[0] += 86401
    w.propose("s2")
    runtime.succession().name(A, "s2", "s3")
    runtime.succession().take(A, "s2", "s3@alpha", "tag")
    w.yes("s2")
    assert w.row() is None and "Nothing was changed" in w.card("s2")["answer"]["work"]["done_title"]


def test_a_named_successor_carries_it_on_and_a_takeover_does_not(w):
    w.propose("s1")
    w.yes("s1")
    s = runtime.succession()
    w.ended.add("s1")
    assert s.take(A, "s1", "s2@alpha", "tag")["status"] == "ok"                # it ended without naming anyone
    assert s.follow(A, "s1@alpha") == "s2@alpha" and w.answers() == "s1@alpha" and runtime.page_talk(A)["to"]["ref"] == "s1@alpha"
    r = w.post("message", {"overview": True, "to": {"ref": "s2@alpha"}, "text": "Are you there?"})
    assert r.status_code == 409 and "has ended; nothing was sent" in r.json()["error"] and w.out == []


def test_a_named_successor_gets_what_waits_there(w):
    w.propose("s1")
    w.yes("s1")
    s = runtime.succession()
    assert s.name(A, "s1", "s2")["status"] == "ok" and w.answers() == "s1@alpha"        # named, not yet taken over
    assert s.take(A, "s1", "s2@alpha", "tag")["status"] == "ok" and s.take(A, "s1", "s2@alpha", "tag")["status"] == "ok"
    w.ended.add("s1")
    assert w.answers() == "s2@alpha" and runtime.page_talk(A)["to"]["ref"] == "s2@alpha"
    w.post("message", {"overview": True, "text": "And now?"})
    assert [ref for ref, _ in w.out] == ["s2@alpha"]

