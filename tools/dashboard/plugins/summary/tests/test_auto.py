"""Auto on the operator's front page: one personal row says which session it is
and is the switch; what they write goes to that session and stands nowhere else."""
import pytest

from tools.dashboard.plugins.summary import auto, runtime
from tools.dashboard.plugins.summary.tests.test_say import A, p  # noqa: F401 - the fixture

DESIGN = "11111111-2222-4333-8444-555555555555"
ROW = {"on": True, "session": "s7@alpha", "org": A, "design": DESIGN}


@pytest.fixture
def w(p, monkeypatch):  # noqa: F811
    p.row, p.state = dict(ROW), "idle"
    monkeypatch.setattr(auto, "read", lambda: dict(p.row))
    monkeypatch.setattr(runtime, "session_state", lambda ref: p.state)
    p.auto = lambda: runtime.build_state().get("auto")
    p.write = lambda text, **kw: p.post("message", {"auto": True, "text": text, **kw})
    return p


def test_what_they_write_goes_to_auto_alone_and_its_answer_stands_there(w):
    a = w.auto()
    assert {k: a[k] for k in ("org", "to", "state", "design", "machine", "lines")} == {
        "org": A, "to": {"ref": "s7@alpha", "label": "Auto"}, "state": "idle", "design": DESIGN, "machine": "alpha", "lines": []}
    sent = w.write("What should I look at?", to={"ref": "s1@alpha"}, org="elsewhere", topic="p-desk").json()     # whatever the page says
    assert sent["delivered"] is True and w.out[-1][0] == "s7@alpha" and "What should I look at?" in w.out[-1][1] and f"graph ask reply {sent['id']}" in w.out[-1][1]
    answer = lambda: w.post(f"message/{sent['id']}/reply", {"text": "Only the opening hours."})  # noqa: E731
    assert answer().status_code == 404                                                                           # s1 is not Auto
    w.who = "s7"
    assert answer().json()["status"] == "ok"
    a = w.auto()
    assert [(x["who"], x["text"]) for x in a["lines"]] == [("you", "What should I look at?"), ("them", "Only the opening hours.")]
    o = runtime.build_state()["orgs"][0]
    assert o["messages"] == [] and "What should I" not in str(o)                                                 # in no organization
    assert a["seen_at"] is None and w.post("seen", {"ask": a["seen_key"], "at": a["lines"][-1]["at"], "org": A}).status_code == 200
    assert w.auto()["seen_at"] == a["lines"][-1]["at"]


def test_the_same_number_sends_once(w):
    n = "number-000001"
    first = w.write("Hello.", n=n).json()
    assert w.write("Hello.", n=n).json() == {**first, "repeat": True} and len(w.auto()["lines"]) == 1


def test_one_that_has_ended_is_said_and_nothing_goes_out(w):
    w.state = "ended"
    r = w.write("Are you there?")
    assert r.status_code == 409 and "has ended" in r.json()["error"] and w.out == [] and w.auto()["state"] == "ended"


@pytest.mark.parametrize("row", [{}, {**ROW, "on": False}, {**ROW, "on": "yes"}, {**ROW, "session": ""}, {**ROW, "session": "s7"}, {**ROW, "org": ""},
                                 {**ROW, "design": "../x"}, {**ROW, "design": DESIGN + "/full"}])
def test_off_or_half_filled_nothing_of_it_is_there(w, row):
    w.row = row
    assert w.auto() is None and w.write("Hello.").status_code == 404 and w.out == []


@pytest.mark.parametrize("opens, says", [(None, False), (False, False), ("yes", False), (1, False), (True, True)])
def test_the_front_page_opens_on_it_only_with_its_own_switch(opens, says):
    them = auto.who({**ROW, **({} if opens is None else {"opens": opens})})
    assert them["session"] == ROW["session"] and them.get("opens", False) is says
    assert auto.for_page(them, [], "idle", lambda k, r: [], lambda lines: {"lines": lines}).get("opens", False) is says


def test_what_they_dismissed_stays_away_until_something_new_is_said():
    row = {"place": dict(auto.PLACE), "text": "Hello", "at": "2026-12-22T21:00:00Z", "replies": [{"text": "Yes?", "at": "2026-12-22T21:05:00Z"}]}
    def lines(away, r=row):
        return auto.for_page(auto.who(ROW), [("k1", r)], "idle", lambda k, r: [{"at": r["at"], "who": "you"}], lambda l: {"lines": l}, away)["lines"]
    assert len(lines({})) == len(lines(None)) == len(lines({"away:msg:k1": "2026-12-22T21:04:00Z"})) == 1
    assert lines({"away:msg:k1": "2026-12-22T21:05:00Z"}) == []
    more = {**row, "replies": [*row["replies"], {"text": "One thing more", "at": "2026-12-22T21:09:00Z"}]}
    assert len(lines({"away:msg:k1": "2026-12-22T21:05:00Z"}, more)) == 1


def test_an_unreadable_row_takes_nothing_else_with_it(w, monkeypatch):
    monkeypatch.setattr(auto, "read", lambda: 1 / 0)
    s = runtime.build_state()
    assert s["auto"] == {"unreadable": True} and s["orgs"]           # which is not "switched off"

def test_no_session_can_make_itself_auto():
    from tools.graph import schemas, settings_ops
    assert schemas.declared_home("summary.auto") == "personal" and schemas.declared_session_writes("summary.auto") is None
    for org in (A, "personal"):
        with settings_ops.session_write(org), pytest.raises(settings_ops.ProtectedSettingError):
            settings_ops._guard_a_sessions_write("summary.auto", "auto", None)


def test_a_computer_that_does_not_know_auto_yet_lets_it_answer_and_shows_nothing(w, monkeypatch):
    """The kinds and the rules of messages.py as they were before Auto."""
    from tools.dashboard.plugins.summary import messages
    sent = w.write("Hello.").json()
    row = dict(runtime.message_service().current(A))[sent["key"]]
    assert row["place"]["kind"] in ("passage", "card", "line", "section", "overview", "better", "check", "closed")
    assert "passage" in messages.KINDS and w.out[-1][1].startswith("Message from the operator, written on their front page: Hello.")
    assert runtime.message_service().for_page(A, {}, lambda ref: "") == []
    assert runtime.message_service().reply(A, sent["id"], "s7@alpha", "Here I am.") == {"status": "ok"}
