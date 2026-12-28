"""What the operator writes to a session from their front page, and the reply.

The page says where a message went and shows what came of it.
A message is stored before it is sent, so the page can say that it
arrived, or that it waits because the session is not running; the asks loop
retries it, and whoever carries on that session's work gets it (successor.py).
The session answers with ``graph ask reply``: a few plain sentences that appear where the
message was written.

A message belongs to the place it was written: a card, a line of the overview,
or a section. Contract: the front page's message-replies note, approved
2026-12-22.
"""
from __future__ import annotations

import contextlib
import hashlib
import logging
import re
import secrets
import threading
import time
from typing import Callable

from tools.dashboard.plugins.summary import asks, attached, once, updates
from tools.dashboard.plugins.summary.answers import after

logger = logging.getLogger(__name__)
TEXT_MAX = 20_000               # as an answer: whole, or refused; never cut
REPLY_MAX = 400
KEEP_S = 7 * 86400
SHOWN = 3                       # per place
BEHIND = 200                    # how many older ones it names
REPLIES = 9                     # how many answers to one message are kept, all of them on the page
QUIET_S = 10 * 60
TOLD = "told"                   # what the dashboard tells the session that is Auto (told.py)
KINDS = ("passage", "card", "line", "section", "overview", "better", "check", "closed", "page_back", TOLD)
UNSAID = ("better", "check", "closed", "page_back", TOLD)       # no line of a conversation, and nobody replies to them (better.py, lines.py, page_words.py)


MISSING = {"status": "missing", "error": "No message with that id for you has reached this machine. If it was only just "
                                         "delivered, its record is still on its way: try again in a minute."}
HANDED = 200                    # messages kept from a hand-over until their rows arrive


@contextlib.contextmanager
def going_on(service, org: str, key: str):
    """One row the loop can't deal with holds up no other. Where nothing can be
    written at all, ``ready`` says so and the pass ends."""
    try:
        yield
    except Exception:  # noqa: BLE001
        service.ready(org)
        logger.warning("summary: the loop could not deal with %s in %s", key, org, exc_info=True)


def answered(reply: dict) -> dict:
    """One reply as the page gets it: its words, its time and what was sent along to open."""
    from tools.dashboard.plugins.summary import previews
    shown = previews.for_page(reply.get("preview"))
    if shown and shown["state"] == "making":       # nothing makes a reply's picture later: it is a titled link
        shown = {**shown, "state": "none"}
    return {"text": reply["text"], "at": reply["at"], **({"preview": shown} if shown else {})}


class MessageService:
    """Two rows for each message, so none has two writers (answers.py says
    why): ``store`` holds what the operator wrote and its delivery, written
    where they wrote it; ``answers`` holds the session's replies, written on
    the session's machine. ``deliver`` sends text into a session (True when it
    got there)."""

    def __init__(self, store, answers, *, deliver: Callable[[str, str, str], bool], clock: Callable[[], float] = time.time,
                 tag: Callable[[], str] | None = None, follow: Callable[[str, str], str] = lambda org, ref: ref,
                 follow_named: Callable[[str, str], str] | None = None,
                 hand: Callable[[str, str, str, dict], object] | None = None,
                 follows: Callable[[str], tuple[Callable, Callable]] | None = None) -> None:
        self.store, self.answers, self.deliver, self.clock, self.tag = store, answers, deliver, clock, tag
        #: Who a session is now: itself, or the one that carries on its work (successor.py).
        self.follow = follow
        #: The same on the overview, where only a successor it named itself comes after it.
        self.follow_named = follow_named or follow
        #: Both for a whole list: (org) -> (follow, follow_named), which read the handovers once and not for each message.
        self.follows = follows or (lambda org: (self.follow, self.follow_named))
        #: Gives the row to the session's machine with the delivery: a session
        #: can answer before the row has synced. {(org, key): row} received so.
        self.hand, self._handed = hand, {}
        #: How a kind of message reads to the session, where it isn't the usual
        #: words: {kind: (row and its org, id) -> text}. "": it is no longer to be said.
        self.compose: dict[str, Callable[[dict, str], str]] = {}
        #: The same for a kind whose session is reminded once: {kind: (after how
        #: many seconds, (row and its org, id) -> text)}.
        self.remind: dict[str, tuple[int, Callable[[dict, str], str]]] = {}
        #: What a section is called, for the session that gets what was written there.
        self.section_name: Callable[[str, str], str] = lambda org, ref: ""
        self._lock, self._last, self._sending = threading.Lock(), "", threading.Lock()
        self.once = once.Once(lambda: self.clock())
        self._later: set[str] = set()

    def _known_kind(self, row: dict) -> bool:
        """Not one that only a later version knows. Two machines run different
        versions for a while at every update, and a way back meets what the
        newer one wrote. Such a message is left as it is, neither shown nor
        counted nor sent: the version that wrote it does that."""
        kind = (row.get("place") or {}).get("kind") or ""
        if not kind or kind in KINDS:
            return True
        if kind not in self._later:
            self._later.add(kind)
            logger.info("summary: messages of the kind %s are for a later version and left alone", kind)
        return False

    def _join(self, org: str, row: dict, said: dict | None, follows: tuple[Callable, Callable] | None = None) -> dict:
        said, (follow, follow_named) = said or {}, follows or (self.follow, self.follow_named)
        out = {**row, "to": (follow_named if (row.get("place") or {}).get("kind") == "overview" else follow)(org, said.get("to") or row["to"]), "replies": said.get("replies") or []}
        if row.get("comment"):                          # whose it is, '' while it looks for its one (comments.py)
            from tools.dashboard.plugins.summary import comments
            out["named"] = out["to"]
            out["to"] = comments.holder_of(out)
        if out["replies"] and row.get("delivery") != "delivered":     # it plainly arrived
            out["delivery"], out["delivered_at"] = "delivered", out["replies"][0]["at"]
        return out

    def view(self, org: str) -> list[tuple[str, dict]]:
        said, follows = dict(self.answers.rows(org)), self.follows(org)
        return [(k, self._join(org, r, said.get(k), follows)) for k, r in self.store.rows(org) if self._known_kind(r)]

    def current(self, org: str) -> list[tuple[str, dict]]:
        """:meth:`view` without what is too old to show or to send again."""
        if not hasattr(self.store, "changed"):
            return self.view(org)
        rows = [(k, r) for k, r in self.store.changed(org, self.answers.set_id) if self._known_kind(r)]
        said, follows = dict(self.answers.some(org, [k for k, _r in rows])), self.follows(org)
        return [(k, self._join(org, r, said.get(k), follows)) for k, r in rows]

    def arrived(self, org: str) -> dict[str, dict]:
        """:meth:`current`, and what was handed over with its delivery before its row synced."""
        return {**{k: r for (o, k), r in list(self._handed.items()) if o == org}, **dict(self.current(org))}

    def message(self, org: str, key: str) -> dict | None:
        row = self.store.get(org, key)
        return self._join(org, row, self.answers.get(org, key)) if row else None

    # ---- the operator ---------------------------------------------------
    def send(self, org: str, *, to: str, text: str, place: dict, by: str, machine_tag: str,
             showing: dict | None = None, files: list[dict] | None = None, n: str = "", comment: dict | None = None, later: bool = False) -> dict:
        """*n*: the number their page gave it (answers.NUMBER). It names the
        message, so the same one again finds it and nothing is sent twice.
        *comment*: it looks for its one, and goes to nobody yet (comments.py).
        *later*: the loop sends it, DELIVERY_RETRY_S from now; until then it can be undone."""
        if place.get("kind") and place["kind"] not in KINDS:         # it would lie there and be read by nobody (_known_kind)
            raise ValueError(f"a message of the kind {place['kind']!r}: name it in KINDS")
        text = (text or "").strip()
        if not text and not files:
            return {"status": "rejected", "error": "empty message"}
        if len(text) > TEXT_MAX:
            return {"status": "rejected", "error": f"that message is over {TEXT_MAX} characters; nothing was sent"}
        mid = message_id(n) if n else secrets.token_hex(4)
        key = f"{to.partition('@')[0]}@{machine_tag}:{mid}"
        with self._sending:                                 # a second try never meets the first
            again = self.sent(org, n, text)
            if again:
                return again
            with self._lock:                                # two in one second still have an order
                self._last = after(asks.now_iso(), self._last)
                at = self._last
            row = {**self._row(to, text, place, by, at, showing, files), **({"comment": comment} if comment else {})}
            self.store.write(org, key, row)
        if later or comment and not comment.get("handed_at"):
            return {"status": "sent", "id": mid, "key": key, "delivered": False}
        return {"status": "sent", "id": mid, "key": key, "delivered": self._try(org, key, row)}

    def sent(self, org: str, n: str, text: str) -> dict | None:
        """The message their page gave the number *n*, as :meth:`send` said it
        the first time, whoever it is for by now; None when there is none."""
        found = next(((k, r) for k, r in self.current(org) if k.rpartition(":")[2] == message_id(n)), None) if n else None
        if not found:
            return None
        key, row = found
        if row["text"] != (text or "").strip():
            return {"status": "rejected", "error": "that number was used for another message; nothing was sent"}
        return {"status": "sent", "id": message_id(n), "key": key, "delivered": row.get("delivery") == "delivered", "repeat": True}

    @staticmethod
    def _row(to: str, text: str, place: dict, by: str, at: str, showing: dict | None, files: list[dict] | None) -> dict:
        return {"to": to, "text": text, "place": place, "by": by, "at": at, "delivery": "pending",
                "attempts": 0, **({"showing": showing} if showing else {}), **({"files": files} if files else {})}

    def ready(self, org: str) -> None:
        """As AskService.ready."""
        getattr(self.store, "ready", lambda org: None)(org)

    def pass_on(self, org: str, key: str, to: str) -> None:
        """The message *key* is for the session *to* now, and goes out again."""
        with self._sending:
            row, said = self.store.get(org, key), self.answers.get(org, key)
            if row:
                self.store.write(org, key, {**{k: v for k, v in row.items() if k != "delivered_at"}, "to": to, "delivery": "pending"})
            if said and said.get("to"):
                self.answers.write(org, key, {**said, "to": to})

    def add(self, org: str, key: str, text: str, about: str) -> bool:
        """More for a message that is still on its way (told.py); False when it has arrived meanwhile."""
        with self._sending:
            row = self.store.get(org, key)
            if not row or row.get("delivery") == "delivered":
                return False
            self.store.write(org, key, {**row, "text": row["text"] + text, "place": {**row["place"], "about": f"{row['place'].get('about') or ''} {about}".strip()}})
            return True

    def again(self, org: str, key: str) -> bool:
        """Send the message *key* now if it hasn't arrived, without waiting for the loop."""
        with self._sending:
            row = self.store.get(org, key)
            return bool(row) and self._known_kind(row) and row.get("delivery") != "delivered" and self._try(org, key, row)

    def _try(self, org: str, key: str, row: dict) -> bool:
        from tools.dashboard.plugins.summary import auto, lines
        self.ready(org)                                 # what can't be noted as delivered would go out again
        mid = key.rpartition(":")[2]
        about = (row.get("place") or {}).get("about") or ""
        said = (row["text"] or "(no words, only what is attached)") + attached.lines(row.get("files"))
        compose = None if auto.is_its(row) else self.compose.get((row.get("place") or {}).get("kind") or "")
        msg = compose({**row, "text": said, "org": org}, mid) if compose else (f"{said}\n\n(The operator wrote this on their front page and reads your answer there, not here: graph say \"One "
               "sentence.\" [--more \"up to three more\"]. Say only what they should know now.)") if (row.get("place") or {}).get("kind") == "overview" and not row.get("comment") else (
               (_taken_back(row["place"], said) if (row.get("place") or {}).get("taken_back") else
                ("Nobody has answered this comment of the operator's, so it is yours to answer. Written on their front page" if (row.get("comment") or {}).get("offered")
                else "Message from the operator, written on their front page")
               + (f", about \u201c{about}\u201d" if about else "") + self._where_it_stood(org, row) + f": {said}\n")
               + ("They are talking about that question, not answering it: it is still open, and its answer comes to you by itself.\n"
                  if (row.get("showing") or {}).get("ask") and row["showing"]["ask"] == (row.get("place") or {}).get("ref") else "")
               + _on_page(row.get("place") or {})
               + "Your reply shows there, under what they wrote. One to three plain sentences, no ids or addresses: "
                 f"graph ask reply {mid} \"...\"\nIf they ask for something, name each thing in their words, so that they see it "
                 "was heard: --took \"A button to add a photo\" (once for each)." + lines.about(row.get("place") or {}) + "\nIf your graph has no such command, commit your work and run "
                 "graph worktree sync first.")
        to = self._join(org, row, self.answers.get(org, key))["to"]
        try:
            if self.hand and to and (row.get("place") or {}).get("kind") != TOLD:     # nobody replies to it, so it needn't be there first
                self.hand(to, org, key, row)
        except Exception:  # noqa: BLE001 — the row syncs either way
            logger.info("summary: %s not handed over; it syncs", key, exc_info=True)
        try:
            ok = not msg or bool(to and self.once.send(to, f"message-{key}", lambda: self.deliver(to, msg, f"message-{key}")))
        except Exception:  # noqa: BLE001
            ok = False
        fresh = self.store.get(org, key) or row
        fresh["attempts"], fresh["last_attempt_at"] = int(fresh.get("attempts") or 0) + 1, asks.now_iso()
        fresh["delivery"] = "delivered" if ok else "waiting"
        if ok:
            fresh["delivered_at"] = asks.now_iso()
        self.store.write(org, key, fresh)
        self.once.noted(to, f"message-{key}")
        return ok

    def _where_it_stood(self, org: str, row: dict) -> str:
        """Written to a section and to no question: which section, and whether
        on its own card. One session gets it, of all that work there, and would
        else take "this card" for one of its own."""
        place = row.get("place") or {}
        if place.get("kind") != "section" or row.get("comment"):
            return ""
        try:
            name = self.section_name(org, str(place.get("ref") or ""))
        except Exception:  # noqa: BLE001 — it goes out all the same
            logger.info("summary: no name for the section %s", place.get("ref"), exc_info=True)
            name = ""
        if not name:
            return ""
        return (f", on the card of the section \u201c{name}\u201d. \u201cThis card\u201d is that one, about the whole section and written from what "
                "all its sessions report; it is none of your questions. They wrote") if place.get("inside") else f", in the section \u201c{name}\u201d"

    # ---- the session ----------------------------------------------------
    def reply(self, org: str, mid: str, session_ref: str, text: str, found: tuple[str, dict] | None = None,
              preview: dict | None = None) -> dict:
        """The session the message went to replies. *preview*: a design it sends along
        (previews.py), shown with the reply. Its words are checked once,
        by the fixed rules alone: a reply should be quick. *found*: the message,
        when it is known to be this session's."""
        found = found or self.mine(org, mid, session_ref)
        if not found:
            return dict(MISSING)
        key, row = found
        if (row.get("place") or {}).get("kind") == "check":
            return {"status": "rejected", "error": f"A check is answered with graph ask checked {row['place']['ref']} \"...\" and --still, what changed, or --no-longer."}
        if (row.get("place") or {}).get("kind") == "closed":
            return {"status": "rejected", "error": "There is nothing to answer: they dismissed it."}
        said = self.answers.get(org, key) or {}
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
        if problems and not said.get("returned"):
            self.answers.write(org, key, {**said, "returned": True})
            return {"status": "returned", "notes": problems}
        self.say(org, key, {"text": updates.clip(asks.redact(text), REPLY_MAX), **({"preview": preview} if preview else {})})
        return {"status": "ok"}

    def mine(self, org: str, mid: str, session_ref: str) -> tuple[str, dict] | None:
        """The message *mid*, when it is for the session *session_ref*: from its
        row, or as it was handed over with the delivery, before the row synced."""
        return next(((k, r) for k, r in self._known(org, mid) if session_ref and k.rpartition(":")[2] == mid and str(r.get("to")).lower() == session_ref.lower()), None)

    def _known(self, org: str, mid: str = "") -> list[tuple[str, dict]]:
        """:meth:`view`, and what was handed over and hasn't synced yet; with
        *mid* the messages without that id need not be among them, nor be read."""
        read = getattr(self.store, "with_ids", None)
        if mid and read:
            rows = {k: self._join(org, r, self.answers.get(org, k)) for k, r in read(org, [mid]) if self._known_kind(r)}
        else:
            rows = dict(self.view(org))
        for (o, key), row in list(self._handed.items()):
            if o == org and key not in rows:
                rows[key] = self._join(org, row, self.answers.get(org, key))
        return list(rows.items())

    def comment(self, org: str, mid: str) -> str:
        """The key of the message *mid* when it looked, or looks, for its one."""
        return next((k for k, r in self._known(org, mid) if k.rpartition(":")[2] == mid and r.get("comment")), "")

    def handed(self, org: str, key: str, row: dict) -> None:
        """A message for a session here, from the machine it was written on."""
        if not self._known_kind(row):
            return
        with self._lock:
            self._handed[(org, key)] = dict(row)
            while len(self._handed) > HANDED:
                self._handed.pop(next(iter(self._handed)))

    def say(self, org: str, key: str, reply: dict) -> None:
        """Add a checked reply to the message *key*."""
        said = self.answers.get(org, key) or {}
        self.answers.write(org, key, {**said, "returned": False, "replies": (
            list(said.get("replies") or []) + [{**reply, "at": asks.now_iso()}])[-REPLIES:]})

    def unanswered(self, org: str, *refs: str) -> list[dict]:
        """What the operator wrote to the sessions *refs*, or to one they carry
        on from, that has no reply yet. Oldest first."""
        now, refs = self.clock(), {r.lower() for r in refs}
        return [{"id": k.rpartition(":")[2], "text": r["text"], "at": r["at"], "about": (r.get("place") or {}).get("about") or "",
                 "delivery": r.get("delivery")}
                for k, r in sorted(self.current(org), key=lambda kv: kv[1]["at"])
                if (r.get("place") or {}).get("kind") not in UNSAID and r["to"].lower() in refs and not r["replies"] and now - asks._ts(r["at"]) < KEEP_S]

    # ---- the loop and the page ------------------------------------------
    def tick(self, org: str, owner: str) -> None:
        now = self.clock()
        rows = self.store.changed(org, self.answers.set_id) if hasattr(self.store, "changed") else self.store.rows(org)
        for key, row in rows:
            if owner not in key or not self._known_kind(row) or row.get("comment") and not row["comment"].get("handed_at"):
                continue                                # nobody's yet, or taken by its own word (comments.py)
            with going_on(self, org, key):
                if row.get("delivery") in ("waiting", "pending") \
                        and now - asks._ts(row["at"]) < KEEP_S \
                        and now - asks._ts(row.get("last_attempt_at") or row["at"]) >= asks.DELIVERY_RETRY_S:
                    self._try(org, key, row)
                elif row.get("delivery") == "delivered" and not row.get("reminded_at"):
                    self._remind(org, key, row, now)

    def _remind(self, org: str, key: str, row: dict, now: float) -> None:
        """Once, and only when it gets there: a machine that is away is not reminded, it is asked later."""
        after_s, text = self.remind.get((row.get("place") or {}).get("kind") or "", (0, None))
        since = asks._ts(row.get("delivered_at") or row["at"])
        if not text or not after_s <= now - since < KEEP_S or now - asks._ts(row.get("last_attempt_at") or row["at"]) < asks.DELIVERY_RETRY_S:
            return
        self.ready(org)
        msg = text({**row, "org": org}, key.rpartition(":")[2])
        if not msg:
            return
        to = self._join(org, row, self.answers.get(org, key))["to"]
        try:
            ok = self.once.send(to, f"message-{key}-reminder", lambda: self.deliver(to, msg, f"message-{key}-reminder"))
        except Exception:  # noqa: BLE001
            ok = False
        fresh = self.store.get(org, key) or row
        self.store.write(org, key, {**fresh, "last_attempt_at": asks.now_iso(), **({"reminded_at": asks.now_iso()} if ok else {})})
        self.once.noted(to, f"message-{key}-reminder")

    def for_page(self, org: str, seen: dict[str, str] | None, label_of: Callable[[str], str],
                 away: dict[str, str] | None = None) -> list[dict]:
        """``org.messages``, newest first, at most three for each place:
        {id, place, to, text, at, state, reply?, earlier? [the answers before
        that one], updated_at, seen_at?}. The
        first of a place also names the older ones that are left out: behind
        {id: when it last moved}, unread [ids of those with an unread answer]."""
        now, count, first, out = self.clock(), {}, {}, []
        for key, row in sorted(self.current(org), key=lambda kv: ((kv[1].get("replies") or [kv[1]])[-1]["at"], kv[1]["at"]), reverse=True):    # what moved last
            place = row.get("place") or {}
            if place.get("kind") == "passage":              # it shows in the document (documents.py)
                continue
            if place.get("kind") in ("overview", *UNSAID):  # a conversation of its own (say.py), or none
                continue
            where = (place.get("kind"), place.get("ref"), place.get("about") if place.get("kind") == "line" else "")
            last = (row.get("replies") or [None])[-1]
            if (away or {}).get(f"away:msg:{key}", "") >= (last or row)["at"] or now - asks._ts((last or row)["at"]) > KEEP_S:
                continue
            if count.get(where, 0) >= SHOWN:                # named all the same: "Dismiss" takes it along, and an unread answer is counted
                if (last or row.get("delivery") == "delivered") and len(first[where].setdefault("behind", {})) < BEHIND:
                    first[where]["behind"][f"msg:{key}"] = (last or row)["at"]
                    if last and seen is not None and (seen.get(f"msg:{key}") or "") < last["at"]:
                        first[where].setdefault("unread", []).append(f"msg:{key}")
                continue
            count[where] = count.get(where, 0) + 1
            state = ("replied" if last else "waiting" if row.get("delivery") != "delivered"
                     else "quiet" if now - asks._ts(row.get("delivered_at") or row["at"]) >= QUIET_S else "delivered")
            m = {"id": f"msg:{key}", "place": place, "to": {"ref": row["to"], "label": label_of(row["to"])},
                 "text": row["text"], "at": row["at"], "state": state, "updated_at": last["at"] if last else row["at"]}
            if row.get("files"):
                m["files"] = attached.for_page(row["files"])
            if last:
                m["reply"] = answered(last)
                if len(row["replies"]) > 1:            # a later answer adds to the one before, it doesn't replace it
                    m["earlier"] = [answered(r) for r in row["replies"][:-1]]
            if seen is not None:                            # only a reply is news; their own words are not
                m["seen_at"] = seen.get(m["id"]) if last else row["at"]
            first.setdefault(where, m)
            out.append(m)
        return out


def _on_page(place: dict) -> str:
    """Written on a card while its page stood there: which line they mean, and how it is changed (page_words.py)."""
    page, cid = place.get("page") or {}, str(place.get("ref") or "").rpartition(":")[2]
    if not page:
        return ""
    return ((f"They mean the line \u201c{page['place']}\u201d on its page, which said: {page.get('words')}\n" if page.get("place") else "They were looking at its page.\n")
            + f"To change words on it, which they see at once: graph ask words {cid} PLACE \"new words\". A change is an answer; reply as well only when there is more to say.\n")


def _taken_back(place: dict, said: str) -> str:
    """How words read that they had given as an answer and took back."""
    return (f"The operator took back what they had answered to your question \u201c{place.get('about')}\u201d; "
            + ("the question stays withdrawn." if place.get("withdrawn") else "the question is open again on their page.")
            + f" Their words remain, as a remark to you and not as an answer: {said}\n"
              "Read it and reply. Don't go on with anything you began because it was an answer; if you had begun something, say in your reply what, and what state it is in.\n")


def message_id(n: str) -> str:
    """A message's id from the number their page gave it."""
    return hashlib.sha256(n.encode()).hexdigest()[:8]


def place_of(body: dict) -> dict:
    """Where it was written, from what the page sends: the card it is on, the
    line it is about, or the section; and ``inside``: they saw it stand there
    when they sent it, so it is not shown again under the cards."""
    place = _where(body)
    return {**place, "inside": True} if body.get("inside") is True and place["kind"] != "overview" else place


def _where(body: dict) -> dict:
    ask, about = str(body.get("ask") or ""), " ".join(str(body.get("about") or "").split())[:120]
    if ask and re.fullmatch(r"[\w.@-]+:[\w.-]+", ask):
        return {"kind": "card", "ref": ask, "about": about}
    if body.get("overview") is True:            # to the session that answers for the organization
        return {"kind": "overview", "ref": "", "about": ""}
    topic = str(body.get("topic") or "")[:60]
    return {"kind": "line", "ref": topic, "about": about} if about else {"kind": "section", "ref": topic, "about": ""}


def showing_of(body: dict) -> dict:
    """The question they were looking at when they began to write, as the page
    says it: {ask, revision}. Empty when there was none."""
    s = body.get("showing") if isinstance(body.get("showing"), dict) else {}
    ask, revision = str(s.get("ask") or ""), str(s.get("revision") or "")[:40]
    return {"ask": ask, "revision": revision} if re.fullmatch(r"[\w.@-]+:[\w.-]+", ask) else {}
