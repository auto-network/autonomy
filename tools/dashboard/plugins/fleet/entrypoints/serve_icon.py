"""The Service icon on a session that a published link serves.

The serving counterpart of the browser plugin's globe: a session that is the
bound target (``kind: session``) of an active published Service gets one icon
per link on its card and viewer. Clicking it opens the public origin in a new
tab, through a small operator-only redirect route because session
contributions only carry dashboard-internal hrefs.

The lookup is the cheapest correct one: the callback runs on every session
list render, so it never reads a whole Settings set and never touches the
network. One payload-filtered read per organization (normally zero rows),
then one by-key reservation read per hit. Target rows replicate across the
organization's machines, so only rows naming this machine count (as in the
gateway supervisor). The icon states that the link is published; it makes
no live "being served" claim, because the gateway's status has no change
event that would refresh a stale one.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging

from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse

from tools.dashboard import api_auth


logger = logging.getLogger(__name__)

SERVE_OPEN_PATH = "/api/plugins/fleet/serve/{reservation_id}/open"

_SERVE_SVG = (
    '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="10" cy="10" r="1.75"></circle>'
    '<path d="M6.5 13.5a5 5 0 0 1 0-7M13.5 6.5a5 5 0 0 1 0 7"></path>'
    '<path d="M4 16a8.5 8.5 0 0 1 0-12M16 4a8.5 8.5 0 0 1 0 12"></path>'
    '</svg>'
)
_SERVED_ACCENT = "#34d399"

#: (org, reservation_id) -> session_id for every link this process has shown
#: or seen bound, so an unbind (whose event names only the reservation) can
#: refresh the session that loses its icon.
_known_bindings: dict[tuple[str, str], str] = {}


def _orgs_of(session_ids: list[str]) -> dict[str, list[str]]:
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.org_identity import session_org_slug

    by_org: dict[str, list[str]] = {}
    for session_id in session_ids:
        try:
            row = dashboard_db.get_session(session_id)
        except Exception:
            row = None
        if not row:
            continue
        org = session_org_slug(row)
        if org:
            by_org.setdefault(org, []).append(session_id)
    return by_org


def _active_links(org: str, session_ids: list[str]) -> list[tuple[str, str, str]]:
    """(session_id, reservation_id, origin) for each active session-kind link
    bound to one of *session_ids* in *org* on this machine. A machine that
    cannot identify itself claims nothing."""
    from tools.dashboard import service_publication as sp
    from tools.graph import settings_ops

    # No target_revision: a revision-shaped read skips the SQL narrowing.
    # A V1 row has no ``kind`` and is a session target by definition.
    targets = settings_ops.read_owned_set(
        sp.SERVICE_TARGET_SET_ID, org=org, where_payload={"session_id": session_ids},
    ).members
    if not targets:
        return []
    local = sp._read_local_machine_id()
    if not local:
        return []
    links = []
    for member in targets:
        payload = member.payload if isinstance(member.payload, dict) else {}
        if payload.get("machine_id") != local:
            continue
        if payload.get("kind", sp.SESSION_TARGET_KIND) != sp.SESSION_TARGET_KIND:
            continue
        session_id = payload.get("session_id")
        if session_id not in session_ids:
            continue
        reservation = sp._member_by_key(org, member.key)
        if reservation is None or reservation.payload.get("state") != "active":
            continue
        try:
            origin = "https://" + sp.reservation_hostname_from_payload(reservation.payload)
        except Exception:
            continue
        links.append((session_id, member.key, origin))
    return links


def session_contributions(session_ids: list[str], request) -> dict[str, list[dict]]:
    """A Service icon on each session an active published link serves.
    Operator only: Published Links are operator-only, and an agent session
    must not learn other sessions' public origins."""
    result: dict[str, list[dict]] = {session_id: [] for session_id in session_ids}
    if not api_auth.principal_from_request(request).global_authority:
        return result
    for org, ids in _orgs_of(list(result)).items():
        try:
            links = _active_links(org, ids)
        except Exception:
            logger.debug("fleet: serve icon lookup failed for %s", org, exc_info=True)
            continue
        for session_id, reservation_id, origin in sorted(links):
            _known_bindings[(org, reservation_id)] = session_id
            host = origin.removeprefix("https://")
            result[session_id].append({
                "id": "serve-" + hashlib.sha256(reservation_id.encode()).hexdigest()[:16],
                "kind": "action", "label": "Serving", "title": f"Published at {host}",
                "href": SERVE_OPEN_PATH.format(reservation_id=reservation_id) + f"?org={org}",
                "icon_svg": _SERVE_SVG, "accent": _SERVED_ACCENT,
                "hard_reload": True, "new_tab": True,
            })
    return result


def _origin_for(org: str, reservation_id: str) -> str | None:
    from tools.dashboard import service_publication as sp

    try:
        sp.validate_reservation_key(reservation_id)
        reservation = sp._member_by_key(org, reservation_id)
    except Exception:
        return None
    if reservation is None or reservation.payload.get("state") != "active":
        return None
    return "https://" + sp.reservation_hostname_from_payload(reservation.payload)


async def open_served(request: Request):
    """302 to the public origin of an active published link (operator only)."""
    refusal = api_auth.require_global_api_authority(request)
    if refusal is not None:
        return refusal
    org = request.query_params.get("org") or ""
    reservation_id = request.path_params.get("reservation_id") or ""
    origin = await asyncio.to_thread(_origin_for, org, reservation_id) if org else None
    if origin is None:
        return JSONResponse({"error": "no active published link"}, status_code=404)
    return RedirectResponse(origin, status_code=302)


# ── live refresh ──────────────────────────────────────────────────────


def _session_bound_to(org: str, reservation_id: str) -> str | None:
    from tools.dashboard import service_publication as sp

    try:
        target = sp._target_member_by_key(org, reservation_id)
    except Exception:
        return None
    session_id = target.payload.get("session_id") if target is not None else None
    return session_id if isinstance(session_id, str) and session_id else None


async def _refresh_on_changes() -> None:
    """Push a session-contributions refresh when a target is bound, rebound
    or unbound, or its reservation changes state. ``setting.changed`` names
    only the reservation key, so the last-known binding (``_known_bindings``)
    names the session a link was taken away from."""
    from tools.dashboard import service_publication as sp
    from tools.dashboard.event_bus import event_bus
    from tools.dashboard.plugin_api.session_contributions import SESSION_CONTRIBUTIONS_TOPIC

    watched = {sp.SERVICE_TARGET_SET_ID, sp.NAMESPACE_RESERVATION_SET_ID}
    queue = event_bus.subscribe(client_id="fleet-serve-icon")
    try:
        while True:
            topic, data, _sequence = await queue.get()
            if (
                topic != "setting.changed" or not isinstance(data, dict)
                or data.get("set_id") not in watched
                or not data.get("org") or not data.get("key")
            ):
                continue
            ref = (str(data["org"]), str(data["key"]))
            current = await asyncio.to_thread(_session_bound_to, *ref)
            previous = _known_bindings.pop(ref, None)
            if current:
                _known_bindings[ref] = current
            for session_id in {s for s in (previous, current) if s}:
                try:
                    await event_bus.broadcast(
                        SESSION_CONTRIBUTIONS_TOPIC, {"session_id": session_id}, dedup=False,
                    )
                except Exception:
                    logger.debug("fleet: serve icon refresh failed", exc_info=True)
    finally:
        event_bus.unsubscribe(queue)


def tasks():
    return [_refresh_on_changes]
