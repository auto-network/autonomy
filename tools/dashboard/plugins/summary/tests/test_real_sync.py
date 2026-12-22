"""Answers over the real sync engine: two machines of one operator, each with
its own database and its own sync worker, over sockets (fleet_sync/harness).
test_two_machines.py models that engine; this runs it."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tools.dashboard.plugins.summary import updates
from tools.dashboard.plugins.summary.tests.test_asks import GOOD
from tools.network.fleet_sync.harness import HarnessFleet

ORG, KEY = "alpha", "s1@sjc:q1"
REPO = Path(__file__).resolve().parents[5]


class Node:
    def __init__(self, fleet, index, name, skew, code):
        self.name = name
        self.p = subprocess.Popen(
            [sys.executable, str(Path(__file__).with_name("sync_node.py")), str(fleet.org_db_path(index, ORG).parent), ORG, name, str(skew)],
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
