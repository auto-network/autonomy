"""Taking a secret out of the session logs, and out of the search over them.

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


def forms(value: str) -> list[bytes]:
    """How it can stand in a line of JSON, also as text inside a text; the longest first."""
    once = [json.dumps(value, ensure_ascii=a)[1:-1] for a in (True, False)]
    twice = [json.dumps(o, ensure_ascii=a)[1:-1] for o in once for a in (True, False)]
    return sorted({o.encode() for o in (value, *once, *twice) if "\n" not in o}, key=len, reverse=True)


def redact_file(path: Path, value: str) -> int:
    """Replace every copy in the file, each in its place. Returns how many."""
    data = path.read_bytes()
    spots: dict[int, int] = {}
    for form in forms(value):
        for m in re.finditer(re.escape(form), data):
            if not any(at < m.end() and m.start() < at + n for at, n in spots.items()):
                spots[m.start()] = len(form)
    if spots:
        with open(path, "r+b") as fh:
            for at, n in spots.items():
                fh.seek(at)
                fh.write(_same_length(data[at:at + n]))
            fh.flush()
            os.fsync(fh.fileno())
    return len(spots)


def redact(row: dict) -> str:
    from tools.dashboard.dao import dashboard_db
    done, waits = set(), set()
    value = next((got[1] for place in row["places"] if (got := value_at(row, place))), None)
    for place in row["places"]:
        path = Path(place["file"])
        if path in done | waits:
            continue
        if dashboard_db.is_session_live(place["session"]):
            waits.add(path)
        elif value is not None and path.is_file():
            redact_file(path, value)
            done.add(path)
    if value is not None:
        from tools.graph import ops as graph_ops
        graph_ops.redact_sessions(value, WORD, org=row.get("org") or "personal")        # at once, also of a running session
    logs = lambda n: f"{n} session log{'' if n == 1 else 's'}"       # noqa: E731
    if waits:
        raise NotYet((f"Redacted in {logs(len(done))} and in the search. " if done else "Redacted in the search. ")
                     + f"{logs(len(waits))} will be redacted when the session ends.")
    return f"Redacted in {logs(len(done))}" if value is not None else "It no longer stood in the session logs"
