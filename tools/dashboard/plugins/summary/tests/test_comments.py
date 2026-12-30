"""A comment on the overview that looks for the one session it concerns."""
import threading
import time

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import server  # noqa: F401  (server first: its import resets the process's signer)
from tools.dashboard.plugins.summary import comments, messages, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.tests.test_projects import ask_env

ORG, FILE = "autonomy", {"name": "shot.png", "path": "/w/shot.png", "rel_path": "uploads/shot.png", "mime": "image/png", "session": "front@alpha"}


@pytest.fixture
def c(monkeypatch):
    e = ask_env(monkeypatch)
    e.t, e.out, e.gone = float(int(time.time())), [], set()
    e.people = {n: {"ref": f"{n}@alpha", "label": n.title(), "active_at": e.t, "state": "working", "passing": True} for n in ("front", "desk", "tools")}
    e.sleepy = set()

    def deliver(ref, text, cid):
        if ref in e.gone:
            return False
        e.out.append((ref, text))
        return True
    e.msgs = messages.MessageService(runtime.MemorySetStore("SessionMessageV1"), runtime.MemorySetStore("SessionMessageReplyV1"), deliver=deliver, clock=lambda: e.t)
    monkeypatch.setattr(messages.asks, "now_iso", lambda: comments.iso(e.t))
    e.svc = comments.CommentService(e.msgs, people=lambda org: sorted(e.people.values(), key=lambda p: -p["active_at"]), named=lambda org: "front@alpha",
                                    wakes=lambda ref: ref not in e.sleepy, clock=lambda: e.t, later=lambda f: f())
    monkeypatch.setattr(runtime, "_MESSAGES", e.msgs)
    monkeypatch.setattr(runtime, "_COMMENTS", e.svc)
    monkeypatch.setattr(runtime, "_SUCCESSION", None)
    e.write = lambda text="This is too long.", **kw: e.svc.send(ORG, text=text, by="op", machine_tag="tag", **kw)
    e.tick = lambda s=0: (setattr(e, "t", e.t + s), e.svc.tick(ORG, "@tag:"), e.msgs.tick(ORG, "@tag:"))
    e.page = lambda **kw: e.svc.for_page(ORG, lambda ref: ref.partition("@")[0].title(), **kw)
    e.to = lambda: [ref.partition("@")[0] for ref, _t in e.out]
    return e


def test_it_goes_to_everybody_at_work_and_the_first_has_it(c):
    r = c.write()
    assert sorted(c.to()) == ["desk", "front", "tools"] and r["delivered"] is False
    p = c.page()[0]
    assert (p["state"], p["who"], p["offered"], p["left_s"], p["can_cancel"]) == ("looking", None, 3, 600, True)
    text = c.out[0][1]
    assert "This is too long." in text and f"graph ask reply {r['id']}" in text and "Do nothing" in text and "Taking it permits nothing" in text
    assert "Say what you'll look at, not what you'll fix." in text
    got = c.svc.take(ORG, r["key"], "desk@alpha")
    assert got["status"] == "yours" and got["row"]["comment"]["taken"]["ref"] == "desk@alpha"
    assert c.svc.take(ORG, r["key"], "tools@alpha") == {"status": "taken", "by": "desk@alpha"}
    assert c.svc.take(ORG, r["key"], "desk@alpha")["status"] == "yours"             # its first answer got lost
    p = c.page()[0]
    assert (p["state"], p["who"], p["can_cancel"]) == ("taken", {"ref": "desk@alpha", "label": "Desk"}, False)
    c.msgs.reply(ORG, r["id"], "desk@alpha", "I'll shorten it.")
    p = c.page()[0]
    assert p["state"] == "answered" and p["replies"][0]["text"] == "I'll shorten it."
    before = len(c.out)
    c.tick(3600)
    assert len(c.out) == before and c.page()[0]["who"]["label"] == "Desk"           # nobody else hears of it


def test_two_at_the_same_moment_give_exactly_one(c):
    for _round in range(20):
        r, got, go = c.write(), [], threading.Barrier(3)

        def take(ref):
            go.wait()
            got.append(c.svc.take(ORG, r["key"], ref)["status"])
        them = [threading.Thread(target=take, args=(f"{n}@alpha",)) for n in ("front", "desk", "tools")]
        [t.start() for t in them], [t.join() for t in them]
        assert sorted(got) == ["taken", "taken", "yours"]


def test_only_one_it_was_offered_to_may_take_it(c):
    r = c.write()
    for who in ("stranger@alpha", "desk@beta", ""):
        assert c.svc.take(ORG, r["key"], who) == {"status": "missing"}
        assert c.msgs.reply(ORG, r["id"], who, "Mine.")["status"] == "missing"
    assert c.svc.take("other", r["key"], "desk@alpha") == {"status": "missing"}
    assert c.msgs.reply(ORG, r["id"], "desk@alpha", "Mine.")["status"] == "missing"      # not without taking it
    c.msgs.follow = lambda org, ref: "heir@alpha" if ref == "desk@alpha" else ref
    assert c.svc.take(ORG, r["key"], "heir@alpha")["status"] == "yours"                 # it carries on desk's work


def test_one_idle_one_is_woken_after_a_minute_the_named_one(c):
    for n in ("front", "tools"):
        c.people[n]["state"] = "idle"
    c.people["codex"] = {**c.people["desk"], "ref": "codex@alpha", "label": "Codex", "passing": False}                # would be woken too
    c.people["full"] = {**c.people["desk"], "ref": "full@alpha", "state": "full"}
    c.people["old"] = {**c.people["desk"], "ref": "old@alpha", "active_at": c.t - 700}
    c.sleepy.add("tools@alpha")
    box = c.svc.box(ORG)
    assert box["looks"] is True and box["at_work"] == 1 and box["one"] is None and [p["label"] for p in box["now_names"]] == ["Desk", "Front", "Tools", "Codex"]
    c.write()
    assert c.to() == ["desk"] and c.page()[0]["offered"] == 1
    c.tick(30)
    assert c.to() == ["desk"]
    c.tick(31)
    assert c.to() == ["desk", "front"]
    c.tick(15)
    assert c.to() == ["desk", "front"]
    c.tick(60), c.tick(60), c.tick(60), c.tick(60)
    assert c.to() == ["desk", "front"]                                                  # one, and no other after it


def test_when_all_are_idle_it_still_looks_and_the_first_is_woken_at_once(c):
    for n, ago in (("front", 300), ("desk", 200), ("tools", 100)):
        c.people[n].update(state="idle", active_at=c.t - ago)
    c.sleepy.add("front@alpha")                                                         # the named one is too large to wake for this
    assert c.svc.box(ORG)["looks"] is True and c.svc.box(ORG)["at_work"] == 0 and c.svc.box(ORG)["one"] == {"ref": "tools@alpha", "label": "Tools"}
    r = c.write()
    assert c.to() == ["tools"] and c.page()[0]["state"] == "looking"                    # the one last active
    c.tick(30)
    assert c.to() == ["tools"]
    c.tick(31)
    assert c.to() == ["tools"]
    c.people["front"].update(state="working", active_at=c.t)                            # it begins to work: now it reads it in passing
    c.tick(5)
    assert c.to() == ["tools", "front"] and c.svc.take(ORG, r["key"], "front@alpha")["status"] == "yours"


def test_ten_idle_ones_and_one_comment_wake_one(c):
    c.people.clear()
    for i, n in enumerate(["front", *(f"s{i}" for i in range(9))]):
        c.people[n] = {"ref": f"{n}@alpha", "label": n.title(), "active_at": c.t - 200 + i, "state": "idle", "passing": True}
    c.write()
    assert c.svc.box(ORG)["one"]["label"] == "Front"
    for _minute in range(9):
        c.tick(60)
        for p in c.people.values():
            p["active_at"] = c.t - 100
    assert c.to() == ["front"] and c.page()[0]["state"] == "looking"
    c.tick(61)                                                                          # nobody's: the named one holds it, it never ends with nobody
    assert c.to() == ["front", "front"] and c.page()[0]["state"] == "handed" and c.page()[0]["who"]["ref"] == "front@alpha"


def test_nobody_works_and_the_named_one_is_gone_the_next_is_woken_once(c):
    del c.people["front"]
    for n, ago in (("desk", 200), ("tools", 100)):
        c.people[n].update(state="idle", active_at=c.t - ago)
    c.write()
    c.tick(61), c.tick(60), c.tick(60)
    assert c.to() == ["tools"]
    c.tick(420)
    assert c.to() == ["tools", "tools"] and c.page()[0]["who"]["ref"] == "tools@alpha"


def test_offered_to_nobody_after_a_minute_the_named_one_gets_it(c):
    for p in c.people.values():
        p["state"] = "idle"
        c.sleepy.add(p["ref"])
    assert c.svc.box(ORG)["one"]["label"] == "Front"                                    # nobody is worth waking: it gets it after a minute
    c.write()
    c.tick(50)
    assert c.out == [] and c.page()[0]["state"] == "looking"
    c.tick(11)
    assert c.to() == ["front"] and c.page()[0]["state"] == "handed"
    c.write("Another one")
    c.people["desk"]["state"] = "working"                                               # one begins within the minute: it keeps its ten
    c.tick(30), c.tick(60)
    assert c.to() == ["front", "desk"] and c.page()[-1]["state"] == "looking"


def test_one_that_begins_to_work_meanwhile_gets_it_once(c):
    c.write()
    c.people["late"] = {**c.people["desk"], "ref": "late@alpha", "label": "Late"}
    c.tick(15), c.tick(15)
    assert c.to().count("late") == 1 and c.page()[0]["offered"] == 4


def test_after_ten_minutes_it_is_the_named_ones(c):
    r = c.write()
    c.tick(599)
    assert c.page()[0]["state"] == "looking" and c.page()[0]["left_s"] == 1
    c.tick(2)
    p = c.page()[0]
    assert (p["state"], p["who"]["label"], p["left_s"], p["can_cancel"]) == ("handed", "Front", 0, False)
    assert c.out[-1][0] == "front@alpha" and "yours to answer" in c.out[-1][1] and "graph say" not in c.out[-1][1]
    assert c.svc.take(ORG, r["key"], "desk@alpha") == {"status": "taken", "by": "front@alpha"}
    assert c.svc.take(ORG, r["key"], "front@alpha")["status"] == "yours"
    assert c.msgs.reply(ORG, r["id"], "front@alpha", "Done.")["status"] == "ok" and c.page()[0]["state"] == "answered"


def test_a_named_one_that_cannot_take_it_lets_it_wait_and_nobody_else_gets_it(c):
    c.write()
    c.gone.add("front@alpha")
    c.tick(601)
    assert c.page()[0]["state"] == "waiting" and c.page()[0]["who"]["label"] == "Front"
    c.gone.clear()
    c.tick(90)
    assert c.page()[0]["state"] == "handed" and c.out[-1][0] == "front@alpha"


def test_one_that_took_it_and_says_nothing_loses_it(c):
    r = c.write()
    c.svc.take(ORG, r["key"], "desk@alpha")
    c.tick(590)
    assert c.page()[0]["state"] == "taken"
    c.tick(20)
    assert (c.page()[0]["state"], c.page()[0]["who"]["label"]) == ("handed", "Front")


def test_cancelled_before_anybody_took_it_is_gone_for_all(c):
    r = c.write()
    before = len(c.out)
    assert c.svc.cancel(ORG, r["key"]) == c.svc.cancel(ORG, r["key"]) == {"status": "taken_back", "text": "This is too long.", "files": []}
    assert c.svc.take(ORG, r["key"], "desk@alpha") == {"status": "cancelled"}
    c.tick(700)
    assert len(c.out) == before and c.page() == []
    c.people["desk"]["active_at"] = c.t
    r = c.write("Another one")
    c.svc.take(ORG, r["key"], "desk@alpha")
    assert c.svc.cancel(ORG, r["key"])["status"] == "taken" and c.page()[0]["who"]["label"] == "Desk"


def test_cancel_against_take_gives_exactly_one(c):
    for _round in range(20):
        r, got, go = c.write(), {}, threading.Barrier(2)

        def do(name, f):
            go.wait()
            got[name] = f()["status"]
        them = [threading.Thread(target=do, args=("take", lambda: c.svc.take(ORG, r["key"], "desk@alpha"))),
                threading.Thread(target=do, args=("cancel", lambda: c.svc.cancel(ORG, r["key"])))]
        [t.start() for t in them], [t.join() for t in them]
        assert got in ({"take": "yours", "cancel": "taken"}, {"take": "cancelled", "cancel": "taken_back"})
        c.svc.take(ORG, r["key"], "desk@alpha")


def test_the_same_number_twice_is_one_comment_and_one_round(c):
    a, b = c.write(n="1.1.aaaaaaaaaaaa"), c.write(n="1.1.aaaaaaaaaaaa")
    assert a["id"] == b["id"] and b["repeat"] and len(c.out) == 3 and len(c.page()) == 1


def test_the_fourth_at_once_goes_straight_to_the_named_one(c):
    for i in range(3):
        c.write(f"Comment {i}")
    c.out.clear()
    c.write("The fourth")
    assert c.to() == ["front"] and c.page()[-1]["state"] == "handed" and "Nobody has answered" not in c.out[0][1]


def test_nobody_at_work_and_nobody_at_all(c):
    for p in c.people.values():
        p.update(active_at=c.t - 3600, state="idle")
    assert c.svc.box(ORG) == {"looks": False, "at_work": 0, "busy": 0, "one": {"ref": "front@alpha", "label": "Front"}, "now_names": [], "named": {"ref": "front@alpha", "label": "Front"}, "holder": {"ref": "front@alpha", "label": "Front"}}
    c.write()
    assert c.to() == ["front"] and c.page()[0]["state"] == "handed"
    del c.people["front"]                                                               # the chosen one has ended: the one last active
    c.people["tools"]["active_at"] = c.t - 60
    assert c.svc.box(ORG)["named"]["label"] == "Tools"
    c.people.clear()
    assert c.svc.box(ORG) is None and c.write("Hello?")["status"] == "nobody" and len(c.page()) == 1


def test_just_one_session(c):
    c.write(to="desk@alpha")
    assert c.to() == ["desk"] and (c.page()[0]["state"], c.page()[0]["who"]["label"]) == ("handed", "Desk")
    assert c.write("Hello?", to="gone@alpha")["status"] == "ended" and len(c.page()) == 1


def test_a_restart_in_the_middle_loses_nobody(c):
    """Noted and not sent yet: the next pass sends it, to each once."""
    c.svc.later = lambda f: None
    c.write()
    assert c.out == [] and c.page()[0]["offered"] == 3
    c.tick(15), c.tick(15)
    assert sorted(c.to()) == ["desk", "front", "tools"]


def test_who_may_open_what_is_attached(c):
    r = c.write(files=[FILE])
    assert FILE["path"] not in c.out[0][1] and FILE["rel_path"] not in c.out[0][1] and "shot.png (image/png)" in c.out[0][1]
    look = lambda ref: c.svc.decide(ORG, r["key"], "look", ref)["status"]
    assert look("desk@alpha") == look("tools@alpha") == "ok" and look("stranger@alpha") == "missing"
    assert c.svc.decide("other", r["key"], "look", "desk@alpha")["status"] == "missing"
    assert c.page()[0]["state"] == "looking"                                            # looking takes nothing
    c.svc.take(ORG, r["key"], "desk@alpha")
    assert look("desk@alpha") == "ok" and look("tools@alpha") == "missing"
    r = c.write("Another one", files=[FILE])
    c.svc.cancel(ORG, r["key"])
    assert look("desk@alpha") == look("front@alpha") == "missing"


@pytest.fixture
def web(c, monkeypatch):
    who = ["desk"]
    monkeypatch.setattr(api, "_operator_guard", lambda r: None)
    monkeypatch.setattr(api, "_caller_session", lambda r: (who[0], ORG))
    monkeypatch.setattr(runtime, "machine_label", lambda: "alpha")
    monkeypatch.setattr(runtime, "session_name", lambda ref: ref.partition("@")[0].title())
    monkeypatch.setattr(api.librarian, "machine_tag", lambda: "tag")
    c.http, c.who = TestClient(Starlette(routes=api.routes), follow_redirects=False), who
    return c


def test_over_the_routes(web):
    sent = web.http.post("/api/summary/message", json={"overview": True, "everybody": True, "org": ORG, "text": "This is too long.", "files": [FILE]})
    assert sent.status_code == 200 and sent.json()["comment"]["state"] == "looking" and sent.json()["comment"]["offered"] == 3
    mid = sent.json()["id"]
    seen = web.http.get(f"/api/summary/message/{mid}/file/0")
    assert seen.status_code == 302 and seen.headers["location"].endswith("/api/session/front@alpha/output/uploads/shot.png")
    assert web.http.get(f"/api/summary/message/{mid}/file/1").status_code == 404
    mine = web.http.post(f"/api/summary/message/{mid}/reply", json={"text": "I'll shorten it."})
    assert mine.status_code == 200 and "It is yours" in mine.json()["note"] and FILE["path"] in mine.json()["note"]
    web.who[0] = "tools"
    late = web.http.post(f"/api/summary/message/{mid}/reply", json={"text": "Mine."})
    assert late.status_code == 409 and "Desk has it already" in late.json()["error"]
    assert web.http.get(f"/api/summary/message/{mid}/file/0").status_code == 404
    web.who[0] = "stranger"
    assert web.http.post(f"/api/summary/message/{mid}/reply", json={"text": "Mine."}).status_code == 404
    refused = web.http.post("/api/summary/message/cancel", json={"id": f"msg:{sent.json()['key']}", "org": ORG})
    assert refused.status_code == 409 and refused.json()["comment"]["state"] == "answered"
    assert [x["text"] for x in web.page()[0]["replies"]] == ["I'll shorten it."]


def test_a_page_of_the_older_version_hears_nothing_of_comments():
    line = {"kind": "comment", "id": "msg:x"}
    state = lambda: {"orgs": [{"id": "a", "box": None, "talk": {"to": None, "lines": [line]}}, {"id": "b", "talk": {"to": {"ref": "s"}, "lines": [{"id": "say:1"}, line]}}, {"id": "c"}]}
    assert runtime.without_comments(state()) == {"orgs": [{"id": "a"}, {"id": "b", "talk": {"to": {"ref": "s"}, "lines": [{"id": "say:1"}]}}, {"id": "c"}]}


def test_the_page_says_that_it_knows_comments(web, monkeypatch):
    web.write()
    monkeypatch.setattr(runtime, "build_state", lambda sel: {"orgs": [{"id": ORG, "talk": runtime.page_talk(ORG)}]})
    monkeypatch.setattr(runtime, "who_answers", lambda org: "")
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: [])
    assert web.http.get("/api/summary/state").json() == {"orgs": [{"id": ORG}]}
    talk = web.http.get("/api/summary/state?comments=1").json()["orgs"][0]["talk"]
    assert talk["to"] is None and [x["state"] for x in talk["lines"]] == ["looking"]


def test_a_comment_that_cannot_be_signed_now_is_not_stored_and_they_keep_their_words(web, monkeypatch):
    from tools.graph import settings_ops

    def locked(*a):
        raise settings_ops.SettingsUnsigned(ORG, "session.message", "k", "no_signer")
    monkeypatch.setattr(web.msgs.store, "write", locked)
    monkeypatch.setattr(runtime, "why_not_saved", lambda exc: "locked")
    r = web.http.post("/api/summary/message", json={"overview": True, "everybody": True, "org": ORG, "text": "This is too long."})
    assert r.status_code == 503 and r.json()["status"] == "locked" and web.page() == [] and web.out == []


def test_cancelled_it_comes_back_with_what_was_added_and_can_be_sent_again(web):
    said = {"overview": True, "everybody": True, "org": ORG, "text": "Look at this.", "files": [FILE]}
    key = web.http.post("/api/summary/message", json=said).json()["key"]
    back = web.http.post("/api/summary/message/cancel", json={"id": f"msg:{key}", "org": ORG}).json()
    assert back == {"status": "taken_back", "text": "Look at this.", "files": [FILE]}
    again = web.http.post("/api/summary/message", json={**said, "text": back["text"], "files": back["files"]})
    assert again.status_code == 200 and [f["name"] for f in again.json()["comment"]["files"]] == ["shot.png"]


def test_the_deciding_machine_is_away(web, monkeypatch):
    """Nothing is decided, and nothing is stored."""
    r = web.write()
    monkeypatch.setattr(runtime, "decide_comment", lambda org, key, what, ref="": {"status": "undecided"})
    said = web.http.post(f"/api/summary/message/{r['id']}/reply", json={"text": "Mine."})
    assert said.status_code == 503 and "Begin nothing" in said.json()["error"]
    assert web.http.post("/api/summary/message/cancel", json={"id": f"msg:{r['key']}", "org": ORG}).json() == {"status": "undecided"}
    assert web.page()[0]["state"] == "looking" and web.page()[0]["replies"] == []


def test_a_sentence_that_must_be_put_differently_keeps_the_comment(web):
    r = web.write()
    said = web.http.post(f"/api/summary/message/{r['id']}/reply", json={"text": "x " * 300}).json()
    assert said["status"] == "returned" and "yours all the same" in said["notes"][-1] and web.page()[0]["state"] == "taken"
    assert web.http.post(f"/api/summary/message/{r['id']}/reply", json={"text": "Shorter now."}).json()["status"] == "ok"


def test_who_is_asked(monkeypatch):
    """The organization's own running sessions: no host terminal, no job the
    dashboard started, none that has ended or whose machine is away."""
    row = lambda name, type="container", harness="claude": {"session": name, "title": name.title(), "ref": f"{name}@alpha", "type": type, "harness": harness}
    rows = [row("desk"), row("codex", harness="codex"), row("term", "host"), row("job", "agentic"), row("run", "dispatch"), row("unknown", ""),
            row("gone"), row("far"), row("full"), {**row("lost"), "ref": ""}]
    states = {"gone": "ended", "far": "away", "full": "full", "codex": "working", "desk": "idle"}
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: rows)
    monkeypatch.setattr(runtime, "last_activity", lambda org: {"desk": 5.0, "codex": 9.0})
    monkeypatch.setattr(runtime, "session_state", lambda ref: states.get(ref.partition("@")[0], "working"))
    got = runtime.people_at_work(ORG)
    assert [(p["ref"].partition("@")[0], p["state"], p["passing"]) for p in got] == [("codex", "working", False), ("desk", "idle", True), ("full", "full", True)]
    tokens = {"desk@alpha": {"context_tokens": 100_000}, "big@alpha": {"context_tokens": 900_000}, "new@alpha": {}}
    monkeypatch.setattr(runtime, "_sessions_everywhere", lambda: tokens)
    monkeypatch.setattr(runtime, "_TOKENS", (float("-inf"), {}))
    assert [runtime.worth_waking(r) for r in ("desk@alpha", "big@alpha", "new@alpha", "nobody@alpha")] == [True, False, False, False]


def test_unreadable_is_not_nobody(c, monkeypatch):
    monkeypatch.setattr(runtime, "_BOX", {})
    assert runtime.page_box(ORG)["box"]["looks"] is True
    monkeypatch.setattr(runtime, "_BOX", {})
    monkeypatch.setattr(c.svc, "people", lambda org: 1 / 0)
    assert runtime.page_box(ORG) == {}
    monkeypatch.setattr(runtime, "_BOX", {})
    monkeypatch.setattr(c.svc, "people", lambda org: [])
    assert runtime.page_box(ORG) == {"box": None}


def test_dismissed_as_the_page_had_it_and_an_answer_after_that_shows(c):
    """The page names the time it knew, to the second: that is enough to stay away, and what comes later is new."""
    r = c.write()
    c.svc.take(ORG, r["key"], "desk@alpha")
    had = c.page()[0]["updated_at"]
    seen = {f"away:msg:{r['key']}": had}
    assert c.page(seen=seen) == []
    c.t += 5
    c.msgs.reply(ORG, r["id"], "desk@alpha", "I'll shorten it.")
    now = c.page(seen=seen)[0]
    assert now["state"] == "answered" and now["updated_at"] > had
    assert c.page(seen={f"away:msg:{r['key']}": now["updated_at"]}) == []
