"""One line of "You asked for", talked about.

A line opens as a conversation, like every card. What they write goes to the
session that has the line; when that one has ended, to the one its section's
messages go to, else to the one that answers for the organization (:func:`first`).

*Check this* asks whether the line is still right. It travels as a message
does, but is no line of the conversation, and only one command answers it
(``graph ask checked``), which says one of three: still right, changed (and
into what), or no longer needed. A reply in words leaves the check open.
One is on its way at a time; without an answer in LATE_S they may ask again,
and then the newer one counts.

*Dismiss* closes the line in their name; it stays readable among the earlier
ones, where they can open it again. The mark is the operator's own, beside what
they have seen, for the line's row is its session's to write. The session is
told a moment later, and hears nothing when they opened it again before that;
later it is told of both. Only they can open it again."""
from __future__ import annotations

import threading

from tools.dashboard.plugins.summary import asks, asked
from tools.dashboard.plugins.summary.answers import after

CHECK, CLOSED = "check", "closed"
KINDS = (CHECK, CLOSED)         # messages that are no line of a conversation
LATE_S = 15 * 60
SENTENCE_MAX = 200
AWAY = "away:line:"             # + the line's id -> "<when>/closed", or "/open" when they took it back
THREE = ("Say one of three: --still; what changed (--commit SHA, --begun, --waits-for \"...\", --done --result \"...\"); "
         "or --no-longer \"why, in a few words\".")
_ONE = threading.Lock()


def closed_marks(seen: dict[str, str] | None) -> dict[str, str]:
    """``{line id: when the operator dismissed it}``."""
    split = ((k[len(AWAY):], *v.partition("/")[::2]) for k, v in (seen or {}).items() if k.startswith(AWAY))
    return {rid: at for rid, at, how in split if how == CLOSED}


def first(ended, *refs: str) -> str:
    """The first of *refs* that hasn't ended; '' when nobody is there."""
    return next((r for r in refs if r and not ended(r)), "")


def _id(key: str) -> str:
    return key.rpartition(":")[2]


def _checks(rows: list[tuple[str, dict]], rid: str) -> list[tuple[str, dict]]:
    """The checks of the line *rid*, oldest first."""
    return sorted(((k, r) for k, r in rows if (r.get("place") or {}).get("kind") == CHECK and r["place"]["ref"] == rid), key=lambda kv: kv[1]["at"])


def said_of(rows: list[tuple[str, dict]], items: dict[str, tuple[str, str]]) -> dict[str, list[tuple[str, dict]]]:
    """``{line id: the messages about it, checks too, oldest first}`` for
    *items* ``{line id: (its section, its text)}``. One written before messages
    named their line is known by its section and the line's text."""
    by_text = {v: rid for rid, v in items.items()}
    out: dict[str, list] = {}
    for key, row in sorted(rows, key=lambda kv: kv[1]["at"]):
        place = row.get("place") or {}
        rid = place.get("ref") if place.get("kind") == CHECK else "" if place.get("kind") != "line" else \
            place.get("line") or by_text.get((place.get("ref"), place.get("about")), "")
        if rid in items:
            out.setdefault(rid, []).append((key, row))
    return out


def for_page(said: list[tuple[str, dict]], now: float) -> dict | None:
    """What the row says of the check: {state: asked | waiting | late, at}, or
    {found, at} once it was answered. A message of theirs that waits is as good
    as a check: whoever reads it looks at the line."""
    checks = [r for _k, r in said if r["place"]["kind"] == CHECK]
    last = checks[-1] if checks else None
    if last and not last["replies"]:
        late = now - asks._ts(last["at"]) >= LATE_S
        return {"state": "late" if late else "waiting" if last.get("delivery") == "waiting" else "asked", "at": last["at"]}
    words = next((r for _k, r in reversed(said) if r["place"]["kind"] == "line"), None)
    if words and not words["replies"] and now - asks._ts(words["at"]) < LATE_S:
        return {"state": "waiting" if words.get("delivery") == "waiting" else "asked", "at": words["at"]}
    return {"found": last["replies"][-1].get("found") or "", "at": last["replies"][-1]["at"]} if last else None


# ---- the operator ---------------------------------------------------------
def _of(v: dict, to: str) -> dict:
    """Whose it was, when somebody else is written to."""
    return {} if to.lower() == v["ref"].lower() else {"of": v["ref"]}


def say(messages, org: str, v: dict, *, topic: str, to: str, text: str, by: str, machine_tag: str, n: str, files=None) -> dict:
    return messages.send(org, to=to, text=text, by=by, machine_tag=machine_tag, n=n, files=files,
                         place={"kind": "line", "ref": topic, "about": v["line"], "line": v["id"], **_of(v, to)})


def check(messages, org: str, v: dict, *, topic: str, to: str, by: str, machine_tag: str, n: str) -> dict:
    """Their tap on "Check this" (again)."""
    with _ONE:
        if v["over"]:
            return {"status": "closed"}
        is_ = for_page(said_of(messages.current(org), {v["id"]: (topic, v["line"])}).get(v["id"], []), messages.clock()) or {}
        if is_.get("state") in ("asked", "waiting"):
            return {"status": "asked", "check": is_}
        out = messages.send(org, to=to, text="Check this", by=by, machine_tag=machine_tag, n=n, place={"kind": CHECK, "ref": v["id"], "about": v["line"], **_of(v, to)})
        if out["status"] != "sent":
            return out
        return {"status": "asked", "check": {"state": "asked" if out["delivered"] else "waiting", "at": (messages.message(org, out["key"]) or {}).get("at") or asks.now_iso()}}


def _mark(book, rid: str, how: str) -> None:
    was = ((book.all() or {}).get(AWAY + rid) or "").partition("/")[0]
    book.mark(AWAY + rid, f"{after(asks.now_iso(), was)}/{how}")


def dismiss(messages, book, org: str, v: dict, *, to: str, by: str, machine_tag: str, n: str) -> dict:
    """The line is closed at once. *to* '': nobody has to be told."""
    done = {"status": "dismissed", "undo_s": asks.UNDO_S}
    if v["over"] or n and messages.sent(org, n, "Dismissed"):
        return done
    _mark(book, v["id"], CLOSED)
    if to and v["state"] not in asked.DONE:
        messages.send(org, to=to, text="Dismissed", by=by, machine_tag=machine_tag, n=n, later=True, place={"kind": CLOSED, "ref": v["id"], "about": v["line"]})
    return done


def undo(messages, book, org: str, v: dict, *, by: str, machine_tag: str, n: str) -> dict:
    if v["over"] != "you":
        return {"status": "ok"}
    _mark(book, v["id"], "open")
    told = [r for _k, r in messages.current(org) if (r.get("place") or {}).get("kind") == CLOSED and r["place"]["ref"] == v["id"]]
    last = max(told, key=lambda r: r["at"], default=None)
    if last and last["delivery"] == "delivered" and not last["place"].get("back"):
        messages.send(org, to=last["to"], text="Not dismissed after all", by=by, machine_tag=machine_tag, n=n,
                      place={"kind": CLOSED, "ref": v["id"], "about": v["line"], "back": True})
    return {"status": "ok"}


# ---- what the session gets, and its answer --------------------------------
def compose_check(asked_, messages):
    """"" when the line is closed meanwhile, or they have asked again."""
    def text(row: dict, mid: str) -> str:
        place = row["place"]
        v = asked_().one(row["org"], place["ref"])
        newest = _checks(messages().current(row["org"]), place["ref"])
        if v and v["over"] or newest and _id(newest[-1][0]) != mid:
            return ""
        rid = place["ref"]
        whose = f" The session that had it ({place['of']}) has ended, so it is yours to look up." if place.get("of") else ""
        stands = f", and it says \u201c{asked.says(v)}\u201d there" if v else ""
        return (f"The operator asks you to check one line of what they asked for on their front page: \u201c{place['about']}\u201d{stands}. Is that still right?{whose} "
                "Look it up, don't guess. One command answers, with one plain sentence for them, and it says one of three:\n"
                f"  still right:     graph ask checked {rid} \"...\" --still\n"
                f"  it has changed:  graph ask checked {rid} \"...\" followed by one of: --commit SHA (the one that finished it), --begun, "
                "--waits-for \"what comes first\", or, only for what needed no commit, --done --result \"what they got\"\n"
                f"  not needed now:  graph ask checked {rid} \"...\" --no-longer \"why, in a few words\"\n"
                "Nothing else ends the check, a reply in words doesn't. If your graph has no such command, commit your work and run graph worktree sync first.")
    return text


def compose_closed(asked_):
    """"" when they have changed their mind meanwhile."""
    def text(row: dict, _mid: str) -> str:
        place, v = row["place"], asked_().one(row["org"], row["place"]["ref"])
        is_closed = bool(v) and v["over"] == "you"
        if place.get("back"):
            return "" if is_closed else (f"The operator still wants what they had dismissed: \u201c{place['about']}\u201d. It stands as before. Nothing to answer. (request {place['ref']})")
        return "" if v and not is_closed else (f"The operator has dismissed something they asked for: \u201c{place['about']}\u201d. It is closed. Don't start it. If you are at it, commit what you have, then stop what you do for it alone, "
                                               f"and don't bring it up again. What is live already stays. Nothing to answer. (request {place['ref']})")
    return text


def about(place: dict) -> str:
    """What a message about a line says to its session besides the usual."""
    if not place.get("line"):
        return ""
    rid = place["line"]
    return (f"\nThis is about a request of theirs ({rid})" + (f"; the session that had it, {place['of']}, has ended" if place.get("of") else "")
            + f". If they say that it is no longer needed, close it and don't argue: graph ask took {rid} --no-longer \"why, in a few words\". "
              f"If it stands elsewhere than their page says, correct it with graph ask took {rid} as well.")


def asked_about(messages, org: str, rid: str) -> set[str]:
    """Who was written to about the line, and so may say more about it."""
    return {r["to"].lower() for _k, r in messages._known(org) if (r.get("place") or {}).get("line") == rid
            or (r.get("place") or {}).get("kind") == CHECK and r["place"]["ref"] == rid}


def answer(asked_, messages, org: str, ref: str, rid: str, text: str, *, still: bool, **links) -> dict:
    """``graph ask checked``."""
    mine = [(k, r) for k, r in _checks(messages._known(org), rid) if r["to"].lower() == ref.lower() and not r["replies"]]
    if not mine:
        return {"status": "missing", "error": "The operator isn't waiting for you to check a request with that id. To say more about one you have: graph ask took ID."}
    text, over, changed = " ".join((text or "").split()), bool(links.get("no_longer")), any(v for k, v in links.items() if k != "no_longer")
    if not text or still + over + changed != 1:
        return {"status": "rejected", "error": ("" if text else "Give one plain sentence for them. ") + THREE}
    bad = next((what for pat, what in asks.INTERNAL if pat.search(text)), None)
    if bad or len(text) > SENTENCE_MAX:
        return {"status": "rejected", "error": f"The sentence contains {bad}; say it in words." if bad else f"Keep the sentence to {SENTENCE_MAX} characters."}
    out = asked_.still(org, ref, rid) if still else asked_.update(org, ref, rid, must_change=changed, **links)
    if out["status"] == "ok":
        messages.say(org, mine[-1][0], {"text": asks.redact(text), "found": "still" if still else "over" if over else "changed"})
    return out
