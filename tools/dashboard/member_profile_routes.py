"""Your own member profile in one organization (``autonomy.org.member-profile#1``).

The profile sheet's per-organization Profile row (auto-334wu) reads and edits
the row :mod:`tools.dashboard.member_directory` keeps for this machine's
operator: the name, byline and photo they present in THAT organization,
separate from Personal and from every other organization.

    GET    /api/orgs/{slug}/member-profile          the row, or the Personal default
    PUT    /api/orgs/{slug}/member-profile          {display_name?, byline?}
    POST   /api/orgs/{slug}/member-profile/avatar   multipart avatar + crop
    DELETE /api/orgs/{slug}/member-profile/avatar   clear the photo

The row is keyed by the operator's persona in the organization, the one the
storage-delegate index records for its ledger. A write is signed by that
delegate (settings_ops' installed signer); without the delegate the row would
be unsigned and every other member's store refuses it, so the routes refuse
instead. Refusals carry catalog messages (operator_messages).
"""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth, member_directory
from tools.dashboard.operator_messages import message

_LOG = logging.getLogger(__name__)


class _Refused(Exception):
    def __init__(self, status: int, code: str, item: dict):
        super().__init__(code)
        self.status, self.code, self.item = status, code, item

    def response(self) -> JSONResponse:
        return JSONResponse({"ok": False, "code": self.code, "messages": [self.item]},
                            status_code=self.status)


def _persona(slug: str) -> str:
    """The operator's member persona in *slug*, from the storage-delegate
    index (public metadata; nothing secret is opened)."""
    from tools.dashboard import org_storage_delegate

    try:
        metadata = org_storage_delegate.prepare(slug)["delegate_metadata"]
    except Exception:
        metadata = {}
    persona = metadata.get("persona_pub") if isinstance(metadata, dict) else None
    if not isinstance(persona, str) or not persona:
        raise _Refused(404, "no-persona", message("member_profile.no_persona", org=slug))
    return persona


def _require_signer(slug: str) -> None:
    from tools.dashboard import org_storage_delegate

    if org_storage_delegate.signing_context(slug) is None:
        raise _Refused(409, "signer-unavailable",
                       message("member_profile.signer_unavailable", org=slug))


def _current(slug: str, persona: str) -> dict | None:
    from tools.graph import settings_ops
    from tools.graph.schemas.org_member_profile import MEMBER_PROFILE_SET_ID

    try:
        row = settings_ops.read_set_key(MEMBER_PROFILE_SET_ID, persona, org=slug)
    except Exception:
        row = None
    payload = (row or {}).get("payload")
    return dict(payload) if isinstance(payload, dict) else None


def _serialize(slug: str, persona: str, payload: dict | None, *, persisted: bool) -> dict:
    payload = payload or {}
    avatar = member_directory.avatar_ref(payload.get("avatar"))
    return {
        "organization": slug,
        "persona_pub": persona,
        "persisted": persisted,
        "display_name": payload.get("display_name") or "",
        "byline": payload.get("byline") or "",
        "avatar": avatar,
        "avatar_url": f"/api/attachment/{avatar}?org={slug}" if avatar else "",
        "color": payload.get("color") or "",
    }


def _base(slug: str, persona: str) -> dict:
    """What an edit starts from: your row, or with none yet the Personal
    presentation the organization would first receive (member_directory,
    photo copied into the organization) — the values GET showed."""
    current = _current(slug, persona)
    if current is not None:
        return current
    return member_directory.presentation_from_personal_profile(slug) or {}


def _require_name(payload: dict) -> None:
    if not member_directory._clean(payload.get("display_name"), member_directory.NAME_MAX):
        raise _Refused(400, "name-required", message("member_profile.name_required"))


def _write(slug: str, persona: str, payload: dict) -> None:
    _require_name(payload)
    member_directory.write_row(slug, persona, payload)


async def get_member_profile(request: Request) -> JSONResponse:
    """Your row in the organization; with none yet, the Personal profile as
    the organization would first receive it, unpersisted."""
    refusal = api_auth.require_global_api_authority(request)
    if refusal is not None:
        return refusal
    slug = request.path_params["slug"]

    def _read() -> dict:
        persona = _persona(slug)
        current = _current(slug, persona)
        if current is not None:
            return _serialize(slug, persona, current, persisted=True)
        from tools.dashboard import personal_profile

        profile = personal_profile.get_effective_profile() or {}
        shown = _serialize(slug, persona, {
            "display_name": profile.get("display_name") or "",
            "byline": profile.get("biography") or "",
        }, persisted=False)
        photo = member_directory.avatar_ref(profile.get("avatar_attachment_id"))
        if photo:
            # Not copied until the first write; shown from Personal meanwhile.
            shown["avatar_url"] = f"/api/attachment/{photo}?org=personal"
        return shown

    try:
        return JSONResponse({"ok": True, "profile": await asyncio.to_thread(_read)})
    except _Refused as refused:
        return refused.response()


async def put_member_profile(request: Request) -> JSONResponse:
    """Merge ``display_name`` and/or ``byline`` into your row; the photo and
    every omitted field are kept."""
    refusal = api_auth.require_global_api_authority(request)
    if refusal is not None:
        return refusal
    slug = request.path_params["slug"]
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or not ({"display_name", "byline"} & set(body)) \
            or set(body) - {"display_name", "byline"}:
        return JSONResponse({"ok": False, "code": "bad-request",
                             "error": "send display_name and/or byline only"},
                            status_code=400)

    def _update() -> dict:
        persona = _persona(slug)
        _require_signer(slug)
        payload = _base(slug, persona)
        for field in ("display_name", "byline"):
            if field in body:
                payload[field] = body[field] if isinstance(body[field], str) else ""
        _write(slug, persona, payload)
        return _serialize(slug, persona, _current(slug, persona), persisted=True)

    try:
        return JSONResponse({"ok": True, "profile": await asyncio.to_thread(_update)})
    except _Refused as refused:
        return refused.response()


async def post_member_avatar(request: Request) -> JSONResponse:
    """Normalize a photo (the shared profile_image seam, as the Personal and
    organization-icon routes do) and store it in THIS organization's
    attachment store as your row's avatar."""
    refusal = api_auth.require_global_api_authority(request)
    if refusal is not None:
        return refusal
    slug = request.path_params["slug"]
    from tools.dashboard import identity_routes, profile_image

    try:
        body = await identity_routes._read_bounded_body(
            request, identity_routes._max_avatar_request_bytes())
    except identity_routes._RequestTooLarge:
        return JSONResponse({"ok": False, "code": "request_too_large",
                             "error": "the upload exceeds the accepted size bound"},
                            status_code=413)
    try:
        avatar_bytes, crop_text = identity_routes._parse_avatar_multipart(
            request.headers.get("content-type", ""), body)
        crop = json.loads(crop_text) if crop_text is not None else None
    except Exception:
        return JSONResponse({"ok": False, "code": "bad_request",
                             "error": "multipart avatar and JSON crop required"},
                            status_code=400)
    if avatar_bytes is None or crop is None:
        return JSONResponse({"ok": False, "code": "bad_request",
                             "error": "multipart avatar and JSON crop required"},
                            status_code=400)

    def _store() -> dict:
        from tools.graph import ops as graph_ops

        persona = _persona(slug)
        _require_signer(slug)
        payload = _base(slug, persona)
        _require_name(payload)  # refuse before an attachment exists
        # Normalize first: a bad image or crop never creates an attachment.
        processed = profile_image.process_profile_image(avatar_bytes, crop)
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".webp") as tmp:
                tmp.write(processed.canonical_webp)
                tmp_path = tmp.name
            att = graph_ops.attach_file(tmp_path, org=slug, alt_text="Member profile photo",
                                        original_filename="profile-avatar.webp")
        finally:
            identity_routes._safe_unlink(tmp_path)
        payload["avatar"] = att["id"]
        _write(slug, persona, payload)
        return _serialize(slug, persona, _current(slug, persona), persisted=True)

    try:
        return JSONResponse({"ok": True, "profile": await asyncio.to_thread(_store)})
    except _Refused as refused:
        return refused.response()
    except profile_image.ProfileImageError as exc:
        return JSONResponse({"ok": False, "code": exc.code, "error": str(exc)},
                            status_code=400)
    except Exception:
        _LOG.exception("member profile photo upload failed for %s", slug)
        return JSONResponse({"ok": False, "code": "store_failed",
                             "error": "the photo could not be stored"}, status_code=500)


async def delete_member_avatar(request: Request) -> JSONResponse:
    """Clear your row's photo; the immutable attachment is not deleted."""
    refusal = api_auth.require_global_api_authority(request)
    if refusal is not None:
        return refusal
    slug = request.path_params["slug"]

    def _clear() -> dict:
        persona = _persona(slug)
        _require_signer(slug)
        payload = _base(slug, persona)
        payload["avatar"] = ""
        _write(slug, persona, payload)
        return _serialize(slug, persona, _current(slug, persona), persisted=True)

    try:
        return JSONResponse({"ok": True, "profile": await asyncio.to_thread(_clear)})
    except _Refused as refused:
        return refused.response()


ROUTES = [
    Route("/api/orgs/{slug}/member-profile", get_member_profile, methods=["GET"]),
    Route("/api/orgs/{slug}/member-profile", put_member_profile, methods=["PUT"]),
    Route("/api/orgs/{slug}/member-profile/avatar", post_member_avatar, methods=["POST"]),
    Route("/api/orgs/{slug}/member-profile/avatar", delete_member_avatar, methods=["DELETE"]),
]
