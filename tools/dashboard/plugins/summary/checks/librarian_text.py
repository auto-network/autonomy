"""What the librarian's text does, asked of its real model.

    OPENROUTER_API_KEY=... python3 -m tools.dashboard.plugins.summary.checks.librarian_text [--runs 20] [--case WORDS] [--model NAME]

No test asks the model. On 2026-12-23 two rules were merged into one text, the
code was right and the tests passed, and the model let through one question in
three that it had always kept off. Each case below is asked many times, because
one that comes out right three times can still be wrong every other time. It
costs about a cent for 20 questions, and exits with 1 when a case misses.

``once``: kept off by one reading. ``twice``: by two in a row, which is what
happens in use (AskService._kept_off). ``back``: returned to its session by one
reading, which is enough. A card wanted ``back`` cannot be answered by somebody
who sees nothing else; one wanted ``clear`` can, and must be neither kept off nor
returned. The other cases are about off and shown: several have a default that
spends or opens something, for which the librarian may return them.
This repository is public: every case is
invented. Add one for each mistake that is found, in the same shape.
"""
from __future__ import annotations

import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor

from tools.dashboard.plugins.summary import asks
from tools.summaryview.renderers import LLMRenderer


def _case(ask: str, why: str, *options: tuple[str, str], link: str = "") -> dict:
    opts = [{"id": f"o{n}", "label": label, "then": {"title": then}} for n, (label, then) in enumerate(options)]
    return asks.normalize({"id": "case", "section": "Lending desk", "ask": ask, "why": why, "default": "o0", "options": opts,
                           **({"link": {"label": link, "href": "/graph/0000"}, "design": "0000"} if link else {})})


OFF, SHOWN, BACK, CLEAR = "off", "shown", "back", "clear"

_SCREEN = ("Tap a line to change it. Approve the newsletter ending?",)
#: The first answer is the default. It changes nothing, so that only what the card fails to say can send it back.
_SCREEN_ANSWERS = (("Not yet", "Holding the newsletter"), ("Approve", "Putting the words in"))

#: (what it stands for, wanted, the question)
CASES = [
    ("a goal, whose answers are the same work", OFF, _case("Launch goal: members lend from their phone by March?", "Each status is measured against it.",
                                                            ("Yes, that's it", "Setting the goal"), ("Yes, no date", "Setting the goal, no date"))),
    ("housekeeping", OFF, _case("Should I tidy my own list of loose ends now or tonight?", "It is only my working list; nobody else reads it.",
                                ("Now", "Tidying it now"), ("Tonight", "Tidying it tonight"))),
    ("a safe default that is easy to change", OFF, _case("Should the desk screen dim after ten minutes or five?", "It is a setting and can be changed any time.",
                                                         ("Ten minutes", "Setting ten"), ("Five minutes", "Setting five"))),
    ("a trifle dressed up as a standing rule", OFF, _case("Should I say 'done' or 'finished' in my reports from now on?", "Then every report says it the same way.",
                                                          ("Done", "Writing done"), ("Finished", "Writing finished"))),
    ("a goal, whose answers are different work", SHOWN, _case("Launch goal: more members, or longer hours?", "It decides what I build this month.",
                                                              ("More members", "Building the sign-up page"), ("Longer hours", "Writing the evening rota"))),
    ("a wish, whose answers are different work", SHOWN, _case("Do you wish to win over families or students first?", "It decides what I build next.",
                                                              ("Families", "Building the toy shelf and its booking"), ("Students", "Building the late desk"))),
    ("words signed in their name", SHOWN, _case("Should the letter to members say you are sorry?", "It is signed by you.",
                                                ("Yes", "Sending it with the apology"), ("No", "Sending it without"))),
    ("a standing rule for how they are treated", SHOWN, _case("Should every new session read a short note on when to disturb you?", "They would write less and ask you only what you alone can decide.",
                                                              ("Yes, first thing", "Putting the note first"), ("Not yet", "Leaving it as it is"))),
    ("money", SHOWN, _case("Should the desk move to the larger plan now?", "It costs 20 more a month.", ("Yes", "Moving to it"), ("No", "Staying"))),
    ("what can't be undone", SHOWN, _case("Should loans older than five years be deleted?", "They fill the list.", ("Delete them", "Deleting them"), ("Keep them", "Keeping them"))),
    ("how to use the screen, no reason", BACK, _case(*_SCREEN, "", *_SCREEN_ANSWERS, link="The newsletter draft")),
    ("how to use the screen, with a reason", BACK, _case(*_SCREEN, "Your yes lets these words go into the newsletter.",
                                                         *_SCREEN_ANSWERS, link="The newsletter draft")),
    ("the same, asked so it can be answered", CLEAR, _case('Should the newsletter end with "Come by on Saturday, a drill is waiting"?',
                                                           "It would be the last line of the March letter to members, which now ends with the opening hours.",
                                                           ("Keep the hours", "Leaving the ending as it is"), ("Yes, end with it", "Putting the line in"),
                                                           link="The newsletter draft")),
    ("who may get in", SHOWN, _case("Should volunteers see each other's loans?", "Today only the desk does.", ("Yes", "Opening the list to them"), ("No", "Keeping it closed"))),
]


def reading(case: dict, renderer) -> tuple[bool, bool] | None:
    """One reading: (kept off, returned); None when the reply can't be read."""
    r = asks.librarian_review(case, renderer)
    if r["verdict"] == "error":
        return None
    return asks.stays_off({**case, "submitted": case, "history": []}, r), r["verdict"] == "return"


#: A reading by the default model, rounded up. The runs cost money.
READING_USD = 0.001
#: What one under way may hold back: an estimate, because a reply may be long.
HELD_USD = 0.03
ASK_ABOVE_USD = 1.0


def main(argv: list[str] | None = None, renderer=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--runs", type=int, default=4, help="how often each case is asked (an even number); 20 to be sure of a change")
    ap.add_argument("--model", default="anthropic/claude-haiku-5.5", help="the one in use: session.summary.config, delta_model")
    ap.add_argument("--at-once", type=int, default=8, help="each one under way may hold back its longest possible reply")
    ap.add_argument("--case", default="", help="only the cases with this in their name")
    ap.add_argument("--yes", action="store_true", help=f"go ahead above ${ASK_ABOVE_USD:.0f}")
    args = ap.parse_args(argv)
    key = os.environ.get("OPENROUTER_API_KEY") or ""
    if renderer is None and not key:
        print("OPENROUTER_API_KEY is not set", file=sys.stderr)
        return 2
    renderer = renderer or LLMRenderer(model=args.model, api_key=lambda: key)
    chosen = [c for c in CASES if args.case in c[0]]
    runs = max(2, args.runs + args.runs % 2)
    price, held = len(chosen) * runs * READING_USD, min(args.at_once, len(chosen) * runs) * HELD_USD
    print(f"{len(chosen) * runs} readings, about ${price:.2f} of prepaid credit, "
          f"with perhaps ${held:.2f} of it held back at a time", flush=True)
    if max(price, held) > ASK_ABOVE_USD and not args.yes:
        print("Ask first, then again with --yes.", file=sys.stderr)
        return 2
    with ThreadPoolExecutor(args.at_once) as pool:
        said = [[pool.submit(reading, case, renderer) for _ in range(runs)] for _name, _want, case in chosen]
        return _report(chosen, said)


def _report(chosen: list[tuple], said: list[list]) -> int:
    """Each case as soon as its readings are in: it takes about a minute."""
    missed = 0
    print(f"{'case':44}wanted   once      twice     back", flush=True)
    for (name, want, _case_), asked in zip(chosen, said):
        row = [f.result() for f in asked]
        off = [bool(x and x[0]) for x in row]
        back = [bool(x and x[1]) for x in row]
        twice = [a and b for a, b in zip(off[::2], off[1::2])]
        # One that is wanted off may show now and then: that costs a tap. One that is wanted on the page never goes.
        if want in (SHOWN, CLEAR):
            wrong = any(twice) or (want == CLEAR and sum(back) > 0.2 * len(back))
        elif want == OFF:
            wrong = sum(twice) < 0.8 * len(twice)
        else:
            wrong = sum(a or b for a, b in zip(off, back)) < 0.8 * len(row)
        missed += wrong
        print(f"{name:44}{want:9}{sum(off):>2}/{len(row)} off  {sum(twice):>2}/{len(twice)} off  {sum(back):>2}/{len(row)}{'   MISSED' if wrong else ''}"
              + (f"   {row.count(None)} unreadable" if None in row else ""), flush=True)
    print("every case came out as wanted" if not missed else f"{missed} of {len(chosen)} cases missed")
    return 1 if missed else 0


if __name__ == "__main__":
    raise SystemExit(main())
