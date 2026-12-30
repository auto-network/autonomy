"""Auto's session hears when a card changes hands.

What the operator does with a card (answers it, writes on it, hides it with
"Good for now", dismisses it, takes an answer back), and that one needs them
again or is finished, goes to the session that is Auto (auto.py) as one line,
several within a few seconds as one. Only while Auto is on, and only for cards
of the organization its row names: of another organization's cards nothing
leaves here, not even a title. Its own cards are left out, their answers reach
it anyway.

It lies among the messages (messages.py), as a kind of its own that no page
shows, and is delivered, kept while the session is away and tried again as they
are. Nothing is remembered beside that: each thing that happened has its time
in the card's rows, and the message names what it told (``place.about``), so a
restart and a second computer neither lose nor repeat it. When two computers
run this, the one the session is on speaks, and the other only for it.
"""
from __future__ import annotations

import hashlib
import re
from typing import Callable, Iterator, NamedTuple

from tools.dashboard.plugins.summary import answers, asks, good, messages, updates

KIND = messages.TOLD
HERE = "here"                   # place.ref of what was told where the session runs
NEW_S = 600                     # after a start, what is older is no news
SETTLE_S, MOST_S = 3, 10        # wait for more, but not for ever
BEHIND_S = 60                   # how long the other computer leaves it to that one
WORDS, TITLE, FULL = 300, 90, 6000
DID = {"answered": "they answered", "dismissed": "they dismissed it", "reverted": "they took their answer back", "good": "they put it away with \u201cGood for now\u201d",
       "not_good": "it is back on their page", "put_back": "it is back on their page"}
AGAIN = {good.CHANGED: "it asks something else now", good.HELD: "work has come to stand still on it", good.DUE: "its answer is needed soon",
         good.ASKS: "its session asks them something", good.DONE: "what they had asked for on it is done", **asks.BACK_FOR}
BEGIN = "From the operator\u2019s front page, told by the dashboard and not written to you: "


class Fact(NamedTuple):
    id: str                     # the same as long as it is the same thing
    at: str                     # when; "" when nobody wrote that down
    line: str


def short(key: str) -> str:
    """``<session>:<ask id>``, as a link to the card names it."""
    return re.sub(r"^([^@:]+)@[^:]+:", r"\1:", key)


def _quoted(words: str, most: int = WORDS) -> str:
    return f" \u201c{updates.clip(' '.join(words.split()), most)}\u201d"


def _did(x: dict, did: list[dict], op: dict) -> str:
    """What they did, in words. A card with an answer is only put away; an open question is dismissed."""
    if x["what"] == "dismissed" and not (op.get("dismissal") and op.get("at") == x["at"]):
        before = [y["what"] for y in did[:did.index(x)] if y["what"] in ("answered", "reverted")]
        if op.get("dismissed_at") == x["at"] or before[-1:] == ["answered"]:
            return "they put the card away, their answer stands"
    return DID[x["what"]]


def _mark(f: Fact) -> str:
    """A card is finished once for each answer: a later report moves the time it
    carries, so that time is no part of its mark."""
    at = "" if f.id.endswith("|done") else f.at
    return hashlib.sha256(f"{f.id}|{at}".encode()).hexdigest()[:8]


def facts(cards: list[tuple[str, dict]], ops: dict[str, dict], written: list[tuple[str, dict]], back: dict[str, str], but: str) -> Iterator[Fact]:
    """Everything that stands in the rows of *cards* without those of the
    session *but*. *back*: why one that was good for now is there again."""
    named = {}
    for key, row in cards:
        if (row.get("session_ref") or "").lower() == but.lower():
            continue
        op, ans = ops.get(key) or {}, row.get("answer") or {}
        name = named[key] = f"{short(key)}, the question{_quoted(row.get('ask') or '', TITLE)}:"
        did = list(op.get("did") or [])
        if op.get("at") and not op.get("dismissal") and all(x["at"] != op["at"] for x in did):      # a page that gives no number
            did.append({"n": op["at"], "what": "answered", "at": op["at"]})
        for x in did:
            said = ""
            if x["what"] == "answered" and x["at"] == op.get("at"):
                said = _quoted((op.get("text") if op.get("option") == answers.OWN_WORDS else op.get("label")) or "")
            if x["what"] in DID:
                yield Fact(f"{key}|{x['n']}", x["at"], f"{name} {_did(x, did, op)}{said}")
        w = ans.get("work") or {}
        if row.get("state") == "answered" and not w.get("quiet"):
            stands = f"{key}|{ans.get('at')}|"
            why = "yours" if w.get("yours") else "failed" if w.get("state") == "failed" else ""
            if w.get("state") == "done":
                yield Fact(stands + "done", w.get("at") or "", f"{name} it is finished")
            elif why or ans.get("back"):
                why = why or ans["back"]["why"]
                yield Fact(stands + why, w.get("at") or ans["back"]["at"], f"{name} it needs them again, {AGAIN.get(why, why)}")
        if back.get(key):
            yield Fact(f"{key}|{op.get('good_at')}|{back[key]}", "", f"{name} it needs them again, {AGAIN.get(back[key], back[key])}")
    for mid, r in written:
        place = r.get("place") or {}
        if place.get("kind") == "card" and place.get("ref") in named and not place.get("taken_back") and not (r.get("comment") or {}).get("cancelled_at"):
            yield Fact(f"msg:{mid}", r["at"], f"{named[place['ref']]} they wrote on it{_quoted(r['text'] or 'only what is attached')}")


class Teller:
    def __init__(self, *, cards: Callable[[str], tuple[list, dict]], messages, back: Callable[[str, list], dict[str, str]],
                 tag: Callable[[], str], is_here: Callable[[str], bool], clock: Callable[[], float]) -> None:
        self.cards, self.messages, self.back, self.tag, self.is_here, self.clock = cards, messages, back, tag, is_here, clock
        self._known: set[str] | None = None     # None: nothing has been looked at yet
        self._was_off = False
        self._waiting: dict[str, tuple[Fact, float]] = {}

    @property
    def waits(self) -> bool:
        return bool(self._waiting)

    def tick(self, them: dict) -> bool:
        """Look once, and tell what is new. Whether something waits for more to come."""
        if not them:
            self._known, self._was_off, self._waiting = None, True, {}
            return False
        org, now = them["org"], self.clock()
        cards, ops = self.cards(org)
        written = self.messages.current(org)
        found = {f.id: f for f in facts(cards, ops, written, self.back(org, cards), them["session"])}
        mine = [(k, r) for k, r in written if (r.get("place") or {}).get("kind") == KIND]
        told = {m for _k, r in mine for m in str(r["place"].get("about") or "").split()}
        if self._known is None:                 # started: what happened just now is news; switched on: nothing before it is
            since = 0 if self._was_off else NEW_S
            self._known, self._was_off = {f.id for f in found.values() if not f.at or now - asks._ts(f.at) >= since}, False
        for f in found.values():
            if f.id not in self._known and _mark(f) not in told:
                self._waiting.setdefault(f.id, (f, now))
        self._known = set(found)                # what is over may happen again
        self._waiting = {i: x for i, x in self._waiting.items() if _mark(x[0]) not in told}
        if not self._waiting:
            return False
        heard = [t for _f, t in self._waiting.values()]
        if now - max(heard) < SETTLE_S and now - min(heard) < MOST_S:
            return True
        here = self.is_here(them["session"])
        if not here and any(r["place"].get("ref") == HERE for _k, r in mine) and now - max(heard) < BEHIND_S:
            return True
        self._tell(org, them["session"], sorted((f for f, _t in self._waiting.values()), key=lambda f: f.at or "~"), here, mine)
        self._waiting = {}
        return False

    def _tell(self, org: str, to: str, new: list[Fact], here: bool, mine: list[tuple[str, dict]]) -> None:
        text, about = "; ".join(f.line for f in new), " ".join(_mark(f) for f in new)
        # Away: it finds one line when it is back, not one for each time.
        for key, r in mine:
            if r.get("delivery") != "delivered" and r["to"] == to and f"@{self.tag()}:" in key and len(r["text"]) + len(text) < FULL and self.messages.add(org, key, "; " + text, about):
                return
        self.messages.send(org, to=to, text=BEGIN + text, by="dashboard", machine_tag=self.tag(),
                           place={"kind": KIND, "ref": HERE if here else "", "about": about})
