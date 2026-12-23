"""Whether sessions can start on this machine yet, and "Try now" (auto-4g2yv).

``GET /api/session-images`` and ``POST /api/session-images/try`` answer with
:func:`tools.dashboard.image_build_worker.state`. The operator only: the end of a
build's error can name anything on this machine.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth, image_build_worker


async def get_session_images(request: Request) -> JSONResponse:
    refused = api_auth.require_global_api_authority(request)
    if refused is not None:
        return refused
    return JSONResponse(await asyncio.to_thread(image_build_worker.state))


async def post_try(request: Request) -> JSONResponse:
    refused = api_auth.require_global_api_authority(request)
    if refused is not None:
        return refused
    state = await asyncio.to_thread(image_build_worker.state)
    if state.get("renewal"):
        # Sessions start meanwhile, on the older images.
        if not image_build_worker.try_now():
            return JSONResponse({**state, "error": "nothing builds the session images here"}, status_code=503)
        return JSONResponse({**state, "renewal": {**state["renewal"], "trying": True}}, status_code=202)
    if state["state"] != "ready":
        # "building" can also mean that nothing was tried yet; try_now begins
        # no second build beside a running one.
        if not image_build_worker.try_now() and state["started_at"] is None:
            return JSONResponse({**state, "error": "nothing builds the session images here"},
                                status_code=503)
        state = state if state["started_at"] else {**state, "state": "building", "reason": None, "error_end": None,
                 "next_try_at": None, "tries": 0,
                 "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    return JSONResponse(state, status_code=200 if state["state"] == "ready" else 202)


ROUTES = [
    Route("/api/session-images", get_session_images, methods=["GET"]),
    Route("/api/session-images/try", post_try, methods=["POST"]),
]
