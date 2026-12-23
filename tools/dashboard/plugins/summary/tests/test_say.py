"""What a session says on the front page, by command (OD-117)."""
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth, server  # noqa: F401  (server first: its import resets the process's signer)
from tools.dashboard.plugins.summary import asks, librarian, runtime, say, seen
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.entrypoints.schemas import ANSWERING_SET_ID, SAY_SET_ID
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, Env
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401  (the signed-organization fixture)
from tools.graph import settings_ops

A = "autonomy"


@pytest.fixture
def p(monkeypatch):
    """The page over in-memory stores; s1 answers here, and time moves a second at a time."""
    e, clock = Env(), [0]

    def now():
        clock[0] += 1
        return f"2026-12-23T00:{clock[0] // 60:02d}:{clock[0] % 60:02d}Z"
    e.now = asks._ts("2026-12-23T00:00:00Z")
    monkeypatch.setattr(asks, "now_iso", now)
    monkeypatch.setattr(runtime, "MOCK", True)
    for name, v in (("_ASKS", e.svc), ("_SEEN", seen.SeenBook(seen.MemorySeenStore())), ("_SUCCESSION", None), ("_MESSAGES", None), ("_SAY", None), ("_ANSWERING", None), ("_ASKED", None)):
        monkeypatch.setattr(runtime, name, v)
    monkeypatch.setattr(runtime, "_overview_topic", lambda o, s: {})
    monkeypatch.setattr(runtime, "machine_label", lambda: "alpha")
    monkeypatch.setattr(librarian, "machine_tag", lambda: "tag")
    e.out = []
    monkeypatch.setattr(runtime, "deliver", lambda ref, text, cid: e.out.append((ref, text)) or True)
    monkeypatch.setattr(api, "MOCK", False)
    e.who = "s1"
    monkeypatch.setattr(api, "_caller_session", lambda request: (e.who, A))
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid"))
    http = TestClient(Starlette(routes=api.routes))
    e.post = lambda path, body: http.post("/api/summary/" + path, json=body)
    e.get = lambda path: http.get("/api/summary/" + path)
    e.say = lambda text, **kw: e.post("say", {"text": text, **kw}).json()
    e.talk = lambda: runtime.build_state()["orgs"][0].get("talk")
    e.lines = lambda: [(x["who"], x["text"]) for x in e.talk()["lines"]]
    runtime.answering_store().write(A, "me", {"session": "s1@alpha", "at": "x"})
    return e


def test_a_sentence_and_what_they_write_are_one_conversation(p):
    assert p.say("The desk opens on Saturday.", more="Two rules are still open.")["status"] == "said"
    assert p.post("message", {"overview": True, "to": {"ref": "anyone@x"}, "text": "Which two?"}).json()["delivered"] is True
    assert p.out[-1][0] == "s1@alpha" and p.out[-1][1].startswith("Which two?\n") and "graph say" in p.out[-1][1]       # whatever the page says
    assert p.say("Late returns, and Sundays.")["status"] == "said"
    assert p.lines() == [("them", "The desk opens on Saturday."), ("you", "Which two?"), ("them", "Late returns, and Sundays.")]
    t = p.talk()
    assert t["to"]["ref"] == "s1@alpha" and t["lines"][0]["more"] == "Two rules are still open." and t["lines"][1]["state"] == "delivered"
    assert runtime.build_state()["orgs"][0]["messages"] == []                                                         # not among the notes on cards


def test_a_line_they_have_not_seen_can_be_replaced_and_a_seen_one_stays(p):
    assert set(p.say("First.")) == {"status", "id"}                                  # nothing about whether anything was seen
    assert p.say("Better first.", how="instead")["status"] == "said" and p.lines() == [("them", "Better first.")]
    p.say("Second.")
    t = p.talk()
    assert t["seen_at"] is None and p.post("seen", {"ask": t["seen_key"], "at": t["lines"][-1]["at"]}).status_code == 200
    assert p.talk()["seen_at"] == t["lines"][-1]["at"]
    p.say("Third.", how="instead")
    assert p.lines() == [("them", "Better first."), ("them", "Second."), ("them", "Third.")]
    assert p.post("seen", {"ask": "say:nobody@tag:overview", "at": "2026-12-23T00:00:00Z"}).status_code == 404


def test_a_session_learns_yes_or_no_about_its_own_newest_line_and_nothing_else(p, monkeypatch):
    """Allowed by the rule on personal settings (auto-nnfty) under exactly these conditions."""
    ask = lambda q="": p.get("say/seen" + q).json()  # noqa: E731
    p.submit(GOOD)
    p.svc.tick(A)
    assert ask() == {"seen": None}
    p.say("First.")
    assert ask() == {"seen": False}
    t = p.talk()
    p.post("seen", {"ask": t["seen_key"], "at": t["lines"][-1]["at"]})
    assert ask() == {"seen": True} and ask("?on=q1") == {"seen": None}
    p.say("Second.")
    assert ask() == {"seen": False}
    p.who = "s2"                                            # another session, whatever it asks for
    for q in ("", "?session=s1", "?on=q1", "?on=s1:q1", "?on=s1@tag:overview", "?on=overview"):
        assert ask(q) == {"seen": None}, q
    monkeypatch.setattr(api, "_caller_session", lambda request: ("s1", "other"))            # that name in another organization
    assert ask() == {"seen": None}


def test_the_command_waits_until_the_last_line_was_seen(monkeypatch, capsys):
    from tools.dashboard.plugins.summary.entrypoints import cli
    calls, seen_now = [], [False]
    monkeypatch.setattr(cli, "_api", lambda: lambda m, path, body=None: calls.append((m, path, body)) or ({"seen": seen_now[0]} if m == "GET" else {"status": "said"}))

    def say_it(**kw):
        cli.cmd_say(SimpleNamespace(**{**dict(text="Done.", more=None, on=None, read=None, instead=False, also=False), **kw}))
        return capsys.readouterr().out
    with pytest.raises(SystemExit):
        say_it()
    assert "--instead" in capsys.readouterr().out and [c[0] for c in calls] == ["GET"]
    assert "replaces" in say_it(instead=True) and calls[-1][2]["how"] == "instead"
    assert "still unseen above it" in say_it(also=True) and calls[-1][2]["how"] == ""
    seen_now[0] = True
    assert "they had seen" in say_it()


def test_only_the_one_who_answers_speaks_on_the_overview_and_only_its_own_on_a_card(p):
    p.submit(GOOD)
    p.svc.tick(A)
    p.who = "s2"
    r = p.post("say", {"text": "Me too."})
    assert r.status_code == 403 and "only the session that answers" in r.json()["error"]
    assert p.post("say", {"text": "On their card.", "on": "q1"}).status_code == 404
    p.who = "s1"
    assert p.say("About the tools.", on="q1")["status"] == "said" and p.lines() == []
    assert p.say("On the overview.")["status"] == "said"                                                              # each place on its own
    runtime.answering_store().write(A, "me", {"session": "", "at": "x"})
    assert p.talk() is None and p.post("message", {"overview": True, "to": {}, "text": "Anyone?"}).status_code in (400, 404)


def test_the_words_come_back_once_and_are_never_lost(p):
    r = p.say("See /graph/abc-1", more="x" * 281)
    assert r["status"] == "returned" and len(r["notes"]) == 2 and p.lines() == []
    assert p.say("word " * 60)["status"] == "said" and len(p.talk()["lines"][0]["text"]) <= say.TEXT_MAX
    assert p.say("")["status"] == "rejected" and p.say("Long.", read="x" * 20_001)["status"] == "rejected" and len(p.lines()) == 1
    assert p.say("The whole comparison is ready.", read="| a | b |\n")["status"] == "said"
    on = p.talk()["lines"][-1]["read_on"]
    assert runtime.say_service().reads.get(A, on)["text"] == "| a | b |" and "| a |" not in str(runtime.say_service().store.rows(A))
    for i in range(60):
        p.say(f"Line {i}.")
    assert len(runtime.say_service().store.get(A, "s1@tag")["lines"]) == say.KEPT


def test_the_conversation_goes_on_with_whoever_carries_on(p, monkeypatch):
    p.say("I hand over now.")
    runtime.succession().store.write(A, "s1@tag", {"ref": "s1@alpha", "to": "s2@alpha", "taken_at": "2026-12-23T00:00:09Z", "tag": "tag", "by_name": True})
    assert p.talk()["to"]["ref"] == "s2@alpha" and p.lines() == [("them", "I hand over now.")]
    p.who = "s2"
    assert p.say("I have it.")["status"] == "said" and [x[1] for x in p.lines()] == ["I hand over now.", "I have it."]
    p.post("message", {"overview": True, "to": {}, "text": "Good."})
    assert p.out[-1][0] == "s2@alpha"


def test_answering_a_message_by_its_id_is_the_same_thing(p):
    p.post("message", {"overview": True, "to": {}, "text": "When?"})
    mid = p.talk()["lines"][0]["id"].rpartition(":")[2]
    assert p.post(f"message/{mid}/reply", {"text": "On Saturday."}).json()["status"] == "ok"
    assert p.lines() == [("you", "When?"), ("them", "On Saturday.")]


def test_another_members_answerer_and_words_are_never_read_here(org, monkeypatch):  # noqa: F811
    """Rows count only when signed for this dashboard's operator, so two people of
    one organization each see their own box and their own exchange."""
    monkeypatch.setattr(runtime, "MOCK", False)
    for name in ("_SUCCESSION", "_MESSAGES", "_SAY", "_ANSWERING"):
        monkeypatch.setattr(runtime, name, None)
    monkeypatch.setattr(server, "_org_operator_persona", lambda o: org.member.public_hex)
    monkeypatch.setattr(runtime, "session_state", lambda ref: "idle")
    monkeypatch.setattr(runtime, "live_session_rows", lambda o: [])
    row = {"session": "theirs@beta", "at": "2026-12-23T00:00:00Z"}
    org.signer["as"] = org.other.public_hex
    settings_ops.upsert_by_key(ANSWERING_SET_ID, 1, org.other.public_hex, row, org=ORG)
    with pytest.raises(settings_ops.SettingsSignerRefused):                         # nor can they write the row that is mine
        settings_ops.upsert_by_key(ANSWERING_SET_ID, 1, org.member.public_hex, row, org=ORG)
    settings_ops.upsert_by_key(SAY_SET_ID, 1, "theirs@b", {"ref": "theirs@beta", "lines": []}, org=ORG)
    org.signer["as"] = org.member.public_hex
    assert runtime.who_answers(ORG) == "" and runtime.page_talk(ORG) is None and runtime.say_service().store.rows(ORG) == []


@pytest.mark.parametrize("row,want", [
    ({"state": "ACTIVE", "attention": "idle"}, "idle"), ({"state": "ACTIVE", "attention": "tool_running"}, "working"), ({"state": "ACTIVE", "attention": "idle", "blocked": "full"}, "full"),
    ({"state": "ENDED"}, "ended"), (None, "ended")])
def test_what_the_session_can_do_with_a_message(monkeypatch, row, want):
    from tools.dashboard import remote_api
    from tools.dashboard.dao import dashboard_db
    monkeypatch.setattr(dashboard_db, "get_session", lambda n: row)
    monkeypatch.setattr(remote_api, "resolve", {"here": None, "there": (remote_api.FLEET, "PUB")}.get)
    assert runtime.session_state("s1@here") == want
    d = {"activity": (row or {}).get("attention"), "blocked": (row or {}).get("blocked")} if want not in ("ended",) else None
    up = SimpleNamespace(latest=lambda: {"s1@PUB": d} if d else {}, connected=lambda pub: True)
    monkeypatch.setattr(server, "_remote_subscriptions", up)
    assert runtime.session_state("s1@there") == want
    monkeypatch.setattr(server, "_remote_subscriptions", SimpleNamespace(latest=dict, connected=lambda pub: False))
    assert runtime.session_state("s1@there") == "away"


def test_a_synced_row_tells_the_open_page():
    at = lambda s: SimpleNamespace(set_id=s)  # noqa: E731
    assert runtime.page_sets([at(SAY_SET_ID), at("something.else"), at(SAY_SET_ID)], False) == [SAY_SET_ID]
    assert runtime.page_sets([], False) == [] and SAY_SET_ID in runtime.page_sets([], True)


def test_lines_are_counted_by_the_server_and_keep_their_order_whatever_the_clock_says(p, monkeypatch):
    for text in ("One.", "Two.", "Three."):
        p.say(text)
    monkeypatch.setattr(asks, "now_iso", lambda: "2020-01-01T00:00:00Z")            # a clock set back
    p.say("Four.")
    assert [(x["n"], x["text"]) for x in p.talk()["lines"]] == [(1, "One."), (2, "Two."), (3, "Three."), (4, "Four.")]
    p.say("Four, better.", how="instead")
    assert [x["n"] for x in p.talk()["lines"]] == [1, 2, 3, 5] and runtime.say_service().store.get(A, "s1@tag")["n"] == 5       # a number is never used twice


def test_a_message_says_which_question_was_showing(p):
    p.post("message", {"overview": True, "text": "The second one.", "showing": {"ask": "s1@tag:q1", "revision": "2026-12-23T00:00:01Z"}})
    p.post("message", {"overview": True, "text": "And this?", "showing": {"ask": "../x"}})
    rows = [r for _k, r in sorted(runtime.message_service().store.rows(A), key=lambda kv: kv[1]["at"])]
    assert rows[0]["showing"] == {"ask": "s1@tag:q1", "revision": "2026-12-23T00:00:01Z"} and "showing" not in rows[1]


def _card(p, key="s1@tag:q1"):
    return next(a for t in runtime.build_state()["orgs"][0]["topics"] for a in t["asks"] if a["id"] == key)


def test_a_card_has_a_conversation_and_talking_does_not_answer_its_question(p):
    p.submit(GOOD)
    p.svc.tick(A)
    key = "s1@tag:q1"
    assert "talk" not in _card(p)
    question = _card(p, key)["ask"]
    r = p.post("message", {"to": {"ref": "s1@alpha"}, "ask": key, "about": question, "text": "What happens to old loans?", "showing": {"ask": key, "revision": ""}})
    assert r.status_code == 200 and "answer" not in _card(p, key)
    assert question in p.out[-1][1] and "still open" in p.out[-1][1] and "graph ask reply" in p.out[-1][1]
    mid = r.json()["id"]
    assert p.post(f"message/{mid}/reply", {"text": "They keep their old date."}).json()["status"] == "ok"
    assert p.say("One loan has no date at all.", more="I left it out.", on="q1")["status"] == "said"
    t = _card(p, key)["talk"]
    assert [(x["who"], x["text"]) for x in t["lines"]] == [("you", "What happens to old loans?"), ("them", "They keep their old date."), ("them", "One loan has no date at all.")]
    assert t["lines"][-1]["more"] == "I left it out." and t["seen_at"] is None and "answer" not in _card(p, key)
    assert p.post("seen", {"ask": t["seen_key"], "at": t["lines"][-1]["at"]}).status_code == 200 and _card(p, key)["talk"]["seen_at"] == t["lines"][-1]["at"]
    assert "talk" not in {k for m in runtime.build_state()["orgs"][0]["messages"] for k in m}


def test_a_status_card_can_be_talked_with_too(p, monkeypatch):
    monkeypatch.setattr(runtime, "page_projects", lambda o: {"lending": {"name": "Lending", "members": [{"session": "s1", "ref": "s1@alpha"}], "created_at": 1_798_000_000.0,
                                                                          "status": {"where": "The desk opens on Saturday."}, "status_at": "2026-12-22T01:00:00Z"}})
    p.submit(GOOD)
    p.svc.tick(A)
    t = lambda: next(x for x in runtime.build_state()["orgs"][0]["topics"] if x.get("status"))
    topic, ref = t()["id"], t()["source"]["ref"]
    assert ref and "talk" not in t()
    mid = p.post("message", {"to": {"ref": ref}, "topic": topic, "text": "Will it rain?"}).json()["id"]
    assert p.post(f"message/{mid}/reply", {"text": "Not on Saturday."}).json()["status"] == "ok"
    assert [(x["who"], x["text"]) for x in t()["talk"]["lines"]] == [("you", "Will it rain?"), ("them", "Not on Saturday.")]
    assert t()["talk"]["seen_at"] is None and "still open" not in p.out[-1][1]
