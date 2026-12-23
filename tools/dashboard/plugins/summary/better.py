"""The operator says that the choices of an open question don't fit (OD-165).

One tap on the card asks its session for better ones, on the same card: no
answer, no No, and no permission for anything. It travels as a message does,
so it is kept, tried again, and goes to whoever carries on the session's work;
but it is no line of the conversation, and nobody replies to it. The session
asks again under the same id. Until the new version is on the page, the card
stays as they saw it, with its buttons: one of them may fit after all.

Which requests a new version answers, the session's machine writes on the
card's own row when it is asked again (``better``), so no clock decides it."""
from __future__ import annotations

import threading

from tools.dashboard.plugins.summary import asks, updates
from tools.dashboard.plugins.summary.answers import seen_as

KIND = "better"
ROUNDS = 2                      # after that only their own words help
REMIND_S = 30 * 60              # without a new version: its session is reminded, once
LATE_S = 2 * 3600               # then the card says that none has come, and they may ask again; that is no round
WROTE_MAX = 4000
NOTHING_WRITTEN = "Update these choices"
_ONE = threading.Lock()


def requests(messages, org: str) -> dict[str, list[dict]]:
    """``{card: its requests, oldest first}``, also those handed over before their row synced."""
    out: dict[str, list[dict]] = {}
    for key, row in sorted(messages.arrived(org).items(), key=lambda kv: kv[1]["at"]):
        if (row.get("place") or {}).get("kind") == KIND:
            out.setdefault(row["place"]["ref"], []).append({"id": key.rpartition(":")[2], "delivery": row.get("delivery"),
                                                              "since": row.get("delivered_at") or row["at"]})
    return out


def met(row: dict, ids: list[str], at: str) -> dict:
    """The card's record when it is asked again at *at*, with the requests *ids* known."""
    was = row.get("better") or {}
    new = [i for i in ids if i not in (was.get("met") or [])]
    return {"met": (list(was.get("met") or []) + new)[-20:], "rounds": int(was.get("rounds") or 0) + 1, "at": at} if new else was


def being_read(row: dict) -> bool:
    """New choices were made and aren't on the page yet: the card they saw stays."""
    return row.get("state") in ("review", "returned") and bool((row.get("better") or {}).get("met")) \
        and bool(row.get("was_shown")) and not row["was_shown"].get("replaced")


def face(row: dict) -> dict:
    """The card as the page shows it now."""
    return {**seen_as(row), "state": "shown"} if being_read(row) else row


def may(row: dict) -> bool:
    """Never on what can't be undone or is always theirs, nor where nobody is asked."""
    return bool(row.get("options")) and not asks.is_dashboards(row) and not asks.high_stakes(row)


def for_page(row: dict, asked: list[dict], seen_at: str | None = None, *, now: float) -> dict | None:
    """What the card says of it, as the page has it: {state: asked | waiting},
    {late}: asked, and no new choices within two hours,
    {over}: it can't be asked for (again), {fresh}: they haven't looked at the
    new choices yet. *row*: as it is stored."""
    if row.get("state") not in ("shown", "review", "returned"):
        return None
    rec = row.get("better") or {}
    if being_read(row):                         # sent back and left there, it is shown after a while all the same
        return {"state": "asked"}
    open_ = [r for r in asked if r["id"] not in (rec.get("met") or [])]
    if not may(row):
        return {"over": True}
    if open_ and open_[-1]["delivery"] == "waiting":
        return {"state": "waiting"}
    if open_:
        if now - asks._ts(open_[-1]["since"]) < LATE_S:
            return {"state": "asked"}
        return {"late": True, **({"over": True} if int(rec.get("rounds") or 0) >= ROUNDS else {})}
    out = {**({"over": True} if int(rec.get("rounds") or 0) >= ROUNDS else {}),
           **({"fresh": True} if rec.get("at") and (seen_at or "") < rec["at"] else {})}
    return out or None


def ask(svc, messages, org: str, key: str, *, asked: str, wrote: str, by: str, machine_tag: str, n: str) -> dict:
    """The operator's tap. At most one is on its way for a card."""
    wrote = (wrote or "").strip()
    if len(wrote) > WROTE_MAX:
        return {"status": "rejected", "error": f"those words are over {WROTE_MAX} characters; nothing was sent"}
    with _ONE:
        row = svc.card(org, key)
        if not row:
            return {"status": "missing", "error": "that question is not on the page"}
        was = requests(messages, org).get(key, [])
        now = for_page(row, was, now=svc.clock())
        if row["state"] == "answered" or row["state"] not in ("shown", "review", "returned"):
            return {"status": "changed"}
        shown = face(row)
        if (now or {}).get("state"):
            return {"status": "asked", "better": now}
        if asked and asked not in (shown["ask"], updates.clip(shown["ask"], asks.TITLE_MAX)):
            return {"status": "changed", "better": now}
        if (now or {}).get("over"):
            return {"status": "over", "better": now}
        text = wrote or NOTHING_WRITTEN
        out = messages.send(org, to=row["session_ref"], text=text, by=by, machine_tag=machine_tag, n=n,
                            place={"kind": KIND, "ref": key, "about": updates.clip(row["ask"], 120), "wrote": bool(wrote)})
        if out["status"] != "sent":
            return out
        return {"status": "asked", "better": {"state": "asked" if out["delivered"] else "waiting"}}


def _unmet(svc, row: dict, mid: str) -> dict | None:
    """The card of the request *mid*, while it is open and no new version of it answers the request."""
    card = svc.card(row["org"], row["place"]["ref"])
    met_ = ((card or {}).get("better") or {}).get("met") or []
    return card if card and card["state"] in ("shown", "review", "returned") and mid not in met_ else None


def remind(svc):
    """What the session gets when it was asked and nothing has come; "" when there is nothing to remind it of."""
    def text(row: dict, mid: str) -> str:
        card = _unmet(svc, row, mid)
        if not card:
            return ""
        cid = asks.id_for(card)
        return (f"The operator still waits for better choices for your question \u201c{row['place'].get('about') or card['ask']}\u201d: they said that these don't "
                f"fit. Ask it again under the same id: graph ask \"...\" --id {cid} --option ... (all of it anew), or withdraw it if it isn't "
                f"needed any more: graph ask withdraw {cid}. You are reminded only this once. (ask {cid})")
    return text


def compose(svc):
    """What the session gets; "" when they have answered meanwhile, or
    it is gone: a request that waited must not follow their answer. The
    question is named as they saw it, for its session may just have reworded it."""
    def text(row: dict, mid: str) -> str:
        place, card = row["place"], _unmet(svc, row, mid)
        if not card:
            return ""
        cid = asks.id_for(card)
        wrote = f" They wrote: \u201c{row['text']}\u201d." if place.get("wrote") else ""
        return (f"The operator says that these choices don't fit your question \u201c{place.get('about') or card['ask']}\u201d.{wrote} Ask it again under the same id with better "
                f"ones: graph ask \"...\" --id {cid} --option ... (all of it anew). Maybe it's the wrong question: then ask the right one, under the same "
                "id. Don't explain, and don't answer here. This is neither an answer nor a No: start nothing because of it, and don't act on "
                f"your default while they wait for the new choices. (ask {cid})")
    return text
