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

from tools.dashboard.api_auth import require_authenticated_api_caller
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


routes: list[Route] = [
    Route("/api/plugins/getting_started/harnesses", harnesses, methods=["GET"]),
    Route("/api/plugins/getting_started/harnesses/import", harnesses_import, methods=["POST"]),
]
