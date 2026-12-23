"""Which session answers the operator on the overview of their front page.

A session proposes itself with ``graph answers me``. The dashboard then files
one card of its own (asks.file_own) on the operator's page; only their answer
writes the row, under their own persona, and taking the answer back restores
who answered before. The coordinators' conditions, 2026-12-23:

- a session can propose only itself: its name comes from its bearer;
- it may ask once, and not again after a No. The operator can take the No back
  on the card; nothing else brings the question back;
- the card links the session, and a title two sessions share is refused: a
  session chooses its own title;
- one such card a day for an organization, and one open at a time;
- what is written is what the card said: a session that has ended or handed
  over since is not written, and the card says so;
- a handover carries it on when the session itself named its successor, never
  by a takeover alone; without one, nobody answers, and the page says that.
"""
from __future__ import annotations

from typing import Callable

from tools.dashboard.plugins.summary import asks
from tools.dashboard.plugins.summary.updates import clip

KIND = "summary.answering"
PREFIX = "answers-"
DAY_S = 86400


class AnsweringService:
    """``me(org)`` is this dashboard's operator there; ``now_is(org)`` who
    answers now; ``runs(ref)`` whether a session of this machine still does its
    own work; ``name(org, ref)`` its working title, or ''; ``shared(org, ref,
    title)`` whether another live session of the organization has that title."""

    def __init__(self, store, ask_service, *, me: Callable[[str], str], now_is: Callable[[str], str], runs: Callable[[str, str], bool],
                 name: Callable[[str, str], str], shared: Callable[[str, str, str], bool], tag: Callable[[], str], here: Callable[[], str], clock: Callable[[], float]) -> None:
        self.store, self.asks, self.me, self.now_is, self.runs, self.name, self.shared = store, ask_service, me, now_is, runs, name, shared
        self.tag, self.here, self.clock = tag, here, clock

    def _cards(self, org: str) -> list[tuple[str, dict]]:
        """Every card of this kind, on whichever machine it was filed."""
        return [(k, self.asks.card(org, k)) for k, r in self.asks.store.rows(org) if asks.is_dashboards(r) and r["ask_id"].startswith(PREFIX)]

    def propose(self, org: str, session: str) -> dict:
        ref, me = f"{session}@{self.here()}", self.me(org)
        if not me:
            return {"status": "refused", "error": "this dashboard's operator is not known in your organization"}
        current = self.now_is(org)
        if current.lower() == ref.lower():
            return {"status": "ok", "note": "you answer there already; say something with graph say"}
        if not self.runs(org, ref):
            return {"status": "refused", "error": "you have handed your work over; your successor can ask"}
        title = self.name(org, ref)
        if not title:
            return {"status": "refused", "error": "the card names you by your title, and you have none: graph set-label \"Two or three words\", then ask again"}
        if self.shared(org, ref, title):
            return {"status": "refused", "error": "another session has that title, so they couldn't tell which of you it is: graph set-label \"Two or three words\", then ask again"}
        mine = f"{asks.DASHBOARD}@{self.tag()}:{PREFIX}{asks.slug(session, 40)}"
        for key, row in self._cards(org):
            answered = row["state"] == "answered"
            if key == mine:
                return {"status": "refused", "error": "they have your question on their page; they answer it there" if not answered else
                        "you have asked already, and they answered. Only they can bring it back, on the card"}
            if row["state"] == "shown" and not answered:
                return {"status": "refused", "error": "another session has asked, and they haven't answered yet"}
            if self.clock() - asks._ts(row["created_at"]) < DAY_S:
                return {"status": "refused", "error": "they were asked this within the last day; once a day is enough"}
        title, had = clip(title, 40), self.name(org, current) if current else ""
        key = self.asks.file_own(org, self.tag(), self.here(), {
            "id": mine.partition(":")[2], "ask": f"Should {title} answer you on the overview?", "section": "Front page", "default": "no",
            "link": {"label": "Open the session", "href": f"/session/{ref}"},      # a title is the session's own word; this is who it is
            "why": "What you write there goes to it, and it may speak to you there. " + (
                f"Now {clip(had, 40)} does." if had else "The session you chose before no longer does." if current else "Nobody does now."),
            "options": [{"id": "yes", "label": "Yes", "then": {"title": "Setting it up", "done": f"{title} answers you on the overview"}},
                        {"id": "no", "label": "No", "then": {"title": "Nothing changed", "quiet": True}}]},
            {"kind": KIND, "session": ref, "org": org, "for": me})
        return {"status": "asked", "key": key}

    def on_answer(self, action: dict, option: str | None) -> dict | None:
        """The operator's answer; None = they took it back. What it returns is
        what the card says instead of its promise."""
        org, ref, me = action["org"], action["session"], self.me(action["org"])
        if not me or me != action.get("for"):
            raise LookupError("this card was filed for somebody else")
        row = self.store.get(org, me) or {}
        if option == "yes":
            if not self.runs(org, ref):
                return {"done_title": "That session has ended or handed over since. Nothing was changed"}
            if row.get("session") != ref:
                self.store.write(org, me, {"session": ref, "at": asks.now_iso(), "by": ref, "before": row.get("session") or ""})
        elif option is None and row.get("session") == ref:
            self.store.write(org, me, {"session": row.get("before") or "", "at": asks.now_iso(), "by": ref, "before": ""})
        elif option is None and row.get("before") == ref:           # it answers no longer, and doesn't come back after the next one either
            self.store.write(org, me, {**row, "before": ""})
        return None
