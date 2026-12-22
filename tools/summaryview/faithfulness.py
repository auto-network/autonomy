"""Faithfulness check for a mapped page spec (approach B).

The mapper may compress and reorganise, but every fact must come from the
overview. Two checks catch the inventions seen so far, without a judge model:

1. **Options are grounded in their question.** Each question card is matched
   to the overview line it came from (best word overlap). An option is kept
   only if its words appear in that line, or the option repeats the question's
   stated default. Seen on 2026-12-22: the mapper added a "No" option to a
   question whose line offered only "default: yes". Generic words that occur
   elsewhere in the overview do not count; that is why grounding is per line.
2. **Numbers are grounded.** Any number in any slot must occur in the
   overview. An invented count or percentage is removed from the slot it is
   in and reported.

``check`` returns the cleaned spec and a list of violations. The pipeline
records the violations in the dataset row, and a spec with violations is
still shown, minus the ungrounded parts.
"""
from __future__ import annotations

import copy
import re

WORD = re.compile(r"[a-z0-9]+(?:['’-][a-z0-9]+)*")
NUM = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)*(?:%|k|K|M)?")
#: Words that carry no claim on their own (articles, joins). "yes"/"no" are
#: deliberately NOT here: an answer word must be grounded like any other.
FILLER = {"a", "an", "the", "to", "of", "and", "or", "it", "this", "that", "with", "for", "on", "in",
          "go", "use", "keep", "do", "is", "be", "as", "by", "at", "now", "later"}


def words(text: str) -> set[str]:
    return {w for w in WORD.findall((text or "").lower())}


def _lines(markdown: str) -> list[str]:
    out, cur = [], ""
    for line in (markdown or "").splitlines():
        if re.match(r"^\s*(?:[-*]|\d+\.)\s+", line) or line.startswith("#"):
            if cur:
                out.append(cur)
            cur = line
        elif line.strip() and cur:
            cur += " " + line.strip()
        elif line.strip():
            out.append(line)
    if cur:
        out.append(cur)
    return out


def _source_line(question: dict, lines: list[str]) -> str:
    target = words(question.get("ask", "")) - FILLER
    best, score = "", 0.0
    for line in lines:
        lw = words(line)
        if not target or not lw:
            continue
        s = len(target & lw) / len(target)
        if s > score:
            best, score = line, s
    return best if score >= 0.5 else ""


def _grounded(text: str, allowed: set[str]) -> bool:
    w = words(text) - FILLER
    return bool(w) and w <= allowed


def check(spec: dict, markdown: str) -> tuple[dict, list[str]]:
    spec = copy.deepcopy(spec)
    violations: list[str] = []
    lines = _lines(markdown)
    md_nums = {n.rstrip("%kKM").replace(",", "") for n in NUM.findall(markdown or "")}

    for view in spec.get("views", []):
        for el in view.get("elements", []):
            slots = el.get("slots") or {}
            if el.get("element") == "question-card":
                src = _source_line(slots, lines)
                allowed = words(src) | words(slots.get("default", "")) | words(slots.get("ask", ""))
                kept = []
                for opt in slots.get("options", []):
                    if src and (_grounded(opt.get("label", ""), allowed)):
                        kept.append(opt)
                    else:
                        violations.append(f"{el['id']}: option {opt.get('label', '')!r} is not in the overview"
                                          + ("" if src else " (question has no source line)"))
                slots["options"] = kept
            _strip_numbers(slots, md_nums, el.get("id", "?"), violations)
    _strip_numbers(spec.get("header") or {}, md_nums, "header", violations)
    return spec, violations


def _strip_numbers(node, md_nums: set[str], where: str, violations: list[str]) -> None:
    if isinstance(node, dict):
        for k, v in list(node.items()):
            if isinstance(v, str):
                bad = [n for n in NUM.findall(v) if n.rstrip("%kKM").replace(",", "") not in md_nums]
                if bad:
                    violations.append(f"{where}.{k}: number(s) {', '.join(bad)} not in the overview")
                    for n in bad:
                        v = re.sub(rf"(?<![\w.]){re.escape(n)}", "…", v)
                    node[k] = v
            elif isinstance(v, int) and not isinstance(v, bool) and k == "percent":
                if str(v) not in md_nums:
                    violations.append(f"{where}.percent: {v} not in the overview")
                    del node[k]
            else:
                _strip_numbers(v, md_nums, where, violations)
    elif isinstance(node, list):
        for x in node:
            _strip_numbers(x, md_nums, where, violations)
