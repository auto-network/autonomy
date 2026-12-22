"""Approach B: the status element catalog and the page spec.

The mapper (a model, or the rules in ``rules.py``) never writes markup. It
returns a page spec: a header, one to three views (the top toggle, SV-01), and
in each view an ordered list of catalog elements with their slots filled:

    {"catalog": "status-catalog/0",
     "header": {"headline": "...", "phase": "working", "sub": "..."},
     "views": [{"label": "Active", "elements": [
         {"element": "question-card", "id": "q-design",
          "slots": {"ask": "...", "options": [{"label": "...", "answer": "..."}]}}]}]}

``validate`` checks the spec against the catalog and returns a cleaned copy
plus violations. ``templates.render`` turns a valid spec into kit markup
deterministically, so every page looks the same whoever mapped it (SV-04/05).
The catalog is the working artefact of the information-design programme
(SV-09…14): each entry names the kind of information it is for.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

CATALOG = "status-catalog/0"

PHASES = ("working", "waiting", "blocked", "done", "idle", "handing-off")
ITEM_STATES = ("done", "active", "next", "blocked", "paused", "info")
TONES = ("info", "good", "warn", "crit", "neutral")
SESSION_STATES = ("working", "waiting", "idle", "done", "blocked")
REF_KINDS = ("session", "bead", "note", "design", "commit", "file", "url")
ICONS = ("check", "question", "play", "pause", "wrench", "search", "undo", "link", "warning", "clock",
         "spark", "flag", "doc", "people")

S, I, B = "str", "int", "bool"


def _list(item: dict, max_items: int) -> dict:
    return {"type": "list", "item": item, "max": max_items}


#: element -> (purpose: the kind of information it conveys, slot spec)
ELEMENTS: dict[str, tuple[str, dict[str, Any]]] = {
    "question-card": ("A decision the operator owes the session, answerable in one tap.", {
        "ask": (S, 200, True), "why": (S, 240, False), "default": (S, 120, False), "blocking": (B, 0, False),
        "options": _list({"label": (S, 60, True), "answer": (S, 300, False)}, 4),
        "ref": ({"kind": (REF_KINDS, 0, True), "ref": (S, 120, True), "label": (S, 60, False)}, 0, False),
    }),
    "checklist": ("Steps of a plan with their state; old done items fold away.", {
        "title": (S, 60, False),
        "items": _list({"text": (S, 140, True), "state": (ITEM_STATES, 0, True), "detail": (S, 300, False)}, 14),
    }),
    "card-stack": ("Several peer items of equal weight, swiped sideways with dots (SV-11).", {
        "title": (S, 60, False),
        "cards": _list({"title": (S, 80, True), "body": (S, 280, False), "icon": (ICONS, 0, False),
                        "tone": (TONES, 0, False)}, 8),
    }),
    "progress-ladder": ("Where the work is on a fixed path of stages.", {
        "title": (S, 60, False),
        "steps": _list({"label": (S, 40, True), "state": (("done", "active", "next"), 0, True)}, 8),
    }),
    "goal-summary": ("What the work is for, and how far along it is.", {
        "goal": (S, 200, True), "measure": (S, 140, False), "percent": (I, 100, False),
    }),
    "callout": ("One fact the operator must not miss.", {
        "tone": (TONES, 0, True), "text": (S, 280, True), "icon": (ICONS, 0, False),
    }),
    "session-list": ("Other sessions this one depends on or started, with their state.", {
        "title": (S, 60, False),
        "sessions": _list({"name": (S, 80, True), "label": (S, 100, True), "state": (SESSION_STATES, 0, True)}, 8),
    }),
    "fact-grid": ("Key/value facts: branch, commit, model, counts.", {
        "title": (S, 60, False),
        "facts": _list({"label": (S, 40, True), "value": (S, 160, True)}, 10),
    }),
    "timeline": ("Events in time order.", {
        "title": (S, 60, False),
        "events": _list({"at": (S, 40, True), "text": (S, 200, True)}, 12),
    }),
    "note-list": ("Findings or corrections: short statements of fact.", {
        "title": (S, 60, False), "tone": (TONES, 0, False), "icon": (ICONS, 0, False),
        "items": _list({"text": (S, 200, True)}, 12),
    }),
    "link-list": ("Things to open: notes, beads, designs, commits, sessions.", {
        "title": (S, 60, False),
        "links": _list({"kind": (REF_KINDS, 0, True), "ref": (S, 120, True), "label": (S, 80, True)}, 12),
    }),
}

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")


def catalog_version() -> str:
    return "catalog-" + hashlib.sha256(json.dumps(
        {k: [v[0], repr(v[1])] for k, v in sorted(ELEMENTS.items())}, sort_keys=True).encode()).hexdigest()[:12]


def describe() -> str:
    """The catalog as the mapper primer shows it."""
    lines = []
    for name, (purpose, slots) in ELEMENTS.items():
        lines.append(f"- `{name}` — {purpose}\n  slots: {_slot_doc(slots)}")
    return "\n".join(lines)


def _slot_doc(slots: dict) -> str:
    parts = []
    for k, spec in slots.items():
        if isinstance(spec, dict) and spec.get("type") == "list":
            parts.append(f"{k}: [{{{_slot_doc(spec['item'])}}}] (≤{spec['max']})")
        elif isinstance(spec[0], dict):
            parts.append(f"{k}?: {{{_slot_doc(spec[0])}}}")
        else:
            kind, limit, req = spec
            t = "|".join(kind) if isinstance(kind, tuple) else {"str": f"text≤{limit}", "int": f"0..{limit}",
                                                               "bool": "true|false"}[kind]
            parts.append(f"{k}{'' if req else '?'}: {t}")
    return "; ".join(parts)


def _clean(slots: dict, spec: dict, where: str, v: list[str]) -> dict:
    out: dict[str, Any] = {}
    src = slots if isinstance(slots, dict) else {}
    for key in src:
        if key not in spec:
            v.append(f"{where}: unknown slot {key!r}")
    for key, s in spec.items():
        val = src.get(key)
        if isinstance(s, dict) and s.get("type") == "list":
            if val is None:
                continue
            if not isinstance(val, list):
                v.append(f"{where}.{key}: not a list")
                continue
            if len(val) > s["max"]:
                v.append(f"{where}.{key}: {len(val)} items > {s['max']}")
            out[key] = [_clean(x, s["item"], f"{where}.{key}[{i}]", v) for i, x in enumerate(val[: s["max"]])]
            continue
        if isinstance(s[0], dict):
            if isinstance(val, dict):
                out[key] = _clean(val, s[0], f"{where}.{key}", v)
            continue
        kind, limit, req = s
        if val is None or val == "":
            if req:
                v.append(f"{where}.{key}: required")
            continue
        if isinstance(kind, tuple):
            if val in kind:
                out[key] = val
            else:
                v.append(f"{where}.{key}: {str(val)[:20]!r} not one of {'|'.join(kind)}")
        elif kind == "str":
            text = str(val)
            if len(text) > limit:
                v.append(f"{where}.{key}: longer than {limit}")
            out[key] = text[:limit]
        elif kind == "int":
            try:
                out[key] = max(0, min(limit, int(val)))
            except (TypeError, ValueError):
                v.append(f"{where}.{key}: not a number")
        elif kind == "bool":
            out[key] = bool(val)
    return out


def validate(spec: Any) -> tuple[dict, list[str]]:
    """Return (cleaned spec, violations). Unknown elements are dropped."""
    v: list[str] = []
    if not isinstance(spec, dict):
        return {"catalog": CATALOG, "header": {"headline": ""}, "views": []}, ["spec is not an object"]
    h = spec.get("header") if isinstance(spec.get("header"), dict) else {}
    header = _clean(h, {"headline": (S, 120, True), "phase": (PHASES, 0, False), "sub": (S, 240, False)}, "header", v)
    views_in = spec.get("views") if isinstance(spec.get("views"), list) else []
    if not 1 <= len(views_in) <= 3:
        v.append(f"views: {len(views_in)} (expected 1–3)")
    views, seen = [], set()
    for vi, view in enumerate(views_in[:3]):
        if not isinstance(view, dict):
            continue
        label = str(view.get("label") or f"View {vi + 1}")[:20]
        elements = []
        for ei, el in enumerate((view.get("elements") or [])[:20]):
            name = el.get("element") if isinstance(el, dict) else None
            where = f"views[{vi}].elements[{ei}]"
            if name not in ELEMENTS:
                v.append(f"{where}: unknown element {name!r}")
                continue
            eid = str(el.get("id") or "")
            if not ID_RE.match(eid) or eid in seen:
                v.append(f"{where}: bad or duplicate id {eid!r}")
                eid = f"{name}-{vi}-{ei}"
            seen.add(eid)
            elements.append({"element": name, "id": eid,
                             "slots": _clean(el.get("slots") or {}, ELEMENTS[name][1], f"{where}({name})", v)})
        views.append({"label": label, "elements": elements})
    return {"catalog": CATALOG, "header": header, "views": views}, v


def parse_json(text: str) -> Any:
    """The mapper's reply as JSON (tolerates fences and leading prose)."""
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", t)
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in reply")
    return json.loads(t[start:end + 1])
