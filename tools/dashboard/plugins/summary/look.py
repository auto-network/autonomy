"""How the front page looks, as the operator likes it.

The page changes it, and so may a session of the operator's ("make it warmer,
and a bit darker"), in any of their organizations: it is harmless and one tap
takes it back. Both write the same row under the same ranges.
"""
from __future__ import annotations

import math
import threading
from typing import Any

from tools.dashboard.plugins.summary import asks
from tools.dashboard.plugins.summary.entrypoints.schemas import DIALS, LOOK_KEY, LOOK_SET_ID, SCHEMA_REVISION, VOICES

KEPT = 10


class BadLook(ValueError):
    """Not a look; the message is for whoever asked."""


def parse(raw: Any) -> dict:
    """{voice?, dials{}} of what was asked for; raises BadLook in plain words.
    ``null`` puts one back to the page's own."""
    raw = raw if isinstance(raw, dict) else {}
    unknown = sorted(set(raw) - {"voice", *DIALS})
    if unknown:
        raise BadLook(f"There is no {', '.join(unknown)}. You can set voice, {', '.join(DIALS)}.")
    out: dict = {"dials": {}}
    if "voice" in raw:
        if raw["voice"] not in (None, "", *VOICES):
            raise BadLook(f"voice is one of {', '.join(VOICES)}.")
        out["voice"] = raw["voice"] or ""
    for name in DIALS:
        if name in raw:
            v = raw[name]
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v)
                                  or not 0 <= v <= 1):
                raise BadLook(f"{name} is a number from 0 to 1.")
            out["dials"][name] = None if v is None else round(float(v), 3)
    if "voice" not in out and not out["dials"]:
        raise BadLook(f"Say what to change: voice, {', '.join(DIALS)}.")
    return out


class SettingsLook:
    def read(self) -> dict:
        from tools.graph import settings_ops
        row = settings_ops.read_set_key(LOOK_SET_ID, LOOK_KEY, org="personal", peers=[])
        return dict((row or {}).get("payload") or {})

    def write(self, row: dict) -> None:
        from tools.graph import settings_ops
        settings_ops.write_by_key(LOOK_SET_ID, SCHEMA_REVISION, LOOK_KEY, row, org="personal")


class MemoryLook:
    def __init__(self) -> None:
        self.row: dict = {}

    def read(self):
        return dict(self.row)

    def write(self, row):
        from tools.dashboard.plugins.summary.entrypoints.schemas import SummaryLookV1
        from tools.dashboard.plugins.summary.runtime import validate_row
        validate_row(SummaryLookV1, row)
        self.row = dict(row)


class Look:
    def __init__(self, store) -> None:
        self.store = store
        self._lock = threading.Lock()

    def change(self, raw: Any, by: str = "") -> dict:
        """Change only what is named. A slider moved again by the same hand
        replaces that change, so undo goes back to before it was touched."""
        new = parse(raw)
        with self._lock:
            row = self.store.read()
            was = {"voice": row.get("voice") or "", "dials": dict(row.get("dials") or {})}
            now = {"voice": new.get("voice", was["voice"]),
                   "dials": {k: v for k, v in {**was["dials"], **new["dials"]}.items() if v is not None}}
            if now != was:
                before = list(row.get("before") or [])
                same_touch = row.get("at") and by == (row.get("by") or "") \
                    and asks._ts(asks.now_iso()) - asks._ts(row["at"]) < 5
                if not same_touch:
                    before.append({**was, "by": row.get("by") or "", "at": row.get("at") or ""})
                self.store.write({**now, "by": by, "at": asks.now_iso(), "before": before[-KEPT:]})
            return self.for_page()

    def undo(self) -> dict:
        with self._lock:
            row = self.store.read()
            before = list(row.get("before") or [])
            if before:
                self.store.write({**before.pop(), "before": before})
            return self.for_page()

    def for_page(self) -> dict:
        """state.look: {voice?, light?, warmth?, weight?, by, at, undo}. A dial
        nobody set is left out, so the page keeps its own."""
        row = self.store.read()
        out = {**(row.get("dials") or {}), "by": row.get("by") or "", "at": row.get("at") or None,
               "undo": bool(row.get("before"))}
        if row.get("voice"):
            out["voice"] = row["voice"]
        return out
