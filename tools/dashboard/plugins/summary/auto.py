"""Auto on the operator's front page: one session that has a page of its own.

It stands before all organizations in the row at the top, with the face its
page has now. Its surface is the newest version of its one design, drawn by the
page in a closed frame (page/auto-frame.js); under it one box. What is written
there goes to that session and to nobody else, and only its answers stand there;
neither is shown in an organization.

Its messages lie among those about a document (the place "passage"), about one
that doesn't exist. A computer whose version doesn't know Auto yet leaves them
off its page all the same, and lets a session there answer them: under a place of
their own it would have told Auto that there is no such message.

Which session and which design is one personal row, which is also the switch:
without it, or with ``on`` false, nothing of this is on the page. A session
can't write it, and nothing here ever takes a page's word for who Auto is.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from tools.dashboard.plugins.summary.entrypoints.schemas import AUTO_KEY, AUTO_SET_ID

PLACE = {"kind": "passage", "ref": "@auto", "about": ""}        # no note has such an id
LINES = 50
REF_RE = re.compile(r"[\w.-]+@[\w-]+")
DESIGN_RE = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


def is_its(row: dict) -> bool:
    return (row.get("place") or {}).get("ref") == PLACE["ref"]


def read() -> dict:
    from tools.dashboard.plugins.summary import runtime
    from tools.graph import settings_ops
    if runtime.MOCK:
        return {}
    row = settings_ops.read_set_key(AUTO_SET_ID, AUTO_KEY, org="personal", peers=[])
    return dict((row or {}).get("payload") or {})


def who(row: dict | None = None) -> dict:
    """{session, org, design} when Auto is on and all three are there; {} otherwise."""
    row = read() if row is None else row
    ok = row.get("on") is True and REF_RE.fullmatch(str(row.get("session") or "")) and row.get("org") and DESIGN_RE.fullmatch(str(row.get("design") or ""))
    return {**{k: row[k] for k in ("session", "org", "design")}, **({"opens": True} if row.get("opens") is True else {})} if ok else {}


def for_page(them: dict, rows: list[tuple[str, dict]], state: str, said: Callable[[str, dict], list[dict]],
             talk: Callable[[list[dict]], dict], away: dict[str, str] | None = None) -> dict[str, Any]:
    """What the page gets: {org, to, state, design, machine, opens?, lines, seen_key?, seen_at?}."""
    # What they dismissed stays away until something new is said to it, as with every message (messages.for_page).
    lines = [x for k, r in rows if is_its(r) and (away or {}).get(f"away:msg:{k}", "") < ((r.get("replies") or [])[-1:] or [r])[0]["at"] for x in said(k, r)]
    return {"org": them["org"], "to": {"ref": them["session"], "label": "Auto"}, "state": state, "design": them["design"],
            "machine": them["session"].partition("@")[2], **({"opens": True} if them.get("opens") else {}),
            **talk(sorted(lines, key=lambda y: (y["at"], y["who"] == "them"))[-LINES:])}
