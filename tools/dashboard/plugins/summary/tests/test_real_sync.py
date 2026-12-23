"""Answers over the real sync engine: two machines of one operator, each with
its own database and its own sync worker, over sockets (fleet_sync/harness).
test_two_machines.py models that engine; this runs it."""
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tools.dashboard.plugins.summary import updates
from tools.dashboard.plugins.summary.tests.test_asks import GOOD
from tools.network.fleet_sync.harness import HarnessFleet

ORG, KEY = "alpha", "s1@sjc:q1"
REPO = Path(__file__).resolve().parents[5]


class Node:
    def __init__(self, fleet, index, name, skew, code, org=ORG, orgs_dir=None):
        self.name = name
        self.p = subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("sync_node.py")), str(orgs_dir or fleet.org_db_path(index, ORG).parent), org, name, str(skew)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, cwd=code,
            env={**os.environ, "PYTHONPATH": str(code)})
        while "ready" not in (line := self.p.stdout.readline()):
            assert line, f"{name} did not start"

    def __call__(self, do, **kw):
        self.p.stdin.write(json.dumps({"do": do, **kw}) + "\n")
        self.p.stdin.flush()
        while not (line := self.p.stdout.readline()).startswith("{"):
            assert line, f"{self.name} ended"
        out = json.loads(line)
        assert "ok" in out, out
        return out["ok"]

    def post(self, path, body, **kw):
        return self("post", path=path, body=body, **kw)


def until(what, timeout=25.0, label=""):
    t = time.monotonic()
    while True:
        got = what()
        if got:
            return got, time.monotonic() - t
        if time.monotonic() - t > timeout:
            return None, timeout
        time.sleep(0.03)


def rounds(tmp_path, count, *, skew=(0, 0), told=False, code=REPO):
    """*count* times: the operator answers on Home while the session's machine
    writes the same card before the answer is there; then the session reports,
    and the operator takes the answer back. Returns what became of each."""
    fleet = HarnessFleet(tmp_path / "fleet", size=2, org_scopes=(ORG,)).build()
    seen = []
    try:
        fleet.start_all()
        home, sjc = Node(fleet, 0, "home", skew[0], code), Node(fleet, 1, "sjc", skew[1], code)
        ask = {**GOOD, "id": "q1"}
        assert sjc.post("ask", ask)["status"] == 200
        sjc("tick")
        assert until(lambda: (home("card", key=KEY) or {}).get("state") == "shown", label="the question")[0]
        for i in range(count):
            text = f"Answer number {i}, in their own words."
            out = home.post("answer", {"ask": KEY, "option": "own-words", "text": text})
            assert out["status"] == 200, out
            # Before the answer can have synced, the session's machine writes the card.
            sjc.post("ask", {**ask, "why": f"Reworded {i} times."})
            sjc("tick")
            if told:
                sjc.post("answer/arrived", {"org": ORG, "ask": KEY, "op": home("mine", key=KEY)}, **{"as": "machine"})

            def there(node):
                c = node("card", key=KEY)
                return c["state"] == "answered" and c["answer"]["text"] == text and c["answer"]["delivery"] == "delivered"

            def arrived():
                sjc("tick")
                return there(sjc)
            ok, took = until(arrived, timeout=25 if code == REPO else 6)
            if ok:
                r = sjc.post("ask/q1/progress", {"step": 1, "title": f"Work {i}", "steps": ["a", "b"], **updates.EXAMPLE["working"]})
                assert r["status"] == 200, r
                ok, _t = until(lambda: there(home) and home("card", key=KEY)["answer"]["work"]["title"] == f"Work {i}")
            seen.append((bool(ok), round(took, 2)))
            back = home.post("revert", {"ask": KEY})["body"]["status"]
            if back == "reverted":
                assert until(lambda: sjc("tick") or sjc("card", key=KEY)["state"] != "answered")[0]
            until(lambda: home("card", key=KEY)["state"] == "shown" and sjc("card", key=KEY)["state"] == "shown", timeout=10)
        heard = sjc("heard") + home("heard")
        rounds.refused = (home("refused"), sjc("refused"))
        return seen, [h for h in heard if h.startswith("Answer from the operator")]
    finally:
        for n in ("home", "sjc"):
            if n in locals():
                locals()[n].p.kill()
        fleet.shutdown()


@pytest.mark.parametrize("skew,count", [((0, 0), 3), ((2, 0), 2)])
def test_every_answer_arrives_once_over_the_real_engine(tmp_path, skew, count):
    """With clocks two seconds apart too: the engine refuses the slower machine's
    writes until it has caught up with what it received, so they come late, but
    none is lost or doubled. Short here; 20 rounds each way were run on
    2026-12-22, and the code before the operator's own rows lost 6 answers of 6."""
    seen, heard = rounds(tmp_path, count, skew=skew)
    assert [ok for ok, _t in seen] == [True] * count, seen
    assert [f"number {i}," in h for i, h in enumerate(heard)] == [True] * count, heard


@pytest.mark.parametrize("new_on", ["home", "sjc"])
def test_a_handover_over_the_real_engine(tmp_path, new_on):
    """s1 on SJC hands over to s2: an open question, an answer and a message it
    never got because it had ended, and work under way. Here the old machine is
    asked by the test; in production, by runtime.take_over."""
    fleet = HarnessFleet(tmp_path / "fleet", size=2, org_scopes=(ORG,)).build()
    nodes = []
    try:
        fleet.start_all()
        home, sjc = nodes = [Node(fleet, i, n, 0, REPO) for i, n in enumerate(("home", "sjc"))]
        new, ref = (home, "s2@home") if new_on == "home" else (sjc, "s2@sjc")
        for q in ("q1", "open", "going"):
            assert sjc.post("ask", {**GOOD, "id": q})["status"] == 200
        sjc("pass")

        def card(node, q):
            return node("card", key=f"s1@sjc:{q}") or {}
        assert until(lambda: all(card(home, q).get("state") == "shown" for q in ("q1", "open", "going")))[0]
        home.post("answer", {"ask": "s1@sjc:going", "option": "coord"})
        assert until(lambda: sjc("pass") or (card(sjc, "going").get("answer") or {}).get("delivery") == "delivered")[0]
        assert sjc.post("ask/going/progress", {"step": 1, **updates.EXAMPLE["working"]})["status"] == 200
        sjc("ended", session="s1")
        home.post("answer", {"ask": KEY, "option": "coord"})
        home("write", to="s1@sjc", text="Where are we?")
        assert until(lambda: sjc("pass") or (card(sjc, "q1").get("answer") or {}).get("delivery") == "waiting")[0]

        r = sjc.post("succeed", {"org": ORG, "from": "s1", "to": ref, "tag": new.name}, **{"as": "machine"})
        assert r["status"] == 200 and len(r["body"]["cards"]) == 3 and r["body"]["busy"] == 0, r

        def all_there():
            for n in nodes:
                n("pass")
            return all(card(n, q)["session_ref"] == ref for n in nodes for q in ("q1", "open", "going")) and \
                (card(home, "q1")["answer"] or {}).get("delivery") == "delivered"
        assert until(all_there)[0]
        for q in ("q1", "going"):
            r = new.post(f"ask/s1:{q}/progress", {"step": 2, **updates.EXAMPLE["working"]}, session="s2")
            assert r["status"] == 200, r
        assert until(lambda: all(card(n, q)["answer"]["work"]["steps"][1]["state"] == "active" for n in nodes for q in ("q1", "going")))[0]
        home.post("answer", {"ask": "s1@sjc:open", "option": "author"})
        assert until(lambda: all_there() and (card(home, "open").get("answer") or {}).get("delivery") == "delivered")[0]
        # The message is tried again a minute after its last try; the page already names the successor.
        assert [m["to"]["ref"] for m in home("messages")] == [ref]
        got = [(to, text) for n in nodes for to, text in zip(n("to"), n("heard")) if text.startswith("Answer from")]
        assert [to for to, _t in got].count(ref) == 2 and len(got) == 3, got
    finally:
        for n in nodes:
            n.p.kill()
        fleet.shutdown()


def test_what_a_session_says_on_one_machine_is_read_on_the_other(tmp_path, count=4):
    """The conversation on the overview: the session is on SJC, the operator on
    Home. Every line of both arrives, in order, on both. How long it takes is
    in ``took`` (seconds from the command to the other machine)."""
    fleet = HarnessFleet(tmp_path / "fleet", size=2, org_scopes=(ORG,)).build()
    nodes, took = [], []
    try:
        fleet.start_all()
        home, sjc = nodes = [Node(fleet, i, n, 0, REPO) for i, n in enumerate(("home", "sjc"))]
        home("answers", ref="s1@sjc")
        assert until(lambda: sjc("talk"))[0]

        def lines(node):
            return [(x["who"], x["text"]) for x in node("talk")["lines"]]
        want = []
        for i in range(count):
            assert sjc.post("say", {"text": f"Line {i}."})["body"]["status"] == "said"
            want.append(("them", f"Line {i}."))
            ok, t = until(lambda: lines(home) == want)
            assert ok, lines(home)
            took.append(round(t, 2))
            time.sleep(1.05)                                # stamps are whole seconds
            assert home.post("message", {"overview": True, "to": {}, "text": f"And {i}?"})["body"]["delivered"] is True
            want.append(("you", f"And {i}?"))
            assert until(lambda: lines(sjc) == want)[0], lines(sjc)
            time.sleep(1.05)
        test_what_a_session_says_on_one_machine_is_read_on_the_other.took = took
        assert max(took) < 5, took
    finally:
        for n in nodes:
            n.p.kill()
        fleet.shutdown()


def test_an_answer_and_a_withdrawal_that_cross_over_the_real_engine(tmp_path):
    """2026-12-23: a question was replaced 19 seconds before the operator
    answered the card they had open. In either order, synced or not."""
    fleet = HarnessFleet(tmp_path / "fleet", size=2, org_scopes=(ORG,)).build()
    nodes = []
    try:
        fleet.start_all()
        home, sjc = nodes = [Node(fleet, i, n, 0, REPO) for i, n in enumerate(("home", "sjc"))]
        for q, first in (("a", "withdraw"), ("b", "withdraw-synced"), ("c", "answer")):
            key, text = f"s1@sjc:{q}", f"My words about {q}."
            assert sjc.post("ask", {**GOOD, "id": q})["status"] == 200
            sjc("tick")
            assert until(lambda: (home("card", key=key) or {}).get("state") == "shown")[0]
            if first == "answer":
                assert home.post("answer", {"ask": key, "option": "own-words", "text": text, "asked": GOOD["ask"]})["status"] == 200
            assert sjc.post(f"ask/{q}/withdraw", {})["status"] == 200
            if first == "withdraw-synced":
                assert until(lambda: home("card", key=key)["state"] == "withdrawn")[0]
            if first != "answer":
                assert home.post("answer", {"ask": key, "option": "own-words", "text": text})["body"]["status"] == "answered"

            def there():
                sjc("tick")
                return all((c := n("card", key=key))["state"] == "answered" and c["answer"]["text"] == text
                           and c["answer"]["delivery"] == "delivered" for n in nodes)
            assert until(there)[0], (q, home("card", key=key), sjc("card", key=key))
        heard = [h for h in sjc("heard") + home("heard") if h.startswith("Answer from the operator")]
        assert [sum(f"My words about {q}." in h for h in heard) for q in "abc"] == [1, 1, 1] and len(heard) == 3
        assert home("card", key="s1@sjc:a")["answer"]["late"] == "withdrawn"
    finally:
        for n in nodes:
            n.p.kill()
        fleet.shutdown()


def test_a_question_in_the_operators_own_space_goes_between_their_machines_and_nowhere_else(tmp_path):
    """Its sets are at home in an organization; the rows lie in the personal
    store. The store decides where they go: asked on SJC, read and answered on
    Home, delivered on SJC, and no organization's store ever holds one, while
    that organization syncs beside it."""
    fleet = HarnessFleet(tmp_path / "fleet", size=2, org_scopes=(ORG,)).build()
    nodes = []
    try:
        fleet.start_all()
        for i, name in enumerate(("home", "sjc")):
            orgs = tmp_path / name / "orgs"                 # this machine's stores, where a dashboard looks for them
            orgs.mkdir(parents=True)
            (orgs / f"{ORG}.db").symlink_to(fleet.org_db_path(i, ORG))
            (orgs.parent / "personal.db").symlink_to(fleet.machines[i].db_path)
            nodes.append(Node(fleet, i, name, 0, REPO, org="personal", orgs_dir=orgs))
        home, sjc = nodes
        assert sjc.post("ask", {**GOOD, "id": "q1"})["status"] == 200
        sjc("pass")
        assert until(lambda: (home("card", key=KEY) or {}).get("state") == "shown")[0]
        assert home.post("answer", {"ask": KEY, "option": "own-words", "text": "Yes, on Friday."})["status"] == 200
        assert until(lambda: sjc("pass") or ((sjc("card", key=KEY) or {}).get("answer") or {}).get("delivery") == "delivered")[0]
        assert "Yes, on Friday." in " ".join(sjc("heard")) and home("heard") == []
        assert until(lambda: home("card", key=KEY)["answer"].get("delivery") == "delivered")[0]
        fleet.write_org(0, ORG, "note-after", "the organization's own")
        assert until(lambda: fleet.has_org(1, ORG, "note-after"))[0]
        for i in (0, 1):
            here, there = (sqlite3.connect(f"file:{p}?mode=ro", uri=True) for p in (fleet.machines[i].db_path, fleet.org_db_path(i, ORG)))
            count = "SELECT COUNT(*) FROM settings WHERE set_id LIKE 'session.ask%'"
            assert here.execute(count).fetchone()[0] >= 2 and there.execute(count).fetchone()[0] == 0
            here.close(), there.close()
    finally:
        for n in nodes:
            n.p.kill()
        fleet.shutdown()


def _together(*calls):
    """Each in a thread of its own, let go at the same moment."""
    go, got = threading.Barrier(len(calls)), [None] * len(calls)

    def run(i, call):
        go.wait()
        got[i] = call()
    them = [threading.Thread(target=run, args=x) for x in enumerate(calls)]
    [t.start() for t in them], [t.join() for t in them]
    return got


def test_a_comment_has_exactly_one_taker_on_two_machines(tmp_path, count=20):
    """Written on Home, offered to one session on each machine, and both take
    it at the same moment. Then the machine that decides is gone: nothing is
    decided until it is back; the ten minutes end meanwhile, and it alone
    gives the comment to the named one."""
    people = ["s1@sjc", "h1@home"]
    fleet = HarnessFleet(tmp_path / "fleet", size=2, org_scopes=(ORG,)).build()
    nodes = {}

    def start(i, name):
        nodes[name] = Node(fleet, i, name, 0, REPO)
        for n in nodes.values():
            n("with", peers={m: x("port") for m, x in nodes.items() if x is not n}, people=people)
        return nodes[name]
    try:
        fleet.start_all()
        home, sjc = start(0, "home"), start(1, "sjc")

        def write(text):
            r = home.post("message", {"overview": True, "everybody": True, "org": ORG, "text": text})
            assert r["status"] == 200 and r["body"]["comment"]["offered"] == 2, r
            return r["body"]

        def reply(node, session, mid):
            return node.post(f"message/{mid}/reply", {"text": f"{session} here."}, session=session)

        def line(node, mid):
            return next((x for x in node("comments") if x["id"].endswith(":" + mid)), {})
        winners = []
        for i in range(count):
            mid = write(f"Comment {i}")["id"]
            assert until(lambda: sum(f"graph ask reply {mid}" in h for h in home("heard")) == 2)[0]
            got = _together(lambda: reply(sjc, "s1", mid), lambda: reply(home, "h1", mid))
            assert sorted(r["status"] for r in got) == [200, 409], got
            who = people[0] if got[0]["status"] == 200 else people[1]
            winners.append(who)
            assert until(lambda: all((x := line(n, mid)).get("state") == "answered" and x["who"]["ref"] == who for n in (home, sjc)))[0], (line(home, mid), line(sjc, mid))
            assert [r["text"] for r in line(home, mid)["replies"]] == [f"{who.partition('@')[0]} here."]
        test_a_comment_has_exactly_one_taker_on_two_machines.winners = winners

        for n in (home, sjc):
            n("looking", seconds=4)
        mid = write("While you are gone")["id"]
        assert until(lambda: line(sjc, mid).get("state") == "looking" and sum(mid in h for h in home("heard")) == 2)[0]
        home.p.kill()
        home.p.wait()
        r = reply(sjc, "s1", mid)
        assert r["status"] == 503 and r["body"]["status"] == "undecided", r
        r = sjc.post("message/cancel", {"id": line(sjc, mid)["id"], "org": ORG})
        assert (r["status"], r["body"]) == (503, {"status": "undecided"})
        time.sleep(4.5)
        sjc("pass")
        assert line(sjc, mid)["state"] == "looking" and line(sjc, mid)["replies"] == []     # not this machine's to give away
        home = start(0, "home")
        home("pass")
        assert until(lambda: all(line(n, mid).get("state") == "handed" for n in (home, sjc)))[0], line(home, mid)
        assert line(sjc, mid)["who"]["ref"] == people[0] and reply(home, "h1", mid)["status"] == 409
        assert reply(sjc, "s1", mid)["status"] == 200
        assert until(lambda: line(home, mid)["state"] == "answered")[0]
    finally:
        for n in nodes.values():
            n.p.kill()
        fleet.shutdown()
