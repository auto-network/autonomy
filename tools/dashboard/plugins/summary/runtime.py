"""Wiring for asks and the summary page: Settings store, delivery into
sessions, the librarian reviewer, and the page state (summary-view/4)."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import threading
from typing import Any

from tools.dashboard.plugins.summary import asks, librarian
from tools.dashboard.plugins.summary.entrypoints.schemas import ASK_SET_ID, SCHEMA_REVISION

logger = logging.getLogger(__name__)
MOCK = bool(os.environ.get("DASHBOARD_MOCK"))
PAGE_ORGS = ("autonomy",)          # slice 1: the autonomy organization only
DELIVER_TIMEOUT_S = 20


# --------------------------------------------------------------------------
# Store

def own_rows(org: str, set_id: str, key_prefix: str | None = None,
             key: str | None = None) -> list[tuple[str, dict]]:
    """``[(key, payload)]`` of live base rows of *set_id* in *org* that this
    dashboard's operator signed (its delegate writes them in process).

    Two different protections, against two different writers:

    * A session on THIS dashboard: only ``@written_by("dashboard")`` on the
      sets stops it. A generic Settings write (``graph set add``) is signed
      with this dashboard's own delegate, which resolves to the operator, so
      this filter would NOT drop such a row.
    * Another member's machine: org sync replicates the rows it wrote, signed
      by that member's delegate; this filter drops them (the jobs.py rule),
      so they are never shown or delivered here.

    Fails closed: no ledger, no persona, or a bad signature reads as absent."""
    from tools.dashboard import jobs
    clause, params = "supersedes IS NULL AND excludes IS NULL", ()
    if key is not None:
        clause, params = clause + ' AND "key"=?', (key,)
    elif key_prefix:
        head = key_prefix + ":"
        clause, params = clause + ' AND substr("key", 1, ?) = ?', (len(head), head)
    try:
        genesis, rows = jobs._read_rows(org, set_id, clause, params)
    except Exception:  # noqa: BLE001 — unreadable or unsigned store: nothing is acted on
        logger.warning("summary: %s in %s unreadable as signed rows", set_id, org, exc_info=True)
        return []
    operator = jobs.operator_persona(genesis)
    latest: dict[str, dict] = {}
    for row, persona, _by_persona in rows:
        if operator is not None and persona == operator:
            latest[row["key"]] = jobs._payload(row)        # oldest first: the last one wins
    return sorted(latest.items())


class SettingsAskStore:
    def rows(self, org: str, prefix: str | None = None) -> list[tuple[str, dict]]:
        return own_rows(org, ASK_SET_ID, key_prefix=prefix)

    def get(self, org: str, key: str) -> dict | None:
        found = own_rows(org, ASK_SET_ID, key=key)
        return dict(found[0][1]) if found else None

    def write(self, org: str, key: str, row: dict) -> None:
        from tools.graph import settings_ops
        settings_ops.write_by_key(ASK_SET_ID, SCHEMA_REVISION, key, row, org=org)


def validate_row(schema: type, row: dict) -> None:
    """What a Settings write checks on a payload: declared fields only, then
    the schema's own validation. In-memory stores call it so they fail where
    Settings would."""
    from tools.graph.schemas.registry import enforce_declared_fields
    enforce_declared_fields(schema, dict(row))
    schema.validate(dict(row))


class MemoryAskStore:
    """In-process store for the mock dashboard and tests. It validates every
    row against the schema exactly as Settings would, so a field the code
    writes but the schema does not declare fails here too (2026-12-22: six
    undeclared fields reached the live dashboard because this store did not)."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], dict] = {}
        self._lock = threading.Lock()

    def rows(self, org, prefix=None):
        with self._lock:
            return [(k, dict(v)) for (o, k), v in sorted(self._rows.items())
                    if o == org and (prefix is None or k.startswith(prefix + ":"))]

    def get(self, org, key):
        with self._lock:
            v = self._rows.get((org, key))
            return dict(v) if v else None

    def write(self, org, key, row):
        from tools.dashboard.plugins.summary.entrypoints.schemas import SessionAskV1
        validate_row(SessionAskV1, row)
        with self._lock:
            self._rows[(org, key)] = dict(row)


# --------------------------------------------------------------------------
# Delivery: the same paths the composer uses

_LOOP: asyncio.AbstractEventLoop | None = None


def bind_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _LOOP
    _LOOP = loop


def _run(coro, timeout: float = DELIVER_TIMEOUT_S):
    if _LOOP is None:
        coro.close()
        raise RuntimeError("summary runtime has no event loop")
    return asyncio.run_coroutine_threadsafe(coro, _LOOP).result(timeout)


def machine_label() -> str:
    try:
        from tools.dashboard.vault_open_central import this_machine_label
        return this_machine_label()
    except Exception:  # noqa: BLE001
        return "local"


async def _deliver_async(session_ref: str, message: str, client_id: str) -> bool:
    from tools.dashboard import remote_api
    name, _, machine = session_ref.partition("@")
    target = remote_api.resolve(machine) if machine else None
    if target is None:
        from tools.dashboard import tmux_route
        from tools.dashboard.tmux_send import tmux_send
        try:
            if not tmux_route.deliverable(name):
                return False
        except Exception:  # noqa: BLE001
            return False
        await tmux_send(name, message)
        return True
    if target[0] == "unknown":
        return False
    status, _data, _record = await remote_api.call_json(
        target, "POST", "/api/session/send", {"tmux_session": name, "message": message, "client_id": client_id})
    return status is not None and 200 <= status < 300


def session_ended(name: str) -> bool:
    """True only when this machine knows the session is not running. A
    session this machine cannot see is not assumed to have ended."""
    if MOCK:
        try:
            with open(os.environ.get("SUMMARY_MOCK_LIVE_FILE", "/tmp/summary-mock-live.txt")) as fh:
                return name not in fh.read().split()
        except OSError:
            return True
    try:
        from tools.dashboard import tmux_route
        from tools.dashboard.dao import dashboard_db
        row = dashboard_db.get_session(name)
        if row is None:
            return False
        return not tmux_route.deliverable(name)
    except Exception:  # noqa: BLE001
        return False


def deliver(session_ref: str, message: str, client_id: str) -> bool:
    if MOCK:
        # Mock dashboard only: sessions listed in this file count as running.
        try:
            with open(os.environ.get("SUMMARY_MOCK_LIVE_FILE", "/tmp/summary-mock-live.txt")) as fh:
                return session_ref.partition("@")[0] in fh.read().split()
        except OSError:
            return False
    try:
        return bool(_run(_deliver_async(session_ref, message, client_id)))
    except Exception:  # noqa: BLE001 — unreachable is "not delivered", never a crash
        logger.info("summary: delivery to %s failed", session_ref, exc_info=True)
        return False


def notify(session_ref: str, text: str) -> bool:
    return deliver(session_ref, "[Summary librarian] " + text, "")




def reviewer():
    if MOCK:
        return None
    cfg = librarian.service().store.config()
    try:
        return librarian.build_renderer(str(cfg["delta_model"]), str(cfg["delta_endpoint"]),
                                        str(cfg.get("credential") or ""))
    except Exception:  # noqa: BLE001
        return None


_ASKS: asks.AskService | None = None


def ask_service() -> asks.AskService:
    global _ASKS
    if _ASKS is None:
        store = MemoryAskStore() if MOCK else SettingsAskStore()
        from tools.dashboard.plugins.summary import activity
        _ASKS = asks.AskService(store, notify=notify, deliver=deliver, reviewer=reviewer,
                                on_review=(lambda **kw: None) if MOCK else activity.record_review,
                                reserve=activity.ReviewBudget(asks.REVIEWS_PER_DAY).reserve)
    return _ASKS


_SEEN = None


def seen_book():
    global _SEEN
    if _SEEN is None:
        from tools.dashboard.plugins.summary import seen
        _SEEN = seen.SeenBook(seen.MemorySeenStore() if MOCK else seen.SettingsSeenStore())
    return _SEEN


def on_page(row: dict, now: float) -> bool:
    """Open questions, and answered ones until dismissed or a week old."""
    if row.get("dismissed") or row.get("state") not in ("shown", "answered"):
        return False
    return row["state"] == "shown" or now - asks._ts(row.get("answer", {}).get("at", "")) <= RECEIPT_DAYS * 86400


def mark_seen(key: str, at: str) -> bool:
    """The operator saw *key* as it was at *at*. False for a card that is not
    on the page. Never later than the card's newest change, so a wrong clock
    or a made-up time cannot hide what comes next."""
    import time as _time
    for org in PAGE_ORGS:
        row = ask_service().store.get(org, key)
        if row and on_page(row, _time.time()):
            newest = asks.updated_at(row)
            if asks._ts(at):
                seen_book().mark(key, min(at, newest))
            return True
    return False


LIVE_CARDS_S = 8
_LIVE_CARDS: tuple[float, dict[str, str]] = (float("-inf"), {})


def live_cards_recent() -> dict[str, str]:
    """live_cards(), read at most every few seconds: the page asks every two
    while something runs, and each read verifies every row's signature."""
    global _LIVE_CARDS
    import time as _time
    if _time.monotonic() - _LIVE_CARDS[0] >= LIVE_CARDS_S:
        _LIVE_CARDS = (_time.monotonic(), live_cards())
    return _LIVE_CARDS[1]


def live_cards(now: float | None = None) -> dict[str, str]:
    """``{session_ref: card}``: the card a session's running work lights. It
    is the one the session last reported on, and only while that card says it
    is working: a run says nothing about an answer the session has not begun."""
    import time as _time
    now = _time.time() if now is None else now
    best: dict[str, tuple[str, str]] = {}
    for org in PAGE_ORGS:
        for key, row in ask_service().store.rows(org):
            if on_page(row, now) and asks.card_state(row) == "working":
                mark = (row["answer"].get("reported_at") or "", key)
                best[row["session_ref"]] = max(best.get(row["session_ref"], ("", "")), mark)
    return {ref: key for ref, (_at, key) in best.items()}


def flush_seen() -> int:
    """Write held marks (the asks loop calls this every few seconds)."""
    import time as _time

    def gone():
        now = _time.time()
        return {k for org in PAGE_ORGS for k, r in ask_service().store.rows(org) if not on_page(r, now)}
    return seen_book().flush(gone)


# --------------------------------------------------------------------------
# Page state: summary-view/4

def _overview_topic(org: str, session: str) -> dict:
    """now + progress from the session's newest overview (schema v0 rules)."""
    try:
        revs = librarian.service().store.revisions(org, session)
    except Exception:  # noqa: BLE001
        revs = []
    if not revs:
        return {}
    from tools.summaryview import rules
    doc = rules.parse(revs[-1]["markdown"])
    items = []
    for sec in doc["sections"]:
        kind, _ = rules._kind(sec["heading"])
        if kind not in ("now", "next", "done"):
            continue
        for it in sec["items"][:8]:
            st, text = rules._state(it, {"now": "active", "next": "next", "done": "done"}[kind])
            items.append({"text": rules._strip(text)[:90], "state": {"paused": "next", "blocked": "next",
                                                                        "info": "next"}.get(st, st)})
    out = {"now": rules._strip(doc["headline"])[:160]} if doc["headline"] else {}
    if doc["front"].get("title") or doc["headline"]:
        out["_title"] = rules._strip(doc["front"].get("title") or doc["headline"])
    if items:
        order = {"done": 0, "active": 1, "next": 2}
        out["progress"] = {"title": doc["front"].get("title", "Plan")[:60] or "Plan",
                           "items": sorted(items, key=lambda i: order.get(i["state"], 3))[:12]}
    return out


SESSION_ID = re.compile(r"^(?:auto|host|chat|chatwith)-[\w-]+(?:@[\w.-]+)?$")


def _names(row: dict, overview: dict) -> tuple[str, str]:
    """(short label, title) for a section. Never a session id: the overview's
    title, else the session's working label, else "Untitled work"."""
    if (row.get("section") or "").strip():
        sec = row["section"].strip()
        return sec[:24], sec[:80]
    for cand in (overview.get("_title"), row.get("session_label")):
        c = (cand or "").strip()
        if c and not SESSION_ID.match(c):
            short = re.split(r"\s*[:—–]\s|\s-\s", c)[0].strip() or c
            if len(short) > 24:
                short = short[:25].rsplit(" ", 1)[0] if " " in short[:25] else short[:24]
            return short, c[:80]
    return "Untitled work", "Untitled work"


RECEIPT_DAYS = 7


def _org_face(org: str) -> dict:
    """The organization's name, color and icon, from its identity settings."""
    from tools.dashboard.org_identity import resolve_org_identity
    try:
        ident = resolve_org_identity(org)
    except Exception:  # noqa: BLE001 — unreadable settings: the page draws an initial on its own color
        logger.warning("summary: identity of %s unreadable", org, exc_info=True)
        return {"name": org.capitalize()}
    out = {"name": ident["name"] if ident["name"] != org else org.capitalize(), "color": ident["color"]}
    if ident.get("favicon"):
        out["icon"] = ident["favicon"]
    return out


def build_state(selected: dict | None = None) -> dict:
    """summary-view/5: per organization, one topic per session with open
    questions or recent receipts. Answered asks come back as receipts (their
    work, with the plain truth about delivery and silence) until dismissed."""
    import time as _time
    svc = ask_service()
    now = _time.time()
    seen = seen_book().all()
    orgs = []
    for org in PAGE_ORGS:
        topics: dict[str, dict] = {}
        for key, row in svc.store.rows(org):
            if not on_page(row, now):
                continue
            sid = row["session_ref"]
            t = topics.get(sid)
            if t is None:
                ov = _overview_topic(org, row["session"])
                label, title = _names(row, ov)
                ov.pop("_title", None)
                t = topics[sid] = {"id": asks.slug(sid, 48), "label": label, "title": title,
                                   "source": {"kind": "session", "ref": sid},
                                   "now": "", "asks": [], "_t": row.get("created_at", "")}
                t.update(ov)
            card = asks.page_ask(row, key)
            if seen is not None:                # null: never seen; left out: unknown, so nothing glows
                card["seen_at"] = seen.get(key)
            t["asks"].append(card)
        out = []
        for t in sorted(topics.values(), key=lambda x: (-sum(1 for a in x["asks"] if "answer" not in a), x["_t"])):
            t.pop("_t")
            t["asks"].sort(key=lambda a: ("answer" in a, (a.get("answer") or {}).get("at") or ""))
            if not t["now"]:
                n = sum(1 for a in t["asks"] if "answer" not in a)
                told = any(((a.get("answer") or {}).get("work") or {}).get("update") for a in t["asks"])
                t["now"] = (f"{n} question{'s' if n != 1 else ''} from this session." if n
                            else "" if told else "Working on your answers.")
            out.append(t)
        stamps = [r.get("updated_at", "") for _, r in svc.store.rows(org)]
        orgs.append({"id": org, **_org_face(org), "updated_at": max(stamps) if stamps else asks.now_iso(),
                     "topics": out or [{
            "id": "quiet", "label": "All", "title": "Nothing waiting",
            "source": {"kind": "session", "ref": ""}, "now": "No session is waiting on you.", "asks": []}]})
    sel = selected or {}
    org0 = next((o for o in orgs if o["id"] == sel.get("org")), orgs[0])
    topic0 = next((t for t in org0["topics"] if t["id"] == sel.get("topic")), org0["topics"][0])
    return {"version": "summary-view/6", "generated_at": asks.now_iso(), "orgs": orgs,
            "selected": {"org": org0["id"], "topic": topic0["id"]}}
