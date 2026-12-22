"""A linked design as a picture on a card.

A session names a design or a deck; everything the card shows about it comes
from the dashboard that holds it: its title, its newest version, the machine
it lives on, and its picture (design_thumbnails). The asks loop keeps those
current, so the picture follows the design. Nothing here makes a picture:
``graph ask --design`` does that from the session's container, which has a
browser, and until it arrives the card says it is being made.

What is stored on the ask (it travels between machines, so it names the
machine and never a file):
    {id, kind: design|deck, title, machine, revision, picture, since}
``picture`` is the version whose picture exists: the newest, or the one before
it while the newest has none. ``since`` is when the newest version was first
seen without one.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import quote

logger = logging.getLogger(__name__)
MAKING_S = 120                  # no picture after this: the card shows a titled link
REMOTE_EVERY_S = 60             # another machine's design is looked up at most this often
LOOKUP_TIMEOUT_S = 8

_UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
REF_RE = re.compile(rf"(?:/(design|present)/)?({_UUID})(?:/\d+)?(?:\?machine=([A-Za-z0-9][\w-]*))?", re.I)
PATH_RE = re.compile(rf"/(design|present)/({_UUID})(?:/\d+)?(?:\?machine=([A-Za-z0-9][\w-]*))?", re.I)


def parse(text: str) -> dict | None:
    """{id, path, machine} of a design id or its path; None for anything else."""
    m = REF_RE.fullmatch((text or "").strip())
    return {"id": m.group(2).lower(), "path": (m.group(1) or "").lower(), "machine": m.group(3) or ""} if m else None


def named_in(row: dict) -> dict | None:
    """The design a question is about: the one the session named, else the one
    its link opens, else the first whose path is written in its detail (cards
    from before ``--design``)."""
    if row.get("design"):
        return parse(row["design"])
    found = PATH_RE.fullmatch(str((row.get("link") or {}).get("href") or ""))
    if not found:
        for b in row.get("detail") or []:
            for p in b.get("body") or []:
                found = found or PATH_RE.search(str(p))
    return {"id": found.group(2).lower(), "path": found.group(1).lower(), "machine": found.group(3) or ""} if found else None


def without_path(detail: list[dict], design_id: str) -> list[dict]:
    """The detail without the sentences that spell out this design's address:
    the card shows the design itself."""
    out = []
    for b in detail:
        if b.get("type") == "text":
            body = []
            for p in b.get("body") or []:
                kept = [s for s in re.split(r"(?<=[.!?])\s+", p)
                        if not any(m.group(2).lower() == design_id for m in PATH_RE.finditer(s))]
                if kept:
                    body.append(" ".join(kept))
            if not body:
                continue
            b = {**b, "body": body}
        out.append(b)
    return out


def _entry(design_id: str, kind: str, title: str, machine: str, revision: str, picture: str) -> dict:
    return {"id": design_id, "kind": kind, "title": " ".join((title or "Untitled design").split())[:80],
            "machine": machine, "revision": revision, "picture": picture or ""}


def for_page(p: dict | None, now: float | None = None) -> dict | None:
    """The page's contract: {id, kind, title, href, state, image}. Both
    addresses name the machine, so they work on whichever dashboard is open."""
    if not p:
        return None
    from tools.dashboard.plugins.summary import asks
    now = time.time() if now is None else now
    m = quote(p["machine"], safe="")
    state = "ready" if p.get("picture") else "making" if now - asks._ts(p.get("since") or "") < MAKING_S else "none"
    return {"id": p["id"], "kind": p["kind"], "title": p["title"], "state": state,
            "href": f"/{'present' if p['kind'] == 'deck' else 'design'}/{p['id']}?machine={m}",
            "image": f"/api/design-studio/revisions/{p['picture']}/thumbnail?_machine={m}" if state == "ready" else ""}


def needs_picture(p: dict | None, here: str) -> str:
    """The version whose picture this session should make: only for a design on
    its own machine, where it can be stored."""
    return p["revision"] if p and p["machine"] == here and p.get("picture") != p["revision"] else ""


# --------------------------------------------------------------------------
# Looking a design up

def local(org: str, design_id: str) -> dict | None:
    """The design as this dashboard holds it, if it belongs to *org*."""
    from agents import design_db
    from tools.dashboard import design_thumbnails
    conn = design_db._get_conn()
    try:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, COALESCE(design_id, id) AS design_id, title, org FROM designs WHERE COALESCE(design_id, id) = "
            "COALESCE((SELECT COALESCE(design_id, id) FROM designs WHERE id = ?), ?) "
            "ORDER BY COALESCE(revision_seq, 1) DESC, created_at DESC LIMIT 40", (design_id, design_id)).fetchall()]
    finally:
        conn.close()
    if not rows or next((r["org"] for r in rows if r["org"]), None) != org:
        return None                             # another organization's design is the same as none
    picture = next((r["id"] for r in rows if design_thumbnails.thumbnail_path(r["id"])), "")
    return {"id": rows[0]["design_id"], "title": rows[0]["title"], "revision": rows[0]["id"], "picture": picture}


async def remote(org: str, design_id: str, pub: str) -> dict | None:
    from tools.dashboard import remote_api
    status, data, _record = await remote_api.call_json(
        (remote_api.FLEET, pub), "GET", f"/api/design-studio/designs/{design_id}", timeout=LOOKUP_TIMEOUT_S,
        acting_org=org)
    if status == 404:
        return None
    if status != 200 or not isinstance(data, dict):
        raise RuntimeError(f"design lookup: HTTP {status}")
    if data.get("org") != org:
        return None
    return {"id": str(data["design_id"]), "title": data.get("title"), "revision": str(data["latest_revision_id"]),
            "picture": str(data.get("thumbnail_revision_id") or "") if data.get("thumbnail_url") else ""}


def is_deck(org: str, design_id: str) -> bool:
    from tools.graph import settings_ops
    try:
        return settings_ops.read_set_key("dashboard.presentation.deck", design_id, org=org, peers=[]) is not None
    except Exception:  # noqa: BLE001 — a deck opens as a design too
        return False


class Finder:
    """``find(org, ref)``: the design, wherever among the operator's machines
    it is; None when it is on none of them. Raises when a machine that could
    hold it did not answer."""

    def __init__(self, *, here, peers, run, local=local, remote=remote, is_deck=is_deck) -> None:
        self.here, self.peers, self.run = here, peers, run          # peers(): {machine label: machine_pub}
        self.local, self.remote, self.is_deck = local, remote, is_deck

    def find(self, org: str, ref: dict) -> dict | None:
        here = self.here()
        hint = ref.get("machine") or ""
        found, machine, unanswered = None, "", []
        if not hint or hint.lower() == here.lower():
            found, machine = self.local(org, ref["id"]), here
        if found is None:
            for label, pub in self.peers().items():
                if hint and hint.lower() != label.lower():
                    continue
                try:
                    found, machine = self.run(self.remote(org, ref["id"], pub)), label
                except Exception:  # noqa: BLE001
                    logger.info("summary: design lookup on %s failed", label, exc_info=True)
                    unanswered.append(label)
                if found:
                    break
        if found is None:
            if unanswered:
                raise RuntimeError(f"{', '.join(unanswered)} did not answer")
            return None
        kind = "deck" if ref.get("path") == "present" or (not ref.get("path") and self.is_deck(org, found["id"])) \
            else "design"
        return _entry(found["id"], kind, found["title"], machine, found["revision"], found["picture"])
