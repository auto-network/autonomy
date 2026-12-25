"""HTTP surface of the ``mission`` plugin.

Screens are complete documents rendered from the plugin's own settings
sets with the task payload baked in; all interactivity is plain
same-origin fetch against these routes. The plugin serves trusted
templates, so there is no chrome-mediated control mounting, and (v1,
by decision) no relay serving.

Authentication is the substrate's: plugin routes are wrapped in
default-deny auth by the route builder; identity middleware supplies
the trusted organization scope — no org ever arrives in a path or body.
"""
from __future__ import annotations

import asyncio

from starlette.requests import Request
from starlette.responses import (
    HTMLResponse,
    JSONResponse,
    StreamingResponse,
)
from starlette.routing import Route

from tools.dashboard.api_auth import (
    ApiPrincipalKind,
    organization_scope_from_request,
    principal_from_request,
)
from tools.dashboard.plugins.mission import bridge, compose, writes
from tools.dashboard.plugins.mission.entrypoints.schemas import (
    MISSION_SET_ID,
    PILLAR_SET_ID,
)
from tools.graph.schemas.registry import SchemaValidationError


def _org_scopes(request: Request) -> list[str]:
    """The org databases this caller's reads may span.

    An org-bound session reads its own org. A dashboard operator or
    local host session with no explicit org selection holds global
    authority — for them the honest answer is every org, aggregated
    (the same shape the legacy mission list serves), not the personal
    database that a literal None scope would resolve to.
    """
    org = organization_scope_from_request(request)
    if org:
        return [org]
    if principal_from_request(request).global_authority:
        try:
            from tools.graph.cross_org import list_org_slugs
            return [o for o in list_org_slugs() if o != "personal"]
        except Exception:
            return []
    return []


def _operator_persona(org: str | None) -> str | None:
    """Who the operator is in *org*: the persona its members know them by, from
    their own record of it (org_ops.own_row_in), never one of another
    organization. Names and pictures are found by it (compose.load_directory).
    None when they have no record of it."""
    if not org:
        return None
    try:
        from tools.graph import org_ops
        row = org_ops.own_row_in(org)
    except Exception:
        return None
    return row[1] if row else None


def _identity(request: Request, org: str | None = None) -> str:
    """Attribution identity from the API boundary, never the body.

    An org session: its readable session name. The operator: their org
    member persona public key — the same identity the signed-settings
    envelope will stamp as terminal_persona, resolved to their chosen
    per-org display name and icon at render. "operator" only when the
    org has no persona ceremony recorded.
    """
    principal = principal_from_request(request)
    if principal.kind is ApiPrincipalKind.OPERATOR_COOKIE             or (principal.global_authority and not principal.subject):
        return _operator_persona(org) or "operator"
    if principal.subject:
        return principal.subject
    return "unknown"


async def _text_body(request: Request) -> str | None:
    try:
        body = await request.json()
    except Exception:
        return None
    text = (body or {}).get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    return text.strip()


def _refused(exc: Exception) -> JSONResponse:
    status = 400 if isinstance(exc, (writes.WriteRefused,
                                     SchemaValidationError)) else 500
    return JSONResponse({"error": str(exc)}, status_code=status)


async def list_missions(request: Request) -> JSONResponse:
    """Every mission visible to the caller: org-bound sessions see their
    org; the operator sees all orgs aggregated."""
    from tools.graph import ops as graph_ops
    rows = []
    for org in _org_scopes(request):
        try:
            members = graph_ops.read_set(MISSION_SET_ID, org=org, peers=[])
        except Exception:
            continue
        for m in members:
            row = {"mission_id": m.key, "org": org, **dict(m.payload)}
            try:
                row["activity"] = compose.activity_summary(org, m.key)
            except Exception:
                row["activity"] = None
            rows.append(row)
    # Lifecycle groups first (active, paused, complete), recency within
    # each — the many-missions ordering the homepage renders directly.
    order = {"active": 0, "paused": 1, "complete": 2}
    rows.sort(key=lambda r: (
        order.get(r.get("status") or "active", 0),
        -(((r.get("activity") or {}).get("last_at")) or 0),
        r.get("name") or ""))
    return JSONResponse({"missions": rows})


def _owning_org(request: Request, mission_id: str) -> str | None:
    for org in _org_scopes(request):
        try:
            if compose.load_mission(org, mission_id) is not None:
                return org
        except Exception:
            continue
    return None


async def list_pillars(request: Request) -> JSONResponse:
    """The mission's pillars in declared order: ``{pillars: [...]}``."""
    org = _owning_org(request, request.path_params["mission_id"])
    return JSONResponse({"pillars": compose.load_pillars(
        org, request.path_params["mission_id"]) if org else []})


async def list_items(request: Request) -> JSONResponse:
    """Viewer-shaped items; ``?pillar=<id>`` narrows to one surface."""
    org = _owning_org(request, request.path_params["mission_id"])
    items = compose.load_items(org, request.path_params["mission_id"]) \
        if org else []
    pillar = request.query_params.get("pillar")
    if pillar:
        items = [i for i in items if i["surface_id"] == pillar]
    return JSONResponse({"items": items})


async def list_tasks(request: Request) -> JSONResponse:
    """The bead-bridge payload: ``{tasks: {pillar_id: [...]}}``."""
    mission_id = request.path_params["mission_id"]
    org = _owning_org(request, mission_id)
    pillars = compose.load_pillars(org, mission_id) if org else []
    # Off the loop: the bridge may run bd on the machine holding the
    # tracker, which waits on this loop (bridge._bd).
    bridge.bind_loop(asyncio.get_running_loop())
    return JSONResponse(
        {"tasks": await asyncio.to_thread(compose.load_beads, org, mission_id, pillars)})


async def ops_data(request: Request) -> JSONResponse:
    from tools.dashboard.plugins.mission.ops import load_ops
    mission_id = request.path_params["mission_id"]
    org = await asyncio.to_thread(_owning_org, request, mission_id)
    if org is None:
        return JSONResponse({"error": "unknown mission"}, status_code=404)
    bridge.bind_loop(asyncio.get_running_loop())
    return JSONResponse(await asyncio.to_thread(load_ops, org, mission_id),
                        headers={"Cache-Control": "no-store"})


async def ops_screen(request: Request) -> HTMLResponse:
    from pathlib import Path
    mission_id = request.path_params["mission_id"]
    org = await asyncio.to_thread(_owning_org, request, mission_id)
    if org is None:
        return JSONResponse({"error": "unknown mission"}, status_code=404)
    root = Path(__file__).resolve().parent.parent
    doc = (root / "ops.html").read_text(encoding="utf-8")
    doc = doc.replace("__OPS_SCRIPT__", (root / "ops.js").read_text(encoding="utf-8"))
    doc = doc.replace("__OPS_CONFIG__", compose._blob({"mission_id": mission_id, "org": org}))
    return HTMLResponse(doc, headers={"Cache-Control": "no-store"})


async def task_detail(request: Request) -> JSONResponse:
    """Detail for the beads a reader opened: ``?ids=a,b,c``.

    The screen bakes only the task summary; description, close reason
    and bd comments come from here, per sheet. The bd subprocesses run
    off the event loop so a slow tracker never stalls other requests.
    """
    mission_id = request.path_params["mission_id"]
    ids = [s.strip() for s in (request.query_params.get("ids") or "")
           .split(",") if s.strip()]
    org = _owning_org(request, mission_id) if ids else None
    if not org:
        return JSONResponse({"tasks": {}})
    from starlette.concurrency import run_in_threadpool
    bridge.bind_loop(asyncio.get_running_loop())
    detail = await run_in_threadpool(
        bridge.load_task_detail, mission_id, ids, org)
    return JSONResponse({"tasks": detail})


async def get_chat(request: Request) -> JSONResponse:
    """One pillar's chat log: ``{entries: [...]}``."""
    pp = request.path_params
    org = _owning_org(request, pp["mission_id"])
    logs = compose.load_chat(org, pp["mission_id"]) if org else {}
    return JSONResponse({"entries": logs.get(pp["pillar_id"], [])})


async def mission_screen(request: Request):
    """The complete mission document. ``?pillar=<id>`` opens focused.

    ``?progress=1`` streams stage markers ahead of the document so the
    loading interstitial can narrate the compose (settings counts, bead
    bridge) on the same round trip — no separate progress endpoint.
    """
    mission_id = request.path_params["mission_id"]
    org = _owning_org(request, mission_id)
    focus = request.query_params.get("pillar")
    bridge.bind_loop(asyncio.get_running_loop())
    if org and request.query_params.get("progress"):
        if compose.load_mission(org, mission_id) is None:
            return JSONResponse({"error": "unknown mission"},
                                status_code=404)
        # identity encoding is load-bearing: GZipMiddleware skips
        # responses that already declare one. Under gzip, zlib sits on
        # the tiny stage markers until the deflate buffer fills — the
        # browser would receive the whole narration at once, defeating
        # the streaming interstitial (curl streamed; browsers did not).
        return StreamingResponse(
            compose.render_stages(org, mission_id, focus),
            media_type="text/html",
            headers={"Content-Encoding": "identity"})
    doc = (await asyncio.to_thread(compose.render_screen, org, mission_id, focus)
           if org else None)
    if doc is None:
        return JSONResponse({"error": "unknown mission"}, status_code=404)
    return HTMLResponse(doc)


def _item_link(mission_id: str, pillar_id: str, item_id: str) -> str:
    """The operator-facing deep link to one item.

    ``/mission/<uuid>#item=<pillar>:<item-id>`` opens that item (a
    question or decision on its own page). Relative, so it opens on
    whichever dashboard the operator uses: missions are replicated
    Settings, and an absolute link to this machine's origin did not open
    from the operator's other machines (2026-11-27).
    """
    from urllib.parse import quote
    return (f"/mission/{quote(mission_id)}#item="
            f"{quote(pillar_id + ':' + item_id, safe=':')}")


async def put_item(request: Request) -> JSONResponse:
    """Create or fully rewrite one item; the schema is the gate."""
    pp = request.path_params
    org = _owning_org(request, pp["mission_id"]) \
        or organization_scope_from_request(request)
    try:
        payload = await request.json()
        if not isinstance(payload, dict):
            raise writes.WriteRefused("payload must be an object")
        writes.upsert_item(org, pp["mission_id"], pp["pillar_id"],
                           pp["item_id"], payload)
    except Exception as exc:                      # noqa: BLE001
        return _refused(exc)
    return JSONResponse({"ok": True, "url": _item_link(
        pp["mission_id"], pp["pillar_id"], pp["item_id"])})


async def post_state(request: Request) -> JSONResponse:
    """Checkpoint transition: history appended, confirmation stamped."""
    pp = request.path_params
    org = _owning_org(request, pp["mission_id"])
    try:
        body = await request.json()
        item = writes.transition(
            org, pp["mission_id"], pp["pillar_id"], pp["item_id"],
            to_state=str((body or {}).get("state") or ""),
            by=_identity(request, org),
            at=(body or {}).get("at"),
            turn=(body or {}).get("turn"))
    except Exception as exc:                      # noqa: BLE001
        return _refused(exc)
    return JSONResponse({"ok": True, "state": item["state"],
                         "url": _item_link(pp["mission_id"], pp["pillar_id"],
                                           pp["item_id"])})


def _address_here(seat: str) -> str:
    """The stored form of the session a seat names: its bare name when it
    runs on this machine, ``name@<machine_pub>`` when it runs on another
    (session_control_client.canonical_address: a machine typed by key, key
    prefix or display name resolves through the roster). A bare seat is
    this machine's session; a machine nothing resolves is kept as given."""
    seat = str(seat or "")
    if "@" not in seat:
        return seat
    from tools.dashboard import session_control_client

    return session_control_client.canonical_address(seat) or seat


def _session_index() -> dict[str, dict]:
    """``{address: {label, live}}`` for the sessions a seat can name, keyed
    as :func:`_address_here` returns them: this machine's by bare name,
    other machines' by ``name@<machine_pub>`` from the synced presence rows
    (live while their machine is reachable)."""
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db

    live = {r.get("tmux_name") for r in dashboard_db.get_live_sessions()}
    index: dict[str, dict] = {}
    for row in dashboard_db.get_all_sessions():
        name = row.get("tmux_name") or ""
        if name:
            index[name] = {"label": row.get("label") or "", "live": name in live}
    for row in session_presence.remote_status_rows():
        name = row["tmux_name"].rpartition("@")[0]
        index[f"{name}@{row['machine_pub']}"] = {
            "label": row.get("label") or "", "live": bool(row.get("reachable"))}
    return index


def _coordinator_of(org: str | None, mission_id: str,
                    pillar_id: str) -> str:
    pillars = compose.load_pillars(org, mission_id)
    me = next((x for x in pillars if x["pillar_id"] == pillar_id), None)
    return _address_here((me or {}).get("coordinator_session") or "")


def _not_relayed(text: str) -> dict:
    """What the answer adds when *text* is stored and no session is sent it."""
    from tools.dashboard.crosstalk_delivery import CLOSES_BLOCK, closes_block
    return {"not_relayed": CLOSES_BLOCK} if closes_block(text) else {}


async def _may_reach(request: Request, by: str, target: str) -> bool:
    """Whether what *request* wrote may be sent to the session *target* of a
    mission's record: a plain session name, with a machine or without, and
    for a session's own token one it reaches by CrossTalk."""
    from tools.dashboard import server
    from tools.graph.schemas.personal_session_presence import is_tmux_name

    if not is_tmux_name(target.partition("@")[0]):
        return False
    return not principal_from_request(request).org_bound or not await asyncio.to_thread(
        server._crosstalk_hidden, request, by, target)


async def _relay_to_coordinator(request: Request, org: str | None, mission_id: str,
                                pillar_id: str, by: str,
                                note: str) -> bool:
    """Best-effort CrossTalk to the pillar's coordinator (storage always
    precedes delivery; a failed relay never loses the write)."""
    try:
        target = _coordinator_of(org, mission_id, pillar_id)
        if not target or target == by or not await _may_reach(request, by, target):
            return False
        from tools.dashboard.crosstalk_delivery import closes_block, deliver_from_chat
        if closes_block(note):
            return False
        out = await deliver_from_chat(by, target, note)
        return bool(out.get("delivered"))
    except Exception:                             # noqa: BLE001
        return False


async def _relay_to_asker(request: Request, org: str | None, mission_id: str,
                          pillar_id: str, item: dict | None, by: str,
                          note: str) -> bool:
    """Best-effort CrossTalk to the session that asked a question.

    Questions are often asked by a session other than the pillar's
    coordinator (a reviewer, a builder); without this, a reply or answer
    reached the coordinator and never the asker. Only a known session is
    messaged: a member's ``asked_by`` is a persona key, not an address.
    The coordinator is skipped here because the coordinator relay already
    delivered to it.
    """
    try:
        if (item or {}).get("kind") != "question":
            return False
        asker = _address_here((item or {}).get("asked_by") or "")
        if not asker or asker == by:
            return False
        if asker == _coordinator_of(org, mission_id, pillar_id) or not await _may_reach(request, by, asker):
            return False
        from tools.dashboard.dao import dashboard_db
        if "@" not in asker and not await asyncio.to_thread(
                dashboard_db.session_exists, asker):
            return False
        from tools.dashboard.crosstalk_delivery import closes_block, deliver_from_chat
        if closes_block(note):
            return False
        out = await deliver_from_chat(by, asker, note)
        return bool(out.get("delivered"))
    except Exception:                             # noqa: BLE001
        return False


def _entry_route(fn, what: str = "entry", **fixed):
    async def handler(request: Request) -> JSONResponse:
        pp = request.path_params
        org = _owning_org(request, pp["mission_id"])
        text = await _text_body(request)
        if text is None:
            return JSONResponse({"error": "text required"}, status_code=400)
        by = _identity(request, org)
        try:
            item = fn(org, pp["mission_id"], pp["pillar_id"], pp["item_id"],
                      text=text, by=by, **fixed)
        except Exception as exc:                  # noqa: BLE001
            return _refused(exc)
        # The chat route always relayed; item entries silently did not —
        # a question reply reached the record but never the coordinator
        # (found live by the operator on the first cross-org mission).
        link = _item_link(pp["mission_id"], pp["pillar_id"], pp["item_id"])
        relayed = await _relay_to_coordinator(
            request, org, pp["mission_id"], pp["pillar_id"], by,
            f"[mission {what} \u00b7 {pp['pillar_id']}] "
            f"on item {pp['item_id']}: {text}\n"
            f"View: [{link}]({link})")
        asker_notified = await _relay_to_asker(
            request, org, pp["mission_id"], pp["pillar_id"], item, by,
            f"[mission {what} \u00b7 {pp['pillar_id']}] "
            f"on your question {pp['item_id']}: {text}\n"
            f"Reply with: graph mission reply {pp['mission_id']} "
            f"{pp['pillar_id']} {pp['item_id']} \"...\"\n"
            f"View: [{link}]({link})")
        return JSONResponse({"ok": True, "relayed": relayed,
                             "asker_notified": asker_notified, "url": link,
                             **_not_relayed(text)})
    return handler


async def post_chat(request: Request) -> JSONResponse:
    """One message into the pillar's untracked log."""
    pp = request.path_params
    org = _owning_org(request, pp["mission_id"])
    text = await _text_body(request)
    if text is None:
        return JSONResponse({"error": "text required"}, status_code=400)
    by = _identity(request, org)
    try:
        entries = writes.add_chat(org, pp["mission_id"], pp["pillar_id"],
                                  text=text, by=by)
    except Exception as exc:                      # noqa: BLE001
        return _refused(exc)
    # Storage precedes delivery, and delivery is best-effort: the pillar's
    # coordinator hears about the message over CrossTalk when one is
    # declared and live; a failed relay never loses the message.
    relayed = await _relay_to_coordinator(
        request, org, pp["mission_id"], pp["pillar_id"], by,
        f"[mission chat \u00b7 {pp['pillar_id']}] {text}\n"
        f"Reply with: graph mission chat {pp['mission_id']} "
        f"{pp['pillar_id']} \"...\"")
    return JSONResponse({"ok": True, "entries": entries, "relayed": relayed, **_not_relayed(text)})


async def allocation(request: Request) -> JSONResponse:
    """Sessions by pillar across every visible mission — who holds what.
    Joins each pillar's coordinator_session with the sessions this
    dashboard knows, its own and other machines' (:func:`_session_index`:
    label + liveness), so the screen can show the pillar's name beside the
    session's own title.
    """
    # dashboard.db reads (get_all_sessions is a SELECT * over every row)
    # off the loop thread so a busy DB can't stall the request (auto-gwdqq).
    labels = await asyncio.to_thread(_session_index)
    out = []
    from tools.graph import ops as graph_ops
    for org in _org_scopes(request):
        try:
            members = graph_ops.read_set(MISSION_SET_ID, org=org, peers=[])
        except Exception:
            continue
        for m in members:
            mission = {"mission_id": m.key, "org": org,
                       "name": (m.payload or {}).get("name") or "",
                       "status": (m.payload or {}).get("status") or "active",
                       "pillars": []}
            for pl in compose.load_pillars(org, m.key):
                sid = pl.get("coordinator_session") or ""
                info = labels.get(_address_here(sid)) or {}
                mission["pillars"].append({
                    "pillar_id": pl["pillar_id"],
                    "name": pl.get("name") or "",
                    "color": pl.get("color") or "",
                    "session": sid,
                    "session_title": info.get("label") or "",
                    "live": bool(info.get("live")),
                })
            out.append(mission)
    out.sort(key=lambda r: r.get("name") or "")
    return JSONResponse({"missions": out})


#: The session-viewer cross-link glyph (same concentric mark the
#: legacy plugin used, so the operator's muscle memory carries over).
_SESSION_ICON = (
    '<svg viewBox="0 0 16 16" fill="none" aria-hidden="true">'
    '<circle cx="8" cy="8" r="6.2" stroke="currentColor" stroke-width="1.5"/>'
    '<circle cx="8" cy="8" r="2.4" fill="currentColor"/></svg>'
)


def session_contributions(session_ids: list[str],
                          request: Request) -> dict[str, list[dict]]:
    """Session-viewer chrome: coordinated pillars link into /mission.

    Reverse lookup over the mission.* settings (pillar payloads carry
    ``coordinator_session``), scoped exactly like every other read here.
    Completed missions contribute nothing — a live session should not
    badge into a retired record.
    """
    from tools.graph import ops as graph_ops
    result: dict[str, list[dict]] = {sid: [] for sid in session_ids}
    wanted = set(session_ids)
    for org in _org_scopes(request):
        try:
            missions = {m.key: dict(m.payload) for m in
                        graph_ops.read_set(MISSION_SET_ID, org=org,
                                           peers=[])}
            pillars = graph_ops.read_set(PILLAR_SET_ID, org=org, peers=[])
        except Exception:
            continue
        badged: set[tuple[str, str]] = set()   # (session, mission_id)
        for m in pillars:
            payload = dict(m.payload or {})
            coord = _address_here(payload.get("coordinator_session") or "")
            if coord not in wanted:
                continue
            mission_id, _, pillar_id = m.key.partition(":")
            mission = missions.get(mission_id)
            if not mission or (mission.get("status") or "active") == \
                    "complete":
                continue
            mission_name = str(mission.get("name") or "Mission Control")
            pillar_name = str(payload.get("name") or "pillar")
            badged.add((coord, mission_id))
            result[coord].append({
                "id": f"mission-pillar:{m.key}",
                "kind": "action",
                "label": mission_name,
                "title": f"Open {mission_name} \u2014 {pillar_name} "
                         "in Mission Control",
                # the mission app always lands whole; ?pillar= focuses
                "href": f"/mission/{mission_id}",
                "icon_svg": _SESSION_ICON,
                "accent": str(payload.get("color") or "#8b85ff"),
                "hard_reload": False,
            })
        # The MISSION coordinator badges too: the registry row's own
        # coordinator_session is what mission-surface chat/question
        # relays target, so after the allocation-truth fix (pillars
        # naming the sessions actually driving them, mission-level
        # coordination on the registry) it showed no icon while pillar
        # coordinators did. Deduped: a session already badged for this
        # mission via a pillar keeps its pillar-accented entry.
        for mission_id, mission in missions.items():
            coord = _address_here((mission or {}).get("coordinator_session") or "")
            if (coord not in wanted
                    or (mission.get("status") or "active") == "complete"
                    or (coord, mission_id) in badged):
                continue
            mission_name = str(mission.get("name") or "Mission Control")
            result[coord].append({
                "id": f"mission-coordinator:{mission_id}",
                "kind": "action",
                "label": mission_name,
                "title": f"Open {mission_name} \u2014 mission "
                         "coordinator in Mission Control",
                "href": f"/mission/{mission_id}",
                "icon_svg": _SESSION_ICON,
                "accent": "#8b85ff",
                "hard_reload": False,
            })
    return result


async def post_mission_status(request: Request) -> JSONResponse:
    """Transition a mission's lifecycle: {status: active|paused|complete}."""
    mission_id = request.path_params["mission_id"]
    org = _owning_org(request, mission_id)
    if org is None:
        return JSONResponse({"error": "unknown mission"}, status_code=404)
    try:
        body = await request.json()
        status = (body or {}).get("status")
        mission = compose.load_mission(org, mission_id) or {}
        mission["status"] = status
        mission["status_changed_at"] = writes.now_iso()
        from tools.graph import settings_ops
        from tools.dashboard.plugins.mission.entrypoints.schemas import (
            SCHEMA_REVISION,
        )
        settings_ops.upsert_by_key(MISSION_SET_ID, SCHEMA_REVISION,
                                   mission_id, mission, org=org)
    except Exception as exc:                      # noqa: BLE001
        return _refused(exc)
    return JSONResponse({"ok": True, "status": status})


_ITEM = "/api/mission/item/{mission_id}/{pillar_id}/{item_id}"

routes: list = [
    Route("/api/mission/ops/{mission_id}", ops_data, methods=["GET"]),
    Route("/api/mission/screen/{mission_id}/ops", ops_screen, methods=["GET"]),
    Route("/api/mission/missions", list_missions, methods=["GET"]),
    Route("/api/mission/screen/{mission_id}", mission_screen, methods=["GET"]),
    Route("/api/mission/status/{mission_id}", post_mission_status,
          methods=["POST"]),
    Route("/api/mission/allocation", allocation, methods=["GET"]),
    Route("/api/mission/pillars/{mission_id}", list_pillars, methods=["GET"]),
    Route("/api/mission/items/{mission_id}", list_items, methods=["GET"]),
    Route("/api/mission/tasks/{mission_id}", list_tasks, methods=["GET"]),
    Route("/api/mission/tasks/{mission_id}/detail", task_detail,
          methods=["GET"]),
    Route("/api/mission/chat/{mission_id}/{pillar_id}", get_chat,
          methods=["GET"]),
    Route(_ITEM, put_item, methods=["PUT"]),
    Route(_ITEM + "/state", post_state, methods=["POST"]),
    Route(_ITEM + "/work", _entry_route(writes.add_work, what="work note"),
          methods=["POST"]),
    Route(_ITEM + "/reply",
          _entry_route(writes.add_discussion, what="question reply"),
          methods=["POST"]),
    Route(_ITEM + "/progress",
          _entry_route(writes.add_discussion, what="progress update",
                       progress=True),
          methods=["POST"]),
    Route(_ITEM + "/answer",
          _entry_route(writes.answer_question, what="answer"),
          methods=["POST"]),
    Route("/api/mission/chat/{mission_id}/{pillar_id}", post_chat,
          methods=["POST"]),
]
