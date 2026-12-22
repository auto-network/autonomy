"""HTTP surface of the ``summary`` plugin.

Session side (bearer identifies the session; no name in the path):
  PUT  /api/summary/overview                 {"markdown": ...}  store a revision (coalesced)
  GET  /api/summary/overview                 the caller's newest revision

Viewer side (served by the machine running the session; ``name@machine``
forwards through the remote API, limited to the caller's organization):
  GET  /api/summary/session/{tmux_name}           newest page in the kit document
  GET  /api/summary/session/{tmux_name}/log       generation log (no inputs/outputs)
  GET  /api/summary/session/{tmux_name}/history   overview revisions
  GET  /api/summary/session/{tmux_name}/generation/{gen}   one full dataset row
  POST /api/summary/session/{tmux_name}/feedback  {"gen", "verdict": up|down, "note"}
  POST /api/summary/session/{tmux_name}/render    {"mode": "keyframe"} force a fresh keyframe
"""
from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth, remote_api
from tools.dashboard.plugins.summary import librarian
from tools.summaryview import kit

MOCK = bool(os.environ.get("DASHBOARD_MOCK"))


def _err(msg: str, status: int) -> JSONResponse:
    return JSONResponse({"error": msg}, status_code=status)


def _session_org(session: str) -> str:
    """The organization whose store holds this session's overview."""
    if MOCK:
        return "autonomy"
    try:
        from tools.dashboard.dao import dashboard_db
        from tools.dashboard.org_identity import session_org_slug
        slug = session_org_slug(dashboard_db.get_session(session) or {})
    except Exception:  # noqa: BLE001
        slug = ""
    return slug if slug and slug not in ("?", "unknown", "machine") else "personal"


def _caller_session(request: Request) -> tuple[str, str] | JSONResponse:
    """(session, org) of a session caller, from its bearer."""
    if MOCK:
        session = request.query_params.get("session") or ""
        return (session, "autonomy") if session else _err("mock: ?session= required", 400)
    from tools.dashboard.server import authenticate_session_request
    ident, error = authenticate_session_request(request)
    if error is not None:
        return error
    session, org = ident
    return session, (org or _session_org(session))


def _viewer_guard(request: Request, session: str) -> tuple[str, JSONResponse | None]:
    org = _session_org(session)
    if MOCK:
        return org, None
    refused = api_auth.require_authenticated_api_caller(request)
    if refused is not None:
        return org, refused
    if api_auth.caller_org_scope_hides(request, org):
        return org, _err("not found", 404)
    return org, None


async def put_overview(request: Request) -> JSONResponse:
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    try:
        body = await request.json()
    except ValueError:
        return _err("body must be JSON", 400)
    markdown = body.get("markdown") if isinstance(body, dict) else None
    if not isinstance(markdown, str):
        return _err("markdown (string) required", 400)
    result = await librarian.service().submit(org, session, markdown)
    status = 400 if result.get("status") == "rejected" else 200
    return JSONResponse({**result, "session": session}, status_code=status)


async def get_own_overview(request: Request) -> JSONResponse:
    who = _caller_session(request)
    if isinstance(who, JSONResponse):
        return who
    session, org = who
    revs = await asyncio.to_thread(librarian.service().store.revisions, org, session)
    return JSONResponse({"session": session, "overview": revs[-1] if revs else None,
                         "state": librarian.service().state(org, session)})


@remote_api.remote("fleet", "org", session_field="tmux_name", org_scoped=True)
async def get_summary(request: Request) -> JSONResponse:
    session = request.path_params["tmux_name"]
    org, denied = _viewer_guard(request, session)
    if denied:
        return denied
    svc = librarian.service()
    revs, gens = await asyncio.gather(asyncio.to_thread(svc.store.revisions, org, session),
                                      asyncio.to_thread(svc.store.generations, org, session))
    latest = revs[-1] if revs else None
    shown = librarian.latest_ok(gens)
    last = gens[-1] if gens else None
    known = request.query_params.get("known") or ""
    stamp = f"{shown['gen'] if shown else 0}:{latest['rev'] if latest else 0}:{last['gen'] if last else 0}"
    state = svc.state(org, session)
    if latest and (not shown or int(shown.get("overview_rev") or 0) < int(latest["rev"])) and state == "idle":
        state = "behind"
    payload: dict = {"session": session, "stamp": stamp, "state": state,
                     "sandbox": kit.IFRAME_SANDBOX, "kit_version": kit.kit_version()}
    if known and known == stamp:
        return JSONResponse({**payload, "unchanged": True})
    payload["overview"] = ({k: latest.get(k) for k in ("rev", "at", "sha", "markdown")} if latest else None)
    payload["render"] = librarian.generation_meta(shown) if shown else None
    payload["last"] = librarian.generation_meta(last) if last else None
    payload["doc"] = kit.document((shown.get("output") or {}).get("html") or "") if shown else None
    return JSONResponse(payload)


@remote_api.remote("fleet", "org", session_field="tmux_name", org_scoped=True)
async def get_log(request: Request) -> JSONResponse:
    session = request.path_params["tmux_name"]
    org, denied = _viewer_guard(request, session)
    if denied:
        return denied
    gens = await asyncio.to_thread(librarian.service().store.generations, org, session)
    rows = [librarian.generation_meta(g) for g in gens][-librarian.LOG_LIMIT:]
    totals = {"generations": len(gens),
              "keyframes": sum(1 for g in gens if g.get("mode") == "keyframe"),
              "deltas": sum(1 for g in gens if g.get("mode") == "delta"),
              "escalations": sum(1 for g in gens if g.get("outcome") == "escalated"),
              "cost_usd": round(sum(float(g.get("cost_usd") or 0) for g in gens), 6)}
    return JSONResponse({"session": session, "generations": list(reversed(rows)), "totals": totals})


@remote_api.remote("fleet", "org", session_field="tmux_name", org_scoped=True)
async def get_history(request: Request) -> JSONResponse:
    session = request.path_params["tmux_name"]
    org, denied = _viewer_guard(request, session)
    if denied:
        return denied
    revs = await asyncio.to_thread(librarian.service().store.revisions, org, session)
    return JSONResponse({"session": session, "revisions": list(reversed(revs))[:100]})


@remote_api.remote("fleet", "org", session_field="tmux_name", org_scoped=True)
async def get_generation(request: Request) -> JSONResponse:
    session = request.path_params["tmux_name"]
    org, denied = _viewer_guard(request, session)
    if denied:
        return denied
    try:
        gen = int(request.path_params["gen"])
    except ValueError:
        return _err("gen must be a number", 400)
    gens = await asyncio.to_thread(librarian.service().store.generations, org, session)
    row = next((g for g in gens if int(g.get("gen") or 0) == gen), None)
    return JSONResponse(row) if row else _err("not found", 404)


@remote_api.remote("fleet", "org", session_field="tmux_name", org_scoped=True)
async def post_feedback(request: Request) -> JSONResponse:
    session = request.path_params["tmux_name"]
    org, denied = _viewer_guard(request, session)
    if denied:
        return denied
    try:
        body = await request.json()
        gen = int(body.get("gen"))
    except (ValueError, TypeError, AttributeError):
        return _err("gen required", 400)
    verdict = body.get("verdict")
    if verdict not in ("up", "down"):
        return _err("verdict must be up or down", 400)
    note = str(body.get("note") or "")[:1000]
    svc = librarian.service()

    def apply() -> dict | None:
        gens = svc.store.generations(org, session)
        row = next((g for g in gens if int(g.get("gen") or 0) == gen), None)
        if row is None:
            return None
        principal = api_auth.principal_from_request(request)
        entry = {"verdict": verdict, "note": note,
                 "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "by": principal.persona_id or principal.subject or "operator"}
        row["feedback"] = (list(row.get("feedback") or []) + [entry])[-20:]
        svc.store.write_generation(org, session, row)
        return entry

    entry = await asyncio.to_thread(apply)
    return JSONResponse({"ok": True, "feedback": entry}) if entry else _err("not found", 404)


@remote_api.remote("fleet", "org", session_field="tmux_name", org_scoped=True)
async def post_render(request: Request) -> JSONResponse:
    session = request.path_params["tmux_name"]
    org, denied = _viewer_guard(request, session)
    if denied:
        return denied
    librarian.service().notify(org, session, force_mode="keyframe")
    return JSONResponse({"ok": True, "state": librarian.service().state(org, session)})


routes: list[Route] = [
    Route("/api/summary/overview", put_overview, methods=["PUT", "POST"]),
    Route("/api/summary/overview", get_own_overview, methods=["GET"]),
    Route("/api/summary/session/{tmux_name}", get_summary, methods=["GET"]),
    Route("/api/summary/session/{tmux_name}/log", get_log, methods=["GET"]),
    Route("/api/summary/session/{tmux_name}/history", get_history, methods=["GET"]),
    Route("/api/summary/session/{tmux_name}/generation/{gen}", get_generation, methods=["GET"]),
    Route("/api/summary/session/{tmux_name}/feedback", post_feedback, methods=["POST"]),
    Route("/api/summary/session/{tmux_name}/render", post_render, methods=["POST"]),
]
