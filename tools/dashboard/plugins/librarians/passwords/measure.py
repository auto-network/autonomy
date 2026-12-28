"""How well and how fast a model on this computer finds the invented secrets.

    python3 -m tools.dashboard.plugins.librarians.passwords.measure http://127.0.0.1:PORT/v1 MODEL [parallel]

Every case of cases.py stands between invented lines; 60 more passages hold
nothing. It uses the librarian's own question, engine and rules, so it measures
what will run. Nothing real is read, and nothing is stored.
"""
from __future__ import annotations

import collections
import json
import random
import sys
import time

from tools.dashboard.plugins.librarians import engines, passwords
from tools.dashboard.plugins.librarians.librarian import Block, Piece
from tools.dashboard.plugins.librarians.passwords.cases import cases

LINES = (
    "def close_desk(day):\n    rows = [r for r in LOANS if r.day == day]\n    return sum(r.fee for r in rows)",
    "$ git status --short\n M desk/rules.py\n?? notes/monday.md",
    "The kiln test passed on Friday. Four members booked the bench for Saturday morning, and the volunteers want the door list by noon.",
    "INFO 09:14:02 worker started, queue=loans depth=3\nINFO 09:14:05 loan 5512 returned by member 77\nWARN 09:15:40 retry in 5 s",
    "| Tool | Out | Back |\n|---|---|---|\n| Router | Mon | Wed |\n| Sander | Tue | |",
    "token = request.headers.get('Authorization', '').partition(' ')[2]\nif not token:\n    raise Unauthorized('sign in first')",
    "I read the three reports. Two say the same: the sander is overdue. I will write to Ben and update the list.",
    "PASS tests/test_rules.py::test_overdue (0.02 s)\nPASS tests/test_rules.py::test_grace (0.01 s)\n2 passed in 0.31s",
    '{"id": "0a1b2c3d-0000-4000-8000-000000000009", "state": "open", "sha": "9f8c1e02ab77d3c4e55f60718293a4b5c6d7e8f9"}',
    "password_hash = hashlib.scrypt(pw.encode(), salt=salt, n=2**14, r=8, p=1)\nstore.write(member, password_hash.hex())",
)


def passages() -> list[tuple[dict, Piece]]:
    pick = random.Random(3)
    around = lambda: "\n\n".join(pick.sample(LINES, 5))     # noqa: E731
    out = [(c, Piece(f"{around()}\n{c['text']}\n{around()}", {})) for c in cases()]
    return out + [({"group": "nothing in it", "name": "", "value": ""}, Piece(f"{around()}\n\n{around()}", {})) for _ in range(60)]


def measure(engine: dict, ask=engines.ask) -> dict:
    todo, calls = passages(), []
    began = time.time()
    replies = ask(passwords.SECRETS.question, [p.text for _c, p in todo], engine=engine, on_call=calls.append)
    took = time.time() - began
    names = ("patterns", "model", "both")
    out = {"found": {}, "missed": collections.Counter(), "unread": 0, "passages": len(todo), "seconds": round(took, 1),
           "tokens_read": sum(c["input_tokens"] + c["cache_read_tokens"] for c in calls), "tokens_written": sum(c["output_tokens"] for c in calls)}
    for (case, piece), reply in zip(todo, replies, strict=True):
        by_rule = {f.identity for f in passwords.rules(piece)}
        try:
            by_model = {f.identity for f in passwords.read(reply, Block((piece,)))}
        except Exception:  # noqa: BLE001
            by_model, out["unread"] = set(), out["unread"] + 1
        row = out["found"].setdefault(case["group"], {"of": 0, **dict.fromkeys(names, 0)})
        row["of"] += 1
        for name, values in zip(names, (by_rule, by_model, by_rule | by_model)):
            hit = any(v in case["value"] or case["value"].split("\n")[0] in v for v in values) if case["value"] else bool(values)
            row[name] += hit
        if case["value"] and not hit:
            out["missed"][case["name"]] += 1
    out["tokens_a_second"] = round(out["tokens_read"] / took) if took else 0
    return out


if __name__ == "__main__":
    row = {"endpoint": sys.argv[1], "model": sys.argv[2], "at_once": int(sys.argv[3]) if len(sys.argv) > 3 else 4}
    print(json.dumps({"model": row["model"], **measure(row)}, indent=1))
