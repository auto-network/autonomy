"""Whether a session's open questions still need an answer (auto-slkwy).

And a card whose work is under way is not left without words: see
:meth:`Rechecks._remind`.

A question outlives its reason: the work moved on, or the operator answered it
in the chat. So its session is asked, in one message for all its questions:

* after the operator wrote to it or its project: at most once in 3 hours
* once, 3 hours after the question
* then daily, only if something changed since

and never again before the operator has done something here: answered,
dismissed or wrote. A question from
before this existed (no ``recheck`` on its row) waits for the first of these.

Nobody answers within an hour: the question may be out of date. The hour counts
only while the session's machine is up. What came of it is on the question's
own row, written by the machine that owns it; the page only draws it."""
from __future__ import annotations

import logging
from typing import Any, Callable

from tools.dashboard.plugins.summary import asks
from tools.summaryview.redact import redact

logger = logging.getLogger(__name__)

EVERY_S = 3 * 3600          # between two messages to one session; also when a question is first asked about
DAILY_S = 24 * 3600
SETTLE_S = 5 * 60           # after the operator wrote: the session reads that first
REPLY_S = 3600
RETRY_S = 5 * 60
SAVE_S = 15 * 60            # how much of the hour a restart may forget
GAP_S = 3 * 60              # a longer pause between two passes: this machine was not up
QUIET_S = 3600              # work under way, without a new word on the card
KEEPS = 3                   # as often in a row with nothing new, a "keep" confirms nothing
REASON_MIN, REASON_MAX = 10, 300
LOG_MAX = 20

SILENT, ENDED, KEPT = "silent", "ended", "kept"


def fresh(row: dict, at: str, what: str = "") -> dict:
    """The record of a question put (again) at *at*: nothing asked about yet."""
    log = list((row.get("recheck") or {}).get("log") or [])
    return {"since": at, "log": (log + ([{"at": at, "what": what}] if what else []))[-LOG_MAX:]}


def confirmed_at(row: dict) -> str:
    """When its session last stood by the question."""
    rec = row.get("recheck") or {}
    return max(rec.get("kept_at") or "", rec.get("since") or row.get("created_at") or "")


def stays_first(row: dict) -> bool:
    """One that holds work up or can't be undone stays in the count."""
    return bool(row.get("holds_up")) or asks.high_stakes(row)


def for_page(row: dict) -> dict | None:
    """``{state, since, counts}`` of a question to say something about.

    state    silent  asked, and no reply within the hour
             ended   the same, and its session has ended
             kept    its session still needs it, three times with nothing new
    since    silent, ended: when its session last stood by it
             kept: the last thing that was new, at the latest the first of
             those three times
    counts   it stays in the count and in its place"""
    rec = row.get("recheck") or {}
    if not rec.get("state") or row.get("state") != "shown":
        return None
    if rec["state"] == KEPT and stays_first(row):
        return None                             # its session does answer
    return {"state": rec["state"], "since": rec["new_at"] if rec["state"] == KEPT else confirmed_at(row), "counts": stays_first(row)}


UNCOUNTED_STATE = "open, but it may be out of date: never write that it waits for the operator, or that anything waits for its answer"


def uncounted(row: dict) -> bool:
    """An open question that is no longer among those that wait for the operator."""
    return not (for_page(row) or {"counts": True})["counts"]


def state_of(row: dict) -> str:
    """The state the status writers' fingerprints go by: leaving the count and
    coming back are changes, or what they wrote about it would stay."""
    return row["state"] + ("/uncounted" if uncounted(row) else "")


def warning(row: dict) -> str:
    """What the session is told with an answer to such a question."""
    if (row.get("recheck") or {}).get("state") not in (SILENT, ENDED):
        return ""
    return (f"\nYou asked this at {row['created_at'][:16].replace('T', ' ')} UTC and have not confirmed it since "
            f"{confirmed_at(row)[:16].replace('T', ' ')} UTC. Check first whether it still applies. If it doesn't, change nothing, and "
            "say so on the card.")


def note(rec: dict, at: str, what: str) -> None:
    rec["log"] = (list(rec.get("log") or []) + [{"at": at, "what": what}])[-LOG_MAX:]


def quiet_since(row: dict) -> float:
    """When a card whose work is under way last got words; 0 = it isn't under
    way, or its next step is the operator's."""
    ans = row.get("answer") or {}
    w = ans.get("work") or {}
    if row.get("state") != "answered" or ans.get("dismissal") or ans.get("delivery") != "delivered" or w.get("quiet") or w.get("yours") \
            or w.get("state") not in ("queued", "working"):
        return 0.0
    return max(asks._ts(x or "") for x in ((w.get("update") or {}).get("at"), ans.get("delivered_at"), ans.get("at")))


def waiting(row: dict) -> bool:
    """Its session was asked and has neither replied nor run out of time."""
    rec = row.get("recheck") or {}
    return bool(rec.get("asked_at")) and not rec.get("state") and (rec.get("kept_at") or "") < rec["asked_at"]


def due(rows: list[dict], look: dict, acted: float, now: float) -> str:
    """Why a session is asked about *rows* now: wrote | time | daily | back; "" = not now."""
    recs = [r.get("recheck") or {} for r in rows]
    last = max((asks._ts(x.get("asked_at") or "") for x in recs), default=0.0)
    if last and acted <= last:
        return ""
    if any(x.get("state") == ENDED for x in recs) and not look.get("ended"):
        return "back"
    if last and now - last < EVERY_S:
        return ""
    wrote = [t for t in look.get("times") or [] if any(t > max(last, asks._ts(r["created_at"])) for r in rows)]
    if wrote and now - min(wrote) >= SETTLE_S:
        return "wrote"
    if any(x and not x.get("asked_at") and now - asks._ts(x["since"]) >= EVERY_S and acted > asks._ts(x["since"]) for x in recs):
        return "time"
    if last and now - last >= DAILY_S and (wrote or float(look.get("changed") or 0) > last or any(_new_design(r) for r in rows)):
        return "daily"
    return ""


def _revision(row: dict) -> str:
    return str((row.get("preview") or {}).get("revision") or "")


def _new_design(row: dict) -> bool:
    rec = row.get("recheck") or {}
    return "revision" in rec and rec["revision"] != _revision(row)


def message(rows: list[dict], now: float) -> str:
    one = len(rows) == 1
    lines = "\n".join(f"- {asks.id_for(r)} (asked {asks._mins(now - asks._ts(r['created_at']))} ago): \u201c{r['ask']}\u201d" for r in rows)
    return (f"{'This question of yours is' if one else 'These questions of yours are'} still open on the operator's page. "
            f"Do{'es it' if one else ' they'} still need an answer?\n{lines}\n"
            f"Reply{'' if one else ' for each'} within the hour, with one of these:\n"
            "- it does: `graph ask keep ID \"what still waits for the answer\"` (the operator doesn't see it)\n"
            "- it doesn't, or they already told you: `graph ask withdraw ID`\n"
            "- it does, but the words no longer fit: ask it again with `--id ID`\n"
            "Without a reply, their page says it may be out of date. Do nothing else because of this message.")


class Rechecks:
    """``look(org, refs)``: ``{session_ref: {times, ended, up, changed}}``, when
    the operator wrote to the session or its project, whether it has ended,
    whether its machine answers, and when it last reported something; and with
    it when the operator last did anything here, 0 = not known."""

    def __init__(self, service, *, look: Callable[[str, list[str]], tuple[dict[str, dict], float]],
                 on: Callable[[], bool] = lambda: True) -> None:
        self.svc, self.look, self.on = service, look, on
        self._last: dict[str, float] = {}
        self._waited: dict[tuple[str, str], float] = {}     # (question, asked_at) -> seconds of the hour that have counted
        self._tried: dict[str, float] = {}

    def tick(self, org: str) -> None:
        if not self.on():                       # and the hour of those already asked stands still
            return
        self.svc.ready(org)
        now = self.svc.clock()
        step = now - self._last.get(org, float("-inf"))
        self._last[org] = now
        step = step if 0 <= step <= GAP_S else 0.0
        groups: dict[str, list[tuple[str, dict]]] = {}
        quiet: dict[str, list[tuple[str, dict]]] = {}
        for key, row in self.svc.current(org):
            if not self.svc.owns(key, row) or asks.gone(row, now) or asks.is_dashboards(row):
                continue
            if row["state"] == "shown":
                groups.setdefault(row["session_ref"], []).append((key, row))
            elif quiet_since(row) and now - quiet_since(row) >= QUIET_S and row["answer"].get("reminded_for") != quiet_since(row):
                quiet.setdefault(row["session_ref"], []).append((key, row))
        if not groups and not quiet:
            return
        looked, acted = self.look(org, sorted({*groups, *quiet}))
        for ref, rows in quiet.items():
            self._remind(org, ref, rows, looked.get(ref) or {}, acted)
        for ref, rows in groups.items():
            look = looked.get(ref)
            if look is None:
                continue                        # nothing is known of it: no message, and no time counts
            open_ = [(k, r) for k, r in rows if waiting(r)]
            if open_:
                self._wait(org, ref, open_, look, now, step)
                continue
            if look.get("ended") and all((r.get("recheck") or {}).get("state") == ENDED for _k, r in rows):
                continue
            why = due([r for _k, r in rows], look, acted, now)
            if why:
                self._ask(org, ref, [(k, r) for k, r in rows if why == "wrote" or r.get("recheck")], look, why, now)

    def _remind(self, org: str, ref: str, rows: list[tuple[str, dict]], look: dict, acted: float) -> None:
        """Work under way for an hour without a new word, and the operator has
        been here since the last one: its session is reminded, once, and not
        again before it has reported (the operator, 2026-12-23: a card nobody
        updated all night)."""
        rows = [(k, r) for k, r in rows if acted > quiet_since(r)]
        if not rows or look.get("ended") or not look.get("up"):
            return
        text = ("The operator has been on their page, and "
                f"{'a card of yours has' if len(rows) == 1 else 'cards of yours have'} had no new words for over an hour:\n"
                + "\n".join(f"- {asks.id_for(r)}: \u201c{(r['answer'].get('work') or {}).get('title') or r['ask']}\u201d" for _k, r in rows)
                + "\nSay now what is true of it, also when it only waits, and for what: `graph ask progress ID --headline \"\u2026\" "
                  "--detail \"\u2026\"`. If the work is over, `--done --result \"\u2026\"` or `--failed \"why\"`. You aren't reminded again "
                  "before you have reported.")
        try:
            if not self.svc.deliver(ref, text, f"remind-{ref}-{asks.now_iso()}"):
                return                          # tried again next time
        except Exception:  # noqa: BLE001
            logger.info("summary: %s could not be reminded of its cards", ref, exc_info=True)
            return
        for key, was in rows:
            with self.svc._rows:
                row = self.svc.store.get(org, key)
                if row and self.svc.owns(key, row) and quiet_since(row) == quiet_since(was):
                    row["answer"]["reminded_for"] = quiet_since(row)
                    self.svc.store.write(org, key, row)

    def _change(self, org: str, key: str, asked_at: str | None, change: Callable[[dict, dict], Any]) -> None:
        """Change the record of a question that is still open, and still in the
        round of *asked_at*: its session or the operator may have been faster."""
        with self.svc._rows:
            row = self.svc.store.get(org, key)
            if not row or row["state"] != "shown" or not self.svc.owns(key, row):
                return
            rec = dict(row.get("recheck") or {})
            if asked_at is not None and (rec.get("asked_at") != asked_at or not waiting(row)):
                return
            change(rec, row)
            row["recheck"] = rec
            self.svc.store.write(org, key, row)

    def _ask(self, org: str, ref: str, rows: list[tuple[str, dict]], look: dict, why: str, now: float) -> None:
        at = asks.now_iso()

        def asked(rec: dict, row: dict) -> None:
            for gone in ("state", "delivered_at", "waited"):
                # One that may be out of date stays so until somebody replies.
                if gone != "state" or rec.get("state") == ENDED:
                    rec.pop(gone, None)
            rec.setdefault("since", row["created_at"])
            rec.update(asked_at=at, why=why, news_at=float(look.get("changed") or 0), new_design=_new_design(row), revision=_revision(row))
            note(rec, at, f"asked: {why}")
        for key, _row in rows:
            self._change(org, key, None, asked)
        self._send(org, ref, [k for k, _r in rows], at, look, now)

    def _send(self, org: str, ref: str, keys: list[str], at: str, look: dict, now: float) -> None:
        self._tried[ref] = now
        if look.get("ended") or not look.get("up"):
            return
        rows = [r for r in (self.svc.card(org, k) for k in keys) if r and r["state"] == "shown"]
        if not rows:
            return
        try:
            ok = bool(self.svc.deliver(ref, message(rows, now), f"recheck-{ref}-{at}"))
        except Exception:  # noqa: BLE001 — unreachable is "not delivered"; tried again
            logger.info("summary: %s could not be asked about its questions", ref, exc_info=True)
            ok = False
        if ok:
            for key in keys:
                self._waited.pop((key, at), None)       # the hour runs from when it got there
                self._change(org, key, at, lambda rec, _row: rec.update(delivered_at=asks.now_iso(), waited=0))

    def _wait(self, org: str, ref: str, rows: list[tuple[str, dict]], look: dict, now: float, step: float) -> None:
        for key, row in rows:
            rec = row["recheck"]
            if not look.get("up"):
                continue                        # its machine is silent, not the session
            at, saved = rec["asked_at"], float(rec.get("waited") or 0)
            waited = self._waited[(key, at)] = self._waited.get((key, at), saved) + step
            if waited >= REPLY_S:
                state = ENDED if look.get("ended") else SILENT

                def over(rec: dict, _row: dict) -> None:
                    rec["state"] = state
                    rec.pop("waited", None)
                    note(rec, asks.now_iso(), "no reply: ended" if state == ENDED else "no reply")
                self._change(org, key, at, over)
                self._waited.pop((key, at), None)
            elif waited - saved >= SAVE_S:
                self._change(org, key, at, lambda rec, _row: rec.update(waited=int(waited)))
        left = [(k, r["recheck"]["asked_at"]) for k, r in rows if not r["recheck"].get("delivered_at")]
        if left and now - self._tried.get(ref, float("-inf")) >= RETRY_S:
            for at in sorted({a for _k, a in left}):
                self._send(org, ref, [k for k, a in left if a == at], at, look, now)


def keep(service, org: str, key: str, reason: str) -> dict:
    """Its session still needs the answer. *reason*: what waits for it."""
    reason = " ".join(redact(str(reason or "")).split())
    if len(reason) < REASON_MIN:
        return {"status": "rejected", "error": "Say in a few words what still waits for the answer: graph ask keep ID \"...\". If nothing "
                                               "does, take the question back: graph ask withdraw ID"}
    with service._rows:
        card, row = service.card(org, key), service.store.get(org, key)
        if not card or not row:
            return {"status": "missing"}
        if card["state"] != "shown":
            return {"status": card["state"]}
        if not service.owns(key, row):
            return {"status": "elsewhere"}
        at, rec = asks.now_iso(), dict(row.get("recheck") or fresh(row, row["created_at"]))
        before = rec.get("kept_at") or ""
        if rec.get("asked_at", "") > before:            # a reply; said again unasked, it counts once
            new = rec.get("new_design") or float(rec.get("news_at") or 0) > asks._ts(before)
            rec["keeps"] = 1 if new or not before else int(rec.get("keeps") or 0) + 1
            if rec["keeps"] == 1:
                rec["new_at"] = at
        rec.update(kept_at=at, waits_for=reason[:REASON_MAX])
        rec.pop("waited", None)
        rec.pop("state", None)
        if int(rec.get("keeps") or 0) >= KEEPS:
            rec["state"] = KEPT
        note(rec, at, "kept")
        row["recheck"] = rec
        service.store.write(org, key, row)
    out = {"status": "kept", "keeps": int(rec.get("keeps") or 0)}
    if rec.get("state") == KEPT and not stays_first(row):
        out["note"] = (f"You kept it {rec['keeps']} times and nothing has changed since, so it no longer counts among their open questions. "
                       "It stays on their page and can still be answered. If it matters, ask it again with --id in words that fit today.")
    return out
