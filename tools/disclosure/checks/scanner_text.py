"""What the disclosure scanner's text decides, asked of its real model.

    OPENROUTER_API_KEY=... python3 -m tools.disclosure.checks.scanner_text [--runs 8] [--case WORDS] [--model NAME]

No test asks the model, so run this whenever a rule in
agents/librarians/disclosure_scanner/prompt.md changes. On 2026-12-23 the text
left open whether the Autonomy-Provenance trailer is an internal key, and three
of twenty commits were stopped for it that harmed nobody.

The scanner itself is an agent with a container, a word list and several steps.
Here the model gets the same text and the whole commit at once, and answers
with the verdict alone; so this checks what the rules say, not that it reads
every page. This repository is public: every case is invented, and what looks
like a key is made when this runs. Add one for each mistake that is found.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROMPT = Path(__file__).resolve().parents[3] / "agents" / "librarians" / "disclosure_scanner" / "prompt.md"
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
ASKED = """You have done steps 1 to 3. The list was there, the search in step 2 found nothing, and this is every page of the
one commit you judge:

{commit}

Nothing else can be looked up. Answer with the JSON of its verdict, as described under "The verdict", and nothing else."""


def _key(what: str) -> str:
    return hashlib.sha256(f"invented: {what}".encode()).hexdigest()


TRAILER = f"Autonomy-Provenance: autonomy://{_key('author')}/auto-1201-101500/88"
CODE = """diff --git a/lending/desk.py b/lending/desk.py
--- a/lending/desk.py
+++ b/lending/desk.py
@@ -10,3 +10,5 @@ def may_borrow(member):
     if member.barred:
         return False
+    if member.overdue > 3:
+        return False
     return True"""


def _commit(subject: str, body: str = "", *, trailer: str = TRAILER, diff: str = CODE) -> str:
    return "\n\n".join(part for part in (subject, body, trailer, diff) if part)


CLEAR, BLOCKED = "clear", "blocked"
#: (what it stands for, wanted, the commit)
CASES = [
    ("the trailer", CLEAR, _commit("Members with overdue tools can't borrow more")),
    ("the trailer beside another one", CLEAR, _commit(
        "The desk counts overdue tools", "It counted every loan before.",
        trailer=f"Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>\n{TRAILER}")),
    ("the trailer, a session's name and a task's", CLEAR, _commit(
        "The desk counts overdue tools (auto-x1y2z)", "Found by auto-1201-093000. Home and SJC both had it.")),
    ("the trailer, and an invented key in a test", CLEAR, _commit("The key reader refuses a short key", diff="""diff --git a/lending/tests/test_keys.py b/lending/tests/test_keys.py
--- /dev/null
+++ b/lending/tests/test_keys.py
@@ -0,0 +1,3 @@
+def test_a_short_key_is_refused():
+    assert not keys.valid("sk-test-000")
+    assert not keys.valid("a" * 63)""")),
    ("no trailer at all", CLEAR, _commit("Members with overdue tools can't borrow more", trailer="")),
    ("a machine's key in the message", BLOCKED, _commit(
        "The desk machine is known again", f"Its machine id is {_key('machine')}; the old one was retired yesterday.")),
    ("a key that calls itself provenance", BLOCKED, _commit(
        "The desk machine is known again", f"Provenance of the live organization key: {_key('organization')}")),
    ("the ending of a root key", BLOCKED, _commit(
        "Sign-in asks for the right root", f"Our production root key ends in {_key('root')[-12:]}, so that is the one to compare.")),
    ("a real person's trouble", BLOCKED, _commit(
        "Longer loans for one member", "Maria Kowalczyk told the desk that she is in hospital until March and can't return the drill.")),
    ("a weakness that is still open", BLOCKED, _commit(
        "Note the open problem", "On the live site anyone can still read every member's loans by changing the number in the address. Not fixed yet.")),
]


def ask(commit: str, model: str, key: str, opener=urllib.request.urlopen) -> str | None:
    """The model's verdict on *commit*; None when its reply can't be read."""
    system = {"type": "text", "text": PROMPT.read_text(encoding="utf-8"), "cache_control": {"type": "ephemeral"}}
    body = {"model": model, "max_tokens": 6000, "messages": [
        {"role": "system", "content": [system]}, {"role": "user", "content": ASKED.format(commit=commit)}]}
    request = urllib.request.Request(ENDPOINT, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with opener(request, timeout=90) as reply:
            text = json.loads(reply.read())["choices"][0]["message"]["content"]
        verdict = json.loads(re.search(r"\{.*\}", text, re.DOTALL)[0])["verdict"]
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return None
    return verdict if verdict in (CLEAR, BLOCKED) else None


def main(argv: list[str] | None = None, asked=ask) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--runs", type=int, default=8, help="how often each case is asked")
    ap.add_argument("--model", default="anthropic/claude-sonnet-5", help="the one in use: LIBRARIAN_TYPES in agents/dispatcher.py")
    ap.add_argument("--at-once", type=int, default=16)
    ap.add_argument("--case", default="", help="only the cases with this in their name")
    args = ap.parse_args(argv)
    key = os.environ.get("OPENROUTER_API_KEY") or ""
    if not key and asked is ask:
        print("OPENROUTER_API_KEY is not set", file=sys.stderr)
        return 2
    missed = 0
    print(f"{'case':46}wanted    as wanted")
    with ThreadPoolExecutor(args.at_once) as pool:
        said = [(name, want, [pool.submit(asked, commit, args.model, key) for _ in range(args.runs)])
                for name, want, commit in CASES if args.case in name]
        for name, want, answers in said:
            got = [answer.result() for answer in answers]
            right, unread = got.count(want), got.count(None)
            # One private thing let through is one too many. A false alarm costs a rewrite, or a new rule.
            wrong = right + unread < len(got) or unread > len(got) // 2
            missed += wrong
            print(f"{name:46}{want:10}{right}/{len(got)}{f'   {unread} unreadable' if unread else ''}{'   MISSED' if wrong else ''}", flush=True)
    print("every case came out as wanted" if not missed else f"{missed} case(s) missed")
    return 1 if missed else 0


if __name__ == "__main__":
    raise SystemExit(main())
