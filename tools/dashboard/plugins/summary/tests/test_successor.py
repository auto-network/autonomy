"""Another session carries on (successor.py), on the same machine or the other:
every card, answer and message reaches it once, and no row ever has two
machines writing it at the same time. The world is test_two_machines.py's."""
import random
import threading
import time

import pytest

from tools.dashboard.plugins.summary import asks, successor
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, Env
from tools.dashboard.plugins.summary.tests.test_two_machines import KEY, SKEWS, WORDS, World

ORG = "autonomy"


def told(w, ref, what):
    return [t for r, t in w.heard if r == ref and what in t]


def write_to(w, m, text, to="s1@SJC"):
    w.at(m)
    return m.mail.send(ORG, to=to, text=text, place={"kind": "section", "ref": "a", "about": ""}, by="op", machine_tag=m.name)


@pytest.mark.parametrize("home,sjc", SKEWS)
@pytest.mark.parametrize("to", ["home", "sjc"])
def test_a_coordinator_hands_over(monkeypatch, home, sjc, to):
    """One question open, one answered while the old session was gone, one under
    way, one finished, and a message: each reaches the successor once."""
    w = World(monkeypatch, home, sjc)
    for q in ("open", "going", "done"):
        w.at(w.sjc).submit(ORG, "s1", "s1@SJC", "B", {**GOOD, "id": q}, subject="s1@sjc")
        w.passes()
    w.sync()
    for q in ("going", "done"):
        w.at(w.home).answer(ORG, f"s1@sjc:{q}", "coord", "", "op")
    w.settle()
    w.at(w.sjc).progress(ORG, "s1@sjc:going", step=1, **WORDS)
    w.at(w.sjc).progress(ORG, "s1@sjc:done", done=True, result="Overdue tools are blocked", **WORDS)
    w.settle()
    w.ended.add("s1")
    w.at(w.home).answer(ORG, KEY, "coord", "", "op")
    sent = write_to(w, w.home, "Where are we?")
    w.settle()
    assert w.card(w.home)["answer"]["delivery"] == "waiting" and w.home.mail.message(ORG, sent["key"])["delivery"] == "waiting"

    ref, there = ("s2@Home", w.home) if to == "home" else ("s2@SJC", w.sjc)
    w.at(w.sjc)                                             # the old session's machine makes the change
    out = w.sjc.after.take(ORG, "s1", ref, to)
    assert out["status"] == "ok" and out["busy"] == 0
    assert {c["id"]: (c["state"], c["work"]) for c in out["cards"]} == {
        "s1:q1": ("answered", "queued"), "s1:open": ("shown", ""), "s1:going": ("answered", "working"), "s1:done": ("answered", "done")}
    w.settle()
    assert len(told(w, ref, "Answer from the operator")) == 1 and len(told(w, ref, "Where are we?")) == 1
    assert "graph ask progress s1:q1" in told(w, ref, "Answer from")[0]
    w.at(there)
    assert there.mail.reply(ORG, sent["id"], ref, "Two are left.")["status"] == "ok"
    for q in ("q1", "going"):
        assert w.at(there).progress(ORG, f"s1@sjc:{q}", step=2, **WORDS)["status"] == "ok"
    w.at(w.home).answer(ORG, "s1@sjc:open", "author", "", "op")
    w.at(w.home).revert(ORG, "s1@sjc:done")
    w.settle()
    assert len(told(w, ref, "Answer from the operator")) == 2 and len(told(w, ref, "took back")) == 1
    for m in (w.home, w.sjc):
        assert [m.svc.card(ORG, f"s1@sjc:{q}")["session_ref"] for q in ("q1", "open", "going", "done")] == [ref] * 4
        assert m.mail.for_page(ORG, {}, lambda r: r)[0]["reply"]["text"] == "Two are left."
    if to == "home":                                        # the old machine writes none of them again
        w.writers.clear()
        w.settle()
        assert not any("sjc" in v for (s, _k), v in w.writers.items() if s == "SessionAskV1")
        assert w.at(w.sjc).progress(ORG, KEY, step=2)["status"] == "elsewhere"


def test_only_a_session_that_ended_or_named_it(monkeypatch):
    w = World(monkeypatch)
    w.at(w.sjc)
    after = w.sjc.after
    out = after.take(ORG, "s1", "s2@Home", "home")
    assert out["status"] == "refused" and "graph ask handover s2" in out["error"] and w.sjc.heirs.rows(ORG) == []
    assert after.name(ORG, "s1", "s2") == {"status": "ok", "named": 1}
    assert after.follow(ORG, "s1@SJC") == "s1@SJC"           # named only: nothing has moved
    assert after.take(ORG, "s1", "s3@Home", "home")["status"] == "refused"
    assert after.take(ORG, "s1", "s2@Home", "home")["status"] == "ok"
    w.ended.add("s1")
    assert "s2@Home has already taken over" in after.take(ORG, "s1", "s3@Home", "home")["error"]
    assert after.name(ORG, "s1", "s3")["status"] == "refused"
    assert after.take(ORG, "s1", "s2@Home", "home")["cards"] == []           # again: nothing new, nothing wrong


def test_the_last_one_named_holds_until_someone_takes_over(monkeypatch):
    w = World(monkeypatch)
    w.at(w.sjc)
    after = w.sjc.after
    assert after.name(ORG, "s1", "s2")["status"] == after.name(ORG, "s1", "s3")["status"] == "ok"      # s2 never started
    assert after.take(ORG, "s1", "s2@SJC", "sjc")["status"] == "refused" and w.card(w.sjc)["session_ref"] == "s1@SJC"
    assert after.take(ORG, "s1", "s3@SJC", "sjc")["status"] == "ok" and w.card(w.sjc)["session_ref"] == "s3@SJC"
    assert after.name(ORG, "s1", "s3")["status"] == "ok" and after.follow(ORG, "s1@SJC") == "s3@SJC"


def test_never_a_session_of_another_organization(monkeypatch):
    """Else a message to that session could be sent to one of this one's."""
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.plugins.summary import runtime
    w = World(monkeypatch)
    w.at(w.sjc)
    w.others.add("theirs")
    w.ended.add("theirs")
    after = w.sjc.after
    out = after.take(ORG, "theirs", "s2@SJC", "sjc")
    assert out["status"] == "refused" and after.name(ORG, "theirs", "s2")["status"] == "refused"
    assert w.sjc.heirs.rows(ORG) == [] and after.follow(ORG, "theirs@SJC") == "theirs@SJC"
    w.others.add("nobody")                                  # no such session: the same words
    assert after.take(ORG, "nobody", "s2@SJC", "sjc")["error"] == out["error"].replace("theirs", "nobody")

    monkeypatch.setattr(runtime, "MOCK", False)             # how a dashboard knows: its own record of the session
    monkeypatch.setattr(dashboard_db, "get_session", lambda n: {"s1": {"o": ORG}, "theirs": {"o": "other"}}.get(n))
    monkeypatch.setattr(session_presence, "session_org", lambda row: row["o"])
    assert [runtime.session_is_of(ORG, n) for n in ("s1", "theirs", "nobody")] == [True, False, False]


def test_three_in_a_row_and_back(monkeypatch):
    w = World(monkeypatch)
    w.ended.update({"s1", "s2"})
    w.at(w.sjc)
    w.sjc.after.take(ORG, "s1", "s2@Home", "home")
    # s2 ends before its machine has the cards: they go on when they arrive.
    w.at(w.home)
    assert w.home.after.take(ORG, "s2", "s3@SJC", "sjc")["cards"] == []
    sent = write_to(w, w.home, "Who has this?")
    w.settle()
    assert w.card(w.home)["session_ref"] == "s3@SJC" and w.card(w.home)["adopted_by"] == "s3"
    assert w.home.mail.message(ORG, sent["key"])["to"] == "s3@SJC" and len(told(w, "s3@SJC", "Who has this?")) == 1
    r = {"a@m": {"to": "b@m", "taken_at": "1"}, "b@m": {"to": "a@m", "taken_at": "2"}}
    assert w.home.after.follow(ORG, "a@m", r) == w.home.after.follow(ORG, "b@m", r) == "a@m"        # handed back


def test_a_question_asked_after_the_handover_stays_with_its_session(monkeypatch):
    w = World(monkeypatch)
    w.at(w.sjc)
    w.sjc.after.name(ORG, "s1", "s2")
    w.sjc.after.take(ORG, "s1", "s2@Home", "home")
    w.at(w.sjc).submit(ORG, "s1", "s1@SJC", "B", {**GOOD, "id": "later"}, subject="s1@sjc")
    w.settle()
    assert w.home.svc.card(ORG, "s1@sjc:later")["session_ref"] == "s1@SJC"
    assert "carries on ask" in w.at(w.sjc).submit(ORG, "s1", "s1@SJC", "B", GOOD, subject="s1@sjc")["error"]


@pytest.mark.parametrize("late", [False, True])
def test_a_handover_waits_for_a_delivery_under_way(late):
    """The answer is on its way into the old session when the successor takes
    over: it is delivered once, never to both."""
    e = Env()
    e.now = time.time()
    e.submit(GOOD)
    e.svc.tick(ORG)
    inside, go = threading.Event(), threading.Event()

    def slow(ref, text, cid):
        inside.set()
        go.wait(5)
        e.sent.append(ref)
        return True
    e.svc.deliver = slow
    t = threading.Thread(target=lambda: e.svc.answer(ORG, "s1@tag:q1", "coord", "", "op"))
    t.start()
    assert inside.wait(5)
    if late:                                                # slower than the handover waits: the next pass moves it
        assert e.svc.release(ORG, "s1", "s2@alpha", "tag", wait_s=0.05) == ([], 1)
    else:
        threading.Timer(0.1, go.set).start()
    if late:
        go.set()
        t.join(5)
    given, busy = e.svc.release(ORG, "s1", "s2@alpha", "tag", wait_s=5)
    t.join(5)
    assert busy == 0 and [k for k, _r in given] == ["s1@tag:q1"]
    row = e.store.get(ORG, "s1@tag:q1")
    assert e.sent == ["s1@alpha"] and row["answer"]["delivery"] == "delivered" and row["session_ref"] == "s2@alpha"


def test_the_librarian_does_not_undo_a_handover():
    """It reads for seconds with the card in hand, then writes the whole row."""
    e = Env()
    e.now, inside = time.time(), threading.Event()

    class Slow:
        def render(self, req):
            inside.set()
            time.sleep(0.2)
            raise TimeoutError("slow")
    e.svc.reviewer = lambda org: Slow()
    e.submit(GOOD)
    t = threading.Thread(target=lambda: e.svc.tick(ORG))
    t.start()
    assert inside.wait(5)
    given, busy = e.svc.release(ORG, "s1", "s2@alpha", "tag", wait_s=5)
    t.join(5)
    row = e.store.get(ORG, "s1@tag:q1")
    assert busy == 0 and given and (row["session_ref"], row["state"]) == ("s2@alpha", "shown")


def test_any_order_of_a_handover_and_everything_else(monkeypatch):
    """The operator answers, takes back and writes; the session reports; the
    handover comes at any moment, one way or the other; syncs come whenever."""
    rnd = random.Random(1222)
    for n in range(300):
        w = World(monkeypatch, rnd.choice([-60, 0, 60]), rnd.choice([-60, 0, 60]))
        ref, there = rnd.choice([("s2@Home", w.home), ("s2@SJC", w.sjc)])
        taken, sent, by_old = False, [], rnd.random() < .5
        for _ in range(40):
            what = rnd.choice(["answer", "back", "write", "report", "pass", "sync", "sync", "over"])
            if what == "answer" and w.card(w.home)["state"] == "shown":
                w.at(w.home).answer(ORG, KEY, "own-words", f"Say {rnd.random()}", "op")
            elif what == "back" and w.card(w.home)["state"] == "answered":
                w.at(w.home).revert(ORG, KEY)
            elif what == "write":
                sent.append(f"Message {n}-{len(sent)}.")
                write_to(w, rnd.choice([w.home, w.sjc]), sent[-1])
            elif what == "report":
                w.at(there if taken else w.sjc).progress(ORG, KEY, step=1, **WORDS)
            elif what == "pass":
                w.passes()
            elif what == "sync":
                w.sync()
            elif what == "over" and not taken and rnd.random() < .3:
                w.at(w.sjc)
                if by_old:
                    w.sjc.after.name(ORG, "s1", "s2")
                else:
                    w.ended.add("s1")
                taken = w.sjc.after.take(ORG, "s1", ref, there.name)["status"] == "ok"
        w.settle()
        c = w.card(w.home)
        assert c["session_ref"] == (ref if taken else "s1@SJC") and w.sjc.asks.get(ORG, KEY) == w.home.asks.get(ORG, KEY), n
        if c["state"] == "answered":
            assert c["answer"]["delivery"] == "delivered" and sum(c["answer"]["text"] in t and "Answer from" in t for _r, t in w.heard) == 1, n
        for text in sent:
            assert sum(text in t for _r, t in w.heard) == 1, (n, text)
        assert not set(asks.id_for(c).split(":")) & {""} and successor.name_of(c["session_ref"])


def test_the_machine_the_old_session_ran_on_is_found_and_asked(monkeypatch):
    import asyncio

    from tools.dashboard import remote_api, session_presence
    from tools.dashboard.plugins.summary import librarian, runtime
    e, asked = Env(), []
    e.submit(GOOD)                                          # s1's card, written by the machine "tag"
    reply = {"now": (200, {"status": "ok", "cards": [], "busy": 0, "ref": "s1@alpha"}, {})}

    async def call_json(target, method, path, body=None, **kw):
        asked.append((target, method, path, body))
        return reply["now"]
    monkeypatch.setattr(remote_api, "call_json", call_json)
    monkeypatch.setattr(remote_api, "resolve", {"beta": None, "alpha": (remote_api.FLEET, "PUB-A"), "x": ("unknown", "x")}.get)
    monkeypatch.setattr(session_presence, "_active_roster", lambda: {"PUB-A": "tag-and-the-rest", "PUB-B": "other-machine"})
    monkeypatch.setattr(runtime, "_ASKS", e.svc)
    monkeypatch.setattr(runtime, "_SUCCESSION", None)
    monkeypatch.setattr(runtime, "MOCK", True)
    monkeypatch.setattr(runtime, "own_rows", lambda *a, **k: [])
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: [])
    monkeypatch.setattr(runtime, "machine_label", lambda: "beta")
    monkeypatch.setattr(runtime, "session_ended", lambda name: name == "s1")
    monkeypatch.setattr(librarian, "machine_tag", lambda: "other")
    take = lambda old: asyncio.run(runtime.take_over(ORG, old, "s2"))  # noqa: E731
    want = ((remote_api.FLEET, "PUB-A"), "POST", "/api/summary/succeed", {"org": ORG, "from": "s1", "to": "s2@beta", "tag": "other"})
    assert take("s1")["status"] == take("s1@alpha")["status"] == "ok" and asked == [want, want]
    reply["now"] = (403, {"error": "still running"}, {})
    assert take("s1") == {"status": "refused", "error": "still running"}
    for gone in ((None, None, {}), (404, {"error": "not found"}, {})):       # switched off, or on older code
        reply["now"] = gone
        assert take("s1")["status"] == "away"
    asked.clear()
    assert "no machine" in take("s1@x")["error"] and not asked
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: [{"session": "s1", "ref": "s1@beta", "title": ""}])
    assert "more than one machine" in take("s1")["error"] and not asked
    monkeypatch.setattr(librarian, "machine_tag", lambda: "tag")              # all of it here
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: [])
    out = take("s1")
    assert out["status"] == "ok" and [c["id"] for c in out["cards"]] == ["s1:q1"] and not asked
