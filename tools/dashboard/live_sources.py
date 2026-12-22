"""Live status from data that already exists.

The operator, 2026-12-22 (OD-94): a ring's percentage must come from "a
deterministic function that's able to call an API to track the status of that
value and convert it into a percentage", run in a set number of milliseconds;
"if it's like checking the status of a test run that's already saved, we don't
need to save it somewhere else".

A SOURCE is such a function, registered here by the platform or by a plugin
(``live_sources:`` in plugin.yaml). A session names a source and a ref; it
never supplies code or an address. Rules the reader keeps, not the source:

* fresh or nothing: a reading says when its data last changed, and one older
  than the source allows is no reading, so work that died at 60% never shows
  60% for ever;
* on time or nothing: over its budget, the source rests for a minute. Python
  cannot stop a running function, so one that is still running is not started
  again: a slow source holds up only itself;
* an error rests only the ref that caused it: one session's wrong field name
  must never put out another's ring;
* one reading per ref for a moment, however many pages ask.

Contract: the front page's live-status note, approved 2026-12-22.
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable

logger = logging.getLogger(__name__)
KINDS = ("tests", "publish", "research", "build", "work")      # what the page has a color for
REST_S = 60
WORDS_MAX = 24
MAX_BUDGET_MS = 250


@dataclass(frozen=True)
class LiveContext:
    """Whose work it is; filled in by the dashboard from what it stored."""

    org: str
    session: str
    now: float


@dataclass(frozen=True)
class Reading:
    """How far something is. ``total`` 0 means "running, no idea how far"."""

    at: float                       # epoch seconds: when the data last changed
    done: float = 0
    total: float = 0
    part: float | None = None       # 0..1, instead of done and total
    words: str = ""


@dataclass(frozen=True)
class Source:
    name: str
    read: Callable[[dict, LiveContext], "Reading | None"]
    kind: str
    words: str
    fresh_s: float
    budget_ms: int
    cache_s: float
    parse: Callable[[str], dict]
    usage: str


_SOURCES: dict[str, Source] = {}


class BadRef(ValueError):
    """Not a ref of this source; the message is for the session."""


def _no_ref(text: str) -> dict:
    if text:
        raise BadRef("takes no ref")
    return {}


def live_source(name: str, *, kind: str, words: str, fresh_s: float, budget_ms: int = 50, cache_s: float = 2,
                parse: Callable[[str], dict] = _no_ref, usage: str = ""):
    """Register the decorated ``(ref, ctx) -> Reading | None``. *parse* turns
    what a session wrote after ``name=`` into the ref, or raises BadRef."""
    if kind not in KINDS:
        raise ValueError(f"live source {name}: kind is one of {', '.join(KINDS)}")
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,31}", name) or fresh_s <= 0 or not 0 < budget_ms <= MAX_BUDGET_MS:
        raise ValueError(f"live source {name}: needs a plain name, fresh_s, and a budget of at most {MAX_BUDGET_MS} ms")

    def register(fn):
        _SOURCES[name] = Source(name, fn, kind, words[:WORDS_MAX], fresh_s, budget_ms, cache_s, parse, usage or name)
        return fn
    return register


def usages() -> list[str]:
    return [s.usage for _n, s in sorted(_SOURCES.items())]


def parse_spec(spec: str) -> dict:
    """``{source, ref}`` of ``name`` or ``name=ref``; raises BadRef."""
    name, _, rest = (spec or "").strip().partition("=")
    if name == "none" and not rest:
        return {"source": "none", "ref": {}}
    src = _SOURCES.get(name)
    if src is None:
        raise BadRef(f"There is no live source {name!r}. Use one of: {'; '.join(usages())}; none.")
    try:
        return {"source": name, "ref": src.parse(rest.strip())}
    except BadRef as exc:
        raise BadRef(f"{name} {exc}. Write it as: {src.usage}") from None


class Reader:
    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="live-source")
        self._lock = threading.Lock()
        #: ref -> (good until, the ring or None, what went wrong)
        self._cache: dict[tuple, tuple[float, dict | None, str]] = {}
        self._resting: dict[str, float] = {}
        self._turns: dict[str, threading.Lock] = {}

    def read(self, live_from: dict, org: str, session: str) -> dict | None:
        """``{kind, done, total, label}`` for the page, or None for no ring."""
        src = _SOURCES.get(str((live_from or {}).get("source") or ""))
        if src is None:
            return None
        ref = live_from.get("ref") if isinstance(live_from.get("ref"), dict) else {}
        memo, now = (src.name, json.dumps(ref, sort_keys=True), org, session), self.clock()
        hit = self._hit(memo, now)
        if hit:
            return hit[1]
        with self._lock:
            if now < self._resting.get(src.name, 0):
                return None
            turn = self._turns.setdefault(src.name, threading.Lock())
        # One call of a source at a time. Another page asking now waits its
        # turn and takes the answer; behind a call that is stuck it gives up.
        if not turn.acquire(timeout=src.budget_ms / 1000):
            return None
        hit = self._hit(memo, now)
        if hit:
            turn.release()
            return hit[1]

        def call():
            try:
                try:
                    got, error, keep = self._page(src, src.read(ref, LiveContext(org, session, now)), now), "", src.cache_s
                except Exception as exc:  # noqa: BLE001 — this ref's fault: no ring for it, and no harm to others
                    got, error, keep = None, f"{exc}" or type(exc).__name__, REST_S
                    logger.warning("live source %s could not read %s: %s", src.name, memo[1][:200], error)
                with self._lock:                        # before the turn passes, so the next in line finds it
                    for k in [k for k, (until, *_v) in self._cache.items() if now >= until]:
                        del self._cache[k]
                    self._cache[memo] = (now + keep, got, error)
                return got
            finally:
                turn.release()                          # when it really ends, however late
        try:
            return self._pool.submit(call).result(timeout=src.budget_ms / 1000)
        except FutureTimeout:
            with self._lock:
                self._resting[src.name] = now + REST_S
            logger.warning("live source %s took over %d ms; resting for %d s", src.name, src.budget_ms, REST_S)
            return None

    def problem(self, live_from: dict, org: str, session: str) -> str:
        """Why the last read of this ref failed; empty when it did not."""
        ref = live_from.get("ref") or {}
        with self._lock:
            hit = self._cache.get((live_from.get("source"), json.dumps(ref, sort_keys=True), org, session))
        return hit[2] if hit else ""

    def _hit(self, memo: tuple, now: float) -> tuple | None:
        with self._lock:
            hit = self._cache.get(memo)
        return hit if hit and now < hit[0] else None

    @staticmethod
    def _page(src: Source, r: Any, now: float) -> dict | None:
        if r is None:
            return None
        if not isinstance(r, Reading):
            raise TypeError("a source returns a Reading or None")
        numbers = [r.at, r.done, r.total] + ([r.part] if r.part is not None else [])
        if any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x < 0 for x in numbers):
            raise ValueError("a reading's numbers are finite and not negative")
        if now - r.at > src.fresh_s:
            return None
        done, total = (r.done, r.total) if r.part is None else (round(min(1, r.part) * 100), 100)
        if total and done >= total:
            return None                                 # finished: the session says what came of it
        whole = lambda x: int(x) if float(x).is_integer() else round(x, 2)  # noqa: E731
        return {"kind": src.kind, "done": whole(done), "total": whole(total),
                "label": " ".join((r.words or src.words).split())[:WORDS_MAX]}


reader = Reader()


def epoch(iso: str) -> float:
    return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(timezone.utc).timestamp()


# --------------------------------------------------------------------------
# The platform's own

def _run_ref(text: str) -> dict:
    if text and not re.fullmatch(r"[A-Za-z0-9][\w.:-]{0,199}", text):
        raise BadRef("takes a run id")
    return {"run": text} if text else {}


@live_source("tests", kind="tests", words="Running tests", fresh_s=15, budget_ms=20, cache_s=1, parse=_run_ref,
             usage="tests, or tests=RUN-ID")
def tests(ref: dict, ctx: LiveContext) -> Reading | None:
    """agent-test's own reports, as live_runs keeps them: the session's newest
    run, or the one named."""
    from tools.dashboard import live_runs
    r = live_runs.of(ctx.session, ref.get("run"))
    return Reading(at=ctx.now - r["age"], done=r["done"], total=r["total"]) if r else None


_FIELD = r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*"


def _setting_ref(text: str) -> dict:
    m = re.fullmatch(rf"([a-z][\w.-]*)(?:#\d+)?/(.+):({_FIELD})/({_FIELD}|\d+(?:\.\d+)?)", text)
    if not m:
        raise BadRef("takes a setting, its key, and the names of two of its fields")
    set_id = m.group(1)
    from tools.graph.schemas import registry
    home = registry.declared_home(set_id)
    if home is None:
        raise BadRef(f"does not know the set {set_id}")
    if home != "organization" or registry.declared_vault_tier(set_id) is not None:
        raise BadRef("reads only an organization's own sets, never personal, machine or vault ones")
    return {"set": set_id, "key": m.group(2), "done": m.group(3), "total": m.group(4)}


@live_source("setting", kind="work", words="Working", fresh_s=600, parse=_setting_ref,
             usage="setting=SET-ID/KEY:DONE-FIELD/TOTAL-FIELD (or a number for the total)")
def setting(ref: dict, ctx: LiveContext) -> Reading | None:
    """One row of the session's own organization that already says how far
    something is. ``at`` is when that row was last written."""
    from tools.graph import settings_ops
    checked = _setting_ref(f"{ref['set']}/{ref['key']}:{ref['done']}/{ref['total']}")    # the stored ref is checked again
    row = settings_ops.read_set_key(checked["set"], checked["key"], org=ctx.org, peers=[])
    if not row:
        return None

    def number(name: str):
        value: Any = row["payload"]
        for part in name.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} is not a number in {checked['set']}")
        return value
    total = float(checked["total"]) if checked["total"][0].isdigit() else number(checked["total"])
    return Reading(at=epoch(row["updated_at"]), done=number(checked["done"]), total=total)
