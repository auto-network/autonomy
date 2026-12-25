"""The operator's side of a card has a row of its own.

A row is written whole, and on every machine the newest write wins. A card had
two writers, the machine of its session and whichever dashboard the operator
used, so a report written before an answer had synced erased the answer
(reproduced 2026-12-22). Now no row has two:

* ``session.ask.answer``, keyed as the ask: what the operator did, and only
  that. Written where they act, only when they act.
* ``session.ask``: the question, and what came of the answer (delivery, work,
  progress). Written only by the machine that owns the card.

A read joins the two. The owner carries out what it finds in the operator's
row and records it in its own, naming the answer by its ``at``, so an answer
taken back or changed is never confused with the one before. ``at`` always
moves forward on one card, whatever the clocks say.

Cards answered before this kept the answer in the ask's row; it counts until
the operator's row says otherwise.

A session can take its question back, or put it differently, while the
operator has it open. Their answer belongs to what they saw, so it is taken up
all the same (taken_up): the card says what happened, and the session is told
and decides. Until 2026-12-23 such an answer was stored and nobody heard of it.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone

PICKUP_S = 120                  # the session's machine should have it by now


#: A thing the operator does has a number, made on their page before the first
#: try and kept for every other one, so that a try whose reply was lost can be
#: made again (auto-5459p). It is stored with what it did, in the same write.
NUMBER = re.compile(r"[A-Za-z0-9._-]{12,64}")
DID_S, DID_MAX = 2 * 86400, 60          # longer than anything waits on a page; more than anybody does to one card in that time


class BadNumber(ValueError):
    """A number was sent and is none: doing it without one would do it anew
    with every try, while the page believes it is safe."""


def number(body: dict) -> str:
    """The number in *body*; "" when the page names none. Raises BadNumber."""
    raw = body.get("n")
    if raw is None:
        return ""
    if not isinstance(raw, str) or not NUMBER.fullmatch(raw):
        raise BadNumber("n must be 12 to 64 letters, digits, dots, dashes or underscores; nothing was done")
    return raw


def number_of(op: dict | None) -> str:
    """The number the answer that stands was given under; "" when it had none."""
    return next((x["n"] for x in reversed((op or {}).get("did") or []) if x["what"] == "answered" and x["at"] == op.get("at")), "")


def stands_as(op: dict | None, done: dict) -> bool:
    """Whether what was *done* (an entry of ``did``) is the answer that stands."""
    return bool(op) and done["what"] in ("answered", "dismissed") and op.get("at") == done["at"] and stands(op)


def digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]


def did(op: dict | None, n: str) -> dict | None:
    """What was done to this card under the number *n*, if anything."""
    return next((x for x in (op or {}).get("did") or [] if n and x["n"] == n), None)


def with_number(op: dict, was: dict | None, n: str, what: str, of: str, now: str) -> dict:
    """*op* with what was done before, as *was* has it, and this."""
    from tools.dashboard.plugins.summary import asks
    kept = [x for x in (was or {}).get("did") or [] if x["n"] != n and asks._ts(now) - asks._ts(x["at"]) < DID_S]
    kept += [{"n": n, "what": what, "of": of, "at": now}] if n else []
    return {**{k: v for k, v in op.items() if k != "did"}, **({"did": kept[-DID_MAX:]} if kept else {})}


def after(now: str, *known: str) -> str:
    """*now*, or a second past the newest of *known* when this clock is behind."""
    newest = max([k for k in known if k] or [""])
    if now > newest:
        return now
    t = datetime.strptime(newest, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) + timedelta(seconds=1)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def of_legacy(answer: dict) -> dict:
    """The operator's row of a card answered under the old scheme."""
    return {**{k: answer.get(k) or "" for k in ("option", "label", "text", "asked", "at", "by")},
            **({"files": answer["files"]} if answer.get("files") else {}), **({"page": answer["page"]} if answer.get("page") else {})}


def stands(op: dict | None) -> bool:
    """Whether the operator's row holds an answer they have not taken back."""
    return bool(op and op.get("at") and (op.get("taken_back_at") or "") < op["at"])


def earlier(op: dict | None, standing: str = "") -> list[dict]:
    """The answers they gave on this card besides the one of the time *standing*,
    oldest first: what happened stays in the conversation, whatever they did
    after it. ``how`` it ended: "back", taken back; "changed", they edited it;
    "", the card was asked anew."""
    if not op or not op.get("at"):
        return []
    now = [] if op.get("dismissal") or op["at"] == standing else [_entry(op, "" if stands(op) else "back")]
    return list(op.get("past") or []) + now


def past(was: dict | None, replaced: bool) -> dict:
    """What a new answer's row takes over from the one before it, *was*."""
    if not was or not was.get("at"):
        return {}
    old = list(was.get("past") or [])
    if not was.get("dismissal"):
        old.append(_entry(was, "changed" if replaced and stands(was) else "" if stands(was) else "back"))
    return {"past": old[-PAST_MAX:]} if old else {}


def _entry(op: dict, how: str) -> dict:
    own = op.get("option") == OWN_WORDS
    return {**{k: op.get(k) or "" for k in ("option", "label", "at")}, "how": how, **({"remark": True} if op.get("remark") else {}),
            **({"text": op.get("text") or ""} if own and not op.get("remark") else {}), **({"files": op["files"]} if own and op.get("files") and not op.get("remark") else {})}


def is_remark(op: dict | None, at: str) -> bool:
    """Whether the answer of the time *at* was taken back and its words went to
    the session as a message, which says that too."""
    return any(x.get("at") == at and x.get("remark") for x in [op or {}, *((op or {}).get("past") or [])])


def first_work(row: dict, op: dict) -> dict:
    """The receipt as it starts, from the option's own promise."""
    from tools.dashboard.plugins.summary import updates
    opt = next((o for o in row.get("options") or [] if o["id"] == op.get("option")), None)
    th = (opt or {}).get("then") or {"title": updates.WAITING_TITLE}
    work = {"state": "done" if th.get("quiet") else "queued", "quiet": bool(th.get("quiet")), "final": bool(th.get("final")),
            "title": th.get("title", ""), "done_title": th.get("done") or ("" if not opt else th.get("title", "")),
            "note": th.get("note", ""), "by": "",
            "steps": [{"text": x, "state": "next"} for x in th.get("steps") or []]}
    if not opt:
        work["plan_needed"] = True              # the session's first report names the work and its steps
    return work


#: What of a card the operator reads and answers: kept in ``was_shown`` while
#: its session puts it differently.
FACE = ("ask", "why", "default", "options", "peek", "detail", "look_first", "link", "open_question", "design", "preview", "section")
WITHDRAWN = "The session had just taken this question back. Your answer goes to it anyway."
REWORDED = "The session was just putting this question differently. Your answer goes to it anyway."


def seen_as(row: dict, asked: str = "", option: str = "", label: str = "") -> dict:
    """The card as the operator saw it: as it reads now, or as it read before
    its session put it differently, if the new words were not shown yet or
    *asked*, the question they answered, is the old one. Where only the choices
    changed, the one they tapped tells: *option* with the words *label*."""
    was = row.get("was_shown") or {}
    def has(card):
        return any(o["id"] == option and o["label"] == label for o in card.get("options") or [])
    if was and (not was.get("replaced") or asked and asked == was["ask"] and (asked != row["ask"] or label and has(was) and not has(row))):
        return {**row, **{k: was[k] for k in FACE if k in was}}
    return row


#: What stands as the option of an answer that is none of the session's own.
#: DISMISSED is an open question the operator dismissed: it counts as an answer,
#: "not needed any more", is delivered once, can be taken back, and the
#: question can't be asked again. It is never permission for anything. Which
#: answer is one, the operator's row says (``dismissal``), never this word: a
#: session names the ids of its options.
PAST_MAX = 12                           # earlier answers of one card that stay in its conversation
OWN_WORDS, DISMISSED = "own-words", "dismissed"
RESERVED = (OWN_WORDS, DISMISSED)


def taken_up(row: dict, op: dict) -> dict:
    """*row* with the operator's answer *op* on it, whatever became of the
    question since they read it."""
    from tools.dashboard.plugins.summary import asks, updates
    out = dict(seen_as(row, op.get("asked") or "", op.get("option") or "", op.get("label") or ""))
    late = "withdrawn" if row.get("state") == "withdrawn" else "reworded" if row.get("was_shown") and (
        out["ask"] != row["ask"] or out.get("options") != row.get("options") or row.get("state") != "shown") else ""
    ans = first_answer(out, op)
    if late == "withdrawn" and asks.is_dashboards(row):         # it was settled another way: nothing is carried out
        ans.update(delivery="delivered", delivered_at=op["at"],
                   work={"state": "done", "quiet": True, "title": "This was already settled; nothing was changed", "steps": []})
    elif late == "withdrawn":                   # what its options promised no longer holds: the session says what follows
        ans["work"] = {"state": "queued", "quiet": False, "final": False, "title": updates.PASSING_TITLE, "done_title": "", "note": "",
                       "by": "", "steps": [], "plan_needed": True}
    if op.get("dismissal"):                     # nothing follows, whatever its options promised
        ans["dismissal"], ans["work"] = True, {"state": "done", "quiet": True, "title": "Dismissed", "steps": []}
        if late == "withdrawn" or asks.is_dashboards(row):      # nobody waits for it: nothing to carry out, nobody to tell
            ans.update(delivery="delivered", delivered_at=op["at"])
    if late:
        ans["late"] = late
        if not asks.is_dashboards(row) and not op.get("dismissal"):
            ans["work"]["update"] = {"headline": WITHDRAWN if late == "withdrawn" else REWORDED, "detail": "", "at": op["at"]}
    out["state"], out["answer"] = "answered", ans
    out.pop("was_shown", None)
    return out


def under_way(row: dict) -> bool:
    """Whether its session has reported on the answer that stands: then it is at
    work on it. That it has read it, nobody knows."""
    w = (row.get("answer") or {}).get("work") or {}
    return not w.get("quiet") and (w.get("state") or "queued") != "queued"


def put_instead(row: dict, was: dict) -> None:
    """The answer just taken up on *row* is their edited one, for *was*. What the
    session had got before is named to it; what never reached it, isn't. Its
    first report may have crossed the edit (made on another machine): its work
    stays then, and it is told that it had begun."""
    begun = under_way({"answer": was})
    known = {"label": was.get("label") or "", "option": was.get("option") or ""} if was.get("delivery") == "delivered" else was.get("instead_of") or {}
    if known:
        row["answer"]["instead_of"] = {**known, "begun": begun or bool(known.get("begun"))}
    if begun:
        row["answer"]["work"] = was["work"]


def untaken(row: dict) -> str:
    """The state of a card whose answer the operator took back: open again,
    but never a question its session had withdrawn."""
    return "withdrawn" if (row.get("answer") or {}).get("late") == "withdrawn" else "shown"


def first_answer(row: dict, op: dict) -> dict:
    return {**of_legacy(op), "delivery": "pending", "attempts": 0, "to": row.get("session_ref", ""), "work": first_work(row, op)}


def is_dismissed(row: dict, op: dict) -> bool:
    """Whether the operator's dismissal *op* holds. One of an answered card
    ends once, when its session has something for them (AskService._comes_back
    names the dismissal it ended, so no clock decides); the next one holds."""
    ans, at = row.get("answer") or {}, op.get("dismissed_at") or ""
    ended = (ans.get("back") or {}).get("of") if ans.get("at") == op.get("at") else None
    return at > (op.get("at") or "") and at != ended


def join(row: dict, op: dict | None, now: float | None = None) -> dict:
    """The card as it is: the operator's row decides whether and what they
    answered, the ask's row what came of it. ``earlier``: :func:`earlier`."""
    out = _join(row, op, now)
    if (op or {}).get("good_at"):
        from tools.dashboard.plugins.summary import good
        out = {**out, **good.stands(out, op)}
    before = earlier(op, (out.get("answer") or {}).get("at") or "" if out.get("state") == "answered" else "")
    return {**out, "earlier": before} if before else out


def _join(row: dict, op: dict | None, now: float | None) -> dict:
    if not op:
        return row
    held = row.get("answer") or {}
    out = dict(row)
    if is_dismissed(row, op):
        out["dismissed"], out["dismissed_at"] = True, op["dismissed_at"]
    elif op.get("at"):
        out["dismissed"] = False
    if held.get("at") and held["at"] > max(op.get("at") or "", op.get("taken_back_at") or ""):
        return out                              # the owner already heard of a newer answer than has synced here
    if not op.get("at"):
        return out
    if not stands(op):
        if row.get("state") == "answered":
            out["state"], out["answer"] = untaken(row), {}
        return out
    if row.get("state") == "answered" and held.get("at") == op["at"]:
        return out
    from tools.dashboard.plugins.summary import asks
    out = {**taken_up(row, op), **{k: out[k] for k in ("dismissed", "dismissed_at") if k in out}}
    ans = out["answer"]
    if ans["delivery"] == "pending" and now is not None and now - asks._ts(op["at"]) > PICKUP_S:
        ans["delivery"], ans["away"] = "waiting", True
    return out


class MemoryAnswers:
    """In-process store for tests and the mock; validates like Settings."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], dict] = {}

    def all(self, org: str) -> dict[str, dict]:
        return {k: dict(v) for (o, k), v in list(self._rows.items()) if o == org}

    def get(self, org: str, key: str) -> dict | None:
        v = self._rows.get((org, key))
        return dict(v) if v else None

    def write(self, org: str, key: str, row: dict) -> None:
        from tools.dashboard.plugins.summary.entrypoints.schemas import AskAnswerV1
        from tools.dashboard.plugins.summary.runtime import validate_row
        validate_row(AskAnswerV1, row)
        self._rows[(org, key)] = dict(row)
