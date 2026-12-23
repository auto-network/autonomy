"""What a session says to the operator on their front page, by command.

The operator, 2026-12-23 (OD-117): the session controls "the one sentence
that's visible on the screen and maybe a subtitle for that sentence",
"directly and independently from your session log". So nothing is taken from a
transcript: ``graph say`` puts one sentence there.

One row for each session, written only by its own machine: its last lines.
What the operator writes stays a message (messages.py) with the place
"overview". The conversation is the two in order of time, put together where
it is read, so no row ever has two writers.

On the overview only the session that answers for the organization speaks
(``session.answering``, one row for each person); on a card only the session
whose card it is. A line is one thing they should know now: a new one waits
until the last was seen, unless the session says that it replaces it or that
both matter. ``seen_last`` tells
a session yes or no about its own newest line and nothing else (the
operator's seen marks are personal); ``say`` itself never says whether
something was seen.
"""
from __future__ import annotations

import secrets
import threading
from typing import Callable

from tools.dashboard.plugins.summary import asks, updates
from tools.dashboard.plugins.summary.answers import after

TEXT_AIM, TEXT_MAX, MORE_AIM, MORE_MAX, READ_MAX, KEPT = 90, 120, 140, 280, 20_000, 50
OVERVIEW = "overview"


def problems(text: str, more: str) -> list[str]:
    """Why a line can't stand as it is. Fixed rules only: saying it is quick."""
    out = []
    if len(text) > TEXT_MAX:
        out.append(f"The sentence has {len(text)} characters; aim for {TEXT_AIM}, never more than {TEXT_MAX}. The rest belongs in --more or --read.")
    if len(more) > MORE_MAX:
        out.append(f"--more has {len(more)} characters; aim for {MORE_AIM}, never more than {MORE_MAX}. The rest belongs in --read.")
    for name, words in (("sentence", text), ("--more", more)):
        what = next((w for pat, w in asks.INTERNAL if pat.search(words)), None)
        if what:
            out.append(f"The {name} contains {what}; say it in words.")
    return out


class SayService:
    """``seen(key)`` is when the operator last saw the line behind *key*;
    ``answers(org)`` the session that answers for it (name@machine) or ''."""

    def __init__(self, store, reads, *, seen: Callable[[str], str], answers: Callable[[str], str], tag: Callable[[], str]) -> None:
        #: Long texts have rows of their own: a session's row is synced whole with
        #: every sentence.
        self.store, self.reads, self.seen, self.answers, self.tag = store, reads, seen, answers, tag
        self._lock = threading.Lock()

    @staticmethod
    def seen_key(row_key: str, place: str) -> str:
        return f"say:{row_key}:{'overview' if place == OVERVIEW else 'card/' + place}"

    def say(self, org: str, session: str, ref: str, text: str, more: str = "", *, on: str = OVERVIEW, how: str = "",
            read: str = "") -> dict:
        """*on* is the overview or a card's key; *how* "instead"
        replaces the newest line there if it is still unseen."""
        text, more = (" ".join(asks.redact(str(x or "")).split()) for x in (text, more))
        read = asks.redact(str(read or "")).strip()
        if not text:
            return {"status": "rejected", "error": "nothing said"}
        if len(read) > READ_MAX:
            return {"status": "rejected", "error": f"the text to read on has {len(read)} characters; at most {READ_MAX}. Nothing was said"}
        if on == OVERVIEW and self.answers(org).lower() != ref.lower():
            return {"status": "refused", "error": "On the overview only the session that answers for the organization speaks, and that is not you. "
                                                  "Say it on a card of yours (--on CARD-ID)."}
        key = f"{session}@{self.tag()}"
        with self._lock:
            row = self.store.get(org, key) or {"ref": ref, "lines": []}
            lines = list(row.get("lines") or [])
            wrong = problems(text, more)
            if wrong and row.get("returned") != on:
                self.store.write(org, key, {**row, "ref": ref, "returned": on})
                return {"status": "returned", "notes": wrong}
            last = self._last(row, on)
            if how == "instead" and last and not self._saw(key, on, last):      # one they have seen stays
                lines.remove(last)
            n = int(row.get("n") or 0) + 1              # the order of this session's lines, whatever any clock says
            line = {"n": n, "id": secrets.token_hex(4), "text": updates.clip(text, TEXT_MAX), "more": updates.clip(more, MORE_MAX), "on": on,
                    "at": after(asks.now_iso(), last["at"] if last else "")}
            if read:
                self.reads.write(org, f"{key}:{line['id']}", {"text": read, "at": line["at"]})
                line["read_on"] = True
            self.store.write(org, key, {**row, "ref": ref, "n": n, "returned": "", "lines": (lines + [line])[-KEPT:]})
        return {"status": "said", "id": line["id"]}

    @staticmethod
    def _last(row: dict | None, on: str) -> dict | None:
        return next((x for x in reversed((row or {}).get("lines") or []) if x["on"] == on), None)

    def _saw(self, key: str, on: str, last: dict) -> bool:
        return self.seen(self.seen_key(key, on)) >= last["at"]

    def seen_last(self, org: str, session: str, on: str = OVERVIEW) -> dict:
        """Whether the operator has seen *session*'s own newest line there:
        {"seen": true | false}, or null when it has said nothing."""
        key = f"{session}@{self.tag()}"
        last = self._last(self.store.get(org, key), on)
        return {"seen": self._saw(key, on, last) if last else None}

    def thread(self, org: str, refs: set[str], written: list[dict], on: str = OVERVIEW) -> list[dict]:
        """The conversation, oldest first: the lines of the sessions *refs* (the
        one that answers, and those whose work it carries on) and what the
        operator *written* there."""
        said = [{"id": f"say:{k}/{x['id']}", "who": "them", "text": x["text"], "more": x.get("more") or "", "at": x["at"], "n": x["n"],
                 **({"read_on": f"{k}:{x['id']}"} if x.get("read_on") else {}),
                 "seen_key": self.seen_key(k, on)}
                for k, r in self.store.rows(org) if r["ref"].lower() in refs for x in r.get("lines") or [] if x["on"] == on]
        # Between the two sides time decides, there is nothing else; within one
        # session its own count does.
        out = sorted(said + [{**w, "who": "you"} for w in written], key=lambda x: (x["at"], x["who"] == "them", x.get("n") or 0))
        return out[-KEPT:]
