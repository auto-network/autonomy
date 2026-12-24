"""The summary librarian: store, coalescing writer, and the render worker.

A session writes its markdown overview (``graph overview set``). The writer
stores it as a new revision — coalesced, so a chatty session costs at most one
organization write per ``min_interval_s`` — and wakes the librarian. The
librarian, a background task of this dashboard process, renders the revision
through ``tools.summaryview.pipeline``: a keyframe by the stronger model or a
delta by the faster one, and stores every attempt as a dataset row. The
viewer reads the newest successful row and wraps it in the kit document at
read time.

The librarian runs where the session runs (this machine), because that is
where its overview arrives; other machines read through the remote API.
"""
from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from tools.dashboard.plugins.summary.entrypoints.schemas import (
    CONFIG_KEY, CONFIG_SET_ID, GENERATION_SET_ID, OVERVIEW_SET_ID, SCHEMA_REVISION,
    SummaryConfigV1,
)
from tools.summaryview import pipeline
from tools.summaryview.redact import redact
from tools.summaryview.renderers import EchoRenderer, HttpRenderer, LLMRenderer

logger = logging.getLogger(__name__)

MAX_MARKDOWN = 16_000
LOG_LIMIT = 200


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(value: str) -> float:
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return 0.0


_MACHINE_TAG: str | None = None
NO_KEY_YET = "local"


def machine_tag() -> str:
    """A short, stable tag for this machine, so two machines' sessions that
    happen to share a tmux name never share history in a replicated set.

    A new dashboard runs before anybody has signed in, and gets its key only
    then. Until 2026-12-23 it kept "local" up to its next start, and what it
    had written under that belonged to nobody afterwards: an open question
    could not be delivered any more. Only the real one is remembered."""
    global _MACHINE_TAG
    if _MACHINE_TAG is None:
        tag = ""
        try:
            from tools.network import machine_boot
            tag = str(machine_boot.machine_id(org="machine") or "")[:12]
        except Exception:  # noqa: BLE001
            tag = ""
        if not tag:
            return NO_KEY_YET
        _MACHINE_TAG = tag
    return _MACHINE_TAG


def subject(session: str) -> str:
    return f"{session}@{machine_tag()}"


# --------------------------------------------------------------------------
# Store

class Store(Protocol):
    def revisions(self, org: str, session: str) -> list[dict]: ...
    def newest(self, org: str, session: str) -> dict | None: ...
    def write_revision(self, org: str, session: str, row: dict) -> None: ...
    def generations(self, org: str, session: str) -> list[dict]: ...
    def write_generation(self, org: str, session: str, row: dict) -> None: ...
    def config(self, strict: bool = False) -> dict: ...


def config_defaults() -> dict:
    """The schema's declared defaults — one source, never a copy."""
    out: dict[str, Any] = {}
    for name, meta in (SummaryConfigV1._field_metadata or {}).items():
        if "default" in meta:
            out[name] = meta["default"]
        elif meta.get("default_factory"):
            out[name] = meta["default_factory"]()
    return out


class SettingsStore:
    """Organization-homed Settings (see schemas.py for why)."""

    def _rows(self, set_id: str, org: str, session: str) -> list[dict]:
        # Only rows this dashboard's operator signed (runtime.own_rows).
        from tools.dashboard.plugins.summary.runtime import own_rows
        return [dict(p) for _k, p in own_rows(org, set_id, key_prefix=subject(session))]

    def revisions(self, org, session):
        return sorted(self._rows(OVERVIEW_SET_ID, org, session), key=lambda r: int(r.get("rev") or 0))

    def newest(self, org, session):
        """The last of :meth:`revisions`, without reading the others; None when there is none."""
        from tools.dashboard.plugins.summary.runtime import newest_revisions
        return max((dict(p) for _k, p in newest_revisions(org, OVERVIEW_SET_ID, subject(session))), key=lambda r: int(r.get("rev") or 0), default=None)

    def write_revision(self, org, session, row):
        from tools.dashboard.plugins.summary.runtime import write_row
        write_row(OVERVIEW_SET_ID, SCHEMA_REVISION, f"{subject(session)}:{int(row['rev']):06d}", row, org=org)

    def generations(self, org, session):
        return sorted(self._rows(GENERATION_SET_ID, org, session), key=lambda r: int(r.get("gen") or 0))

    def write_generation(self, org, session, row):
        from tools.dashboard.plugins.summary.runtime import write_row
        write_row(GENERATION_SET_ID, SCHEMA_REVISION, f"{subject(session)}:{int(row['gen']):06d}", row, org=org)

    def ready(self, org):
        from tools.dashboard.plugins.summary.runtime import ready
        ready(org)

    def config(self, strict=False):
        """With *strict* an unreadable setting raises: what decides who may
        read the operator's words must not take "unreadable" for "never set"."""
        cfg = config_defaults()
        try:
            from tools.graph import settings_ops
            got = settings_ops.read_set(CONFIG_SET_ID, key_equals=CONFIG_KEY, org="personal", peers=[])
            row = got.to_dict().get(CONFIG_KEY)
            if row is None and any(n for why, n in got.dropped.items() if why != "deprecated_filtered"):
                raise ValueError(f"the row of {CONFIG_SET_ID} can't be used: {got.dropped.to_dict()}")
            if row is not None:
                if not isinstance(row.payload, dict):
                    raise ValueError(f"the row of {CONFIG_SET_ID} holds no fields")
                cfg.update(row.payload)
        except Exception:  # noqa: BLE001 — an unreadable config falls back to defaults
            if strict:
                raise
            logger.debug("summary: config unreadable; defaults", exc_info=True)
        return cfg


class MemoryStore:
    """In-process store for the mock dashboard and tests."""

    def __init__(self, cfg: dict | None = None) -> None:
        self._rev: dict[tuple[str, str], list[dict]] = {}
        self._gen: dict[tuple[str, str], list[dict]] = {}
        self._cfg = {**config_defaults(), **(cfg or {})}
        self._lock = threading.Lock()

    def revisions(self, org, session):
        with self._lock:
            return [dict(r) for r in self._rev.get((org, session), [])]

    def newest(self, org, session):
        return next(reversed(self.revisions(org, session)), None)

    def write_revision(self, org, session, row):
        from tools.dashboard.plugins.summary.entrypoints.schemas import SessionOverviewV1
        from tools.dashboard.plugins.summary.runtime import validate_row
        validate_row(SessionOverviewV1, row)      # as Settings would (see runtime.MemoryAskStore)
        with self._lock:
            rows = [r for r in self._rev.setdefault((org, session), []) if r["rev"] != row["rev"]]
            self._rev[(org, session)] = sorted(rows + [dict(row)], key=lambda r: r["rev"])

    def generations(self, org, session):
        with self._lock:
            return [dict(r) for r in self._gen.get((org, session), [])]

    def write_generation(self, org, session, row):
        from tools.dashboard.plugins.summary.entrypoints.schemas import SummaryGenerationV1
        from tools.dashboard.plugins.summary.runtime import validate_row
        validate_row(SummaryGenerationV1, row)
        with self._lock:
            rows = [r for r in self._gen.setdefault((org, session), []) if r["gen"] != row["gen"]]
            self._gen[(org, session)] = sorted(rows + [dict(row)], key=lambda r: r["gen"])

    def config(self, strict=False):
        return dict(self._cfg)


# --------------------------------------------------------------------------
# Renderers from config

def key_of(org: str, configured: str) -> str:
    """The name of *org*'s own key, of the kind the setting *configured* names:
    ``<organization>:<name>``, and the bare name in the operator's own space.
    Empty when the endpoint takes none."""
    name = configured.rpartition(":")[2]
    return name if not name or org == "personal" else f"{org}:{name}"


def _credential_fn(key: str):
    if not key:
        return lambda: None
    cache: dict[str, Any] = {}

    def fetch() -> str | None:
        hit = cache.get("v")
        if hit and time.monotonic() - hit[1] < 300:
            return hit[0]
        try:
            from agents.session_launcher import _resolve_credential
            value = _resolve_credential(key)
        except Exception:  # noqa: BLE001 — never format the exception (it may name the value)
            logger.warning("summary: credential %r could not be resolved", key)
            value = None
        if value:
            cache["v"] = (value, time.monotonic())
        return value
    return fetch


def build_renderer(model: str, endpoint: str, credential: str):
    if model == "echo" or endpoint == "echo":
        return EchoRenderer()
    key_fn = _credential_fn(credential)
    if endpoint.startswith("contract:"):
        return HttpRenderer(endpoint[len("contract:"):], api_key=key_fn)
    return LLMRenderer(model=model, endpoint=endpoint, api_key=key_fn)


# --------------------------------------------------------------------------
# The service: writer + worker

@dataclass
class _Pending:
    markdown: str
    count: int
    handle: asyncio.TimerHandle | None = None


class _Recorded:
    """A renderer whose every billed call is in the token ledger, before the
    reply is read: one that turns out unusable was billed all the same."""

    def __init__(self, inner, org: str) -> None:
        self._inner, self._org, self.id = inner, org, inner.id

    def render(self, req):
        from agents.use_gate import SUMMARY_PAGE_USE
        from tools.dashboard import token_ledger
        from tools.dashboard.plugins.summary import asks
        started = time.time()
        res = self._inner.render(req)
        if res.usage.input_tokens or res.usage.output_tokens or res.cost_usd:
            token_ledger.record_call(asks.call_record(res, started=started), use=SUMMARY_PAGE_USE, org=self._org,
                                     run_id=f"summary-page-{uuid.uuid4().hex[:12]}")
        return res


#: How often an accepted overview that can't be signed yet is tried again.
RETRY_S = 15


class SummaryService:
    def __init__(self, store: Store, *, renderers=None, admit=None) -> None:
        self.store = store
        #: Asks to start one page; False when session summaries are stopped.
        self._admit = admit or (lambda org, session: True)
        self._renderers = renderers           # (keyframe, delta) override for tests/mock
        self._pending: dict[tuple[str, str], _Pending] = {}
        self._last_write: dict[tuple[str, str], float] = {}
        self._queue: asyncio.Queue | None = None
        self._queued: set[tuple[str, str]] = set()
        self._running: dict[tuple[str, str], float] = {}
        self._dirty: set[tuple[str, str]] = set()
        self._forced: dict[tuple[str, str], str] = {}
        self._lock = threading.Lock()

    # ---- writer -------------------------------------------------------
    def _write_revision(self, org: str, session: str, markdown: str, count: int) -> dict:
        newest = self.store.newest(org, session)
        rev = (int(newest["rev"]) if newest else 0) + 1
        row = {"session": session, "rev": rev, "markdown": markdown, "sha": pipeline.sha(markdown),
               "at": _now_iso(), "coalesced": count}
        self.store.write_revision(org, session, row)
        self._last_write[(org, session)] = time.time()
        return row

    async def submit(self, org: str, session: str, markdown: str) -> dict:
        """Accept an overview write. Returns what happened to it."""
        md = redact(markdown or "").strip()
        if not md:
            return {"status": "rejected", "error": "empty overview"}
        if len(md) > MAX_MARKDOWN:
            return {"status": "rejected", "error": f"overview larger than {MAX_MARKDOWN} bytes"}
        key = (org, session)
        if hasattr(self.store, "ready"):                # refused now, not when the interval is up and nobody listens
            await asyncio.to_thread(self.store.ready, org)
        cfg = self.store.config()
        revs = await asyncio.to_thread(self.store.revisions, org, session)
        latest = revs[-1] if revs else None
        pending = self._pending.get(key)
        if latest and latest.get("sha") == pipeline.sha(md) and pending is None:
            return {"status": "unchanged", "rev": int(latest["rev"])}
        last = self._last_write.get(key) or (_parse_iso(latest["at"]) if latest else 0.0)
        wait = float(cfg.get("min_interval_s") or 0) - (time.time() - last)
        if wait <= 0 and pending is None:
            row = await asyncio.to_thread(self._write_revision, org, session, md, 1)
            self.notify(org, session)
            return {"status": "stored", "rev": row["rev"]}
        # Coalesce: keep only the newest text; flush once the interval is up.
        loop = asyncio.get_running_loop()
        if pending is None:
            pending = self._pending[key] = _Pending(md, 1)
            pending.handle = loop.call_later(max(0.0, wait), lambda: asyncio.ensure_future(self._flush(key)))
        else:
            pending.markdown = md
            pending.count += 1
        return {"status": "coalesced", "flush_in_s": round(max(0.0, wait), 1), "absorbed": pending.count}

    async def _flush(self, key: tuple[str, str]) -> None:
        pending = self._pending.pop(key, None)
        if pending is None:
            return
        org, session = key
        try:
            await asyncio.to_thread(self._write_revision, org, session, pending.markdown, pending.count)
        except PermissionError:                         # it can't be signed right now: kept until it can
            newer = self._pending.setdefault(key, pending)
            if newer is pending:
                pending.handle = asyncio.get_running_loop().call_later(RETRY_S, lambda: asyncio.ensure_future(self._flush(key)))
            return
        except Exception:  # noqa: BLE001
            logger.exception("summary: coalesced overview write failed for %s", session)
            return
        self.notify(org, session)

    # ---- worker -------------------------------------------------------
    def notify(self, org: str, session: str, *, force_mode: str | None = None) -> None:
        key = (org, session)
        if force_mode:
            self._forced[key] = force_mode
        if key in self._running:
            self._dirty.add(key)
            return
        if key in self._queued:
            return
        self._queued.add(key)
        if self._queue is None:
            self._queue = asyncio.Queue()
        self._queue.put_nowait(key)

    def state(self, org: str, session: str) -> str:
        key = (org, session)
        if key in self._running:
            return "rendering"
        if key in self._queued or key in self._pending:
            return "queued"
        return "idle"

    async def worker(self) -> None:
        if self._queue is None:
            self._queue = asyncio.Queue()
        while True:
            key = await self._queue.get()
            cfg = self.store.config()
            await asyncio.sleep(float(cfg.get("debounce_s") or 0))
            self._queued.discard(key)
            self._running[key] = time.time()
            try:
                await asyncio.to_thread(self.render_once, *key)
            except PermissionError:                     # nothing can be signed right now: this page is made once it can
                logger.info("summary: the page of %s waits, its rows can't be signed now", key[1])
                asyncio.get_running_loop().call_later(RETRY_S, self.notify, *key)
            except Exception:  # noqa: BLE001
                logger.exception("summary: render failed for %s", key[1])
            finally:
                self._running.pop(key, None)
            if key in self._dirty:
                self._dirty.discard(key)
                self.notify(*key)

    def _tiers(self, cfg: dict, org: str):
        if self._renderers is not None:
            return self._renderers
        cred = key_of(org, str(cfg.get("credential") or ""))
        return (build_renderer(str(cfg["keyframe_model"]), str(cfg["keyframe_endpoint"]), cred),
                build_renderer(str(cfg["delta_model"]), str(cfg["delta_endpoint"]), cred))

    def render_once(self, org: str, session: str) -> list[dict]:
        """Render the newest revision if it is not yet shown. Returns the
        rows written (empty when nothing was due)."""
        cfg = self.store.config()
        if not cfg.get("enabled", True):
            return []
        getattr(self.store, "ready", lambda org: None)(org)          # no page is paid for that couldn't be stored
        force = self._forced.pop((org, session), None)
        revs = self.store.revisions(org, session)
        if not revs:
            return []
        latest = revs[-1]
        gens = self.store.generations(org, session)
        shown = latest_ok(gens)
        if shown and int(shown.get("overview_rev") or 0) >= int(latest["rev"]) and not force:
            return []
        if not self._admit(org, session):
            logger.info("summary: session summaries are stopped; %s keeps its page", session)
            return []
        prev = None
        if shown:
            prev = pipeline.Previous(
                gen=int(shown["gen"]), html=(shown.get("output") or {}).get("html") or "",
                markdown=(shown.get("inputs") or {}).get("new_markdown") or "",
                overview_rev=int(shown.get("overview_rev") or 0),
                kit_version=str(shown.get("kit_version") or ""),
                primer_version=str(shown.get("primer_version") or ""),
                deltas_since_keyframe=int(shown.get("deltas_since_keyframe") or 0))
        keyframe, delta = (_Recorded(r, org) for r in self._tiers(cfg, org))
        rows = pipeline.generate(
            session=session, new_markdown=latest["markdown"], overview_rev=int(latest["rev"]),
            prev=prev, keyframe=keyframe, delta=delta,
            policy=pipeline.Policy(keyframe_every=int(cfg.get("keyframe_every") or 10)),
            force_mode=force)
        next_gen = (int(gens[-1]["gen"]) if gens else 0) + 1
        for row in rows:
            row["gen"] = next_gen
            if row.get("cost_usd") is None:
                row.pop("cost_usd", None)       # not reported: left out, never written as free
            row["ops"] = row.get("ops") or {}
            self.store.write_generation(org, session, row)
            next_gen += 1
        return rows


def latest_ok(gens: list[dict]) -> dict | None:
    for row in reversed(gens):
        if row.get("outcome") == "ok" and (row.get("output") or {}).get("html"):
            return row
    return None


def generation_meta(row: dict) -> dict:
    """A log line: everything but the inputs and outputs."""
    keep = ("gen", "at", "mode", "reason", "outcome", "error", "renderer", "model", "provider",
            "latency_ms", "usage", "cost_usd", "kit_version", "primer_version", "overview_rev",
            "base_gen", "deltas_since_keyframe", "ops", "feedback", "contract")
    out = {k: row.get(k) for k in keep}
    lint = row.get("lint") or {}
    out["lint"] = {"ok": bool(lint.get("ok")), "count": int(lint.get("count") or 0),
                   "violations": list(lint.get("violations") or [])[:5]}
    out["html_bytes"] = len((row.get("output") or {}).get("html") or "")
    return out


# --------------------------------------------------------------------------
# Process singleton

def _admit_page(org: str, session: str) -> bool:
    from agents import use_gate
    return use_gate.admit(use_gate.SUMMARY_PAGE_USE, org=org, kind="call", trigger=f"session:{session}").allowed


_SERVICE: SummaryService | None = None


def service() -> SummaryService:
    global _SERVICE
    if _SERVICE is None:
        if os.environ.get("DASHBOARD_MOCK"):
            _SERVICE = SummaryService(MemoryStore({"min_interval_s": 0, "debounce_s": 0.2}),
                                      renderers=(EchoRenderer(), EchoRenderer()))
            _seed_mock(_SERVICE)
        else:
            _SERVICE = SummaryService(SettingsStore(), admit=_admit_page)
    return _SERVICE


def _seed_mock(svc: SummaryService) -> None:
    """The mock dashboard shows recorded real generations when a seed file
    exists (tools/summaryview/fixtures/mock_seed.json)."""
    import json
    from pathlib import Path

    from tools.dashboard.plugins.summary.runtime import MOCK_ORGS
    seed = Path(__file__).resolve().parents[3] / "summaryview" / "fixtures" / "mock_seed.json"
    try:
        data = json.loads(seed.read_text())
    except (OSError, ValueError):
        return
    for entry in data.get("sessions", []):
        org, session = entry.get("org") or MOCK_ORGS[0], entry["session"]
        for rev in entry.get("revisions", []):
            svc.store.write_revision(org, session, rev)
        for gen in entry.get("generations", []):
            svc.store.write_generation(org, session, gen)
