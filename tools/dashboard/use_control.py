"""The dashboard's side of the start limit (agents/use_gate.py, auto-mxvol):
it publishes a stop to the operator's other machines, tells the operator once
with a card on the front page, and serves the routes that stop a use, let it
run again and change its limit.

What is written where an organization's sessions can read it never says what
another organization runs. A card goes to the organization whose work stopped,
when the page shows that organization; for any other, the stored card and its
answer carry only a random ref, and the operator's own page fills in the name
when it is drawn. The Activity entry is always nameless, because a machine's
run history is not divided by organization.

``use_gate`` refuses starts by itself, in the process that starts the work.
Nothing here is needed for a stop to hold.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from agents import use_gate
from tools.dashboard import api_auth
from tools.graph.schemas import use_control as schemas

logger = logging.getLogger(__name__)

CARD_ACTION = "use-stop"
RETRY_S = 60.0
_retry_at = 0.0


# ---------------------------------------------------------------------------
# Publishing

def _publish(row: dict) -> None:
    from tools.graph import settings_ops
    settings_ops.upsert_by_key(
        schemas.USE_STOP_SET_ID, schemas.USE_STOP_REVISION,
        use_gate.setting_key(row["org"], row["use"]),
        {"stopped": bool(row["stopped"]), "at": float(row["at"]), "by": row["by"], "reason": row["reason"],
         "counted_from": float(row["counted_from"]), "kind": row["kind"], "label": row["label"],
         "refs": row["refs"]},
        org="personal")
    use_gate.mark(row, "published")


def _record_stopped_run(row: dict) -> None:
    """One Activity entry for the stop, not one per refused start."""
    from agents import dispatch_db
    from tools.dashboard.plugins.summary import activity
    from tools.data_paths import resolve_store
    reason = "A kind of agent work started too often and stopped itself. The home screen says which."
    run_id = f"use-stopped-{time.strftime('%Y%m%d-%H%M%S', time.gmtime(row['at']))}-{uuid.uuid4().hex[:6]}"
    out_dir = resolve_store("agent_runs") / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "results.json").write_text(json.dumps({
        "run_id": run_id, "started_at": row["at"], "duration_ms": 0, "use": None, "org": None,
        "machine": activity._machine(), "for_session": None,
        "trigger": {"kind": "limit", "ref": use_gate.card_ref(row)},
        "outcome": "stopped", "reason": reason, "calls": [], "status": "done", "kind": "use_stopped",
        "notes": reason}, indent=1))
    dispatch_db.insert_run(
        run_id=run_id, bead_id="", started_at=row["at"], completed_at=row["at"], status="DONE",
        reason=reason, decision=None, commit_hash="", branch="", branch_base="", image="",
        container_name="", exit_code=0, output_dir=str(out_dir), librarian_type="use_stopped", kind="librarian")


def _words(row: dict, *, elsewhere: str = "") -> dict:
    """The question and its reason, naming the work."""
    label = use_gate.label_for(row["use"], row["label"])
    where = f" in {elsewhere}" if elsewhere else ""
    return {"ask": f"\u201c{label}\u201d{where} stopped itself. Keep it stopped?",
            "why": f"{row['reason']} Nothing new starts. Work already running finishes."}


def _runs_link(row: dict) -> dict:
    """Where its runs are: the Tokens page, open at this work on the day it
    stopped. Nothing while that page is switched off."""
    from urllib.parse import quote
    try:
        from tools.dashboard import server
        if not server._plugin_enabled_map().get("tokens"):
            return {}
    except Exception:  # noqa: BLE001 -- the card stands without it
        logger.warning("use control: whether the Tokens page is on can't be told", exc_info=True)
        return {}
    label = LINK_LABELS.get(row["use"], "See what it ran")
    return {"link": {"label": label, "href": f"/tokens?work={quote(row['use'], safe='')}&at={int(row['at'])}"}}


LINK_LABELS = {"document.review": "See the documents read"}

NAMELESS = {"ask": "Agent work in another organization stopped itself. Keep it stopped?",
            "why": "It started more often than its limit. Nothing new starts. Work already running finishes."}


def card(row: dict, *, named: bool) -> dict:
    """The card for one stop, as it is stored."""
    return {
        "id": f"stopped-{use_gate.card_ref(row)}-{int(row['at'] * 1000)}",
        "section": "Agent spend",
        **({**_words(row), **_runs_link(row)} if named else NAMELESS),
        "default": "keep",
        "options": [
            {"id": "keep", "label": "Keep it stopped",
             "then": {"title": "It stays stopped", "quiet": True,
                      "note": "Nothing new starts until you let it run again."}},
            {"id": "run", "label": "Let it run again",
             "then": {"title": "Running again",
                      "note": "The same limit applies, so it stops itself again if it speeds up."}},
        ],
    }


def _file_card(row: dict) -> None:
    from tools.dashboard.plugins.summary import librarian, runtime
    named = row["org"] in runtime.shown_orgs()
    place = row["org"] if named else runtime.own_place()
    if not place:
        raise RuntimeError("the page shows no organization right now, so a stop can't be put on it")
    runtime.ask_service().file_own(
        place, librarian.machine_tag(), runtime.machine_label(),
        card(row, named=named), {"kind": CARD_ACTION, "ref": use_gate.card_ref(row), "named": named})


def name_for_operator(action: dict) -> dict:
    """The words a nameless card shows on the operator's own page. Read when
    the page is drawn and never stored; empty when this machine cannot tell."""
    if action.get("kind") != CARD_ACTION or action.get("named"):
        return {}
    try:
        row = use_gate.by_ref(str(action.get("ref") or ""))
        if row is None:
            return {}
        words = {**_words(row, elsewhere=row["org"].capitalize()), **_runs_link(row)}
        # A later stop or resume of the same use has its own reason.
        return words if row.get("stopped") and row.get("by") == "limit" else {
            "ask": words["ask"], "why": NAMELESS["why"]}
    except Exception:  # noqa: BLE001
        logger.warning("use control: a card's work could not be named", exc_info=True)
        return {}


def publish_pending(now: float | None = None) -> int:
    """Publish what this machine stopped or resumed, from either process.
    Runs in the agent queue's own loop. A failure is tried again after a
    minute; the stop itself already holds."""
    global _retry_at
    now = time.monotonic() if now is None else now
    if now < _retry_at:
        return 0
    done = 0
    for row in use_gate.pending():
        try:
            if not row["carded"] and row["stopped"] and row["by"] == "limit":
                _file_card(row)
                use_gate.mark(row, "carded")
                _record_stopped_run(row)
            if not row["published"]:
                _publish(row)
            done += 1
        except Exception:  # noqa: BLE001
            _retry_at = now + RETRY_S
            logger.exception("use %s in %s: its stop could not be published; trying again in a minute",
                             row["use"], row["org"])
    return done


# ---------------------------------------------------------------------------
# The operator's choice

def _withdraw_cards(state: dict) -> None:
    """The question is settled elsewhere, so its open cards go."""
    from tools.dashboard.plugins.summary import runtime
    svc = runtime.ask_service()
    for org in runtime.orgs_now().members:
        for key, row in svc.store.rows(org):
            action = (row.get("submitted") or {}).get("action") or {}
            if row.get("state") == "shown" and action.get("kind") == CARD_ACTION \
                    and action.get("ref") in state["refs"].split():
                svc.withdraw(org, key)


def _wake_queue() -> None:
    """Waiting runs start now rather than at the queue's next look."""
    from tools.dashboard import server
    from tools.dashboard.plugins.summary import runtime
    if runtime._LOOP is not None:
        runtime._LOOP.call_soon_threadsafe(server._agentic_queue_event.set)


def resume(org: str, use: str, *, by: str) -> dict:
    row = use_gate.resume(use, org=org, by=by)
    _publish(row)
    _wake_queue()
    return row


def on_card_answer(action: dict, option: str | None) -> None:
    """*option* is None when the operator takes the answer back, which stops
    the use again."""
    if action.get("kind") != CARD_ACTION:
        raise ValueError(f"unknown card action {action.get('kind')!r}")
    row = use_gate.by_ref(action["ref"])
    if row is None:
        raise LookupError("this machine has not heard of that stop yet")
    if option == "run":
        resume(row["org"], row["use"], by="operator")
    elif not use_gate.is_stopped(row["use"], org=row["org"]):
        _publish(use_gate.stop(row["use"], org=row["org"], by="operator", reason="You stopped it."))


# ---------------------------------------------------------------------------
# Routes

def _operator_only(request: Request) -> JSONResponse | None:
    if api_auth.principal_from_request(request).global_authority:
        return None
    return JSONResponse({"error": "only the operator may do this"}, status_code=403)


async def _target(request: Request) -> tuple[str, str] | JSONResponse:
    """(organization, use). A session reaches only its own organization's
    uses; another's reads the same as one that does not exist. The operator may add
    ``?org=``, which is needed only when several organizations have the use."""
    use = request.path_params["use"]
    known = await asyncio.to_thread(use_gate.organizations, use) if use_gate.USE_RE.fullmatch(use) else []
    principal = api_auth.principal_from_request(request)
    wanted = request.query_params.get("org")
    if not principal.global_authority:
        known = [org for org in known if org == principal.org]
    if wanted:
        known = [org for org in known if org == wanted]
    if not known:
        return JSONResponse({"error": "no such use on this machine"}, status_code=404)
    if len(known) > 1:
        return JSONResponse({"error": "several organizations have this use; add ?org=", "orgs": known},
                            status_code=409)
    return known[0], use


async def get_uses(request: Request) -> JSONResponse:
    """GET /api/use -- every use on this machine: counts, limits, stops. The
    uses of all organizations, so for the operator only."""
    refused = _operator_only(request)
    if refused is not None:
        return refused
    return JSONResponse({"uses": await asyncio.to_thread(use_gate.overview)})


async def post_stop(request: Request) -> JSONResponse:
    """POST /api/use/{use}/stop -- the operator, or a session for its own
    organization's work: stopping only ever reduces what runs."""
    refused = api_auth.require_authenticated_api_caller(request)
    if refused is not None:
        return refused
    target = await _target(request)
    if isinstance(target, JSONResponse):
        return target
    org, use = target
    principal = api_auth.principal_from_request(request)
    by = "operator" if principal.global_authority else str(principal.subject or "a session")

    def run() -> None:
        reason = "You stopped it." if by == "operator" else f"The session {by} stopped it."
        _publish(use_gate.stop(use, org=org, by=by, reason=reason))
    if not await asyncio.to_thread(use_gate.is_stopped, use, org=org):
        await asyncio.to_thread(run)
    return JSONResponse({"org": org, "use": use, "stopped": True})


async def post_resume(request: Request) -> JSONResponse:
    """POST /api/use/{use}/resume -- the operator only."""
    refused = _operator_only(request)
    if refused is not None:
        return refused
    target = await _target(request)
    if isinstance(target, JSONResponse):
        return target
    org, use = target

    def run() -> None:
        _withdraw_cards(resume(org, use, by="operator"))
    await asyncio.to_thread(run)
    return JSONResponse({"org": org, "use": use, "stopped": False})


async def put_limit(request: Request) -> JSONResponse:
    """PUT /api/use/{use}/limit {per_hour, per_day} -- the operator only."""
    refused = _operator_only(request)
    if refused is not None:
        return refused
    target = await _target(request)
    if isinstance(target, JSONResponse):
        return target
    org, use = target
    try:
        body: Any = await request.json()
        payload = {"per_hour": body["per_hour"], "per_day": body["per_day"]}
        schemas.UseLimitV1.validate(payload)
    except (ValueError, KeyError, TypeError) as exc:
        return JSONResponse({"error": f"per_hour and per_day are required: {exc}"}, status_code=400)

    def run() -> None:
        from tools.graph import settings_ops
        settings_ops.upsert_by_key(schemas.USE_LIMIT_SET_ID, schemas.USE_LIMIT_REVISION,
                                   use_gate.setting_key(org, use), payload,
                                   org="personal")
    await asyncio.to_thread(run)
    return JSONResponse({"org": org, "use": use, **payload})


routes: list = [
    Route("/api/use", get_uses, methods=["GET"]),
    Route("/api/use/{use}/stop", post_stop, methods=["POST"]),
    Route("/api/use/{use}/resume", post_resume, methods=["POST"]),
    Route("/api/use/{use}/limit", put_limit, methods=["PUT"]),
]
