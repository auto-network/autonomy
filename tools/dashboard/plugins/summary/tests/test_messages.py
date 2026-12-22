"""Where a message goes, and what comes back (operator, 2026-12-22)."""
import time

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth, server  # noqa: F401  (server first: its import resets the process's signer)
from tools.dashboard.plugins.summary import asks, librarian, messages, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.tests.test_projects import ask_env
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401  (the signed-organization fixture)

KEY = "s1@tag:q1"


@pytest.fixture
def m(monkeypatch):
    e = ask_env(monkeypatch)
    e.live, e.out, e.t = True, [], time.time()

    def deliver(ref, text, cid):
        if e.live:
            e.out.append((ref, text))
        return e.live
    e.svc = messages.MessageService(runtime.MemorySetStore("SessionMessageV1"), runtime.MemorySetStore("SessionMessageReplyV1"), deliver=deliver, clock=lambda: e.t)
    monkeypatch.setattr(runtime, "_MESSAGES", e.svc)
    monkeypatch.setattr(runtime, "_SUCCESSION", None)       # it holds the ask service it was made with
    e.send = lambda text="When does it start?", to="s1@alpha", **place: e.svc.send(
        "autonomy", to=to, text=text, place=messages.place_of(place), by="op", machine_tag="tag")
    e.page = lambda seen=None: e.svc.for_page("autonomy", seen if seen is not None else {}, lambda ref: "Desk check")
    return e


def test_a_message_arrives_is_answered_and_the_reply_is_news(m):
    r = m.send(ask=KEY)
    assert r["delivered"] is True and "When does it start?" in m.out[0][1] and f"graph ask reply {r['id']}" in m.out[0][1]
    p = m.page()[0]
    assert (p["state"], p["to"], p["place"]["ref"]) == ("delivered", {"ref": "s1@alpha", "label": "Desk check"}, KEY)
    assert p["seen_at"] == p["updated_at"] == p["at"] and "reply" not in p             # their own words are not news
    assert m.svc.reply("autonomy", r["id"], "S1@Alpha", "On Saturday, once the volunteers know.")["status"] == "ok"
    p = m.page()[0]
    assert p["state"] == "replied" and p["reply"]["text"].startswith("On Saturday") and p["seen_at"] is None
    assert m.page({p["id"]: p["updated_at"]})[0]["seen_at"] == p["updated_at"]
    m.svc.reply("autonomy", r["id"], "s1@alpha", "It started.")
    assert m.page()[0]["reply"]["text"] == "It started."


def test_only_the_session_it_was_sent_to_may_reply(m):
    r = m.send()
    for who in ("s2@alpha", "s1@beta", ""):
        assert m.svc.reply("autonomy", r["id"], who, "Hello")["status"] == "missing"
    assert m.svc.reply("other", r["id"], "s1@alpha", "Hello")["status"] == "missing"
    assert m.page()[0]["state"] == "delivered"


def test_a_message_waits_for_its_session_or_its_successor(m):
    m.live = False
    r = m.send()
    assert r["delivered"] is False and m.page()[0]["state"] == "waiting"
    m.svc.tick("autonomy", "@tag:")
    assert m.svc.store.rows("autonomy")[0][1]["attempts"] == 1                       # not every pass
    m.t += 90
    m.svc.tick("autonomy", "@elsewhere:")                                            # another machine's to retry
    m.svc.tick("autonomy", "@tag:")
    assert m.svc.store.rows("autonomy")[0][1]["attempts"] == 2
    m.live = True
    m.svc.follow = lambda org, ref: "s2@alpha" if ref == "s1@alpha" else ref         # s2 carries on (successor.py)
    assert [x["id"] for x in m.svc.unanswered("autonomy", "s2@alpha")] == [r["id"]]
    m.t += 90
    m.svc.tick("autonomy", "@tag:")
    assert m.out[-1][0] == "s2@alpha"
    assert m.page()[0]["state"] == "delivered" and m.svc.reply("autonomy", r["id"], "s2@alpha", "I have it.")["status"] == "ok"
    assert m.svc.unanswered("autonomy", "s2@alpha") == [] and m.svc.reply("autonomy", r["id"], "s1@alpha", "x")["status"] == "missing"


def test_no_answer_for_ten_minutes_is_said(m):
    m.send()
    m.t += messages.QUIET_S + 5
    assert m.page()[0]["state"] == "quiet"


def test_a_replys_words_come_back_once(m):
    r = m.send()
    out = m.svc.reply("autonomy", r["id"], "s1@alpha", "See /graph/abc-1")
    assert out["status"] == "returned" and "a path" in out["notes"][0] and "reply" not in m.page()[0]
    long = "It is on at the desk and works. " * 20
    assert m.svc.reply("autonomy", r["id"], "s1@alpha", long)["status"] == "ok" and len(m.page()[0]["reply"]["text"]) <= 400
    assert m.svc.reply("autonomy", r["id"], "s1@alpha", "  ")["status"] == "rejected"


def test_it_is_kept_where_it_was_written_whole_and_not_for_ever(m):
    assert messages.place_of({"ask": KEY, "about": "x"})["kind"] == "card"
    assert messages.place_of({"about": "Overdue tools can't be borrowed", "topic": "p-lending"}) == {
        "kind": "line", "ref": "p-lending", "about": "Overdue tools can't be borrowed"}
    assert messages.place_of({"topic": "p-lending"}) == {"kind": "section", "ref": "p-lending", "about": ""}
    assert messages.place_of({"ask": "../../x"})["kind"] == "section"
    text = "word " * 1000
    m.send(text, about="A line", topic="p-lending")
    assert text.strip() in m.out[-1][1] and "about \u201cA line\u201d" in m.out[-1][1]
    assert m.send("x" * 20_001)["status"] == "rejected" and m.send("  ")["status"] == "rejected"
    for i in range(5):
        m.send(f"n{i}", topic="p-lending")
    assert sorted(x["place"]["kind"] for x in m.page()) == ["line", "section", "section", "section"]
    first = m.page()[0]
    away = {"away:" + first["id"]: "2099-01-01T00:00:00Z"}
    left = m.svc.for_page("autonomy", {}, lambda ref: "x", away=away)
    assert len(left) == 4 and first["id"] not in [x["id"] for x in left]             # an older one takes its place
    m.t += messages.KEEP_S + 60
    assert m.page() == []


@pytest.fixture
def routes(m, monkeypatch):
    monkeypatch.setattr(api, "MOCK", False)
    monkeypatch.setattr(runtime, "machine_label", lambda: "alpha")
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: [])
    monkeypatch.setattr(librarian, "machine_tag", lambda: "tag")
    m.who = "s1"
    monkeypatch.setattr(api, "_caller_session", lambda request: (m.who, "autonomy"))
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid"))
    m.http = TestClient(Starlette(routes=api.routes))
    m.post = lambda path, body: m.http.post("/api/summary/" + path, json=body)
    return m


def test_the_routes_from_the_page_to_the_session_and_back(routes, monkeypatch):
    m = routes
    r = m.post("message", {"to": {"ref": "s1@alpha"}, "ask": KEY, "text": "When?"}).json()
    msgs = runtime.build_state()["orgs"][0]["messages"]
    assert msgs[0]["state"] == "delivered" and msgs[0]["to"]["label"] == "Lending rules" and msgs[0]["seen_at"]
    m.who = "s2"
    assert m.post(f"message/{r['id']}/reply", {"text": "Not mine"}).status_code == 404
    m.who = "s1"
    assert m.post(f"message/{r['id']}/reply", {"text": "On Saturday."}).json() == {"status": "ok"}
    p = runtime.build_state()["orgs"][0]["messages"][0]
    assert p["reply"]["text"] == "On Saturday." and p["seen_at"] is None
    assert m.post("seen", {"ask": p["id"], "at": p["updated_at"]}).status_code == 200
    assert runtime.build_state()["orgs"][0]["messages"][0]["seen_at"] == p["updated_at"]
    assert m.post("message/dismiss", {"id": p["id"]}).status_code == 200
    assert runtime.build_state()["orgs"][0]["messages"] == []


def test_only_sessions_the_server_put_on_the_page_can_be_written_to(routes, monkeypatch):
    m = routes
    body = {"to": {"ref": "s7@Home"}, "about": "Overdue tools can't be borrowed", "topic": "p-lending", "text": "Nice. What's left?"}
    assert m.post("message", body).status_code == 404
    line = {"text": "Overdue tools can't be borrowed", "session": {"ref": "s7@Home", "label": "Desk check"}}
    monkeypatch.setattr(runtime, "page_overview", lambda org: {"now": [], "next": [], "done": [line]})
    assert m.post("message", body).json()["delivered"] is True
    assert m.out[-1][0] == "s7@Home" and "about \u201cOverdue tools can't be borrowed\u201d" in m.out[-1][1]
    assert m.post("message", {**body, "to": {"ref": "s8@Home"}}).status_code == 404


def test_messages_live_signed_in_the_organizations_settings(org, monkeypatch):  # noqa: F811
    from tools.dashboard.plugins.summary.entrypoints.schemas import MESSAGE_SET_ID
    from tools.graph.schemas.registry import declared_home, declared_writer
    assert declared_home(MESSAGE_SET_ID) == "organization" and declared_writer(MESSAGE_SET_ID) == "dashboard"
    svc = messages.MessageService(runtime._SetStore("session.message"), runtime._SetStore("session.message.reply"), deliver=lambda *a: True)
    r = svc.send(ORG, to="s1@alpha", text="When?", place={"kind": "section", "ref": "a", "about": ""}, by="op", machine_tag="tag")
    assert svc.reply(ORG, r["id"], "s1@alpha", "On Saturday.")["status"] == "ok"
    assert len(runtime.own_rows(ORG, MESSAGE_SET_ID)) == 1
    assert svc.for_page(ORG, {}, lambda ref: "x")[0]["reply"]["text"] == "On Saturday."
    assert asks._ts(svc.store.rows(ORG)[0][1]["delivered_at"])


def test_a_page_opened_before_a_handover_still_finds_the_session(routes, monkeypatch):
    """It is followed to its successor, and only within one organization."""
    m, heirs = routes, {("autonomy", "old@alpha"): "s1@alpha", ("autonomy", "theirs@alpha"): "s9@alpha"}

    class Heirs:
        def follow(self, org, ref):
            return heirs.get((org, ref), ref)
    monkeypatch.setattr(runtime, "succession", lambda: Heirs())
    monkeypatch.setattr(runtime, "writable_sessions", lambda page: {"s1@alpha": "autonomy", "s9@alpha": "other"})
    assert m.post("message", {"to": {"ref": "old@alpha"}, "text": "When?"}).status_code == 200 and m.out[-1][0] == "s1@alpha"
    sent = len(m.out)
    for ref in ("theirs@alpha", "nobody@alpha"):            # s9 is another organization's
        assert m.post("message", {"to": {"ref": ref}, "text": "When?"}).status_code == 404
    assert len(m.out) == sent
