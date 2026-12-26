"""The person's choice of how their own Auto looks and sounds (dashboard.auto.choice).

Only the person at the dashboard reads or changes it. Before there is an
account the set-up keeps the choice in the browser and sends it once there is one.
"""
from __future__ import annotations

import asyncio
import re

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth
from tools.graph.schemas.dashboard_auto import AUTO_CHOICE_KEY, AUTO_CHOICE_REVISION, AUTO_CHOICE_SET_ID

ID_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
FIELDS = ("figure", "voice")


def read() -> dict:
    from tools.graph import settings_ops
    row = settings_ops.read_set_key(AUTO_CHOICE_SET_ID, AUTO_CHOICE_KEY, org="personal", peers=[])
    kept = (row or {}).get("payload") or {}
    return {**{k: str(kept.get(k) or "") for k in FIELDS}, "aloud": kept.get("aloud") is True}


def write(change: dict) -> dict:
    from tools.graph import settings_ops
    row = {**read(), **change}
    settings_ops.write_by_key(AUTO_CHOICE_SET_ID, AUTO_CHOICE_REVISION, AUTO_CHOICE_KEY, row, org="personal")
    return row


async def get_choice(request: Request) -> JSONResponse:
    denied = api_auth.require_global_api_authority(request)
    return denied if denied is not None else JSONResponse(await asyncio.to_thread(read))


async def put_choice(request: Request) -> JSONResponse:
    denied = api_auth.require_global_api_authority(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or not body or set(body) - {*FIELDS, "aloud"}:
        return JSONResponse({"error": "figure, voice or aloud, nothing else"}, status_code=400)
    if not isinstance(body.get("aloud", False), bool):
        return JSONResponse({"error": "aloud is true or false"}, status_code=400)
    if any(not isinstance(v, str) or (v and not ID_RE.fullmatch(v)) for k, v in body.items() if k != "aloud"):
        return JSONResponse({"error": "an id is small letters, digits and hyphens"}, status_code=400)
    return JSONResponse(await asyncio.to_thread(write, body))


routes = [
    Route("/api/auto/choice", get_choice, methods=["GET"]),
    Route("/api/auto/choice", put_choice, methods=["PUT"]),
]
