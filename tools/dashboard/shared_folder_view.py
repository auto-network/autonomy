"""Organization settings → Shared mounts: the screen's read
(approved Design Studio design a2357a71, revision d9a0d998;
graph://0fba493b-78d "Shared mounts screen").

``GET /api/orgs/{slug}/shared-folders`` answers the screen's view state and
nothing more::

    {"service_running": bool,
     "folders": [{"id", "name", "description"?, "workspaces": [str],
                  "head": {"generation", "committed_at", "delta_bytes",
                           "folder_bytes"?} | null,
                  "lease": {"session", "persona_name"} | null,
                  "local": {...} | absent}]}

Every field comes from a component the design names; this module only
joins them:

- ``name``, ``description``: ``autonomy.org.shared-folder``;
- ``head``: ``autonomy.org.shared-folder-head``;
- ``lease``: ``autonomy.org.shared-folder-lease`` while it is Held (its
  ``expires`` in the future). ``persona_name`` is the holder's display name
  in ``autonomy.org.member-profile``; the persona key never leaves here;
- ``workspaces``: the workspaces whose ``autonomy.workspace.mount`` rows
  name the folder in ``shared_folder``;
- ``local``: this machine's folder service
  (:func:`tools.network.shared_folders.service.machine_local_status`), as it
  reports it. ``service_running`` is false when no folder service runs
  here; a folder it does not report has no ``local``.

Live changes are pushed, not polled: the folder service publishes
``shared-folder.changed`` and the sync loop ``setting.changed``.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

logger = logging.getLogger(__name__)

MOUNT_SET_ID = "autonomy.workspace.mount"
MOUNT_REVISION = 4
_HEAD_FIELDS = ("generation", "committed_at", "delta_bytes", "folder_bytes")


def _members(read: Callable[..., Any], set_id: str, slug: str, **kwargs) -> dict[str, dict]:
    """``{key: payload}`` of *set_id* in *slug*'s own store."""
    out = {}
    for member in getattr(read(set_id, org=slug, **kwargs), "members", []) or []:
        if isinstance(member.payload, dict):
            out[str(member.key)] = member.payload
    return out


def _optional(read: Callable[..., Any], set_id: str, slug: str, **kwargs) -> dict[str, dict]:
    """As :func:`_members`, but a set this store cannot read is empty: a
    folder still shows without its lease or its workspaces."""
    try:
        return _members(read, set_id, slug, **kwargs)
    except Exception:
        logger.warning("shared mounts: %s unreadable in %s", set_id, slug, exc_info=True)
        return {}


def _local_status(slug: str) -> dict[str, dict] | None:
    from tools.network.shared_folders import service
    return service.machine_local_status(slug)


def folder_view(slug: str, *, read: Callable[..., Any] | None = None,
                local_status: Callable[[str], dict[str, dict] | None] | None = None,
                now: float | None = None) -> dict:
    """The Shared mounts view state of organization *slug* on this machine."""
    from tools.graph.schemas.org_member_profile import MEMBER_PROFILE_SET_ID
    from tools.graph.schemas.shared_folder import (
        SHARED_FOLDER_HEAD_SET_ID,
        SHARED_FOLDER_SET_ID,
    )
    from tools.graph.schemas.shared_folder_lease import LEASE_SET_ID

    if read is None:
        from tools.graph import settings_ops
        read = settings_ops.read_owned_set
    now = time.time() if now is None else now

    folders = _members(read, SHARED_FOLDER_SET_ID, slug)
    heads = _optional(read, SHARED_FOLDER_HEAD_SET_ID, slug)
    leases = _optional(read, LEASE_SET_ID, slug)
    mounts = _optional(read, MOUNT_SET_ID, slug, target_revision=MOUNT_REVISION)
    profiles = _optional(read, MEMBER_PROFILE_SET_ID, slug) if leases else {}

    workspaces: dict[str, set[str]] = {}
    for key, payload in mounts.items():
        folder = payload.get("shared_folder")
        if isinstance(folder, str) and folder:
            workspaces.setdefault(folder, set()).add(key.split(":", 1)[0])

    try:
        local = (local_status or _local_status)(slug)
    except Exception:
        logger.warning("shared mounts: local status unreadable for %s", slug, exc_info=True)
        local = None

    out = []
    for folder_id, payload in folders.items():
        item: dict[str, Any] = {"id": folder_id, "name": str(payload.get("name") or folder_id)}
        if payload.get("description"):
            item["description"] = str(payload["description"])
        item["workspaces"] = sorted(workspaces.get(folder_id, ()))
        head = heads.get(folder_id)
        item["head"] = ({k: head[k] for k in _HEAD_FIELDS if k in head}
                        if head and "generation" in head else None)
        item["lease"] = None
        lease = leases.get(folder_id)
        if lease and isinstance(lease.get("expires"), int) and lease["expires"] > now:
            profile = profiles.get(str(lease.get("persona") or ""), {})
            item["lease"] = {"session": str(lease.get("session") or ""),
                             "persona_name": str(profile.get("display_name") or "")}
        if local is not None and folder_id in local:
            item["local"] = local[folder_id]
        out.append(item)
    out.sort(key=lambda f: (f["name"].lower(), f["id"]))
    return {"service_running": local is not None, "folders": out}


async def api_org_shared_folders(request: Request) -> JSONResponse:
    """GET /api/orgs/{slug}/shared-folders: the Shared mounts screen's data."""
    from tools.dashboard import api_auth
    from tools.graph import org_ops

    slug = request.path_params["slug"]
    # Invariant 1: an organization session sees only its own organization.
    if api_auth.caller_org_scope_hides(request, slug) or \
            await asyncio.to_thread(org_ops.get_org, slug) is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    try:
        view = await asyncio.to_thread(folder_view, slug)
    except Exception as exc:
        logger.exception("shared folder view failed for org %s", slug)
        return JSONResponse({"error": f"{type(exc).__name__}: {exc}"}, status_code=502)
    return JSONResponse(view)


ROUTES = [
    Route("/api/orgs/{slug}/shared-folders", api_org_shared_folders, methods=["GET"]),
]
