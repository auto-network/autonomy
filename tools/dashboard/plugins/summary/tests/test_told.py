"""Auto's session hears when a card changes hands (told.py): one line, once, of
its own organization and of no other."""
import asyncio
from datetime import datetime, timezone

import pytest

from tools.dashboard.plugins.summary import addresses, asks, auto, good, messages, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, Env
from tools.dashboard.plugins.summary.tests.test_say import A, p  # noqa: F401 - the fixture
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401 - the signed organization

ROW = {"on": True, "session": "s7@alpha", "org": A, "design": "11111111-2222-4333-8444-555555555555"}
KEY, B = "s1@tag:q1", "garden"
Q1, Q2, Q3 = (f"s{s}:q{q}, the question \u201cShould overdue tools block new checkouts?\u201d:" for s, q in ((1, 1), (1, 2), (3, 1)))
N = "number-{:06d}".format


@pytest.fixture
def w(p, monkeypatch):  # noqa: F811
    p.row, p.live, p.here, p.n = dict(ROW), True, True, 0
    monkeypatch.setattr(auto, "read", lambda: dict(p.row))
    monkeypatch.setattr(runtime, "_TELLER", None)
    monkeypatch.setattr(addresses, "is_here", lambda ref: p.here)
    monkeypatch.setattr(runtime, "deliver", lambda ref, text, cid: p.live and (p.out.append((ref, text)) or True))
    monkeypatch.setattr(asks, "now_iso", lambda: datetime.fromtimestamp(p.now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))

    def num():
        p.n += 1
        return N(p.n)

    def look(s=5):
        """A few seconds pass, and what Auto was told meanwhile."""
        was = len(p.out)
        for _ in range(s):
            runtime.tell_auto()
            p.now += 1
        return [t.removeprefix("From the operator\u2019s front page, told by the dashboard and not written to you: ")
                for ref, t in p.out[was:] if ref == "s7@alpha"]
    p.num, p.look = num, look
    p.submit(GOOD)
    p.svc.tick(A)
    assert look() == []                         # the first look: it was there before
    p.now += 60
    p.answer = lambda option="coord", text="", key=KEY, org=A: p.svc.answer(org, key, option, text, "op", n=num())
    return p


def test_what_they_do_with_a_card_is_told_once_with_their_words(w):
    w.answer()
    assert w.look(2) == [] and w.look() == [f"{Q1} they answered \u201cBlock them\u201d"] and w.look(30) == []
    w.svc.revert(A, KEY, n=w.num())
    assert w.look() == [f"{Q1} they took their answer back"]
    w.answer("own-words", "Only the drills,\nand  only on Saturdays.")
    assert w.look() == [f"{Q1} they answered \u201cOnly the drills, and only on Saturdays.\u201d"]
    w.svc.revert(A, KEY, n=w.num())
    w.look()
    good.put(w.svc, A, KEY, True, n=w.num())
    assert w.look() == [f"{Q1} they put it away with \u201cGood for now\u201d"]
    w.svc.dismiss(A, KEY, n=w.num())
    assert w.look() == [f"{Q1} they dismissed it"] and w.look(30) == []


def test_an_answered_card_is_put_away_and_an_open_question_dismissed(w):
    w.answer()
    w.now += 1
    assert w.svc.dismiss(A, KEY, n=w.num())["status"] != "rejected"
    assert w.look() == [f"{Q1} they answered \u201cBlock them\u201d; {Q1} they put the card away, their answer stands"]
    w.svc.put_back(A, KEY, n=w.num())
    assert w.look() == [f"{Q1} it is back on their page"]
    for again in (w.svc.dismiss, w.svc.put_back, w.svc.dismiss, w.svc.put_back):    # to and fro before anything was told
        again(A, KEY, n=w.num())
        w.now += 1
    said, = w.look()
    assert said.count("they put the card away, their answer stands") == 2 and "dismissed" not in said
    w.svc.revert(A, KEY, n=w.num())
    w.look()
    w.svc.dismiss(A, KEY, n=w.num())                                            # open again: this one is meant for good
    assert w.look() == [f"{Q1} they dismissed it"]


def test_an_answer_without_a_number_is_told_as_well(w):
    w.svc.answer(A, KEY, "coord", "", "op")
    assert w.look() == [f"{Q1} they answered \u201cBlock them\u201d"] and w.look(30) == []


def test_what_they_write_on_it_and_several_things_are_one_line(w):
    w.submit({**GOOD, "id": "q2"})
    w.svc.tick(A)
    w.answer(key="s1@tag:q2")
    w.now += 1
    sent = w.post("message", {"ask": KEY, "about": "x", "to": {"ref": "s1@alpha"}, "text": "What do the others say?", "org": A, "n": w.num()})
    assert sent.status_code == 200, sent.text
    assert w.look() == [f"{Q2} they answered \u201cBlock them\u201d; {Q1} they wrote on it \u201cWhat do the others say?\u201d"] and w.look(30) == []


def test_that_it_needs_them_again_and_that_it_is_finished(w):
    w.answer()
    w.look()
    w.svc.tick(A)
    w.svc.progress(A, KEY, step=1)
    assert w.look() == []                                                       # how far the work is changes no hands
    w.svc.progress(A, KEY, step=2, yours=True)
    assert w.look() == [f"{Q1} it needs them again, a step waits on them"]
    w.svc.progress(A, KEY, failed="The desk is locked.")
    assert w.look() == [f"{Q1} it needs them again, the work stopped"]
    w.svc.progress(A, KEY, done=True)
    assert w.look() == [f"{Q1} it is finished"] and w.look(30) == []


def test_a_finished_card_is_told_once_however_often_it_is_reported_on(w, monkeypatch):
    w.answer()
    w.look()
    w.svc.progress(A, KEY, done=True)
    assert w.look() == [f"{Q1} it is finished"]
    for _ in range(3):                      # a later report moves its time, and the dashboard starts anew
        w.now += 60
        w.svc.progress(A, KEY, done=True, headline="The desk has the new block now.", detail="x" * 130, result="Overdue tools block")
        monkeypatch.setattr(runtime, "_TELLER", None)
        assert w.look(30) == []


def test_a_question_good_for_now_that_needs_them_again(w):
    good.put(w.svc, A, KEY, True, n=w.num())
    w.look()
    w.submit({**GOOD, "holds_up": "Nobody can print the labels."})
    w.svc.tick(A)
    assert w.look() == [f"{Q1} it needs them again, work has come to stand still on it"] and w.look(30) == []


def test_another_organizations_cards_never_reach_it(w, monkeypatch):
    monkeypatch.setattr(runtime, "MOCK_ORGS", (A, B))
    w.svc.submit(B, "s2", "s2@alpha", "Gardener", {**GOOD, "ask": "Shall we plant the pear tree?"}, subject="s2@tag")
    w.svc.tick(B)
    w.answer(key="s2@tag:q1", org=B, option="own-words", text="Yes, by the wall.")
    assert w.svc.card(B, "s2@tag:q1")["state"] == "answered" and w.look(30) == []
    assert not [r for o in (A, B) for _k, r in runtime.message_service().view(o) if (r.get("place") or {}).get("kind") == messages.TOLD]
    w.answer()                                                                  # beside it, its own organization's
    said = w.look()
    assert said == [f"{Q1} they answered \u201cBlock them\u201d"] and "pear" not in str(w.out) and "wall" not in str([t for r, t in w.out if r == "s7@alpha"])


@pytest.mark.parametrize("row", [{}, {**ROW, "on": False}, {**ROW, "session": ""}, {**ROW, "org": "elsewhere"}])
def test_off_nothing_goes_out_and_what_happened_then_is_no_news_later(w, row):
    w.row = row
    w.answer()
    assert w.look(20) == []
    if row.get("org") != "elsewhere":
        w.row = dict(ROW)
        assert w.look(20) == []
        w.svc.revert(A, KEY, n=w.num())
        assert w.look() == [f"{Q1} they took their answer back"]


def test_its_own_cards_are_left_out(w):
    w.svc.submit(A, "s7", "s7@alpha", "Auto", GOOD, subject="s7@tag")
    w.svc.tick(A)
    w.answer(key="s7@tag:q1")
    assert [x for x in w.look(20) if "s7:q1" in x] == []


def test_away_it_finds_one_line_when_it_is_back(w):
    w.live = False
    w.answer()
    assert w.look() == []
    w.svc.revert(A, KEY, n=w.num())
    assert w.look() == []
    w.live, w.now = True, w.now + 120
    was = len(w.out)
    runtime.message_service().tick(A, "@tag:")
    assert [t.partition("to you: ")[2] for r, t in w.out[was:] if r == "s7@alpha"] == [f"{Q1} they answered \u201cBlock them\u201d; {Q1} they took their answer back"]
    assert w.look(30) == []


def test_a_restart_and_a_second_computer_neither_lose_nor_repeat_it(w, monkeypatch):
    w.answer()
    monkeypatch.setattr(runtime, "_TELLER", None)                               # it went down before it could say so
    assert w.look() == [f"{Q1} they answered \u201cBlock them\u201d"]
    monkeypatch.setattr(runtime, "_TELLER", None)
    assert w.look(20) == []
    w.here = False                                                              # the other computer leaves it to the one the session is on
    w.svc.revert(A, KEY, n=w.num())
    assert w.look(30) == [] and w.look(50) == [f"{Q1} they took their answer back"]  # and speaks when that one doesn't


def test_no_page_shows_it_and_nobody_owes_it_an_answer(w):
    w.answer()
    w.look()
    key, row = next((k, r) for k, r in runtime.message_service().current(A) if (r.get("place") or {}).get("kind") == messages.TOLD)
    s = runtime.build_state()
    assert "told by the dashboard" not in str(s) and s["auto"]["lines"] == [] and s["orgs"][0]["messages"] == []
    assert runtime.message_service().unanswered(A, "s7@alpha") == [] and row["by"] == "dashboard" and row["to"] == "s7@alpha"


def test_the_loop_looks_at_once_when_something_was_done_and_outlives_a_fault(w, monkeypatch):
    looked = []

    def tell():
        looked.append(1)
        if len(looked) == 1:
            raise OSError("busy")
        return False
    monkeypatch.setattr(runtime, "tell_auto", tell)
    monkeypatch.setattr(api, "TELL_S", 30)

    async def run():
        task = asyncio.create_task(api.tell_auto_loop())
        await asyncio.sleep(.1)
        assert len(looked) == 1
        api._kick()
        await asyncio.sleep(.1)
        assert len(looked) == 2 and not task.done()
        task.cancel()
    asyncio.run(run())


def test_on_the_real_store_it_reads_the_cards_only_when_something_was_written(org, monkeypatch):  # noqa: F811
    """Every card costs a signature; asking whether anything changed is one question."""
    import statistics
    import time
    for name in ("_ASKS", "_MESSAGES", "_SUCCESSION", "_SAY", "_ASKED", "_TELLER", "_SEEN"):
        monkeypatch.setattr(runtime, name, None)
    monkeypatch.setattr(runtime, "_TOLD_BY", (None, float("-inf")))
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "shown_orgs", lambda: (ORG,))
    monkeypatch.setattr(addresses, "is_here", lambda ref: True)
    out = []
    monkeypatch.setattr(runtime, "deliver", lambda ref, text, cid: out.append((ref, text)) or True)
    monkeypatch.setattr(auto, "read", lambda: {**ROW, "org": ORG})
    e = Env()
    e.submit(GOOD)
    e.svc.tick(A)
    row = {**e.store.get(A, KEY), "created_at": asks.now_iso()}
    for i in range(40):
        runtime.ask_service().store.write(ORG, f"s{i}@tag:q1", {**row, "session": f"s{i}", "session_ref": f"s{i}@alpha"})
    reads, real = [], runtime.own_rows
    monkeypatch.setattr(runtime, "own_rows", lambda *a, **kw: reads.append(a) or real(*a, **kw))
    assert runtime.tell_auto() is False and reads
    del reads[:]
    took = []
    for _ in range(20):
        at = time.perf_counter()
        assert runtime.tell_auto() is False
        took.append(time.perf_counter() - at)
    assert reads == [] and statistics.median(took) < .1
    print(f"a look when nothing was written: {statistics.median(took) * 1000:.1f} ms")
    good.put(runtime.ask_service(), ORG, "s3@tag:q1", True, n=N(1))
    assert runtime.tell_auto() is True and reads                        # seen; it waits a moment for more
    runtime._TELLER.clock = lambda: time.time() + 5
    assert runtime.tell_auto() is False
    assert [(ref, text.partition("to you: ")[2]) for ref, text in out] == [("s7@alpha", f"{Q3} they put it away with \u201cGood for now\u201d")]


def test_it_goes_from_this_computer_to_the_one_the_session_is_on_whatever_version_that_has(w, monkeypatch):
    """The way of every message to a session elsewhere; the other computer is asked for nothing of this kind, and its loop has no part in it."""
    from tools.dashboard import remote_api
    calls, up = [], [False]

    async def call_json(target, method, path, body=None, **kw):
        calls.append((target, method, path, body))
        return (200 if up[0] else None), {}, None
    monkeypatch.setattr(remote_api, "call_json", call_json)
    monkeypatch.setattr(addresses, "at", lambda ref: (remote_api.FLEET, "the-other"))
    monkeypatch.setattr(addresses, "is_here", lambda ref: False)
    monkeypatch.setattr(runtime, "deliver", lambda ref, text, cid: asyncio.run(runtime._deliver_async(ref, text, cid)))
    monkeypatch.setattr(runtime.message_service(), "deliver", runtime.deliver)
    monkeypatch.setattr(runtime.message_service(), "hand", lambda *a: calls.append(("handed", *a)))
    w.answer()
    w.look()
    key, row = next((k, r) for k, r in runtime.message_service().current(A) if (r.get("place") or {}).get("kind") == messages.TOLD)
    assert row["delivery"] == "waiting" and len(calls) == 1                     # the other one is away
    up[0], w.now = True, w.now + 120
    runtime.message_service().tick(A, "@other:")                                # a computer sends what was written on it, and nothing else
    assert len(calls) == 1 and "@tag:" in key
    runtime.message_service().tick(A, "@tag:")
    target, method, path, body = calls[-1]
    assert (len(calls), target, method, path, body["tmux_session"]) == (2, (remote_api.FLEET, "the-other"), "POST", "/api/session/send", "s7")
    assert body["message"].endswith(f"{Q1} they answered \u201cBlock them\u201d")
    assert dict(runtime.message_service().current(A))[key]["delivery"] == "delivered"
