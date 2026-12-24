"""An open question that is good for now.

They hide it, and it stays open: nothing is decided and its session hears
nothing. What they did is in their own row of the card (``AskAnswerV1``), so it
holds on all their computers, and an answer, which writes that row anew, ends
it. Nothing runs for it: whoever reads the card compares what is there now with
what they had before them, and it stands on their page again when it needs them:

    changed   it asks something else, or offers other choices
    held      work has come to stand still on it
    due       the time its answer is needed by is near
    asks      its session wrote on it and asks them something
    done      what they had asked for on it is done

Any other reply waits on the card: ``good_reply``.
"""
from __future__ import annotations

import hashlib
import json
import re

from tools.dashboard.plugins.summary import answers, asks

CHANGED, HELD, DUE, ASKS, DONE = "changed", "held", "due", "asks", "done"
DAY_S = 24 * 3600
LINK_RE = re.compile(r"\S+://\S+|/\S*\?\S*")       # a question mark in an address asks nothing


def face(row: dict) -> str:
    """What makes it another question: its words, and what can be chosen."""
    return hashlib.sha256(json.dumps([row.get("ask"), [[o.get("id"), o.get("label")] for o in row.get("options") or []]]).encode()).hexdigest()[:16]


def near(needed_by: str, since: str) -> float:
    """From when on it needs them: a day before, or, hidden with less than two
    days to go, half way there."""
    at, was = asks._ts(needed_by), asks._ts(since)
    return at - min(DAY_S, max(0.0, at - was) / 2)


def stands(row: dict, op: dict | None) -> dict:
    """What the card *row*, joined with the operator's row *op*, gets of it:
    ``good_for_now`` = when they hid it, with ``good_said`` = the newest reply
    they had seen on it then; or ``good_back`` = why it is there again."""
    op = op or {}
    if not op.get("good_at") or row.get("state") != "shown":
        return {}
    if op.get("good_face") != face(row):
        return {"good_back": CHANGED}
    if row.get("holds_up") and not op.get("good_held"):
        return {"good_back": HELD}
    if (row.get("needed_by") or "") > op["good_at"] and asks._ts(asks.now_iso()) >= near(row["needed_by"], op["good_at"]):
        return {"good_back": DUE}
    return {"good_for_now": op["good_at"], "good_said": op.get("good_said") or ""}


def heard(card: dict, said: str, done: list[str] = ()) -> None:
    """The page's *card*, which is good for now, with the conversation on it.
    *said*: the newest reply they had seen; *done*: when what they had asked
    for on it was reported done, for each."""
    new = [x for x in (card.get("talk") or {}).get("lines") or [] if x["who"] == "them" and x["at"] > said]
    why = DONE if any(at > card["good"] for at in done) else \
        ASKS if any("?" in LINK_RE.sub("", f"{x['text']} {x.get('more') or ''}") for x in new) else ""
    if why:
        del card["good"]
        card["back"] = why
    elif new:
        card["good_reply"] = True


def put(svc, org: str, key: str, on: bool, n: str = "", asked: str = "", said: str = "") -> dict:
    """The operator hides the open question, or has it back. *asked*: how it
    read on their page; *said*: the time of the newest reply there, "" for
    none. {status: good | open}; the same number again changes nothing. When it
    reads otherwise by now, it stays: {status: open, changed}. An answered one
    says which answer stands, any other one its state."""
    what = "good" if on else "not_good"
    with svc._acts:
        op = svc.answers.get(org, key) or {}
        done = answers.did(op, n)
        if done and done["what"] != what:
            return {"status": "rejected", "error": "that number was used for something else; nothing was done"}
        row = svc.card(org, key)
        if not row:
            return {"status": "missing"}
        if done:
            return {"status": "good" if row.get("good_for_now") else "open", "repeat": True}
        if row["state"] == "answered":
            return svc._other(key, row)
        if row["state"] != "shown":
            return {"status": row["state"]}
        if on and asked and asked not in (row["ask"], asks.page_ask(row, key)["ask"]):
            return {"status": "open", "changed": True}
        at = answers.after(asks.now_iso(), op.get("good_at"), op.get("at"), op.get("taken_back_at"))
        op = {**op, "good_at": at if on else "", "good_face": face(row) if on else "", "good_said": said if on else "", "good_held": on and bool(row.get("holds_up"))}
        svc.answers.write(org, key, answers.with_number(op, op, n, what, "", at))
        return {"status": what if on else "open"}
