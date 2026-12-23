"""Suggested wording on a passage of a note: the record, and finding its place.

A suggestion is a note comment whose stored anchor is version 2: a quote of
the note's **markdown source** (version 1 quotes the rendered text), plus the
replacement and its state. It lives in the existing ``anchor_json`` column on
purpose: a new column changes the replicated shape of ``note_comments``, and
two machines with different shapes stop synchronizing everything until both
are updated (``fleet_sync.policies.compatibility_digest``). A machine that
predates version 2 shows a plain comment.

States::

    waiting ──keep──▶ kept ──undo──▶ put_back
       ├──put back──▶ put_back
       └──a newer suggestion replaces it──▶ replaced

Everything here is pure; the reads and writes are in :mod:`tools.graph.ops`.
Positions are UTF-16 code units, as in version 1, because a browser counts so.
"""
from __future__ import annotations

WAITING, KEPT, PUT_BACK, REPLACED = "waiting", "kept", "put_back", "replaced"
STATES = (WAITING, KEPT, PUT_BACK, REPLACED)
CONTEXT = 64
MAX_BEFORE = 4096
MAX_AFTER = 8192

_TOP = {"v", "kind", "note_version", "projection", "quote", "position", "suggestion"}
_QUOTE = {"exact", "prefix", "suffix"}
_POSITION = {"start", "end"}
_PLACE = {"version", "start", "prefix", "suffix"}


class NoteConflict(RuntimeError):
    """The note or the suggestion is not in the state this action needs."""

    def __init__(self, reason: str, message: str, **facts):
        super().__init__(message)
        self.reason = reason
        self.facts = facts


def units(text: str) -> int:
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def _index(text: str, unit: int) -> int | None:
    """The string index at UTF-16 position *unit*; None when it is past the
    end or inside a character."""
    seen = 0
    for i, char in enumerate(text):
        if seen == unit:
            return i
        seen += 2 if ord(char) > 0xFFFF else 1
        if seen > unit:
            return None
    return len(text) if seen == unit else None


def cut(body: str, start: int, end: int) -> str | None:
    """The text between two UTF-16 positions; None when they aren't places in it."""
    a, b = _index(body, start), _index(body, end)
    return body[a:b] if a is not None and b is not None and a < b else None


def context(body: str, start: int, end: int) -> tuple[str, str]:
    """What stands before and after two UTF-16 positions, to find them again."""
    a, b = _index(body, start), _index(body, end)
    if a is None or b is None:
        raise ValueError("not a place in this text")
    return _context(body, a, b)


def _context(body: str, start: int, end: int) -> tuple[str, str]:
    prefix, suffix = body[max(0, start - CONTEXT):start], body[end:end + CONTEXT]
    while units(prefix) > CONTEXT:
        prefix = prefix[1:]
    while units(suffix) > CONTEXT:
        suffix = suffix[:-1]
    return prefix, suffix


def find(body: str, exact: str, prefix: str, suffix: str) -> int | None:
    """Where *exact* now is in *body*, or None when it is gone or can't be
    told apart from another copy.

    An occurrence with both neighbours intact wins, then one with either,
    then a sole occurrence. An empty *exact* (the place a kept deletion left)
    is found only by both neighbours.
    """
    spots, at = [], body.find(exact)
    while at != -1:
        end = at + len(exact)
        before = body[:at].endswith(prefix) if prefix else at == 0
        after = body[end:].startswith(suffix) if suffix else end == len(body)
        spots.append((at, before + after))
        if at >= len(body):
            break
        at = body.find(exact, at + 1)
    for need in ((2,) if not exact else (2, 1, 0)):
        hits = [spot for spot, score in spots if score >= need]
        if hits:
            return hits[0] if len(hits) == 1 else None
    return None


def build(body: str, version: int, before: str, after: str, start: int | None) -> dict:
    """The stored record for replacing *before* with *after* in *body*, the
    note's text at *version*. Raises ValueError."""
    if not isinstance(before, str) or not before.strip():
        raise ValueError("a suggestion needs the wording it replaces")
    if not isinstance(after, str):
        raise ValueError("a suggestion's new wording must be text")
    if units(before) > MAX_BEFORE or units(after) > MAX_AFTER:
        raise ValueError(f"a suggestion replaces at most {MAX_BEFORE} characters with at most {MAX_AFTER}")
    if before == after:
        raise ValueError("the new wording is the same as the old")
    if start is None:
        at = body.find(before)
        if at == -1:
            raise ValueError(f"version {version} does not contain that wording")
        if body.find(before, at + 1) != -1:
            raise ValueError("that wording appears more than once; say where with start")
    else:
        if isinstance(start, bool) or not isinstance(start, int) or start < 0:
            raise ValueError("start must be a whole number, 0 or more")
        at = _index(body, start)
        if at is None or not body.startswith(before, at):
            raise ValueError(f"version {version} does not have that wording at {start}")
    prefix, suffix = _context(body, at, at + len(before))
    unit = units(body[:at])
    return {
        "v": 2, "kind": "text_quote", "note_version": version, "projection": "markdown_source_v1",
        "quote": {"exact": before, "prefix": prefix, "suffix": suffix},
        "position": {"start": unit, "end": unit + units(before)},
        "suggestion": {"after": after, "state": WAITING, "kept": None},
    }


def validate(record: object) -> dict:
    """*record* unchanged when it is a well-formed version 2 anchor."""
    def need(ok: bool, what: str) -> None:
        if not ok:
            raise ValueError(f"malformed suggestion: {what}")

    def whole(value: object, least: int) -> bool:
        return isinstance(value, int) and not isinstance(value, bool) and value >= least

    need(isinstance(record, dict) and set(record) == _TOP, "fields")
    need(record["v"] == 2 and record["kind"] == "text_quote"
         and record["projection"] == "markdown_source_v1", "kind")
    need(whole(record["note_version"], 1), "note_version")
    quote, position, s = record["quote"], record["position"], record["suggestion"]
    need(isinstance(quote, dict) and set(quote) == _QUOTE
         and all(isinstance(v, str) for v in quote.values()) and bool(quote["exact"].strip()), "quote")
    need(isinstance(position, dict) and set(position) == _POSITION and whole(position["start"], 0)
         and whole(position["end"], 1)
         and position["end"] - position["start"] == units(quote["exact"]), "position")
    need(isinstance(s, dict) and set(s) == {"after", "state", "kept"} and isinstance(s["after"], str)
         and s["state"] in STATES, "suggestion")
    kept = s["kept"]
    need(kept is None or (isinstance(kept, dict) and set(kept) == _PLACE and whole(kept["version"], 1)
                          and whole(kept["start"], 0) and isinstance(kept["prefix"], str)
                          and isinstance(kept["suffix"], str)), "kept")
    need(s["state"] != KEPT or kept is not None, "kept")
    return record


def locate(body: str, version: int, words: str, *, at_version: int, start: int, prefix: str,
           suffix: str) -> int | None:
    """The string index of *words*, last seen at *start* of *at_version*, in
    *body*, the note's text at *version*."""
    at = _index(body, start) if version == at_version else None
    return at if at is not None and body.startswith(words, at) else find(body, words, prefix, suffix)


def _swap(body: str, version: int, old: str, new: str, *, at_version: int, start: int,
          prefix: str, suffix: str) -> tuple[str, int]:
    """*body* with *old* replaced by *new*, and where; NoteConflict when *old*
    can't be placed."""
    at = locate(body, version, old, at_version=at_version, start=start, prefix=prefix, suffix=suffix)
    if at is None:
        raise NoteConflict("passage_changed", "this passage has changed since", current_version=version)
    out = body[:at] + new + body[at + len(old):]
    if not out.strip():
        raise ValueError("that would leave the note empty")
    return out, at


def keep(record: dict, body: str, version: int) -> tuple[str, dict]:
    """``(new body, new record)`` for keeping *record* on *body*, the note's
    text at *version*. The new record says where the wording went."""
    quote, s = record["quote"], record["suggestion"]
    out, at = _swap(body, version, quote["exact"], s["after"], at_version=record["note_version"],
                    start=record["position"]["start"], prefix=quote["prefix"], suffix=quote["suffix"])
    prefix, suffix = _context(out, at, at + len(s["after"]))
    kept = {"version": version + 1, "start": units(out[:at]), "prefix": prefix, "suffix": suffix}
    return out, {**record, "suggestion": {**s, "state": KEPT, "kept": kept}}


def undo(record: dict, body: str, version: int) -> tuple[str, dict]:
    """``(new body, new record)`` for taking back a kept *record*, leaving
    every other change to the note alone."""
    s, kept = record["suggestion"], record["suggestion"]["kept"]
    out, _ = _swap(body, version, s["after"], record["quote"]["exact"], at_version=kept["version"],
                   start=kept["start"], prefix=kept["prefix"], suffix=kept["suffix"])
    return out, {**record, "suggestion": {**s, "state": PUT_BACK}}


def place(record: dict, body: str, version: int) -> tuple[int, int] | None:
    """Where the suggestion's wording is in *body* now, in UTF-16 units: the
    words it would replace, or those it put there. None when that passage has
    changed since, or once it is put back or replaced."""
    s = record["suggestion"]
    if s["state"] == WAITING:
        old, there = record["quote"]["exact"], {**record["quote"], "version": record["note_version"],
                                                "start": record["position"]["start"]}
    elif s["state"] == KEPT:
        old, there = s["after"], s["kept"]
    else:
        return None
    at = locate(body, version, old, at_version=there["version"], start=there["start"],
                prefix=there["prefix"], suffix=there["suffix"])
    return None if at is None else (units(body[:at]), units(body[:at]) + units(old))


def public(record: dict) -> dict:
    """What an API reader sees."""
    s = record["suggestion"]
    return {"before": record["quote"]["exact"], "after": s["after"], "state": s["state"],
            "base_version": record["note_version"], "start": record["position"]["start"],
            "kept_version": (s["kept"] or {}).get("version")}
