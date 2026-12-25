"""A page on a card, whose words change while the operator talks about it.

A session hands a page over with its card (``graph ask page``): one version of
a design that draws itself from a state, words by named places. From then on
the session sends words for those places (``graph ask words``) and nothing
else: the page stays the one they were shown, so what is sent can never be
code. The front page draws it in the closed frame (page/auto-frame.js) and
puts the words in.

Two rows for each card, both keyed as the card, each with one writer, so none
can erase the other's:

- the session's (``session.ask.page``), written on its machine: which version of
  which design, the words as they were when it began, and every change with its
  number;
- the operator's (``session.ask.page.back``), written where they tap: the numbers
  of the changes they put back.

What stands there is read from both. "Before" is how it began; "Put it back"
undoes the last change that still counts, on every computer and also when the
session has ended.
"""
from __future__ import annotations

import json
import re
import threading
from typing import Any, Callable

from tools.dashboard.plugins.summary import asks
from tools.dashboard.plugins.summary.answers import after

PLACES_MAX, WORDS_MAX, KEPT, PLACE_MAX = 40, 600, 60, 80
NAME = re.compile(r"[A-Za-z0-9_-]+")
OPEN = ("review", "returned", "shown")        # a card that has its answer changes no more


class Refused(Exception):
    """In one sentence the session can act on."""


def places(state: Any) -> dict[str, str]:
    """``{place: words}`` of a page's state: ``title``, ``needs.0``. Raises Refused
    for one that can't be talked about place by place."""
    out: dict[str, str] = {}

    def walk(value: Any, at: str) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                if not NAME.fullmatch(str(k)):
                    raise Refused(f"The name {str(k)[:40]!r} in the page's state has more than letters, digits, - and _ in it; rename it.")
                walk(v, f"{at}.{k}" if at else str(k))
        elif isinstance(value, list):
            for n, v in enumerate(value):
                walk(v, f"{at}.{n}" if at else str(n))
        elif isinstance(value, str) and value.strip():
            if len(at) > PLACE_MAX:
                raise Refused(f"The place {at[:40]}… lies too deep in the page's state; keep it flatter.")
            if len(value) > WORDS_MAX:
                raise Refused(f"{at} has {len(value)} characters; a place has at most {WORDS_MAX}. Divide it into several places.")
            out[at] = asks.redact(value)
    walk(state, "")
    if not out:
        raise Refused("The page's fixture has no words in it. The page has to draw its words from its fixture, each at a place with a name.")
    if len(out) > PLACES_MAX:
        raise Refused(f"The page's state has {len(out)} places with words; at most {PLACES_MAX} can be talked about. Leave out what isn't in question.")
    return out


def state_of(fixture: str, name: str = "") -> tuple[str, dict]:
    """The one state of a design's fixture to begin with: the one named *name*,
    else the first, else the fixture itself."""
    try:
        data = json.loads(fixture or "{}")
    except ValueError:
        raise Refused("The design's fixture isn't JSON.") from None
    states = data.get("states") if isinstance(data, dict) else None
    if isinstance(states, dict) and states:
        if name and name not in states:
            raise Refused(f"The design has no state {name!r}; it has: {', '.join(map(repr, states))}.")
        name = name or next(iter(states))
        data = states[name]
    elif name:
        raise Refused("The design's fixture has no states with names; leave --state out.")
    if not isinstance(data, dict) or not data:
        raise Refused("The design has no fixture to draw its words from.")
    return name, data


def words(row: dict, back: dict | None = None) -> dict[str, str]:
    """The words as they stand now."""
    gone = put_back(back)
    out = {**row["begin"], **(row.get("settled") or {})}
    for c in row.get("changes") or []:
        if c["n"] not in gone:
            out.update({p: new for p, (_old, new) in c["words"].items()})
    return out


def put_back(back: dict | None) -> set[int]:
    return {x["n"] for x in (back or {}).get("put_back") or []}


def as_seen(row: dict, back: dict | None, n: int) -> dict[str, str] | None:
    """The words as the change *n* left them: what stood on a page that hadn't heard of
    a later one. None when no such words are known: another page stands there now, the
    change was put back, or it is too long ago."""
    changes, gone = row.get("changes") or [], put_back(back)
    if n in gone or not (n == row["since"] and not row.get("settled") or any(c["n"] == n for c in changes)):
        return None
    return words({**row, "changes": [c for c in changes if c["n"] <= n]}, back)


def for_page(row: dict, back: dict | None = None) -> dict:
    """What the front page draws: which page, its words now and as they began, and the
    number of the last change that counts, by which they put it back or say yes to it."""
    it = last(row, back)
    # What they said before the newest change, or before they put one back, is dealt with.
    heard = max([c["at"] for c in row.get("changes") or [] if c["n"] > row["since"]] + [x["at"] for x in (back or {}).get("put_back") or [] if x["n"] > row["since"]], default="")
    return {**{k: row.get(k) or "" for k in ("design", "machine", "revision", "title", "state")}, "n": it["n"] if it else row["since"],
            "begin": row["begin"], "words": words(row, back), **({"heard": heard} if heard else {}), **({"last": {"at": it["at"], "places": sorted(it["words"])}} if it else {})}


KIND = "page_back"              # a message that says a change was put back: no line of the conversation, and nobody replies to it


def compose(pages):
    """What the session gets when they put a change back; "" when the page is another one by now."""
    def text(row: dict, _mid: str) -> str:
        place = row["place"]
        it = pages().store.get(row["org"], place["ref"])
        if not it or place["n"] <= it["since"]:
            return ""
        cid = place["ref"].rpartition(":")[2]
        return (f"The operator put your last change on the page of your question \u201c{place.get('about')}\u201d back: {row['text']}. Don't make it again. "
                f"How its words stand now: graph ask words {cid}. No answer here is needed. (ask {cid})")
    return text


def lines(agreed: dict) -> str:
    """The words they said yes to, for the session that gets the answer."""
    return "\nThe page as they saw it, all of its words:\n" + "\n".join(f"- {place}: {text}" for place, text in agreed["words"].items())


def last(row: dict, back: dict | None = None) -> dict | None:
    """The last change that still counts."""
    gone = put_back(back)
    return next((c for c in reversed(row.get("changes") or []) if c["n"] not in gone), None)


class PageWords:
    """``find(org, design, state)`` gives ``{design, machine, revision, title, state,
    places}`` or raises Refused; ``card(org, key)`` the card's row."""

    def __init__(self, store, backs, *, card: Callable[[str, str], dict | None], find: Callable[[str, str, str], dict]) -> None:
        self.store, self.backs, self.card, self.find = store, backs, card, find
        self._lock = threading.Lock()

    def _open(self, org: str, key: str) -> dict:
        card = self.card(org, key)
        if not card or card.get("state") not in OPEN or card.get("dismissed"):
            raise Refused("That question is over: it was answered, dismissed or withdrawn. Its page changes no more.")
        return card

    def hand_over(self, org: str, key: str, design: str, state: str = "") -> dict:
        """The page goes on the card. The same one again changes nothing; another
        one, or a newer version, begins anew."""
        card = self._open(org, key)
        if card.get("options"):
            raise Refused("That question has choices of its own. A page brings its own: they say what to change, or yes. Ask with --open instead.")
        found = self.find(org, design, state)
        with self._lock:
            was = self.store.get(org, key)
            same = was and all(was.get(k) == found[k] for k in ("design", "revision", "state"))
            if not same:
                # The numbers go on, so what they put back on the page before means nothing on this one.
                n = int((was or {}).get("n") or 0)
                was = {"session_ref": card["session_ref"], **{k: found[k] for k in ("design", "machine", "revision", "title", "state")},
                       "begin": found["places"], "settled": {}, "changes": [], "n": n, "since": n, "at": asks.now_iso()}
                self.store.write(org, key, was)
        return {"status": "handed over" if not same else "there already", "revision": was["revision"], "state": was["state"],
                "words": words(was, self.backs.get(org, key))}

    def _row(self, org: str, key: str) -> dict:
        row = self.store.get(org, key)
        if not row:
            raise Refused("That question has no page yet. Hand it over first: graph ask page CARD-ID DESIGN-ID.")
        return row

    def change(self, org: str, key: str, new: dict[str, Any]) -> dict:
        """The session says some places in other words. One call is one change, which they can put back."""
        self._open(org, key)
        if not isinstance(new, dict) or not new:
            raise Refused("Say which place and its new words: graph ask words CARD-ID PLACE \"new words\".")
        with self._lock:
            row, back = self._row(org, key), self.backs.get(org, key)
            now, said = words(row, back), {}
            for place, text in new.items():
                if place not in row["begin"]:
                    raise Refused(f"The page has no place {str(place)[:PLACE_MAX]!r}. Its places: {', '.join(row['begin'])}.")
                if not isinstance(text, str) or not text.strip():
                    raise Refused(f"{place} would be empty; send the words that shall stand there.")
                text = " ".join(asks.redact(text).split())
                if len(text) > WORDS_MAX:
                    raise Refused(f"The words for {place} have {len(text)} characters; at most {WORDS_MAX}. Say it shorter.")
                if text != now[place]:
                    said[place] = [now[place], text]
            if not said:
                return {"status": "as it was", "n": row["n"], "words": now}
            before = (row.get("changes") or [{}])[-1].get("at") or row["at"]
            row = {**row, "n": row["n"] + 1, "changes": [*(row.get("changes") or []), {"n": row["n"] + 1, "at": after(asks.now_iso(), before), "words": said}]}
            gone = put_back(back)
            while len(row["changes"]) > KEPT:
                old = row["changes"].pop(0)
                if old["n"] not in gone:
                    row["settled"] = {**(row.get("settled") or {}), **{p: w for p, (_o, w) in old["words"].items()}}
            self.store.write(org, key, row)
        return {"status": "changed", "n": row["n"], "words": words(row, back)}

    def undo(self, org: str, key: str, n: int) -> dict:
        """The operator puts the change *n* back: only the last one that counts, as they
        see it. Twice the same is once."""
        self._open(org, key)
        with self._lock:
            row, back = self._row(org, key), self.backs.get(org, key) or {"put_back": []}
            if n not in put_back(back):
                it = last(row, back)
                if not it or it["n"] != n:
                    raise Refused("It has changed again meanwhile.")
                oldest = min(c["n"] for c in row["changes"])        # what is newer than this row knows stays: the row may be behind the operator's
                back = {"put_back": [*(x for x in back["put_back"] if x["n"] >= oldest), {"n": n, "at": asks.now_iso()}]}
                self.backs.write(org, key, back)
        it = next((c for c in row["changes"] if c["n"] == n), {"words": {}})
        return {"status": "put back", "n": n, "revision": row["revision"], "page": for_page(row, back),
                "said": "; ".join(f"{place} says again \u201c{old}\u201d" for place, (old, _new) in it["words"].items())}

    def agreed(self, org: str, key: str, n: int, revision: str) -> dict:
        """The words they said yes to: those of the change *n*, which is the one that
        stood on their page, also when a newer one has come in that second."""
        row, back = self.store.get(org, key), self.backs.get(org, key)
        seen = as_seen(row, back, n) if row and row["revision"] == revision else None
        if seen is None:
            raise Refused("The page has changed meanwhile. Look at it once more.")
        return {"n": n, "revision": revision, "words": seen}

    def of_cards(self, org: str, keys: list[str]) -> dict[str, dict]:
        """The pages on the cards *keys*, for the front page."""
        def some(store) -> dict[str, dict]:
            return dict(store.some(org, keys)) if hasattr(store, "some") else {k: r for k, r in store.rows(org) if k in keys}
        rows = some(self.store) if keys else {}
        backs = some(self.backs) if rows else {}
        return {k: for_page(r, backs.get(k)) for k, r in rows.items()}

    def stands(self, org: str, key: str) -> dict:
        """For the session: every place with its words now, and what they put back."""
        row, back = self._row(org, key), self.backs.get(org, key)
        return {"n": row["n"], "design": row["design"], "revision": row["revision"], "state": row["state"], "words": words(row, back),
                "put_back": sorted(x for x in put_back(back) if x > (row.get("since") or 0))}
