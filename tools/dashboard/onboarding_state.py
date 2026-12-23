"""``/api/onboarding/state``: what first-run onboarding recorded on this machine.

The Welcome page records three things here: the organization step skipped
("Just me for now") or done, onboarding finished, and the operator's answer
to the Your vault question. They live in one machine-homed Setting
(``dashboard.onboarding.state``, tools/graph/schemas/onboarding_state.py).

The route is the operator's alone, for reading and for writing: their browser,
or they themselves from another of their machines. An organization's session
and a host terminal's session are refused, so no agent can answer the vault
question for them. While nothing is enrolled the human gate is open and the
operator's browser arrives without a cookie; that is admitted, as
``require_global_api_authority`` admits it.

Contract (first described by auto-1203-093314, rebuilt here):
GET → {ok, state}; POST {org_step: skipped|created} and/or {finished: true}
and/or {vault_remote_unlock: allowed|local_only} → {ok, state}. Unknown
fields or values are 400.
"""

from __future__ import annotations

import asyncio
import logging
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

_OPERATOR_KINDS = {
    api_auth.ApiPrincipalKind.OPERATOR_COOKIE,
    api_auth.ApiPrincipalKind.REMOTE_MACHINE,
}


def _refuse_all_but_operator(request: Request) -> JSONResponse | None:
    refused = api_auth.require_global_api_authority(request)
    if refused is not None:
        return refused
    principal = api_auth.principal_from_request(request)
    if principal.authenticated and principal.kind not in _OPERATOR_KINDS:
        return JSONResponse({"error": "only the operator records onboarding"}, status_code=403)
    return None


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


def _merge(state: dict, body: dict) -> dict:
    """``state`` with ``body`` applied; raises ValueError for anything else."""
    if not isinstance(body, dict) or not body:
        raise ValueError("send org_step, finished or vault_remote_unlock")
    unknown = set(body) - {"org_step", "finished", "vault_remote_unlock"}
    if unknown:
        raise ValueError(f"unknown field(s): {sorted(unknown)}")
    merged = dict(state)
    now = _now()
    if "org_step" in body:
        if body["org_step"] not in ORG_STEPS:
            raise ValueError(f"org_step must be one of {list(ORG_STEPS)}")
        merged["org_step"], merged["org_step_at"] = body["org_step"], now
    if "finished" in body:
        if body["finished"] is not True:
            raise ValueError("finished can only be true")
        merged.setdefault("finished_at", now)
    if "vault_remote_unlock" in body:
        if body["vault_remote_unlock"] not in VAULT_REMOTE_UNLOCK:
            raise ValueError(f"vault_remote_unlock must be one of {list(VAULT_REMOTE_UNLOCK)}")
        merged["vault_remote_unlock"], merged["vault_remote_unlock_at"] = body["vault_remote_unlock"], now
    return merged


def _write(payload: dict) -> None:
    from tools.graph import settings_ops
    settings_ops.write_by_key(SET_ID, SCHEMA_REVISION, KEY, payload, org="machine")


async def api_onboarding_state(request: Request) -> JSONResponse:
    refused = _refuse_all_but_operator(request)
    if refused is not None:
        return refused
    if request.method == "GET":
        return JSONResponse({"ok": True, "state": await asyncio.to_thread(read_state)})
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"}, status_code=400)
    try:
        state = _merge(await asyncio.to_thread(read_state), body)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    await asyncio.to_thread(_write, state)
    return JSONResponse({"ok": True, "state": state})
