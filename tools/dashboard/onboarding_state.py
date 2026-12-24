"""``/api/onboarding/state``: what first-run onboarding recorded on this machine.

The Welcome page records three things here: the organization step skipped
("Just me for now") or done, onboarding finished, and the operator's answer
to the Your vault question. They live in one machine-homed Setting
(``dashboard.onboarding.state``, tools/graph/schemas/onboarding_state.py),
which only the dashboard writes.

Only the operator's browser reads or writes it. Every other session is
refused, and so is the operator acting from another machine: the vault
question guards against a stolen device of theirs, which must not answer it
for this dashboard. While nothing is enrolled the human gate is open and the
operator's browser arrives without a cookie; that is admitted for the
organization step and the finish, as the operator's other changes admit it.

The vault answer is harder to set than a preference: only a signed-in
operator (a session cookie) on a machine with a personal identity sets it,
so nobody on the network can set ``allowed`` before the operator enrolls.

Contract (first described by auto-1203-093314, rebuilt here):
GET → {ok, state}; POST {org_step: skipped|created} and/or {finished: true}
and/or {vault_remote_unlock: allowed|local_only} → {ok, state}. Unknown
fields or values are 400. POST is same-origin only.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from datetime import datetime, timezone

from starlette.requests import Request
from starlette.responses import JSONResponse

from tools.dashboard import api_auth
from tools.graph.schemas.onboarding_state import (
    KEY,
    ORG_STEPS,
    SCHEMA_REVISION,
    SET_ID,
    VAULT_REMOTE_UNLOCK,
)

logger = logging.getLogger(__name__)

#: Read, merge and write happen under this lock, so two answers sent at
#: once (the finish and the vault answer) never wipe each other out.
_LOCK = threading.Lock()


def _operator_only(request: Request) -> JSONResponse | None:
    from tools.dashboard import unlock_routes
    principal = api_auth.principal_from_request(request)
    kind = principal.kind
    if kind is api_auth.ApiPrincipalKind.OPERATOR_COOKIE:
        return None
    if kind is api_auth.ApiPrincipalKind.COMPATIBILITY:
        if not unlock_routes.gate_enforced():
            return None
        return JSONResponse({"error": "authentication required"}, status_code=401)
    return JSONResponse({"error": "only the operator's browser records onboarding"}, status_code=403)


def read_state() -> dict:
    """The recorded state; ``{}`` when onboarding recorded nothing here."""
    from tools.graph import settings_ops
    member = settings_ops.read_set_member(SET_ID, KEY, org="machine")
    return dict(member.payload) if member is not None else {}


def finished() -> bool:
    """Whether onboarding finished on this machine."""
    return bool(read_state().get("finished_at"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _check(body: object) -> dict:
    """``body`` if it is a valid change; raises ValueError otherwise."""
    if not isinstance(body, dict) or not body:
        raise ValueError("send org_step, finished, vault_remote_unlock or address_waiting")
    unknown = set(body) - {"org_step", "finished", "vault_remote_unlock", "address_waiting"}
    if unknown:
        raise ValueError(f"unknown field(s): {sorted(unknown)}")
    if "org_step" in body and body["org_step"] not in ORG_STEPS:
        raise ValueError(f"org_step must be one of {list(ORG_STEPS)}")
    if "finished" in body and body["finished"] is not True:
        raise ValueError("finished can only be true")
    if "vault_remote_unlock" in body and body["vault_remote_unlock"] not in VAULT_REMOTE_UNLOCK:
        raise ValueError(f"vault_remote_unlock must be one of {list(VAULT_REMOTE_UNLOCK)}")
    # The address waited for ('' when it was opened or put away).
    waiting = body.get("address_waiting")
    if "address_waiting" in body and not (isinstance(waiting, str) and len(waiting) <= 300 and (
            waiting == "" or waiting.startswith(("https://", "http://")))):
        raise ValueError("address_waiting must be the address, https://…, or empty")
    return body


def _merge(state: dict, body: dict) -> dict:
    merged = dict(state)
    now = _now()
    if "org_step" in body:
        merged["org_step"], merged["org_step_at"] = body["org_step"], now
    if "finished" in body:
        merged.setdefault("finished_at", now)
    if "vault_remote_unlock" in body:
        merged["vault_remote_unlock"], merged["vault_remote_unlock_at"] = body["vault_remote_unlock"], now
    if "address_waiting" in body:
        if body["address_waiting"]:
            merged["address_waiting"] = body["address_waiting"]
        else:
            merged.pop("address_waiting", None)
    return merged


def _write(payload: dict) -> None:
    from tools.graph import settings_ops
    settings_ops.write_by_key(SET_ID, SCHEMA_REVISION, KEY, payload, org="machine")


def note_fleet_joined() -> None:
    """This computer joined the person's other computer: its set-up is that
    one's, and it waits for everything to come from there. Only the server
    records it, where the joining completes; never undone."""
    with _LOCK:
        state = read_state()
        if "fleet_joined_at" not in state:
            state["fleet_joined_at"] = _now()
            _write(state)


def fleet_waiting(phase) -> bool:
    """Whether this computer joined and is still waiting for everything from
    the other one. ``phase()`` says 'complete' once it is all here; then the
    set-up is finished here too (it never sees the ordinary steps)."""
    state = read_state()
    if not state.get("fleet_joined_at") or state.get("finished_at"):
        return False
    if phase() != "complete":
        return True
    apply({"finished": True})
    return False


def apply(body: dict) -> dict:
    """Record a checked change: read, merge and write as one step."""
    with _LOCK:
        state = _merge(read_state(), body)
        _write(state)
        return state


def note_org_made(was_open: bool) -> None:
    """Record that an organization was made or joined while the set-up was
    open, on the server where that happens, so the set-up shows as under way
    until its finish even when the page is read anew at that very moment.
    Best effort: only the set-up's look after a reload depends on it."""
    if not was_open:
        return
    try:
        apply({"org_step": "created"})
    except Exception:  # noqa: BLE001
        logger.warning("could not record the organization step of the set-up", exc_info=True)


def _setup_open() -> bool:
    # The set-up as the Welcome page shows it: after an organization was made
    # in it, its finish is still recorded.
    from tools.dashboard import server
    return server._welcome_setup_open()


def _has_personal_identity() -> bool:
    from tools.dashboard import server
    return server._has_personal_identity()


async def api_onboarding_state(request: Request) -> JSONResponse:
    refused = _operator_only(request)
    if refused is not None:
        return refused
    if request.method == "GET":
        return JSONResponse({"ok": True, "state": await asyncio.to_thread(read_state)})
    # The operator's changes' same-origin check, which also admits the
    # computer's own http://localhost door.
    from tools.dashboard.attention_routes import _same_origin_guard
    refused = _same_origin_guard(request)
    if refused is not None:
        return refused
    try:
        body = _check(await request.json())
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    if "vault_remote_unlock" in body:
        signed_in = api_auth.principal_from_request(request).kind is api_auth.ApiPrincipalKind.OPERATOR_COOKIE
        if not signed_in or not await asyncio.to_thread(_has_personal_identity):
            return JSONResponse({"ok": False, "error": "the vault answer needs the signed-in operator"},
                                status_code=403)
    if "finished" in body or "org_step" in body:
        from tools.dashboard import unfinished_setup
        if await asyncio.to_thread(unfinished_setup.unfinished):
            return JSONResponse({"ok": False, "error": unfinished_setup.SENTENCE, "code": unfinished_setup.ERROR}, status_code=409)
    if "finished" in body and not await asyncio.to_thread(_setup_open):
        # Only an onboarding in progress records a finish: the operator's own
        # /welcome on a machine set up long ago never writes one.
        body = {k: v for k, v in body.items() if k != "finished"}
        if not body:
            return JSONResponse({"ok": True, "state": await asyncio.to_thread(read_state)})
    state = await asyncio.to_thread(apply, body)
    return JSONResponse({"ok": True, "state": state})
