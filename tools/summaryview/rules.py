"""Approach C: typed overview (schema v0) → page spec by fixed rules. No model.

Schema v0 is a session's status markdown (example: fixtures/coordinator-v0.md, an
invented session): optional front matter, one ``# headline``, then
sections recognised by their heading words:

  Waiting on you / Needs you / Asks  → question-card per item     → Active
  Now                                → checklist (state from icon) → Active
  Running elsewhere                  → session-list                → Active
  Next                               → checklist (next)            → Backlog
  Found                              → note-list                   → Backlog
  Done                               → checklist (done)            → Cleanup
  Corrected                          → note-list                   → Cleanup
  anything else                      → note-list                   → Backlog

The Active / Backlog / Cleanup split is the operator's toggle (SV-01). Which
section belongs to which view is a first guess for experiment E6.
"""
from __future__ import annotations

import re

from tools.summaryview import catalog

SECTION_RULES = [
    (("waiting on you", "needs you", "asks", "questions"), "asks", "Active"),
    (("now", "current"), "now", "Active"),
    (("running elsewhere", "elsewhere", "sessions"), "elsewhere", "Active"),
    (("next",), "next", "Backlog"),
    (("found",), "found", "Backlog"),
    (("done",), "done", "Cleanup"),
    (("corrected", "corrections"), "corrected", "Cleanup"),
]
VIEWS = ("Active", "Backlog", "Cleanup")

STATE_ICONS = [("✅", "done"), ("✔", "done"), ("⏸", "paused"), ("⏳", "active"), ("▶", "active"),
               ("🔨", "active"), ("❌", "blocked"), ("⛔", "blocked")]
PHASE_WORDS = {"handing-off": "handing-off", "waiting": "waiting", "blocked": "blocked", "done": "done",
               "idle": "idle"}

LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
SESSION_RE = re.compile(r"/session/([A-Za-z0-9_.@-]+)")


def _strip(text: str) -> str:
    t = LINK_RE.sub(lambda m: m.group(1), text)
    t = re.sub(r"\*\*|`", "", t)
    return t.strip()


def _emoji_free(text: str) -> str:
    return re.sub(r"^[^\w\[(]+", "", text).strip()


def parse(markdown: str) -> dict:
    front, body = {}, markdown or ""
    m = re.match(r"^---\n(.*?)\n---\n", body, re.S)
    if m:
        for line in m.group(1).splitlines():
            k, _, v = line.partition(":")
            if v:
                front[k.strip()] = v.strip()
        body = body[m.end():]
    headline, sections, cur = "", [], None
    for line in body.splitlines():
        if line.startswith("# ") and not headline:
            headline = line[2:].strip()
        elif line.startswith("## "):
            cur = {"heading": _emoji_free(line[3:]), "items": []}
            sections.append(cur)
        elif cur is not None and re.match(r"^\s*(?:[-*]|\d+\.)\s+", line):
            cur["items"].append(re.sub(r"^\s*(?:[-*]|\d+\.)\s+", "", line).rstrip())
        elif cur is not None and line.strip() and cur["items"] and line.startswith("   "):
            cur["items"][-1] += " " + line.strip()
    return {"front": front, "headline": headline, "sections": sections}


def _kind(heading: str) -> tuple[str, str]:
    h = re.sub(r"\(\d+\)", "", heading.lower()).strip()
    for words, kind, view in SECTION_RULES:
        if any(h.startswith(w) or w == h for w in words):
            return kind, view
    return "other", "Backlog"


def _state(item: str, default: str) -> tuple[str, str]:
    for icon, state in STATE_ICONS:
        if item.startswith(icon):
            return state, item[len(icon):].strip()
    return default, item


def _question(i: int, item: str) -> dict:
    text = _strip(item)
    default = ""
    m = re.search(r"·\s*default:\s*(.+)$", text)
    if m:
        default, text = m.group(1).strip(), text[: m.start()].strip()
    parts = [p.strip() for p in re.split(r"\s+·\s+|\s+→\s+", text) if p.strip()]
    ask = parts[0] if parts else text
    why = " · ".join(parts[1:])
    slots = {"ask": ask[:200], "options": []}
    if why:
        slots["why"] = why[:240]
    if default:
        slots["default"] = default[:120]
        slots["options"].append({"label": f"Go with {default}"[:60], "answer": f"Yes — {default}"})
    ref = re.search(r"/design/([0-9a-f-]{36})", item)
    if ref:
        slots["ref"] = {"kind": "design", "ref": ref.group(1), "label": "Open design"}
    return {"element": "question-card", "id": f"q-{i}", "slots": slots}


def to_spec(markdown: str) -> dict:
    doc = parse(markdown)
    views: dict[str, list] = {v: [] for v in VIEWS}
    for si, sec in enumerate(doc["sections"]):
        kind, view = _kind(sec["heading"])
        items = sec["items"]
        if not items:
            continue
        if kind == "asks":
            views[view].extend(_question(i, it) for i, it in enumerate(items))
        elif kind in ("now", "next", "done"):
            default = {"now": "active", "next": "next", "done": "done"}[kind]
            rows = []
            for it in items:
                state, text = _state(it, default)
                rows.append({"text": _strip(text)[:140], "state": state})
            views[view].append({"element": "checklist", "id": f"{kind}-{si}",
                                "slots": {"title": sec["heading"][:60], "items": rows}})
        elif kind == "elsewhere":
            sessions = []
            for it in items:
                name = SESSION_RE.search(it)
                label = _strip(re.sub(r"^\W+", "", it))
                state = "waiting" if "waiting" in it.lower() else "idle" if "idle" in it.lower() else "working"
                sessions.append({"name": (name.group(1) if name else label.split()[0])[:80],
                                 "label": label[:100], "state": state})
            views[view].append({"element": "session-list", "id": f"elsewhere-{si}",
                                "slots": {"title": sec["heading"][:60], "sessions": sessions}})
        else:
            views[view].append({"element": "note-list", "id": f"{kind}-{si}",
                                "slots": {"title": sec["heading"][:60],
                                          "tone": "warn" if kind == "found" else "neutral",
                                          "items": [{"text": _strip(it)[:200]} for it in items]}})
    phase = PHASE_WORDS.get(doc["front"].get("phase", ""), "working")
    sub = doc["front"].get("title", "")
    spec = {"catalog": catalog.CATALOG,
            "header": {"headline": doc["headline"] or "Session overview", "phase": phase, "sub": sub},
            "views": [{"label": v, "elements": views[v]} for v in VIEWS if views[v]]}
    if not spec["views"]:
        spec["views"] = [{"label": "Active", "elements": []}]
    cleaned, _ = catalog.validate(spec)
    return cleaned
