"""What the operator writes to a session from their front page, and the reply.

The operator, 2026-12-22: "Where does my message go, and what will I see
here?" A message is stored before it is sent, so the page can say that it
arrived, or that it waits because the session is not running; the asks loop
retries it, and a successor takes it over as it does answers. The session
answers with ``graph ask reply``: a few plain sentences that appear where the
message was written.

A message belongs to the place it was written: a card, a line of the overview,
or a section. Contract: the front page's message-replies note, approved
2026-12-22.
"""
from __future__ import annotations

import logging
import re
import secrets
import time
from typing import Callable

from tools.dashboard.plugins.summary import asks, updates

logger = logging.getLogger(__name__)
TEXT_MAX = 20_000               # as an answer: whole, or refused; never cut
REPLY_MAX = 400
KEEP_S = 7 * 86400
SHOWN = 3                       # per place
QUIET_S = 10 * 60
KINDS = ("card", "line", "section")


class MessageService:
    """``store``: rows(org), get(org, key), write(org, key, row); ``deliver``
    sends text into a session (True when it got there)."""

    def __init__(self, store, *, deliver: Callable[[str, str, str], bool], clock: Callable[[], float] = time.time) -> None:
        self.store, self.deliver, self.clock = store, deliver, clock

    # ---- the operator ---------------------------------------------------
    def send(self, org: str, *, to: str, text: str, place: dict, by: str, machine_tag: str) -> dict:
        text = (text or "").strip()
        if not text:
            return {"status": "rejected", "error": "empty message"}
        if len(text) > TEXT_MAX:
            return {"status": "rejected", "error": f"that message is over {TEXT_MAX} characters; nothing was sent"}
        mid = secrets.token_hex(4)
        key = f"{to.partition('@')[0]}@{machine_tag}:{mid}"
        row = {"to": to, "text": text, "place": place, "by": by, "at": asks.now_iso(), "delivery": "pending",
               "attempts": 0, "replies": []}
        self.store.write(org, key, row)
        return {"status": "sent", "id": mid, "key": key, "delivered": self._try(org, key, row)}

    def _try(self, org: str, key: str, row: dict) -> bool:
        mid = key.rpartition(":")[2]
        about = (row.get("place") or {}).get("about") or ""
        msg = ("Message from the operator, written on their front page"
               + (f", about \u201c{about}\u201d" if about else "") + f": {row['text']}\n"
               + "Your reply shows there, under what they wrote. One to three plain sentences, no ids or addresses: "
                 f"graph ask reply {mid} \"...\"")
        try:
            ok = bool(self.deliver(row["to"], msg, f"message-{key}"))
        except Exception:  # noqa: BLE001
            ok = False
        fresh = self.store.get(org, key) or row             # a reply may already have come
        fresh["attempts"], fresh["last_attempt_at"] = int(fresh.get("attempts") or 0) + 1, asks.now_iso()
        fresh["delivery"] = "delivered" if ok else "waiting"
        if ok:
            fresh["delivered_at"] = asks.now_iso()
        self.store.write(org, key, fresh)
        return ok

    def dismiss(self, org: str, key: str) -> bool:
        row = self.store.get(org, key)
        if row:
            row["dismissed"] = True
            self.store.write(org, key, row)
        return bool(row)

    # ---- the session ----------------------------------------------------
    def reply(self, org: str, mid: str, session_ref: str, text: str) -> dict:
        """The session the message went to replies. Its words are checked once,
        by the fixed rules alone: a reply should be quick."""
        found = next(((k, r) for k, r in self.store.rows(org) if k.rpartition(":")[2] == mid and str(r.get("to")).lower() == session_ref.lower()), None)
        if not found:
            return {"status": "missing", "error": "no message with that id was sent to you"}
        key, row = found
        text = " ".join((text or "").split())
        problems = []
        if not text:
            return {"status": "rejected", "error": "empty reply"}
        if len(text) > REPLY_MAX:
            problems.append(f"Keep it to {REPLY_MAX} characters: one to three sentences.")
        for pat, what in asks.INTERNAL:
            if pat.search(text):
                problems.append(f"It contains {what}; say it in words.")
                break
        if problems and not row.get("reply_returned"):
            row["reply_returned"] = True
            self.store.write(org, key, row)
            return {"status": "returned", "notes": problems}
        row["replies"] = (list(row.get("replies") or []) + [{"text": updates.clip(asks.redact(text), REPLY_MAX), "at": asks.now_iso()}])[-3:]
        row["reply_returned"] = False
        if row.get("delivery") != "delivered":              # it plainly arrived
            row["delivery"], row["delivered_at"] = "delivered", asks.now_iso()
        self.store.write(org, key, row)
        return {"status": "ok"}

    def adopt(self, org: str, old: str, new_ref: str) -> int:
        """Waiting messages of an ended or handed-over session go to its successor."""
        n = 0
        for key, row in self.store.rows(org):
            if row.get("to", "").partition("@")[0] == old and row.get("delivery") == "waiting" and not row.get("dismissed"):
                row["to"] = new_ref
                self.store.write(org, key, row)
                n += self._try(org, key, row)
        return n

    # ---- the loop and the page ------------------------------------------
    def tick(self, org: str, owner: str) -> None:
        now = self.clock()
        for key, row in self.store.rows(org):
            if owner in key and row.get("delivery") in ("waiting", "pending") and not row.get("dismissed") \
                    and now - asks._ts(row["at"]) < KEEP_S \
                    and now - asks._ts(row.get("last_attempt_at") or row["at"]) >= asks.DELIVERY_RETRY_S:
                self._try(org, key, row)

    def for_page(self, org: str, seen: dict[str, str] | None, label_of: Callable[[str], str]) -> list[dict]:
        """``org.messages``, newest first, at most three for each place:
        {id, place, to, text, at, state, reply?, updated_at, seen_at?}."""
        now, count, out = self.clock(), {}, []
        for key, row in sorted(self.store.rows(org), key=lambda kv: kv[1]["at"], reverse=True):
            place = row.get("place") or {}
            where = (place.get("kind"), place.get("ref"), place.get("about") if place.get("kind") == "line" else "")
            last = (row.get("replies") or [None])[-1]
            if row.get("dismissed") or now - asks._ts((last or row)["at"]) > KEEP_S or count.get(where, 0) >= SHOWN:
                continue
            count[where] = count.get(where, 0) + 1
            state = ("replied" if last else "waiting" if row.get("delivery") != "delivered"
                     else "quiet" if now - asks._ts(row.get("delivered_at") or row["at"]) >= QUIET_S else "delivered")
            m = {"id": f"msg:{key}", "place": place, "to": {"ref": row["to"], "label": label_of(row["to"])},
                 "text": row["text"], "at": row["at"], "state": state, "updated_at": last["at"] if last else row["at"]}
            if last:
                m["reply"] = {"text": last["text"], "at": last["at"]}
            if seen is not None:                            # only a reply is news; their own words are not
                m["seen_at"] = seen.get(m["id"]) if last else row["at"]
            out.append(m)
        return out


def place_of(body: dict) -> dict:
    """Where it was written, from what the page sends: the card it is on, the
    line it is about, or the section."""
    ask, about = str(body.get("ask") or ""), " ".join(str(body.get("about") or "").split())[:120]
    if ask and re.fullmatch(r"[\w.@-]+:[\w.-]+", ask):
        return {"kind": "card", "ref": ask, "about": about}
    topic = str(body.get("topic") or "")[:60]
    return {"kind": "line", "ref": topic, "about": about} if about else {"kind": "section", "ref": topic, "about": ""}
