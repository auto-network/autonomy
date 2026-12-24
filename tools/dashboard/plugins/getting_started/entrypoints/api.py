"""Getting Started plugin API: the harness sign-in scan.

Design of record graph://5f2f5a49-00d v12 FR7a: the first step in Getting
Started is the harness sign-in. A deterministic scan of the well-known
locations on the operator's machine finds each harness's token, brings it
into the system, and the session starts with it; no browser when a token
exists. The scan is ``graph credentials import`` run in-process.

* ``GET  /api/plugins/getting_started/harnesses`` — the scan without any
  write (what is on this machine, what is already imported).
* ``POST /api/plugins/getting_started/harnesses/import`` — the scan with
  the imports applied; idempotent, the operator's files are never touched.

Both answer ``{"harnesses": [{harness, status, detail, account, usable}],
"usable": [harness, ...], "home": path}``. ``usable`` names the harnesses a
session can launch with now. ``home`` is the operator's home as the operator
knows it (``AUTONOMY_HOST_HOME``, the host path mounted at ``/host-home``), so
a failed scan can say where it looked; ``None`` when the node has no such
mount.
"""
from __future__ import annotations

import asyncio
import os

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard.api_auth import require_authenticated_api_caller, require_global_api_authority
from tools.graph import credential_import


def _scan(dry_run: bool, harnesses: frozenset[str] | None = None) -> dict:
    home = credential_import.operator_home()
    report = credential_import.run_import(home, dry_run=dry_run, harnesses=harnesses)
    out = credential_import.report_to_dict(report)
    # For "Choose your assistant" (operator, 2026-12-03): a sign-in found on
    # the computer is shown, and imported only when the person picks it.
    for row in out["harnesses"]:
        row["found"] = credential_import.sign_in_found(home, row["harness"])
        row["where"] = "this computer" if row["found"] else None
        row["plan"] = None  # not readable from every harness's sign-in yet
    out["home"] = os.environ.get("AUTONOMY_HOST_HOME") or None
    return out


async def harnesses(request: Request):
    auth_error = require_authenticated_api_caller(request)
    if auth_error is not None:
        return auth_error
    return JSONResponse(await asyncio.to_thread(_scan, True))


async def harnesses_import(request: Request):
    """Import sign-ins found on the computer. Body ``{"harness": "claude"}``
    imports only that one (the person's choice); no body keeps the old
    import-everything behaviour for existing callers."""
    auth_error = require_authenticated_api_caller(request)
    if auth_error is not None:
        return auth_error
    chosen = None
    try:
        body = await request.json() if await request.body() else {}
    except Exception:
        return JSONResponse({"error": "body must be JSON"}, status_code=400)
    if isinstance(body, dict) and body.get("harness") is not None:
        harness = body.get("harness")
        if harness not in credential_import.HARNESS_NAMES:
            return JSONResponse({"error": "harness must be claude, codex or grok"}, status_code=400)
        chosen = frozenset({harness})
    return JSONResponse(await asyncio.to_thread(_scan, False, chosen))


# ── sign in inside Autonomy (tools/dashboard/harness_signin.py) ─────────

async def signin_start(request: Request):
    """POST {harness, purpose?, org?, account?} — start the harness's own login in a
    throwaway container; answers the sign-in's view. Operator authority: it
    adds a credential to the operator's vault (or an organization's)."""
    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    from tools.dashboard import harness_signin

    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "body must be JSON"}, status_code=400)
    harness = body.get("harness") if isinstance(body, dict) else None
    if harness not in credential_import.HARNESS_NAMES:
        return JSONResponse({"error": "harness must be claude, codex or grok"}, status_code=400)
    purpose = body.get("purpose") or "onboarding"
    if purpose not in ("onboarding", "renew", "deposit"):
        return JSONResponse({"error": "purpose must be onboarding, renew or deposit"}, status_code=400)
    org = body.get("org") if purpose == "deposit" else None
    renews = None
    if purpose == "renew" and body.get("account") is not None:
        # For exactly one of the operator's own accounts; its name is theirs.
        renews = await asyncio.to_thread(_own_account, harness, body["account"])
        if renews is None:
            return JSONResponse({"error": "no such account"}, status_code=404)
    try:
        signin = await asyncio.to_thread(harness_signin.runner().start, harness, org=org, purpose=purpose, renews=renews)
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=429)
    return JSONResponse(signin.view(), headers={"Cache-Control": "no-store"})


def _own_account(harness: str, account_id) -> tuple[str, str | None] | None:
    from tools.graph import harness_credentials as hv

    return next(((acct.id, acct.get("alias")) for acct in hv.list_public(harness) if acct.id == account_id), None)


def _signin_or_404(signin_id: str):
    from tools.dashboard import harness_signin

    return harness_signin.runner().get(signin_id)


async def signin_current(request: Request):
    """GET — the set-up's sign-in that is under way, for a page that was closed
    and opened again: its view, or null."""
    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    from tools.dashboard import harness_signin

    signin = harness_signin.runner().current(request.query_params.get("account"))
    return JSONResponse(signin.view() if signin else None, headers={"Cache-Control": "no-store"})


async def signin_status(request: Request):
    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    signin = _signin_or_404(request.path_params["signin_id"])
    if signin is None:
        return JSONResponse({"error": "no such sign-in"}, status_code=404)
    return JSONResponse(signin.view(), headers={"Cache-Control": "no-store"})


async def signin_paste(request: Request):
    """POST {code} — the code Claude's page showed, typed into its prompt."""
    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    from tools.dashboard import harness_signin

    try:
        body = await request.json()
        code = str(body["code"])
    except Exception:
        return JSONResponse({"error": "body must carry 'code'"}, status_code=400)
    try:
        signin = await asyncio.to_thread(harness_signin.runner().paste, request.path_params["signin_id"], code)
    except LookupError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(signin.view(), headers={"Cache-Control": "no-store"})


async def signin_cancel(request: Request):
    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    from tools.dashboard import harness_signin

    await asyncio.to_thread(harness_signin.runner().cancel, request.path_params["signin_id"])
    return JSONResponse({"ok": True})


routes: list[Route] = [
    Route("/api/plugins/getting_started/signin", signin_start, methods=["POST"]),
    Route("/api/plugins/getting_started/signin", signin_current, methods=["GET"]),
    Route("/api/plugins/getting_started/signin/{signin_id}", signin_status, methods=["GET"]),
    Route("/api/plugins/getting_started/signin/{signin_id}/paste", signin_paste, methods=["POST"]),
    Route("/api/plugins/getting_started/signin/{signin_id}/cancel", signin_cancel, methods=["POST"]),
    Route("/api/plugins/getting_started/harnesses", harnesses, methods=["GET"]),
    Route("/api/plugins/getting_started/harnesses/import", harnesses_import, methods=["POST"]),
]
