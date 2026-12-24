"""The areas of what an organization works towards, each with where it stands.

A person who directs many sessions sees the big areas, what is left in each and
who directs it.

One session keeps them (`graph overview areas FILE`) and directs none of them.
They are the first card of the organization's page while there are any, each a
line; with an empty list the page is as it was. One row, written whole: the
areas and their order belong together.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Callable

KEY = "areas"
STATES = ("threat", "you", "way", "rest")       # endangers the goal; waits for the operator; under way; nothing to do now
LISTS = {"runs": "Runs", "built": "Built, not on your computers", "missing": "Missing", "questions": "Open questions"}
MOST, LINES = 14, 8
NAME, STANDS, LINE, TITLE, UNDER = 16, 60, 180, 60, 120
SESSION = re.compile(r"(?:auto|host)-\d{4}-\d{6}(?:-\d+)?")


def _text(v: Any, most: int, where: str, problems: list[str], needed: bool = False) -> str:
    from tools.dashboard.plugins.summary import asks
    s = " ".join(v.split()) if isinstance(v, str) else ""
    if not s and (needed or v not in (None, "")):
        problems.append(f"{where}: words are missing.")
    if len(s) > most:
        problems.append(f"{where}: at most {most} characters, it has {len(s)}.")
    problems += [f"{where}: it contains {what}; say it in words." for pat, what in asks.INTERNAL if pat.search(s)]
    return s


def check(raw: Any) -> tuple[dict, list[str]]:
    """(what is kept of *raw*, what is wrong with it). Nothing is dropped in
    silence: with a problem nothing is written."""
    problems: list[str] = []
    raw = raw if isinstance(raw, dict) else {}
    given = raw.get("areas")
    if not isinstance(given, list):
        return {}, ["areas: a list is needed; an empty one takes the areas off the page."]
    if not given:
        return {"areas": []}, []
    out: dict[str, Any] = {"title": _text(raw.get("title"), TITLE, "title", problems, True), "under": _text(raw.get("under"), UNDER, "under", problems), "areas": []}
    if raw.get("day"):
        try:
            out["day"] = date.fromisoformat(str(raw["day"])).isoformat()
        except ValueError:
            problems.append("day: a date like 2027-01-01.")
    if "{days}" in out["title"] and not out.get("day"):
        problems.append("title: {days} counts to a day, so day is needed.")
    if len(given) > MOST:
        problems.append(f"areas: at most {MOST}.")
    names = set()
    for i, a in enumerate(given, 1):
        a = a if isinstance(a, dict) else {}
        name = _text(a.get("name"), NAME, f"area {i}, name", problems, True)
        at = name or f"area {i}"
        if name.lower() in names:
            problems.append(f"{at}: stands there twice.")
        names.add(name.lower())
        if a.get("state") not in STATES:
            problems.append(f"{at}, state: one of {', '.join(STATES)}.")
        session = str(a.get("session") or "").partition("@")[0]
        if session and not SESSION.fullmatch(session):
            problems.append(f"{at}, session: the name of the session that directs it.")
        area = {"name": name, "stands": _text(a.get("stands"), STANDS, f"{at}, stands", problems, True), "state": a.get("state") or "", "session": session}
        ask = str(a.get("ask") or "")
        if ask and not re.fullmatch(r"(?:auto|host)-[\d-]+/[a-z0-9-]{1,48}", ask):
            problems.append(f"{at}, ask: SESSION/ASK-ID of the question that waits for them.")
        if ask:
            area["ask"] = ask
        for k in LISTS:
            lines = a.get(k) or []
            if not isinstance(lines, list) or len(lines) > LINES:
                problems.append(f"{at}, {k}: a list of at most {LINES} lines.")
                continue
            area[k] = [_text(x, LINE, f"{at}, {k}", problems, True) for x in lines]
        out["areas"].append(area)
    return out, problems


def for_page(row: dict | None, *, session_of: Callable[[list[str]], dict | None], open_ask: Callable[[str], str]) -> dict | None:
    """{title, under, day?, at, lines} for the page, or None. A question that
    has been answered no longer waits: its line says so until the area is
    written again. *open_ask*: SESSION/ASK-ID -> the key of a question that is
    open on the page, else ''."""
    if not row or not row.get("areas"):
        return None
    lines = []
    for a in row["areas"]:
        x = {"id": "area:" + a["name"].lower(), "text": a["name"], "stands": a["stands"], "state": a["state"], "refs": [],
             **{k: list(a[k]) for k in LISTS if a.get(k)}}
        if a.get("ask"):
            key = open_ask(a["ask"])
            if key:
                x["ask"] = key
            elif a["state"] == "you":
                x["state"], x["stands"] = "way", "You've answered; it goes on"
        session = session_of([a["session"]]) if a.get("session") else None
        if session:
            x["session"] = session
        lines.append(x)
    return {"title": row.get("title", ""), "under": row.get("under", ""), **({"day": row["day"]} if row.get("day") else {}), "at": row.get("at") or None, "lines": lines}
