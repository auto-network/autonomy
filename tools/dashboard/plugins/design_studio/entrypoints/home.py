"""The home screen of the designs: the designs of all the operator's computers.

``GET /api/design-studio/home`` answers with
``{designs: [...], offline: [{machine, last_seen_at, outdated}]}``.
A design holds ``design_id, organization, title, kind, status`` (active or
archived), ``form_factor, latest_revision_id, revision_count,
latest_created_at, shared, session {name, label, live, working}, machine`` (''
for one of this computer) and ``picture {wide, phone}``, or null.

Each computer answers for itself (``/home/local``): only it knows its designs
and whether their sessions are at work. One that doesn't answer is named, and
the others' designs are shown all the same. *outdated*: it did answer, but its
version doesn't have this list yet.

A session gets the designs of its own organization on this computer, and nothing
about the other computers. The session that made a design is named to it only
when it may see that session.
"""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth, design_lifecycle, remote_api, session_visibility
from tools.dashboard.org_identity import session_org_slug
from tools.dashboard.plugins.design_studio.entrypoints import api as catalog

logger = logging.getLogger(__name__)

AT_WORK = ("thinking", "tool_running")
ENDED = ("ENDED", "FAILED")
#: A session that paused less than this ago is still at work. Its design would
#: jump between two places of the page at every pause otherwise.
PAUSE_S = 600
PEER_TIMEOUT_S = 3.0
#: How long another computer's answer is good for.
KEEP_S = 30.0
#: What `_ask` returns for a computer that is there and has no such list.
OUTDATED = "outdated"
_kept: dict[str, tuple[float, list[dict]]] = {}


def _refused() -> JSONResponse:
    return JSONResponse({"error": "these designs are the operator's"}, status_code=403)


def _iso(value: object) -> str:
    at = design_lifecycle.parse_created_at(value)
    return at.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if at else ""


def _sessions(names: set[str]) -> dict[str, dict]:
    """The session table's rows of *names*."""
    from tools.dashboard.dao import dashboard_db

    found: dict[str, dict] = {}
    listed = sorted(names)
    for start in range(0, len(listed), 500):
        some = listed[start:start + 500]
        for row in dashboard_db.get_conn().execute(
                "SELECT * FROM tmux_sessions "
                f"WHERE tmux_name IN ({','.join('?' * len(some))})", some):
            found[row["tmux_name"]] = dict(row)
    return found


def _session(name: str, said: str, row: dict | None, now: float) -> dict:
    live = row is not None and row.get("state") not in ENDED
    working = live and (row.get("attention") in AT_WORK or now - float(row.get("last_activity") or 0) < PAUSE_S)
    return {"name": name, "label": ((row or {}).get("label") or "").strip() or said or name, "live": live, "working": working}


def _may_see(reader: api_auth.ApiPrincipal, row: dict | None) -> bool:
    """Whether a session may be told of the session of *row*."""
    return row is not None and session_org_slug(row) == reader.org and not session_visibility.of_another_person(reader, row)


def here(now: float | None = None, reader: api_auth.ApiPrincipal | None = None) -> list[dict]:
    """This computer's designs, as the page wants them: all, or what the session
    *reader* may see."""
    now = time.time() if now is None else now
    series = [s for s in catalog._all_series() if reader is None or (reader.org and s.get("org") == reader.org)]
    names = {str(s["creator_session_id"]).partition("@")[0] for s in series if s.get("creator_session_id")}
    try:
        rows = _sessions(names)
    except Exception:  # noqa: BLE001 — the designs are there without their sessions' state
        logger.warning("design home: the sessions could not be read", exc_info=True)
        rows = {}
    out = []
    for s in series:
        name = str(s.get("creator_session_id") or "").partition("@")[0]
        by = _session(name, str(s.get("creator_session_label") or ""), rows.get(name), now)
        if reader is not None and not _may_see(reader, rows.get(name)):
            by = {"name": "", "label": "", "live": False, "working": False}
        wide, phone = s.get("thumbnail_url") or "", s.get("phone_url") or ""
        out.append({
            "design_id": s["design_id"], "organization": s.get("org") or "personal", "title": s["title"],
            "kind": s.get("kind") or "design", "status": "active" if s["status"] == "pending" else "archived",
            "form_factor": s.get("form_factor") or "", "latest_revision_id": s["latest_revision_id"],
            "revision_count": s["revision_count"], "latest_created_at": _iso(s["latest_created_at"]), "shared": bool(s.get("shared")),
            "session": by, "machine": "",
            "picture": {"wide": wide, "phone": phone or wide} if wide else None,
        })
    return out


@remote_api.remote(remote_api.FLEET)
async def get_home_local(request: Request) -> JSONResponse:
    """GET /api/design-studio/home/local: this computer's part."""
    if not api_auth.principal_from_request(request).global_authority:
        return _refused()
    return JSONResponse({"designs": await asyncio.to_thread(here)})


def _of(designs: list[dict], machine: str) -> list[dict]:
    """Another computer's designs: named after it, and their pictures fetched from it."""
    def there(url: str) -> str:
        return url + ("&" if "?" in url else "?") + "_machine=" + quote(machine, safe="")

    return [{**d, "machine": machine, "picture": {k: there(v) for k, v in d["picture"].items()} if d.get("picture") else None}
            for d in designs]


async def _ask(machine: dict, fresh: bool) -> list[dict] | str | None:
    """The designs of another computer, OUTDATED, or None when it doesn't answer."""
    pub, label = machine["machine_pub"], machine["label"]
    at, designs = _kept.get(pub, (float("-inf"), []))
    if not fresh and time.monotonic() - at < KEEP_S:
        return designs
    try:
        status, data, record = await asyncio.wait_for(remote_api.call_json(
            (remote_api.FLEET, pub), "GET", "/api/design-studio/home/local", timeout=PEER_TIMEOUT_S), PEER_TIMEOUT_S + .5)
        if status in (403, 404) or (record or {}).get("refusal") in (remote_api.ROUTE_NOT_REMOTE, remote_api.SCOPE_REFUSED):
            return OUTDATED
        if status != 200:
            raise RuntimeError(f"HTTP {status}")
        designs = _of(data["designs"], label)
    except Exception as exc:  # noqa: BLE001 — away, too slow, or a version without this route
        logger.info("design home: %s did not answer: %s", label, exc or type(exc).__name__)
        return None
    _kept[pub] = (time.monotonic(), designs)
    return designs


def merge(parts: list[list[dict]]) -> list[dict]:
    """Every design once: where two computers have it, the one with the newest
    version. With the same version on both, the archived one, so that nothing put
    away comes back by itself."""
    def weight(d: dict) -> tuple[str, bool]:
        return d["latest_created_at"], d["status"] == "archived"

    best: dict[str, dict] = {}
    for d in (d for part in parts for d in part):
        if d["design_id"] not in best or weight(d) > weight(best[d["design_id"]]):
            best[d["design_id"]] = d
    return list(best.values())


def _others() -> tuple[list[dict], dict[str, int]]:
    from tools.dashboard import fleet_machines, session_presence

    try:
        return fleet_machines.other_machines(), session_presence._peer_last_success_s()
    except LookupError:
        return [], {}


async def get_home(request: Request) -> JSONResponse:
    """GET /api/design-studio/home[?fresh=1]: *fresh* asks the others again."""
    reader = api_auth.principal_from_request(request)
    if not reader.global_authority:
        if not reader.org_bound:
            return _refused()
        return JSONResponse({"designs": await asyncio.to_thread(here, None, reader), "offline": []}, headers={"Cache-Control": "no-store"})
    others, last = await asyncio.to_thread(_others)
    fresh = request.query_params.get("fresh") == "1"
    mine, *theirs = await asyncio.gather(asyncio.to_thread(here), *(_ask(m, fresh) for m in others))
    offline = [{"machine": m["label"], "last_seen_at": datetime.fromtimestamp(last[m["machine_pub"]], timezone.utc)
                .strftime("%Y-%m-%dT%H:%M:%SZ") if last.get(m["machine_pub"]) else None, "outdated": got == OUTDATED}
               for m, got in zip(others, theirs) if not isinstance(got, list)]
    body: dict[str, Any] = {"designs": merge([mine, *(got for got in theirs if isinstance(got, list))]), "offline": offline}
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


ROUTES = [
    Route("/api/design-studio/home", get_home, methods=["GET"]),
    Route("/api/design-studio/home/local", get_home_local, methods=["GET"]),
]
