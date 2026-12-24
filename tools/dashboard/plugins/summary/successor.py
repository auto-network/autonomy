"""When a session ends or runs out of room, and another carries on its work.

What moves: its questions (open, waiting, under way, or finished within the
week), the operator's answers that never reached it, and what they wrote to it.

Every card's row has one writer (answers.py says why), so the machine the old
session ran on makes the change: it names the successor and its machine as the
row's owner, as its own last write to that row. The successor's machine writes
nothing before it has that row. A machine in the middle of something with a
card (a delivery, the librarian) finishes first.

One row for each session that was succeeded, ``session.successor``, keyed
``<session>@<machine tag>`` and written only by that session's machine, says
who carries on. Messages follow it, so one written elsewhere before the
handover was known still finds the successor.
"""
from __future__ import annotations

import logging
from typing import Callable

from tools.dashboard.plugins.summary import asks

logger = logging.getLogger(__name__)


def name_of(ref: str) -> str:
    return (ref or "").partition("@")[0]


class SuccessionService:
    """``ended(name)`` is True only when this machine knows its session *name*
    is not running; ``of_org(org, name)`` when it knows that session as one of
    *org*'s, whether or not it still runs; ``here`` is this machine's name, ``tag`` its key tag."""

    def __init__(self, store, ask_service, *, ended: Callable[[str], bool], of_org: Callable[[str, str], bool],
                 here: Callable[[], str], tag: Callable[[], str]) -> None:
        self.store, self.asks, self.ended, self.of_org, self.here, self.tag = store, ask_service, ended, of_org, here, tag

    def _key(self, session: str) -> str:
        return f"{session}@{self.tag()}"

    def _unknown(self, org: str, session: str) -> dict | None:
        """The refusal for a session that isn't *org*'s: the same whether it is
        another organization's or no session at all."""
        return None if self.of_org(org, session) else {
            "status": "refused", "error": f"no session of your organization called {session} is known on that machine"}

    # ---- on the old session's machine ------------------------------------
    def name(self, org: str, session: str, successor: str) -> dict:
        """The old session says who carries on; the last it names holds. Nothing
        moves until the successor takes over."""
        unknown = self._unknown(org, session)
        if unknown:
            return unknown
        was = self.store.get(org, self._key(session)) or {}
        if was.get("taken_at") and name_of(was["to"]) != name_of(successor):
            return {"status": "refused", "error": f"{was['to']} has already taken over from this session"}
        self.store.write(org, self._key(session), {**was, "ref": f"{session}@{self.here()}", "to": was["to"] if was.get("taken_at") else successor,
                                                   "named_at": asks.now_iso()})
        return {"status": "ok", "named": len(self.asks.held_by(org, session))}

    def take(self, org: str, session: str, new_ref: str, new_tag: str) -> dict:
        """Hand everything of *session* to *new_ref*: only if it named that
        session, or has ended. Doing it again moves what is new since."""
        unknown = self._unknown(org, session)
        if unknown:
            return unknown
        was = self.store.get(org, self._key(session)) or {}
        if name_of(was.get("to")) != name_of(new_ref) and (was.get("taken_at") or not self.ended(session)):
            return {"status": "refused", "error": f"{was['to']} has already taken over from it" if was.get("taken_at") else
                    f"that session is still running and has not named you. Ask it to run: graph ask handover {name_of(new_ref)}"}
        self.store.write(org, self._key(session), {**was, "ref": f"{session}@{self.here()}", "to": new_ref, "tag": new_tag,
                                                   "taken_at": asks.now_iso(), "by_name": name_of(was.get("to")) == name_of(new_ref) and (not was.get("taken_at") or bool(was.get("by_name")))})
        moved, busy = self.asks.release(org, session, new_ref, new_tag)
        return {"status": "ok", "cards": [self._brief(k, r) for k, r in moved], "busy": busy, "ref": f"{session}@{self.here()}"}

    @staticmethod
    def _brief(key: str, row: dict) -> dict:
        ans = row.get("answer") or {}
        return {"id": asks.id_for(row), "ask": row["ask"], "state": row["state"], "answer": ans.get("text", ""),
                "delivery": ans.get("delivery", ""), "work": (ans.get("work") or {}).get("state", "")}

    def tick(self, org: str) -> None:
        """What a take could not move at once, because it was in use or its
        row had not arrived: moved now. A question the old session asked after
        the handover stays its own."""
        given = [(key.rpartition("@")[0], rec) for key, rec in self.store.rows(org) if key.rpartition("@")[2] == self.tag() and rec.get("taken_at")]
        rows = self.asks._current_rows(org) if given else []        # once for all; release reads anew what it moves
        for name, rec in given:
            if any(r["created_at"] <= rec["taken_at"] for _k, r in self.asks.held_by(org, name, rows)):
                self.asks.release(org, name, rec["to"], rec["tag"], asked_by=rec["taken_at"], wait_s=0)

    # ---- on every machine ------------------------------------------------
    def records(self, org: str) -> dict[str, dict]:
        """Lower-cased name@machine of each succeeded session -> its row."""
        return {str(r.get("ref") or "").lower(): r for _k, r in self.store.rows(org) if r.get("taken_at")}

    def follows(self, org: str) -> tuple[Callable[[str, str], str], Callable[[str, str], str]]:
        """:meth:`follow` and :meth:`follow_named` from one reading of the
        handovers, for who asks about a whole list."""
        records = self.records(org)
        named = {k: r for k, r in records.items() if r.get("by_name")}
        return (lambda org, ref: self.follow(org, ref, records)), (lambda org, ref: self.follow(org, ref, named))

    def follow_named(self, org: str, ref: str) -> str:
        """As :meth:`follow`, but only from a session to the one it named
        itself: who may speak to the operator is not taken over."""
        return self.follow(org, ref, {k: r for k, r in self.records(org).items() if r.get("by_name")})

    def follow(self, org: str, ref: str, records: dict[str, dict] | None = None) -> str:
        """Who *ref* is now: itself, or whoever carries on its work."""
        records, path = self.records(org) if records is None else records, []
        while ref.lower() in records:
            rec = records[ref.lower()]
            if rec in path:                                 # it went back to an earlier one: the newest handover holds
                return max(path[path.index(rec):], key=lambda r: r["taken_at"])["to"]
            path.append(rec)
            ref = rec["to"]
        return ref
