"""Layout recordings from the installed iPhone app: ``/api/diag/layout``.

The client is ``static/js/lib/layout-recorder.js``. This side enforces its
promise: a recording is numbers and words from fixed lists, and anything else
is refused rather than stored. Nothing is stored while the
``layout.recorder_enabled`` feature flag is off, which is the default.

Only the operator's own sign-in may post: the log is capped, so any other
caller could push the phone's recordings out of it. Any authenticated caller
may read.
"""
from __future__ import annotations

import json
import logging
import math
import time
import uuid

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth, feature_flags
from tools.graph import settings_ops
from tools.graph.schemas.layout_recording import (
    LAYOUT_RECORDING_REVISION,
    LAYOUT_RECORDING_SET_ID,
    MAX_ROWS,
)

_LOG = logging.getLogger(__name__)

FLAG = "layout.recorder_enabled"
MAX_BODY_BYTES = 64 * 1024
#: Kept per reason, so a frequent one never pushes out a rare one.
MAX_PER_REASON = 10

COLUMNS = [
    "t", "ev", "vis", "kb", "pg", "iw", "ih", "oh", "vh", "vt", "vp", "vs", "sy",
    "ch", "dh", "lvh", "dvh", "svh", "sat", "sab", "ah", "ht", "hb", "ct", "cb", "lb",
]
EVENTS = frozenset({
    "start", "resize", "rotate", "pageshow", "pagehide", "route", "visible", "hidden",
    "focusin", "focusout", "vvresize", "vvscroll", "settle", "heartbeat", "parse",
})
PAGES = frozenset({
    "front", "other", "summary", "session", "sessions", "worktrees", "design", "present",
    "presentations", "notes", "mission", "beads", "search", "terminal",
})
REASONS = frozenset({
    "baseline", "window-too-tall", "height-moved", "composer-low", "composer-high",
    "composer-under-keyboard", "gap-above-keyboard", "zoomed-in", "back-to-normal",
    "left-while-wrong",
})


def _number(value: object) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and abs(value) < 10 ** 10)


def _clean(body: object) -> dict | None:
    """The storable recording, or None when it holds anything unexpected."""
    if not isinstance(body, dict) or body.get("reason") not in REASONS:
        return None
    # Known names, not one exact list: a phone still running the previous
    # version must not have its recording refused after a deploy.
    columns = body.get("columns")
    if not (isinstance(columns, list) and columns
            and all(isinstance(name, str) and name in COLUMNS for name in columns)
            and len(set(columns)) == len(columns)):
        return None
    if not _number(body.get("page_age_ms")):
        return None
    screen, rows, early = body.get("screen"), body.get("rows"), body.get("early")
    if not (isinstance(screen, dict) and set(screen) == {"w", "h", "dpr"}
            and all(_number(v) for v in screen.values())):
        return None
    if not isinstance(rows, list) or not 0 < len(rows) <= MAX_ROWS:
        return None
    for row in rows:
        if not isinstance(row, list) or len(row) != len(columns):
            return None
        for name, value in zip(columns, row):
            allowed = {"ev": EVENTS, "pg": PAGES}.get(name)
            if allowed is not None:
                if not isinstance(value, str) or value not in allowed:
                    return None
            elif value is not None and not _number(value):
                return None
    if not isinstance(early, list) or len(early) > 40:
        return None
    for item in early:
        if not (isinstance(item, list) and len(item) == 4 and isinstance(item[1], str)
                and item[1] in EVENTS and all(_number(item[i]) for i in (0, 2, 3))):
            return None
    return {
        "reason": body["reason"], "page_age_ms": int(body["page_age_ms"]),
        "screen": screen, "early": early, "columns": columns, "rows": rows,
    }


def _newest_first() -> list:
    members = list(settings_ops.read_owned_set(LAYOUT_RECORDING_SET_ID, org=None).members)
    members.sort(key=lambda m: float(m.payload.get("recorded_at") or 0), reverse=True)
    return members


async def post_layout_recording(request: Request) -> JSONResponse:
    principal = api_auth.principal_from_request(request)
    if principal.kind is not api_auth.ApiPrincipalKind.OPERATOR_COOKIE:
        return JSONResponse({"error": "operator_sign_in_required"}, status_code=403)
    if not feature_flags.is_enabled(FLAG):
        return JSONResponse({"error": "recorder_off"}, status_code=403)
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        return JSONResponse({"error": "too_large"}, status_code=413)
    try:
        entry = _clean(json.loads(raw))
    except ValueError:
        entry = None
    if entry is None:
        return JSONResponse({"error": "not_a_recording"}, status_code=400)
    entry["recorded_at"] = time.time()
    entry["user_agent"] = (request.headers.get("user-agent") or "")[:300]
    settings_ops.append_log_entries(
        LAYOUT_RECORDING_SET_ID, LAYOUT_RECORDING_REVISION,
        [(str(uuid.uuid4()), entry)], org=None,
    )
    same_reason = [m.id for m in _newest_first() if m.payload.get("reason") == entry["reason"]]
    stale = same_reason[MAX_PER_REASON:]
    if stale:
        settings_ops.remove_raw_settings(stale, org=None)
    _LOG.info("layout recording saved: reason=%s rows=%d", entry["reason"], len(entry["rows"]))
    return JSONResponse({"ok": True})


async def get_layout_recordings(request: Request) -> JSONResponse:
    """Recordings, newest first. ``?reason=`` filters; ``?limit=`` caps."""
    try:
        limit = max(1, min(int(request.query_params.get("limit", "10")), MAX_PER_REASON * len(REASONS)))
    except ValueError:
        limit = 10
    reason = request.query_params.get("reason")
    found = [m.payload for m in _newest_first()
             if not reason or m.payload.get("reason") == reason]
    return JSONResponse({"enabled": feature_flags.is_enabled(FLAG), "recordings": found[:limit]})


routes = [
    Route("/api/diag/layout", post_layout_recording, methods=["POST"]),
    Route("/api/diag/layout", get_layout_recordings, methods=["GET"]),
]
