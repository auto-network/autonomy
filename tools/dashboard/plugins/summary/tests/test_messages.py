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


def test_every_answer_to_one_message_reaches_the_page_in_order(m):
    r = m.send(ask=KEY)
    m.svc.reply("autonomy", r["id"], "s1@alpha", "Part 0.")
    assert "earlier" not in m.page()[0]
    for i in range(1, 6):
        m.svc.reply("autonomy", r["id"], "s1@alpha", f"Part {i}.")
    p = m.page()[0]
    assert [x["text"] for x in p["earlier"]] == [f"Part {i}." for i in range(5)] and p["reply"]["text"] == "Part 5."
    assert all(x["at"] for x in p["earlier"])


@pytest.mark.parametrize("kind", ["later", "something-later"])
def test_a_kind_of_a_later_version_is_left_alone(m, kind, caplog):
    """Two machines run different versions for a while at every update, and a way back meets what the newer one wrote."""
    wrote = {i: {"to": "s1@alpha", "text": "Dismissed", "by": "op", "at": asks.now_iso(), "delivery": state, "attempts": 0,
                 "place": {"kind": kind, "ref": "0000000a", "about": "A bell", "back": True}}
             for i, state in (("0000001a", "pending"), ("0000001b", "waiting"), ("0000001c", "delivered"))}
    for i, row in wrote.items():
        m.svc.store.write("autonomy", f"op@tag:{i}", dict(row))
    m.svc.remind[kind] = (1, lambda row, mid: "Remember?")
    m.t += 3600
    with caplog.at_level("INFO"):
        for _ in range(3):
            m.svc.tick("autonomy", "@tag:")
            assert m.page() == [] and m.svc.unanswered("autonomy", "s1@alpha") == [] and m.svc.current("autonomy") == []
    assert m.svc.again("autonomy", "op@tag:0000001a") is False and m.svc.reply("autonomy", "0000001c", "s1@alpha", "It is there.")["status"] == "missing"
    m.svc.handed("autonomy", "op@tag:0000001d", dict(wrote["0000001a"]))
    assert m.svc.arrived("autonomy") == {} and m.svc.mine("autonomy", "0000001d", "s1@alpha") is None
    assert m.out == [] and dict(m.svc.store.rows("autonomy")) == {f"op@tag:{i}": row for i, row in wrote.items()}       # the newer one still has to send it
    assert sum(kind in r.getMessage() for r in caplog.records) == 1                                                    # said once


def test_a_kind_nobody_named_cannot_be_written(m):
    """It would lie there and nobody would ever see it."""
    with pytest.raises(ValueError, match="KINDS"):
        m.svc.send("autonomy", to="s1@alpha", text="Hello", place={"kind": "forgotten", "ref": "a"}, by="op", machine_tag="tag")
    assert m.svc.store.rows("autonomy") == []


@pytest.mark.parametrize("place", [*({"kind": k, "ref": "a", "about": "x"} for k in messages.KINDS), {}])
def test_every_kind_of_today_is_sent(m, place):
    m.svc.store.write("autonomy", "op@tag:0000001a", {"to": "s1@alpha", "text": "Hello", "by": "op", "at": asks.now_iso(), "delivery": "pending", "place": place})
    m.t += 3600
    m.svc.tick("autonomy", "@tag:")
    assert len(m.out) == 1 and len(m.svc.current("autonomy")) == 1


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
    # written where they saw it stand: the message itself says so, for every device
    assert messages.place_of({"ask": KEY, "about": "x", "inside": True}) == {"kind": "card", "ref": KEY, "about": "x", "inside": True}
    assert messages.place_of({"topic": "p-lending", "inside": True})["inside"] is True and "inside" not in messages.place_of({"topic": "p-lending", "inside": "yes"})
    assert "inside" not in messages.place_of({"overview": True, "inside": True})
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


def test_a_design_sent_with_a_reply_reaches_the_page_and_is_never_dropped(routes, monkeypatch):
    m = routes
    r = m.post("message", {"to": {"ref": "s1@alpha"}, "ask": KEY, "text": "Where are the icons?"}).json()
    found = {"id": "11111111-2222-3333-4444-555555555555", "kind": "design", "title": "Icons", "machine": "alpha",
             "revision": "v1", "picture": "v1", "since": ""}
    monkeypatch.setattr(runtime.ask_service(), "_preview_of",
                        lambda org, row: (found, []) if row["design"] == found["id"] else ({}, ["No design with that id."]))
    refused = m.post(f"message/{r['id']}/reply", {"text": "Here they are.", "design": "nowhere"})
    assert refused.status_code == 400 and "No design with that id." in refused.json()["error"]
    assert "reply" not in runtime.build_state()["orgs"][0]["messages"][0]           # nothing went without its design
    assert m.post(f"message/{r['id']}/reply", {"text": "Here they are.", "design": found["id"]}).json() == {"status": "ok"}
    p = runtime.build_state()["orgs"][0]["messages"][0]["reply"]["preview"]
    assert p["title"] == "Icons" and p["href"] == f"/design/{found['id']}?machine=alpha" and p["state"] == "ready"


def shown(place="card"):
    return [x["text"] for x in runtime.build_state()["orgs"][0]["messages"] if x["place"]["kind"] == place]


@pytest.fixture
def five(routes, monkeypatch):
    """Five messages on a card and one in its section, each a second after the other."""
    m, clock = routes, [0]
    m.t = asks._ts("2026-12-23T00:00:00Z")

    def now():
        clock[0] += 1
        return f"2026-12-23T00:{clock[0] // 60:02d}:{clock[0] % 60:02d}Z"
    monkeypatch.setattr(asks, "now_iso", now)
    m.ids = [m.post("message", {"to": {"ref": "s1@alpha"}, "ask": KEY, "text": f"n{i}"}).json()["id"] for i in range(5)]
    m.post("message", {"to": {"ref": "s1@alpha"}, "topic": runtime.build_state()["orgs"][0]["topics"][0]["id"], "text": "for the section"})

    def dismiss():
        """As the page does: what it has there, up to what stood on the screen."""
        have = sorted((x for x in runtime.build_state()["orgs"][0]["messages"] if x["place"]["kind"] == "card"), key=lambda x: x["updated_at"])
        old = {k: v for x in have for k, v in {x["id"]: x["updated_at"], **x.get("behind", {})}.items() if x is have[-1] or x["state"] != "waiting" or k != x["id"]}
        return lambda: m.post("message/dismiss", {"id": have[-1]["id"], "at": have[-1]["updated_at"], "with": old})
    m.dismiss = dismiss
    return m


def test_one_dismissal_puts_away_all_that_is_older_in_that_place(five):
    assert shown() == ["n4", "n3", "n2"]
    assert five.dismiss()().status_code == 200 and shown() == [] and shown("section") == ["for the section"]
    runtime.seen_book().flush()                                                  # as another machine reads it
    runtime.seen_book()._held.clear()
    assert shown() == []
    assert five.post(f"message/{five.ids[0]}/reply", {"text": "The first one: yes."}).status_code == 200
    assert shown() == ["n0"]                                                     # a later answer shows, also to the oldest
    five.dismiss()()
    five.post("message", {"to": {"ref": "s1@alpha"}, "ask": KEY, "text": "n5"})
    assert shown() == ["n5"]


def test_an_answer_that_comes_while_the_finger_is_on_dismiss_still_shows(five):
    tap = five.dismiss()
    five.post(f"message/{five.ids[4]}/reply", {"text": "Just now."})
    tap()
    assert shown() == ["n4"]


def test_what_is_not_getting_through_is_not_put_away_with_the_others(five):
    five.live = False
    five.post("message", {"to": {"ref": "s1@alpha"}, "ask": KEY, "text": "stuck"})
    five.live = True
    five.post("message", {"to": {"ref": "s1@alpha"}, "ask": KEY, "text": "newer"})
    five.dismiss()()
    assert shown() == ["stuck"]
    five.dismiss()()                                                             # its own tap does
    assert shown() == []


def test_an_answer_written_before_the_dismissal_that_only_arrives_after_it_shows(five):
    """Written on another machine at an earlier time than what stood here on the screen."""
    five.dismiss()()
    key = next(k for k, _r in five.svc.view("autonomy") if k.endswith(five.ids[1]))
    newest = five.svc.message("autonomy", next(k for k, _r in five.svc.view("autonomy") if k.endswith(five.ids[4])))["at"]
    five.svc.answers.write("autonomy", key, {"replies": [{"text": "On its way for a while.", "at": five.svc.message("autonomy", key)["at"]}]})
    assert shown() == []                                                         # the very time the page knew: nothing new
    five.svc.answers.write("autonomy", key, {"replies": [{"text": "On its way for a while.", "at": asks_between(five.svc.message("autonomy", key), newest)}]})
    [m] = [x for x in runtime.build_state()["orgs"][0]["messages"] if x["place"]["kind"] == "card"]
    assert m["reply"]["text"] == "On its way for a while." and m["reply"]["at"] < newest and m["seen_at"] is None


def asks_between(row, newest):
    from datetime import datetime, timedelta
    t = datetime.strptime(row["replies"][0]["at"], "%Y-%m-%dT%H:%M:%SZ") + timedelta(seconds=1)
    out = t.strftime("%Y-%m-%dT%H:%M:%SZ")
    assert out < newest
    return out


def test_the_older_ones_that_are_left_out_are_named_with_what_is_unread(five):
    five.post(f"message/{five.ids[0]}/reply", {"text": "Yes."})
    for i in (1, 2, 3):
        five.post(f"message/{five.ids[i]}/reply", {"text": f"Said {i}."})
    card = [x for x in runtime.build_state()["orgs"][0]["messages"] if x["place"]["kind"] == "card"]
    assert [x["text"] for x in card] == ["n3", "n2", "n1"] and set(card[0]["behind"]) == {x for x in (f"msg:s1@tag:{five.ids[0]}", f"msg:s1@tag:{five.ids[4]}")}
    assert card[0]["unread"] == [f"msg:s1@tag:{five.ids[0]}"] and all("behind" not in x for x in card[1:])
    five.post("seen", {"ask": card[0]["unread"][0], "at": card[0]["behind"][card[0]["unread"][0]]})
    assert "unread" not in next(x for x in runtime.build_state()["orgs"][0]["messages"] if x["text"] == "n3")


def test_what_moved_last_is_among_what_shows(five):
    five.post(f"message/{five.ids[0]}/reply", {"text": "Yes."})
    assert shown() == ["n0", "n4", "n3"]


def test_the_same_answer_twice_in_a_row_stands_once_in_the_conversation(five):
    for i in (0, 4):
        five.post(f"message/{five.ids[i]}/reply", {"text": "It is on its way."})
    [a] = [a for t in runtime.build_state()["orgs"][0]["topics"] for a in t["asks"] if a["id"] == KEY]
    assert [x["text"] for x in a["talk"]["lines"]] == ["n0", "n1", "n2", "n3", "n4", "It is on its way."] and a["talk"]["seen_key"].endswith(five.ids[4])
    five.post("message", {"to": {"ref": "s1@alpha"}, "ask": KEY, "text": "And now?"})
    five.post(f"message/{five.ids[4]}/reply", {"text": "It is on its way."})
    [a] = [a for t in runtime.build_state()["orgs"][0]["topics"] for a in t["asks"] if a["id"] == KEY]
    assert [x["text"] for x in a["talk"]["lines"]][-3:] == ["It is on its way.", "And now?", "It is on its way."]       # said again later, it stands again


def test_the_same_answer_by_two_sessions_stands_twice():
    lines = [{"id": f"msg:{i}/0", "who": "them", "text": "Done.", "at": str(i), "by": who} for i, who in enumerate(("a@x", "b@x", "B@x"))]
    assert [x["id"] for x in runtime._talk(lines, None)["lines"]] == ["msg:0/0", "msg:2/0"]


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
    row = {**svc.store.rows(ORG)[0][1], "delivery": "pending", "place": {"kind": "something-later", "ref": "a", "back": True}}
    svc.store.write(ORG, "op@tag:0000001a", row)
    assert [k for k, _r in svc.current(ORG)] == [r["key"]] == [k for k, _r in svc.view(ORG)] and svc.store.get(ORG, "op@tag:0000001a") == row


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


# ---- words on a card that has left the page (found 2026-12-23: three answers nobody could see)

@pytest.fixture
def gone(m, monkeypatch):
    """A card they answered; every step has a second of its own."""
    clock = {"t": int(time.time()) - 600}

    def tick():
        clock["t"] += 1
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(clock["t"]))
    monkeypatch.setattr(asks, "now_iso", tick)
    m.cards = runtime.ask_service()
    m.cards.answer("autonomy", KEY, "coord", "", "op")
    m.state = lambda: runtime.build_state()["orgs"][0]
    m.found = lambda: [x["reply"]["text"] for x in m.state()["messages"] if x["place"]["kind"] == "section" and x["place"].get("on")]
    m.write = lambda text="Give me a proper update.": m.send(text, ask=KEY, about="Turning the block on")["id"]
    m.answers = lambda mid, text: m.svc.reply("autonomy", mid, "s1@alpha", text)
    m.sees = lambda: [runtime.mark_seen(x["id"], x["updated_at"]) for x in m.state()["messages"] if x.get("reply")]
    return m


@pytest.mark.parametrize("order", ["written, dismissed, answered", "written, answered unseen, dismissed"])
def test_an_answer_to_words_on_a_dismissed_card_stands_in_its_section(gone, order):
    mid = gone.write()
    if order.startswith("written, answered"):
        gone.answers(mid, "It is on.")
        assert gone.found() == []                               # it stands on the card
        gone.cards.dismiss("autonomy", KEY)
    else:
        gone.cards.dismiss("autonomy", KEY)
        assert gone.state()["topics"][0]["id"] == "quiet"        # nothing to say yet: no section for it
        gone.answers(mid, "It is on.")
    page = gone.state()
    [t], [x] = page["topics"], page["messages"]
    assert x["place"] == {"kind": "section", "ref": t["id"], "about": "", "on": "Turning the block on"} and t["asks"] == []
    assert x["reply"]["text"] == "It is on." and x["seen_at"] is None and x["to"]["label"]
    assert gone.cards.card("autonomy", KEY)["dismissed"]         # the card itself stays away
    gone.sees()
    assert gone.found() == (["It is on."] if order.startswith("written, dismissed") else [])
    assert runtime.put_message_away("autonomy", x["id"][4:]) and gone.found() == [] and gone.state()["topics"][0]["id"] == "quiet"


def test_its_section_names_whom_that_was_with(gone, monkeypatch):
    """Beside a project a section goes by the name its question gave it, and is
    nobody's by itself (seen 2026-12-23: the answer was announced, not shown,
    and could not be answered)."""
    monkeypatch.setattr(runtime, "page_projects", lambda org: {"pond": {"name": "Pond", "members": [{"session": "s9@tag", "first_seen": 1, "last_seen": 1}]}})
    mid = gone.write()
    gone.cards.dismiss("autonomy", KEY)
    gone.answers(mid, "It is on.")
    page = gone.state()
    [x] = page["messages"]
    t = next(t for t in page["topics"] if t["id"] == x["place"]["ref"])
    assert t["id"].startswith("s-") and t["asks"] == [] and t["source"]["ref"] == x["to"]["ref"] == "s1@alpha"
    assert "s1@alpha" in runtime.writable_sessions({"orgs": [page]})          # so a reply to it is taken


def test_what_they_had_read_before_they_dismissed_the_card_does_not_come_back(gone):
    mid = gone.write()
    gone.answers(mid, "It is on.")
    gone.sees()
    gone.cards.dismiss("autonomy", KEY)
    assert gone.found() == [] and gone.state()["topics"][0]["id"] == "quiet"
    gone.answers(mid, "And now it is off again.")                # a later one is news
    assert gone.found() == ["And now it is off again."]


def test_each_of_several_answers_is_there(gone):
    ids = [gone.write(f"Update {i}?") for i in range(3)]
    gone.cards.dismiss("autonomy", KEY)
    for i in ids:
        gone.answers(i, f"Answer {ids.index(i)}.")
    assert sorted(gone.found()) == ["Answer 0.", "Answer 1.", "Answer 2."]
    assert len({x["place"]["ref"] for x in gone.state()["messages"]}) == 1


def test_a_card_that_is_on_the_page_keeps_its_messages(gone):
    gone.answers(gone.write(), "It is on.")
    assert gone.found() == [] and gone.state()["messages"][0]["place"]["kind"] == "card"


@pytest.mark.parametrize("card,seen_at,found", [
    ({"dismissed": True, "dismissed_at": "2026-12-23T03:00:00Z"}, "2026-12-23T03:10:00Z", True),
    ({"dismissed": True, "dismissed_at": "2026-12-23T04:00:00Z"}, "2026-12-23T03:10:00Z", False),
    ({"dismissed": True, "dismissed_at": "2026-12-23T04:00:00Z"}, None, True),
    ({"dismissed": False}, None, True), ({"dismissed": False}, "2026-12-23T03:10:00Z", False),      # more than a week old
    ({"dismissed": True}, "2026-12-23T03:10:00Z", False), ({"dismissed": True, "dismissed_at": None}, None, True),    # an older row, without the time
    (None, None, True), (None, "2026-12-23T03:10:00Z", False)])                                      # its row isn't here
def test_which_answers_are_still_owed(card, seen_at, found):
    assert runtime.orphaned({"seen_at": seen_at, "reply": {"at": "2026-12-23T03:10:00Z"}}, card) is found
    assert not runtime.orphaned({"seen_at": None}, card)


def test_the_session_is_told_when_the_card_has_left_the_page(gone, monkeypatch):
    client = TestClient(Starlette(routes=api.routes))
    monkeypatch.setattr(api, "_caller_session", lambda r: ("s1", "autonomy"))
    monkeypatch.setattr(runtime, "machine_label", lambda: "alpha")
    first, second = gone.write(), gone.write("And now?")
    assert client.post(f"/api/summary/message/{first}/reply", json={"text": "It is on."}).json() == {"status": "ok"}
    for _again in range(2):
        refused = client.post(f"/api/summary/message/{second}/reply", json={"text": "Open http://localhost:8098 first."})
        assert refused.status_code == 400 and "a web address" in refused.json()["error"]
    gone.cards.dismiss("autonomy", KEY)
    said = client.post(f"/api/summary/message/{second}/reply", json={"text": "Still on."}).json()
    assert said["status"] == "ok" and "no longer on their page" in said["note"] and "stands in its section" in said["note"]


def test_one_message_that_cannot_be_placed_never_takes_the_page_with_it(gone, monkeypatch):
    bad = gone.write("One")
    gone.cards.dismiss("autonomy", KEY)
    gone.answers(bad, "It is on.")
    other = gone.send("Two", topic="other-work")["id"]
    gone.answers(other, "Here.")
    monkeypatch.setattr(runtime, "orphaned", lambda m, card: 1 / 0)
    assert [x["reply"]["text"] for x in gone.state()["messages"]] == ["Here."]


def test_what_was_sent_inside_a_conversation_says_so_on_every_page(monkeypatch):
    from tools.dashboard.plugins.summary import runtime
    from tools.dashboard.plugins.summary.tests import test_say
    p = test_say.p.__wrapped__(monkeypatch)
    p.submit({"id": "q1", "section": "Desk", "ask": "Should the desk open at nine?", "why": "The key is at the office.", "default": "y",
              "options": [{"id": "y", "label": "Yes", "then": {"title": "Opening"}}, {"id": "n", "label": "No", "then": {"title": "Waiting"}}]})
    p.svc.tick(test_say.A)
    key = runtime.build_state()["orgs"][0]["topics"][0]["asks"][0]["id"]
    for text, more in (("Below the card.", {}), ("Inside.", {"inside": True})):
        assert p.post("message", {"to": {"ref": "s1@alpha"}, "ask": key, "about": "x", "text": text, **more}).status_code == 200
    assert {m["text"]: m["place"].get("inside") for m in runtime.build_state()["orgs"][0]["messages"]} == {"Below the card.": None, "Inside.": True}
    assert "inside" not in p.out[-1][1].lower().replace("inside.", "")           # the session has nothing to do with it


def test_what_is_written_on_a_sections_own_card_says_so(m, monkeypatch):
    monkeypatch.setattr(runtime, "page_projects", lambda org: {"desk": {"name": "Lending desk"}} if org == "autonomy" else {})
    m.svc.section_name = runtime.section_name
    m.send("Please shorten this card.", topic="p-desk", inside=True)
    assert "on the card of the section “Lending desk”" in m.out[-1][1] and "none of your questions" in m.out[-1][1] and "Please shorten this card." in m.out[-1][1]
    m.send("Who has the key?", topic="p-desk")                              # under the section's cards: which one, no more
    assert "in the section “Lending desk”: Who has the key?" in m.out[-1][1] and "This card" not in m.out[-1][1]
    for place in ({"topic": "s1@alpha", "inside": True}, {"topic": "p-gone", "inside": True}, {"ask": KEY, "about": "The key", "inside": True}, {"topic": "p-desk", "about": "a line"}):
        m.send(**place)
        assert "the section" not in m.out[-1][1]

    def broken(org, ref):
        raise OSError("unreadable")
    m.svc.section_name = broken
    assert m.send("Still there?", topic="p-desk", inside=True)["delivered"] is True and "Still there?" in m.out[-1][1]
