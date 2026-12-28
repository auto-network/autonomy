"""A comment on the overview that looks for the one session it concerns.

The operator writes it without naming anybody. It is offered to the sessions
of the organization that are at work, the first that says it is its own has
it, and after ten minutes without anybody it goes to the session named for the
organization.

It is a message (messages.py) and lies on the message's own row, in the field
``comment``: that row has one writer, the machine the operator wrote on, and
that machine decides who has it, under one lock, by its own clock. The others
ask it. So there is never a second taker, and what
the row says is what was decided. ``to`` is the named session from the start,
where it ends up if nobody takes it.

``comment``: {until, offered: [{ref, at, sent}], idle_at, taken: {ref, at}, handed_at,
cancelled_at}. States, never back to looking:
looking -> taken | handed | waiting | taken_back; taken -> answered | handed |
waiting; handed, waiting -> answered.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from tools.dashboard.plugins.summary import asks
from tools.dashboard.plugins.summary.messages import going_on

logger = logging.getLogger(__name__)

LOOKING_S = 10 * 60             # then the named one gets it
IDLE_AFTER_S = 60               # working sessions read it in passing; one idle one is woken for it, at once only when nobody works
NOBODY_S = 60                   # offered to nobody at all by then: the named one gets it
SILENT_S = 10 * 60              # taken, and not a word since
AT_ONCE = 3                     # looking at the same time; the next goes straight to the named one
NAMES = 12


def iso(at: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))


def state(row: dict) -> str:
    """Where the comment stands, from its row joined with the replies."""
    c = row["comment"]
    if c.get("cancelled_at"):
        return "taken_back"
    if row.get("replies"):
        return "answered"
    if c.get("handed_at"):
        return "handed" if row.get("delivery") == "delivered" else "waiting"
    return "taken" if c.get("taken") else "looking"


def holder_of(row: dict) -> str:
    """Whose it is now, '' while it looks or after it was cancelled."""
    c = row["comment"]
    if c.get("cancelled_at"):
        return ""
    return row.get("named") or row["to"] if c.get("handed_at") else (c.get("taken") or {}).get("ref") or ""


class CommentService:
    """``people(org)``: the running sessions of the organization on the
    operator's machines, last active first: [{ref, label, active_at, state:
    working | idle | full, passing}], *passing* when it reads while it works.
    ``named(org)``: who gets it when nobody takes it, or ''. ``wakes(ref)``:
    whether an idle one is worth waking."""

    def __init__(self, messages, *, people: Callable[[str], list[dict]], named: Callable[[str], str], wakes: Callable[[str], bool],
                 clock: Callable[[], float] = time.time,
                 later: Callable[[Callable[[], None]], object] = lambda f: threading.Thread(target=f, daemon=True).start()) -> None:
        self.messages, self.people, self.named, self.wakes, self.clock, self.later = messages, people, named, wakes, clock, later
        self._lock, self._offering, self._sending = threading.RLock(), threading.Lock(), threading.Lock()

    # ---- who ------------------------------------------------------------
    def around(self, org: str, people: list[dict] | None = None) -> list[dict]:
        """Who can be written to and did something in the last ten minutes."""
        now = self.clock()
        return [p for p in (self.people(org) if people is None else people) if p["state"] != "full" and now - p["active_at"] < LOOKING_S]

    @staticmethod
    def reached(p: dict) -> bool:
        """It reads a comment at once, in the middle of its work. The others
        would have to be woken for it, and one of them is, if need be."""
        return p["state"] == "working" and p["passing"]

    def box(self, org: str) -> dict | None:
        """``org.box`` of the page, None when no session runs. ``looks``: a
        comment to everybody would look for its one, else it goes to the named
        one at once. ``at_work``: how many would read it at once; when nobody
        would, ``one`` is the session that gets it. ``busy``: how many are in the
        middle of something, whether they read it or not. ``now_names``: whom they could
        choose, who works first."""
        people = self.people(org)
        if not people:
            return None
        around = sorted(self.around(org, people), key=lambda p: not self.reached(p))
        who = self._named(org, people)
        named = {"ref": who, "label": next((p["label"] for p in people if p["ref"].lower() == who.lower()), "")}
        at_work = sum(map(self.reached, around))
        one = None if at_work else self._idle_one(around, who) or named
        return {"looks": bool(around), "at_work": at_work, "busy": sum(p["state"] == "working" for p in people), "one": one and {"ref": one["ref"], "label": one["label"]}, "now_names": [{"ref": p["ref"], "label": p["label"]} for p in around[:NAMES]], "named": named, "holder": named}

    def _idle_one(self, left: list[dict], named: str) -> dict | None:
        """The one worth waking: the named one, or else the last active."""
        return next(iter(sorted((p for p in left if self.wakes(p["ref"])), key=lambda p: p["ref"].lower() != named.lower())), None)

    def _named(self, org: str, people: list[dict]) -> str:
        """The chosen one while it runs, else the one last active."""
        chosen = self.named(org)
        return next((p["ref"] for p in people if p["ref"].lower() == chosen.lower()), people[0]["ref"])

    # ---- the operator ---------------------------------------------------
    def send(self, org: str, *, text: str, by: str, machine_tag: str, files: list[dict] | None = None, n: str = "", to: str = "") -> dict:
        """To everybody at work, or to the one session *to* they chose."""
        again = self.messages.sent(org, n, text) if n else None
        if again:
            return again
        people = self.people(org)
        if not people:
            return {"status": "nobody", "error": "No session is running here. Nothing was sent."}
        if to:
            to = next((p["ref"] for p in people if p["ref"].lower() in (to.lower(), self.messages.follow(org, to).lower())), "")
            if not to:
                return {"status": "ended", "error": "That session isn't running any more. Nothing was sent."}
        with self._sending:                             # two at once don't both count as the third
            looking = sum(1 for _k, r in self.rows(org) if state(r) == "looking")
            direct, at = bool(to) or not self.around(org, people) or looking >= AT_ONCE, self.clock()
            out = self.messages.send(org, to=to or self._named(org, people), text=text, place={"kind": "overview", "ref": "", "about": ""}, by=by,
                                     machine_tag=machine_tag, files=files, n=n,
                                     comment={"until": iso(at + LOOKING_S), "offered": [], **({"handed_at": iso(at)} if direct else {})})
        if out.get("status") == "sent" and not out.get("repeat") and not direct:
            self.choose(org, out["key"], people)
            self.later(lambda: self.offer(org, out["key"]))         # the page doesn't wait for seven deliveries
        return out

    def cancel(self, org: str, key: str) -> dict:
        """On the machine that decides."""
        with self._lock:
            row = self._row(org, key)
            if row is None:
                return {"status": "missing"}
            now = state(row)
            if now not in ("looking", "taken_back"):
                return {"status": "taken", "key": key}
            if now == "looking":
                self._change(org, key, cancelled_at=iso(self.clock()))
            # What they wrote goes back into their box, what they had added too.
            return {"status": "taken_back", "text": row["text"], "files": row.get("files") or []}

    # ---- a session ------------------------------------------------------
    def take(self, org: str, key: str, ref: str) -> dict:
        """*ref* says it is its own. On the machine that decides; the first
        wins, and the same one again hears the same."""
        with self._lock:
            row = self._row(org, key)
            if row is None or not self._may(org, row, ref):
                return {"status": "missing"}
            now, who = state(row), holder_of(row)
            if now == "taken_back":
                return {"status": "cancelled"}
            if now == "looking":
                self._change(org, key, taken={"ref": ref, "at": iso(self.clock())})
                return {"status": "yours", "key": key, "row": self.messages.store.get(org, key)}
            if self._same(org, who, ref):               # its first answer may have been lost on the way
                return {"status": "yours", "key": key, "row": self.messages.store.get(org, key)}
            return {"status": "taken", "by": who}

    def may_look(self, org: str, key: str, ref: str) -> dict | None:
        """The row, when *ref* may open what is attached to it: one it was
        offered to while it looks, afterwards only the one that has it."""
        row = self._row(org, key)
        if row is None or state(row) == "taken_back":
            return None
        if state(row) == "looking":
            return row if self._offered(org, row, ref) else None
        return row if self._same(org, holder_of(row), ref) else None

    def decide(self, org: str, key: str, what: str, ref: str = "") -> dict:
        """What another machine of the operator's, or this one, asks here."""
        if what == "take":
            return self.take(org, key, ref)
        if what == "cancel":
            return self.cancel(org, key)
        row = self.may_look(org, key, ref) if what == "look" else None
        return {"status": "ok", "files": row.get("files") or []} if row else {"status": "missing"}

    def _same(self, org: str, one: str, other: str) -> bool:
        """The same session, or the one that carries on its work."""
        return bool(one) and other.lower() in (one.lower(), self.messages.follow(org, one).lower())

    def _offered(self, org: str, row: dict, ref: str) -> bool:
        return any(self._same(org, o["ref"], ref) for o in row["comment"].get("offered") or [])

    def _may(self, org: str, row: dict, ref: str) -> bool:
        return self._offered(org, row, ref) or self._same(org, holder_of(row), ref)

    # ---- the rows -------------------------------------------------------
    def rows(self, org: str) -> list[tuple[str, dict]]:
        return [(k, r) for k, r in self.messages.current(org) if r.get("comment")]

    def _row(self, org: str, key: str) -> dict | None:
        row = self.messages.message(org, key)
        return row if row and row.get("comment") else None

    def _change(self, org: str, key: str, **fields) -> dict:
        row = self.messages.store.get(org, key)
        row = {**row, "comment": {**row["comment"], **fields}}
        self.messages.store.write(org, key, row)
        return row

    # ---- offering -------------------------------------------------------
    def choose(self, org: str, key: str, people: list[dict] | None = None) -> None:
        """Note who gets it now: every working session that hasn't got it, and
        one idle session in all, the named one or else the last active: waking
        one can cost as much as a question to it. It is woken after the first
        minute, at once when nobody is working. Noted before it is sent, so a
        restart in between loses nobody."""
        now = self.clock()
        with self._lock:
            row = self._row(org, key)
            if row is None or state(row) != "looking":
                return
            c = row["comment"]
            had = {o["ref"].lower() for o in c.get("offered") or []}
            left = [p for p in self.around(org, people) if p["ref"].lower() not in had]
            to = [p["ref"] for p in left if self.reached(p)]
            fields = {}
            if not c.get("idle_at") and (not to and not had or now - asks._ts(row["at"]) >= IDLE_AFTER_S):
                idle = self._idle_one([p for p in left if p["ref"] not in to], row["named"])
                if idle:
                    to.append(idle["ref"])
                    fields["idle_at"] = iso(now)
            if to:
                self._change(org, key, offered=[*(c.get("offered") or []), *({"ref": r, "at": iso(now), "sent": False} for r in to)], **fields)

    def offer(self, org: str, key: str) -> None:
        """Send it to those it is noted for and hasn't reached yet. One that
        stops between sending and noting it reads it twice; taking it twice is
        the same as once."""
        with self._offering:
            for ref in [o["ref"] for o in ((self._row(org, key) or {}).get("comment") or {}).get("offered") or [] if not o.get("sent")]:
                row = self._row(org, key)
                if row is None or state(row) != "looking":          # somebody has it by now
                    return
                try:                                    # the row goes along: it can be taken before it has synced
                    if self.messages.hand:
                        self.messages.hand(ref, org, key, self.messages.store.get(org, key))
                except Exception:  # noqa: BLE001
                    logger.info("summary: comment %s not handed over; it syncs", key, exc_info=True)
                try:
                    ok = self.messages.once.send(ref, f"comment-{key}", lambda: self.messages.deliver(ref, self.words(key, row), f"comment-{key}"))
                except Exception:  # noqa: BLE001
                    ok = False
                if ok:
                    with self._lock:
                        offered = self.messages.store.get(org, key)["comment"]["offered"]
                        self._change(org, key, offered=[{**o, "sent": True} if o["ref"] == ref else o for o in offered])
                    self.messages.once.noted(ref, f"comment-{key}")

    @staticmethod
    def words(key: str, row: dict) -> str:
        """What a session reads that it is offered to."""
        mid, files = key.rpartition(":")[2], row.get("files") or []
        seen = "" if not files else "\n" + "\n".join(
            f"Added: {f['name']} ({f['mime'] or 'file'}). Only if the words don't say whether it is about you: "
            f'curl -skL -H "Authorization: Bearer $CROSSTALK_TOKEN" "$GRAPH_API/api/summary/message/{mid}/file/{i}" -o /tmp/{mid}-{i}'
            for i, f in enumerate(files))
        return (f"The operator wrote a comment on their front page, to nobody in particular. It is looking for the one session it is about:\n\n"
                f"{row['text'] or '(no words, only what is added)'}{seen}\n\n"
                f"Is it about your work? Then take it with your first sentence to them: graph ask reply {mid} \"...\"\n"
                "The first one has it; begin nothing before it says that it is yours. Taking it permits nothing that needs their yes.\n"
                "Say what you'll look at, not what you'll fix.\n"
                "Not about your work? Do nothing, and don't mention it.")

    # ---- the loop -------------------------------------------------------
    def tick(self, org: str, owner: str) -> None:
        """Only for what was written on this machine (*owner* in its key)."""
        people = None
        for key, row in self.rows(org):
            if owner not in key:
                continue
            with going_on(self.messages, org, key):
                now, stands, c = self.clock(), state(row), row["comment"]
                if stands == "looking" and now < asks._ts(c["until"]):
                    people = self.people(org) if people is None else people
                    self.choose(org, key, people)
                    self.offer(org, key)
                    if now - asks._ts(row["at"]) >= NOBODY_S and not any(o.get("sent") for o in ((self._row(org, key) or {}).get("comment") or {}).get("offered") or []):
                        self.hand(org, key)                 # nobody works and nobody is worth waking: ten minutes of nothing help nobody
                elif stands == "looking" or stands == "taken" and now - asks._ts(c["taken"]["at"]) >= SILENT_S:
                    self.hand(org, key)

    def hand(self, org: str, key: str) -> None:
        """To the named one, under the same lock as taking; then it is a
        message like every other, delivered now or as soon as it can."""
        with self._lock:
            row = self._row(org, key)
            stands = state(row) if row else ""
            if stands not in ("looking", "taken"):
                return
            people = self.people(org)
            fresh = self.messages.store.get(org, key)
            fresh = {**fresh, "to": self._named(org, people) if people else fresh["to"], "delivery": "pending",
                     "comment": {**fresh["comment"], "handed_at": iso(self.clock())}}
            self.messages.store.write(org, key, fresh)
        self.messages._try(org, key, fresh)

    # ---- the page -------------------------------------------------------
    def for_page(self, org: str, label_of: Callable[[str], str], seen: dict[str, str] | None = None) -> list[dict]:
        """The comments as lines of ``org.talk``, oldest first (contract: OD-159)."""
        from tools.dashboard.plugins.summary import attached
        out, now = [], self.clock()
        for key, row in self.rows(org):
            stands, c, last = state(row), row["comment"], (row.get("replies") or [None])[-1]
            if stands == "taken_back" or (seen or {}).get(f"away:msg:{key}", "") >= (last or row)["at"]:
                continue
            who = holder_of(row)
            out.append({"kind": "comment", "id": f"msg:{key}", "text": row["text"], "files": attached.for_page(row.get("files")), "at": row["at"],
                        "offered": len(c.get("offered") or []), "until": c["until"], "left_s": max(0, int(asks._ts(c["until"]) - now)) if stands == "looking" else 0,
                        "state": stands, "who": {"ref": who, "label": label_of(who)} if who else None, **({"started": True} if c.get("started") else {}),
                        "seen_at": (seen or {}).get(f"msg:{key}") or None,
                        "replies": [{"text": x["text"], "at": x["at"]} for x in row.get("replies") or []],
                        "updated_at": last["at"] if last else row["at"], "seen_key": f"msg:{key}", "can_cancel": stands == "looking"})
        return sorted(out, key=lambda x: x["at"])
