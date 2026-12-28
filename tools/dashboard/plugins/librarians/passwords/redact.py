"""Taking a secret out of the session logs, and out of the search over them.

What is replaced can't be brought back, so it is as little as possible. A
value that could be ordinary text ("2048", "summer") is replaced only where it
was found: in that entry, between the same words. Only one that can't be is
looked for in the whole log and the whole search, and not even that when it
stands in many more places than were found. Never inside a longer word.

A row holds no secret, only where it stands. It is read again from the log, and
its fingerprint must be the row's: a log that has changed is left alone. In the
file it is replaced by as many bytes as it had, in the escaped form of the log
line, so every position behind it still holds: the readers of a log go on from
a byte offset.
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

from tools.dashboard.plugins.librarians.librarian import NotYet
from tools.dashboard.plugins.librarians.passwords import patterns

logger = logging.getLogger(__name__)
WORD = "[redacted]"
AROUND = 160                    # characters shown on each side
NEAR = 24                       # characters on each side that tell one place from another
FAR_MAX = 20                    # more copies than that beyond those found: they are left, and the answer says so
TOUCHED_MAX = 200
CHANGE = " Change this password as well."      # the only step that protects; nobody but the operator knows whether it was done


def _entry_texts(line: bytes, path: Path) -> list[str]:
    from tools.dashboard.plugins.librarians.sources import texts
    from tools.dashboard.session_harness import resolve_harness_for_path
    return [text for _entry, text in texts(resolve_harness_for_path(path).harness, line)]


def value_at(row: dict, place: dict) -> tuple[str, str] | None:
    """(the text it stands in, the secret), or None when it isn't there any more."""
    from tools.dashboard.plugins.librarians import service
    path = Path(place["file"])
    try:
        with open(path, "rb") as fh:
            fh.seek(place["line_at"])
            line = fh.readline()
    except OSError:
        return None
    for text in _entry_texts(line, path):
        value = text[place["start"]:place["start"] + place["length"]]
        if value and service.fingerprint("secrets", value) == row["key"].partition(":")[2]:
            return text, value
    return None


def shown(row: dict) -> str:
    """The line around it, with it and whatever else has the form of a secret left out."""
    for place in row["places"]:
        if got := value_at(row, place):
            text, value = got
            before, after = text[:place["start"]].rpartition("\n")[2], text[place["start"] + len(value):].partition("\n")[0]
            clean = lambda part: patterns.masked(part).replace(value, WORD).replace("****", WORD)      # noqa: E731
            return f"{clean(before)[-AROUND:]}{WORD}{clean(after)[:AROUND]}"
    return "It no longer stands in the log."


def _same_length(raw: bytes) -> bytes:
    word = WORD.encode()
    return word + b"*" * (len(raw) - len(word)) if len(raw) >= len(word) else b"*" * len(raw)


def forms(text: str) -> list[bytes]:
    """How it can stand in a line of JSON, also as text inside a text; the longest first."""
    once = [json.dumps(text, ensure_ascii=a)[1:-1] for a in (True, False)]
    twice = [json.dumps(o, ensure_ascii=a)[1:-1] for o in once for a in (True, False)]
    return sorted({o.encode("utf-8", "surrogatepass") for o in (*once, *twice)}, key=len, reverse=True)


#: Nothing of a word before or behind it. In a log line, a line break is the
#: letters \\n, and a quotation mark can be \\u201c.
BEFORE = rb"(?:(?<![A-Za-z0-9_\x80-\xff])|(?<=\\[nrt])|(?<=\\u20[0-9a-f]{2}))"
AFTER = rb"(?![A-Za-z0-9_\x80-\xff])"
WHOLE = r"(?<!\w){}(?!\w)"


def whole(value: str) -> re.Pattern:
    return re.compile(WHOLE.format(re.escape(value)))


def around(text: str, start: int, length: int) -> tuple[str, str]:
    """The words beside it, which tell this place from every other."""
    return text[max(0, start - NEAR):start], text[start + length:start + length + NEAR]


def spots(line: bytes, value: str, beside: tuple[str, str] | None = None) -> list[tuple[int, int]]:
    """(position, length) of its copies in a piece of a log; with *beside*, only between those words."""
    out: dict[int, int] = {}
    for form in forms(value):
        if beside is None:
            hits = [(m.start(), len(form)) for m in re.finditer(BEFORE + re.escape(form) + AFTER, line)]
        else:
            hits = [(m.start() + len(b), len(form)) for b in dict.fromkeys(forms(beside[0])) for a in dict.fromkeys(forms(beside[1]))
                    for m in re.finditer(re.escape(b + form + a), line)]
        for at, n in hits:
            if not any(at < o + k and o < at + n for o, k in out.items()):
                out[at] = n
    return sorted(out.items())


def write_file(path: Path, places: list[tuple[int, int]]) -> None:
    with open(path, "r+b") as fh:
        for at, n in places:
            fh.seek(at)
            raw = fh.read(n)
            fh.seek(at)
            fh.write(_same_length(raw))
        fh.flush()
        os.fsync(fh.fileno())


def redact(row: dict) -> str:
    """Do it, and return what was done. ``row["done"]["touched"]`` says where."""
    from tools.dashboard.dao import dashboard_db
    from tools.graph import ops as graph_ops
    org = row.get("org") or "personal"
    there = [(place, *got) for place in row["places"] if (got := value_at(row, place))]
    if not there:
        return "It no longer stood in the session logs"
    value = there[0][2]
    word, beside = whole(value), {around(text, place["start"], len(value)) for place, text, _v in there}
    # the places that were found
    files: dict[Path, set[tuple[int, int]]] = {}
    for place, text, _v in there:
        path = Path(place["file"])
        with open(path, "rb") as fh:
            fh.seek(place["line_at"])
            line = fh.readline()
        files.setdefault(path, set()).update((place["line_at"] + at, n) for at, n in spots(line, value, around(text, place["start"], len(value))))
    texts = {text for _p, text, _v in there}
    rows = {}
    for table, row_id, content in graph_ops.session_rows_with(value, org=org):
        new = content
        for before, after in beside:
            if len(before) + len(after) >= NEAR or content in texts:
                new = new.replace(before + value + after, before + WORD + after)
        if new != content:
            rows[(table, row_id)] = (table, row_id, content, new)
    # and, for a value that is nothing else, every other one
    note, held = "", graph_ops.session_rows_with(value, org=org)
    more_rows = {(t, i): (t, i, c, word.sub(WORD, c)) for t, i, c in held if word.search(c)}
    if not patterns.unmistakable(value):
        # Counted in the search alone, where every message stands once. What a
        # command gave back stands only in the log.
        if more := len(more_rows.keys() - rows.keys()):
            many = f"{more}{'+' if len(held) >= graph_ops.SESSION_ROWS_MAX else ''} other message{'' if more == 1 else 's'}"
            note = f" The same text stands in {many}, left as it may be an ordinary word.{CHANGE}"
        elif any(set(spots(path.read_bytes(), value)) - files[path] for path in files):
            note = f" The same text also stands elsewhere in the log, left as it may be an ordinary word.{CHANGE}"
    else:
        more_files = {path: set(spots(path.read_bytes(), value)) for path in files}
        more = sum(len(v - files[p]) for p, v in more_files.items()) + len(more_rows.keys() - rows.keys())
        if more > FAR_MAX:
            note = f" It stands in {more} more places, which were left.{CHANGE}"
        else:
            files, rows = more_files, {**rows, **more_rows}
    waits = {path for path in files if any(dashboard_db.is_session_live(p["session"]) for p, _t, _v in there if Path(p["file"]) == path)}
    touched = [{"file": str(path), "at": at, "length": n} for path in files if path not in waits for at, n in sorted(files[path])]
    graph_ops.replace_session_rows(rows.values(), org=org)
    for path in files.keys() - waits:
        write_file(path, sorted(files[path]))
    row.setdefault("touched", []).extend((touched + [{"table": t, "id": i} for t, i in rows])[:TOUCHED_MAX])
    logs = lambda n: f"{n} session log{'' if n == 1 else 's'}"       # noqa: E731
    if waits:
        gone = len(files) - len(waits)
        raise NotYet((f"Redacted in {logs(gone)} and in the search. " if gone else "Redacted in the search. ")
                     + f"{logs(len(waits))} will be redacted when the session ends.{note or CHANGE}")
    return f"Redacted in {logs(len(files))}.{note or CHANGE}"


def now(row: dict) -> str:
    """What the operator has to know before they answer, as things stand when they open it."""
    from tools.dashboard.dao import dashboard_db
    running = {p["session"] for p in row["places"] if dashboard_db.is_session_live(p["session"])}
    if not running:
        return ""
    return ("The session is still running, so its log is redacted when it ends." if len(running) == 1 else
            f"{len(running)} of the sessions are still running, so their logs are redacted when they end.") + " The search is redacted at once."
