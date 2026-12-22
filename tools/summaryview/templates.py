"""Approach B/C renderer: a validated page spec → kit markup, deterministically.

Every visible structure here is code. The spec contributes only text (escaped)
and choices from closed sets (element names, states, tones, icons). The output
is ordinary kit markup, so B and C are shown by the same stylesheet, script and
sandbox as approach A, which keeps an A/B/C comparison about *who decides the
layout*, not about styling.
"""
from __future__ import annotations

import re
from html import escape

from tools.summaryview import catalog

ICON_GLYPH = {"check": "✓", "question": "?", "play": "▶", "pause": "⏸", "wrench": "🔧", "search": "🔍",
              "undo": "↩", "link": "↗", "warning": "!", "clock": "◷", "spark": "✦", "flag": "⚑", "doc": "▤",
              "people": "◎"}
PHASE_STATUS = {"working": "working", "waiting": "waiting", "blocked": "blocked", "done": "done",
                "idle": "idle", "handing-off": "waiting"}
PHASE_LABEL = {"handing-off": "Handing off"}
ITEM_STATE = {"paused": "blocked"}


def _t(s) -> str:
    return escape(str(s or ""), quote=False)


def _a(s) -> str:
    return escape(str(s or ""), quote=True)


def _id(s: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", s.lower()).strip("-")[:60] or "x"


def _title(slots: dict) -> str:
    return f"<k-title>{_t(slots['title'])}</k-title>" if slots.get("title") else ""


def _ref(r: dict) -> str:
    return f'<k-ref kind="{_a(r["kind"])}" ref="{_a(r["ref"])}">{_t(r.get("label") or r["ref"])}</k-ref>'


def el_question_card(eid, s):
    opts = "".join(f'<k-option value="{_a(o.get("answer") or o["label"])}">{_t(o["label"])}</k-option>'
                   for o in s.get("options", []))
    why = s.get("why", "")
    if s.get("default"):
        why = (why + " · " if why else "") + "Default: " + s["default"]
    ref = f"<k-why>{_ref(s['ref'])}</k-why>" if s.get("ref") else ""
    return (f'<k-question id="{eid}"{" blocking" if s.get("blocking") else ""}><k-ask>{_t(s["ask"])}</k-ask>'
            + (f"<k-why>{_t(why)}</k-why>" if why else "") + ref + opts + "</k-question>")


def el_checklist(eid, s):
    items = "".join(
        f'<k-item id="{eid}-{i}" state="{ITEM_STATE.get(it["state"], it["state"])}">{_t(it["text"])}'
        + (f"<k-detail>{_t(it['detail'])}</k-detail>" if it.get("detail") else "") + "</k-item>"
        for i, it in enumerate(s.get("items", [])))
    return _wrap_titled(eid, s, f'<k-list id="{eid}-list">{items}</k-list>')


def el_card_stack(eid, s):
    cards = "".join(
        f'<k-card id="{eid}-{i}"' + (f' tone="{c["tone"]}"' if c.get("tone") else "") + ">"
        + f"<k-title>{_icon(c.get('icon'))}{_t(c['title'])}</k-title>"
        + (_t(c["body"]) if c.get("body") else "") + "</k-card>"
        for i, c in enumerate(s.get("cards", [])))
    return f'<k-stack id="{eid}"' + (f' title="{_a(s["title"])}"' if s.get("title") else "") + f">{cards}</k-stack>"


def el_progress_ladder(eid, s):
    steps = "".join(f'<k-step state="{st["state"]}">{_t(st["label"])}</k-step>' for st in s.get("steps", []))
    return _wrap_titled(eid, s, f'<k-ladder id="{eid}-ladder">{steps}</k-ladder>')


def el_goal_summary(eid, s):
    body = f"<k-title>{_t(s['goal'])}</k-title>"
    if s.get("measure"):
        body += f"<k-sub>{_t(s['measure'])}</k-sub>"
    if s.get("percent") is not None:
        body += f'<k-progress id="{eid}-p" value="{int(s["percent"])}" label="Progress"></k-progress>'
    return f'<k-card id="{eid}" tone="info">{body}</k-card>'


def el_callout(eid, s):
    return f'<k-alert id="{eid}" tone="{s["tone"]}">{_icon(s.get("icon"))}{_t(s["text"])}</k-alert>'


def el_session_list(eid, s):
    state_map = {"working": "active", "waiting": "blocked", "idle": "info", "done": "done", "blocked": "blocked"}
    items = "".join(
        f'<k-item id="{eid}-{i}" state="{state_map[x["state"]]}">{_t(x["label"])} '
        f'<k-ref kind="session" ref="{_a(x["name"])}">{_t(x["name"])}</k-ref></k-item>'
        for i, x in enumerate(s.get("sessions", [])))
    return _wrap_titled(eid, s, f'<k-list id="{eid}-list">{items}</k-list>')


def el_fact_grid(eid, s):
    facts = "".join(f'<k-fact label="{_a(f["label"])}">{_t(f["value"])}</k-fact>' for f in s.get("facts", []))
    return _wrap_titled(eid, s, f'<k-facts id="{eid}-facts">{facts}</k-facts>')


def el_timeline(eid, s):
    ev = "".join(f'<k-event at="{_a(e["at"])}">{_t(e["text"])}</k-event>' for e in s.get("events", []))
    return _wrap_titled(eid, s, f'<k-timeline id="{eid}-tl">{ev}</k-timeline>')


def el_note_list(eid, s):
    tone = s.get("tone") or "neutral"
    items = "".join(f"<li>{_t(x['text'])}</li>" for x in s.get("items", []))
    title = f"<k-title>{_icon(s.get('icon'))}{_t(s.get('title', ''))}</k-title>" if s.get("title") else ""
    return f'<k-card id="{eid}" tone="{tone}">{title}<ul>{items}</ul></k-card>'


def el_link_list(eid, s):
    links = "".join(f"<li>{_ref(x)}</li>" for x in s.get("links", []))
    return _wrap_titled(eid, s, f"<ul>{links}</ul>", card=True)


def _wrap_titled(eid, s, inner, card=False):
    if card:
        return f'<k-card id="{eid}">{_title(s)}{inner}</k-card>'
    if s.get("title"):
        return f'<k-section id="{eid}" title="{_a(s["title"])}">{inner}</k-section>'
    return inner


def _icon(name):
    return f"{ICON_GLYPH[name]} " if name in ICON_GLYPH else ""


RENDER = {
    "question-card": el_question_card, "checklist": el_checklist, "card-stack": el_card_stack,
    "progress-ladder": el_progress_ladder, "goal-summary": el_goal_summary, "callout": el_callout,
    "session-list": el_session_list, "fact-grid": el_fact_grid, "timeline": el_timeline,
    "note-list": el_note_list, "link-list": el_link_list,
}


def render(spec: dict) -> str:
    """Validated spec → kit page markup."""
    spec, _ = catalog.validate(spec)
    h = spec["header"]
    phase = h.get("phase") or "working"
    head = (f'<k-header id="header"><k-title>{_t(h.get("headline"))}</k-title>'
            f'<k-status state="{PHASE_STATUS[phase]}">{_t(PHASE_LABEL.get(phase, phase.capitalize()))}</k-status>'
            + (f"<k-sub>{_t(h['sub'])}</k-sub>" if h.get("sub") else "") + "</k-header>")
    views = spec["views"]
    bodies = []
    for v in views:
        bodies.append("".join(RENDER[e["element"]](_id(e["id"]), e["slots"]) for e in v["elements"]))
    if len(views) <= 1:
        return "<k-page>" + head + (bodies[0] if bodies else "") + "</k-page>"
    toggle = "".join(f'<k-view label="{_a(v["label"])}">{b}</k-view>' for v, b in zip(views, bodies))
    return f'<k-page>{head}<k-toggle id="views">{toggle}</k-toggle></k-page>'
