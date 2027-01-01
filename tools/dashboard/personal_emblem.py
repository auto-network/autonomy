"""The icon of the person's own workspace (dashboard.personal.emblem).

org_identity gives it to everything that shows the personal organization. Only
the person at the dashboard reads the choice or changes it.
"""
from __future__ import annotations

import asyncio
import functools
import json
from pathlib import Path
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth
from tools.graph.schemas.dashboard_emblem import EMBLEM_KEY, EMBLEM_REVISION, EMBLEM_SET_ID


PHOTO = "photo"                 # a choice beside the icons: the person's own photo, while there is one


def photo() -> str:
    """The address of the person's photo, or nothing."""
    from tools.dashboard import personal_profile
    profile = personal_profile.get_effective_profile() or {}
    return personal_profile.avatar_url(profile.get("avatar_attachment_id")) or ""


@functools.lru_cache(maxsize=1)
def library() -> dict:
    kept = json.loads((Path(__file__).parent / "static/emblems/emblems.json").read_text(encoding="utf-8"))
    return {**kept, "paths": {icon["id"]: icon["path"] for group in kept["groups"] for icon in group["icons"]}}


def read() -> dict:
    """What is shown: the choice, and the first choice for what is missing or unknown."""
    from tools.graph import settings_ops
    row = settings_ops.read_set_key(EMBLEM_SET_ID, EMBLEM_KEY, org="personal", peers=[])
    kept, known = (row or {}).get("payload") or {}, library()
    icon, color = kept.get("icon"), kept.get("color")
    there = icon in known["paths"] or (icon == PHOTO and photo())
    return {"icon": icon if there else known["default"]["icon"],
            "color": color if color in known["colors"] else known["default"]["color"]}


def write(choice: dict) -> dict:
    from tools.dashboard import org_identity
    from tools.graph import settings_ops
    row = {**read(), **choice}
    settings_ops.write_by_key(EMBLEM_SET_ID, EMBLEM_REVISION, EMBLEM_KEY, row, org="personal")
    org_identity.invalidate_personal_identity()
    return row


def picture(choice: dict) -> str:
    """The emblem as an image address that needs nothing else."""
    known = library()
    color, path = known["colors"][choice["color"]], known["paths"][choice["icon"]]
    ground = f'<path fill="{color["ground"]}" d="M0 0h256v256H0z"/>' if color["ground"] else ""
    place = ' transform="translate(48 48) scale(.625)"' if ground else ""
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">{ground}'
           f'<path fill="{color["ink"]}"{place} d="{path}"/></svg>')
    return "data:image/svg+xml," + quote(svg, safe=" =:/'(),;-.")


def shown() -> str:
    """The address of what stands for the workspace now."""
    choice = read()
    return photo() if choice["icon"] == PHOTO else picture(choice)


def page() -> dict:
    """The choice, and the photo that can be chosen ("" without one)."""
    return {**read(), "photo": photo()}


async def get_emblem(request: Request) -> JSONResponse:
    denied = api_auth.require_global_api_authority(request)
    return denied if denied is not None else JSONResponse(await asyncio.to_thread(page))


async def put_emblem(request: Request) -> JSONResponse:
    denied = api_auth.require_global_api_authority(request)
    if denied is not None:
        return denied
    try:
        body = await request.json()
    except ValueError:
        body = None
    known = library()
    if (not isinstance(body, dict) or not body or set(body) - {"icon", "color"}
            or not all(isinstance(v, str) for v in body.values())
            or body.get("icon", known["default"]["icon"]) not in {*known["paths"], PHOTO}
            or body.get("color", known["default"]["color"]) not in known["colors"]):
        return JSONResponse({"error": "an icon and a color from the list, nothing else"}, status_code=400)
    if body.get("icon") == PHOTO and not await asyncio.to_thread(photo):
        return JSONResponse({"error": "there is no photo in the profile"}, status_code=400)
    return JSONResponse(await asyncio.to_thread(write, body))


routes = [
    Route("/api/personal/emblem", get_emblem, methods=["GET"]),
    Route("/api/personal/emblem", put_emblem, methods=["PUT"]),
]
