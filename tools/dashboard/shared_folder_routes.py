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

"""

from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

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
]
