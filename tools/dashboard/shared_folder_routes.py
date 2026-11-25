"""Shared-folder routes (graph://0fba493b-78d v10, v12).

``POST /api/orgs/{slug}/shared-folders/{folder_id}/resume`` -- the manual
Resume of a folder suspended on THIS machine after repeated failed updates.
The Shared mounts screen and ``graph folder resume <folder>`` both call it.

- Body: none (an empty JSON object is accepted).
- Callers: the operator (dashboard authority, any organization), or an
  agent session of organization ``slug`` with its own bearer -- resuming
  only restarts this machine's attempts, so it needs no approval.
- 200 ``{"local": {...}, "resumed": bool}``: ``local`` is the folder's
  status on this machine in the screen's shape (``state`` is ``behind`` --
  about to sync -- after a resume); ``resumed`` is false when the folder
  was not suspended, and then nothing changed.
- 400 ``{"error": "invalid_folder_id"}``; 403 ``{"error": "wrong_org"}``
  for a session of another organization; 503 ``{"error":
  "service_not_running"}`` when this dashboard runs no folder service.

``PUT /api/orgs/{slug}/shared-folders/{folder_id}/enabled`` -- the
per-machine toggle (v12). Every folder is enabled by default.

- Body: ``{"enabled": false}`` disables the folder on THIS machine: it stops
  syncing and serving it and deletes this machine's copy, indexes and
  deltas (the screen asks for confirmation first). ``{"enabled": true}``
  enables it again and pulls the whole folder.
- Callers: the operator only (dashboard authority): disabling deletes data
  on the machine, which no agent session decides.
- 200 ``{"local": {...}, "changed": bool}``: ``local.state`` is
  ``disabled`` after disabling, ``behind`` (about to pull) after enabling;
  ``changed`` is false when it was already in that position.
- 400 ``{"error": "invalid_folder_id"}`` or ``{"error": "enabled_required"}``;
  401/403 as every operator route; 503 ``{"error": "service_not_running"}``.

A session's lease and commit (components 2 and 3). A session asks its own
machine's dashboard; the host does the work
(:mod:`tools.dashboard.shared_folder_host`). The session is the
authenticated principal and the organization the request's approved scope,
never fields of the body.

    POST /api/shared-folders/{folder}/lease
        {"action": "acquire", "wait_seconds": 60}
        {"action": "release", "discard_uncommitted": false}
        {"action": "status", "wait_seconds": 0}
    POST /api/shared-folders/{folder}/commit
        {"action": "begin"}                     freeze; the session builds its candidate
        {"action": "prepare", "release": false} hand it over; the host builds its own
        {"action": "confirm" | "status" | "cancel", "commit_id": "c-…", "wait_seconds": 60}
"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth
from tools.dashboard import shared_folder_host
from tools.dashboard.shared_folder_host import FolderLeaseError
from tools.graph.schemas.shared_folder import valid_folder_id


def _caller_may_act_for(request: Request, slug: str) -> JSONResponse | None:
    from tools.dashboard.api_auth import ApiPrincipalKind, principal_from_request

    principal = principal_from_request(request)
    if principal.global_authority:
        return None
    if principal.kind in (ApiPrincipalKind.ORG_SESSION, ApiPrincipalKind.LOCAL_SESSION):
        if principal.org == slug:
            return None
        return JSONResponse({"error": "wrong_org"}, status_code=403)
    from tools.dashboard.api_auth import require_global_api_authority
    return require_global_api_authority(request)


async def post_resume(request: Request) -> JSONResponse:
    slug = request.path_params["slug"]
    folder_id = request.path_params["folder_id"]
    refused = _caller_may_act_for(request, slug)
    if refused is not None:
        return refused
    if not valid_folder_id(folder_id):
        return JSONResponse({"error": "invalid_folder_id"}, status_code=400)
    from tools.network.shared_folders import service

    folders = service.dashboard_service()
    if folders is None:
        return JSONResponse({"error": "service_not_running"}, status_code=503)
    return JSONResponse(folders.resume(slug, folder_id))

#: The longest a request is held open waiting for a state change.
WAIT_MAX_S = 60.0

_SESSION_KINDS = (api_auth.ApiPrincipalKind.LOCAL_SESSION, api_auth.ApiPrincipalKind.ORG_SESSION)


def _error(code: str, message: str, status: int) -> JSONResponse:
    return JSONResponse({"ok": False, "error": code, "message": message}, status_code=status)


async def _caller(request: Request):
    """``(host, principal, session, org, folder, body)`` or an error response."""
    principal = api_auth.principal_from_request(request)
    if principal.kind not in _SESSION_KINDS or not principal.subject:
        return _error("session_required", "only a session may hold a shared folder's lease", 403)
    org = api_auth.organization_scope_from_request(request)
    if not org:
        return _error("organization_required", "the request names no organization", 400)
    folder = request.path_params["folder"]
    if not valid_folder_id(folder):
        return _error("unknown_folder", f"not a folder id: {folder!r}", 404)
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        return _error("invalid_request", "JSON object required", 400)
    host = shared_folder_host.host()
    if host is None:
        return _error("lease_host_unavailable", "this machine's lease host is not running", 503)
    return host, principal, principal.subject, org, folder, body


def _wait(body: dict, default: float) -> float:
    try:
        value = float(body.get("wait_seconds", default))
    except (TypeError, ValueError):
        value = default
    return max(0.0, min(value, WAIT_MAX_S))


async def api_shared_folder_lease(request: Request) -> JSONResponse:
    caller = await _caller(request)
    if isinstance(caller, JSONResponse):
        return caller
    host, _principal, session, org, folder, body = caller
    action = str(body.get("action") or "status")
    try:
        if action == "acquire":
            result = await host.acquire(org, folder, session, wait_s=_wait(body, 60))
        elif action == "release":
            result = await host.release(org, folder, session,
                                        discard_uncommitted=bool(body.get("discard_uncommitted")))
        elif action == "status":
            holding = host.holding(org, folder, session)
            if holding is not None:
                await host.wait(holding, _wait(body, 0))
            result = host.granted_body(holding) if holding else host.status(org, folder, session)
            # A microVM session: what its read-only view shows and whether a
            # restart is needed to see newer files (auto-rwlxn).
            result.update(await host.view(org, folder, session))
        else:
            return _error("invalid_request", f"unknown action: {action}", 400)
    except FolderLeaseError as exc:
        return JSONResponse(exc.body(), status_code=exc.status)
    return JSONResponse(result)


async def api_shared_folder_commit(request: Request) -> JSONResponse:
    caller = await _caller(request)
    if isinstance(caller, JSONResponse):
        return caller
    host, principal, session, org, folder, body = caller
    action = str(body.get("action") or "")
    commit_id = str(body.get("commit_id") or "")
    try:
        if action == "begin":
            result = await host.begin(org, folder, session)
        elif action == "prepare":
            result = await host.prepare(org, folder, session, release=bool(body.get("release")))
        elif action in ("confirm", "status", "cancel") and not commit_id:
            return _error("invalid_request", "commit_id is required", 400)
        elif action == "confirm":
            result = await host.confirm(org, folder, session, commit_id,
                                        principal=principal, wait_s=_wait(body, 60))
        elif action == "status":
            result = await host.commit_status(org, folder, session, commit_id,
                                              wait_s=_wait(body, 0))
        elif action == "cancel":
            result = await host.cancel(org, folder, session, commit_id)
        else:
            return _error("invalid_request", f"unknown action: {action}", 400)
    except FolderLeaseError as exc:
        return JSONResponse(exc.body(), status_code=exc.status)
    status = 202 if result.get("state") == "awaiting_approval" else 200
    return JSONResponse(result, status_code=status)


async def put_enabled(request: Request) -> JSONResponse:
    from tools.dashboard.api_auth import require_global_api_authority

    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    slug = request.path_params["slug"]
    folder_id = request.path_params["folder_id"]
    if not valid_folder_id(folder_id):
        return JSONResponse({"error": "invalid_folder_id"}, status_code=400)
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or set(body) != {"enabled"} \
            or not isinstance(body["enabled"], bool):
        return JSONResponse({"error": "enabled_required"}, status_code=400)
    from tools.network.shared_folders import service

    folders = service.dashboard_service()
    if folders is None:
        return JSONResponse({"error": "service_not_running"}, status_code=503)
    if body["enabled"]:
        return JSONResponse(await folders.enable(slug, folder_id))
    return JSONResponse(await folders.disable(slug, folder_id))


ROUTES = [
    Route("/api/orgs/{slug}/shared-folders/{folder_id}/resume", post_resume,
          methods=["POST"]),
    Route("/api/orgs/{slug}/shared-folders/{folder_id}/enabled", put_enabled,
          methods=["PUT"]),
    Route("/api/shared-folders/{folder}/lease", api_shared_folder_lease, methods=["POST"]),
    Route("/api/shared-folders/{folder}/commit", api_shared_folder_commit, methods=["POST"]),
]
