"""HTTP surface of the ``scheduler`` plugin (``/api/scheduler/...``).

Authority (plan of record graph://8ecaf8ed-131 §13):

* Anyone with the organization — the operator, a member, a session, an
  agent — may read, write and delete task definitions ("agents definitely
  can control schedules").
* Only a human enables: ``POST .../enable`` accepts only the operator's
  own browser (``OPERATOR_COOKIE``) and pins exactly the definition it
  shows; an edit afterwards waits as a pending change until enabled again.
* Anyone may disable (it only removes authority); it is attributed.

Org scope, the three legs (plugin-author skill §3): an org-bound session
serves exactly its bearer's organization, and a task id in another
organization is the same 404 as one that does not exist; the operator
(global authority) reads across every organization and writes into the
selected one, or the task's owning one; anything else sees nothing.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard.api_auth import (
    ApiPrincipalKind,
    organization_scope_from_request,
    principal_from_request,
)
from tools.dashboard.plugins.scheduler import builtins, machines, model
from tools.dashboard.plugins.scheduler.store import EnableRefused, SettingsStore
from tools.graph.schemas.registry import SchemaValidationError

RUNS_SHOWN = 50
#: A task moved to another host starts there only after this, so the old
#: host, which stops when the replicated row reaches it, never doubles a slot.
MOVE_DELAY = timedelta(minutes=2)

#: The agent-action fields that decide what runs; enabling pins them.
ACTION_PIN_FIELDS = ("prompt_template", "model", "workspace", "input_prompt", "label",
                     "set_revision", "universal")


def action_pin(org: str, member_key: str) -> dict | None:
    """The agent action *member_key* of *org* as it is now: what enabling
    pins, so a later edit of the action changes nothing until re-enabled."""
    from tools.dashboard import server
    payload = server._resolve_agent_action_member(
        set_id="dashboard.agent-actions", member_key=member_key, target_org=org)
    if payload is None:
        return None
    return {k: payload[k] for k in ACTION_PIN_FIELDS if k in payload}

_store = SettingsStore()


def store():
    return _store


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(at: datetime) -> str:
    return at.astimezone(timezone.utc).isoformat(timespec="seconds")


# ── scope ──────────────────────────────────────────────────────────────────


def read_scopes(request: Request) -> list[str]:
    org = organization_scope_from_request(request)
    principal = principal_from_request(request)
    if principal.org_bound:
        return [principal.org] if principal.org else []
    if org:
        return [org]
    if principal.global_authority:
        return store().orgs()
    return []


class Ambiguous(Exception):
    """A bare task id held by more than one of the caller's orgs."""


def owning_org(request: Request, task: str) -> str | None:
    """The org holding *task* among the caller's scopes (None: 404).

    ``?org=`` narrows the search to one of the caller's own scopes (it
    selects, it never grants: an org outside them finds nothing). A bare id
    held by two of the caller's orgs raises :class:`Ambiguous` rather than
    picking one, so the operator never acts on another org's same-named
    task."""
    scopes = read_scopes(request)
    wanted = request.query_params.get("org")
    if wanted:
        scopes = [o for o in scopes if o == wanted]
    found = [org for org in scopes
             if store().task(org, task) is not None or store().enable(org, task) is not None]
    if len(found) > 1:
        raise Ambiguous(f"{task} exists in {', '.join(found)}; name one with ?org=")
    return found[0] if found else None


def write_org(request: Request, task: str) -> str | None:
    """Where a write of *task* lands: its owning org, else the caller's
    selected org, else the only org there is."""
    found = owning_org(request, task)
    if found:
        return found
    scopes = read_scopes(request)
    return scopes[0] if len(scopes) == 1 else None


def identity(request: Request, org: str | None) -> str:
    """Who acted, from the API boundary only (Mission's helper)."""
    from tools.dashboard.plugins.mission.entrypoints.api import _identity
    return _identity(request, org)


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse({"error": message}, status_code=status)


# ── what a task looks like on screen ───────────────────────────────────────


def problems(org: str, payload: dict) -> list[str]:
    """Why this definition could not run here, checked against the org
    (plan §3 ``validate_in_org``): its action or job must exist."""
    out = []
    target = payload.get("target") or {}
    try:
        if target.get("type") == "agent_action":
            from tools.dashboard import server
            if server._resolve_agent_action_member(set_id="dashboard.agent-actions",
                                                   member_key=target.get("action", ""),
                                                   target_org=org) is None:
                out.append(f"no agent action {target.get('action')!r} in {org}")
        elif target.get("type") == "job":
            from tools.dashboard import jobs
            try:
                jobs.signed_definition(target.get("job", ""), org)
            except jobs.JobRefused as exc:
                out.append(str(exc))
    except Exception as exc:  # a check that cannot run is said, not hidden
        out.append(f"could not check the target: {type(exc).__name__}")
    return out


def task_view(org: str, task: str, payload: dict | None, enable: dict | None,
              runs: dict, labels: dict, now: datetime, *, check=None) -> dict:
    check = check or problems
    enable = enable or {}
    enabled = bool(enable.get("enabled"))
    # What a reader sees first is what runs: the enabled (pinned)
    # definition while enabled, else the draft. A pending draft is shown
    # beside it in the detail.
    shown = (enable.get("pinned") if enabled else None) or payload or enable.get("pinned") or {}
    current_sha = model.task_sha(payload) if payload else ""
    pending = bool(enabled and payload and current_sha != enable.get("task_sha256"))
    nxt = model.next_slot(shown.get("trigger") or {}, now) if enabled else None
    ordered = sorted(runs.items())
    last = ordered[-1] if ordered else None
    host = enable.get("host") or (payload or {}).get("host") or ""
    return {
        "org": org, "id": task,
        "title": shown.get("title", task), "summary": shown.get("summary", ""),
        "category": shown.get("category", "general"),
        "kind": model.kind_of(shown),
        "trigger": shown.get("trigger"), "target": shown.get("target"),
        "account": shown.get("account", "pool"),
        "when": model.describe_trigger(shown.get("trigger") or {}),
        "what": model.describe_target(shown.get("target") or {}, shown.get("account")),
        "definition": payload, "task_sha256": current_sha, "deleted": payload is None,
        "created_by": (payload or {}).get("created_by", ""),
        "updated_by": (payload or {}).get("updated_by", ""),
        "updated_at": (payload or {}).get("updated_at", ""),
        "enabled": enabled, "host": host, "host_label": labels.get(host, host[:12]),
        "enabled_sha256": enable.get("task_sha256", ""),
        "enabled_at": enable.get("enabled_at", ""),
        "pending_change": pending,
        "pinned": enable.get("pinned") if pending else None,
        "history": enable.get("history") or [],
        "next_run": _iso(nxt) if nxt else None,
        "last_run": {"key": last[0], **last[1]} if last else None,
        "problems": check(org, payload) if payload else [],
        **_action_view(org, payload, enable),
    }


def _action_view(org: str, payload: dict | None, enable: dict) -> dict:
    """agent_action tasks: the action as Enable would pin it now (shown to
    the operator, its sha256 sent back with Enable), the one pinned when it
    was enabled, and whether they differ."""
    target = (payload or {}).get("target") or {}
    if target.get("type") != "agent_action":
        return {}
    try:
        pin = action_pin(org, target.get("action", ""))
    except Exception:
        pin = None
    sha = model.canonical_sha(pin) if pin is not None else ""
    enabled_sha = enable.get("action_sha256", "") if enable.get("enabled") else ""
    return {"action_now": pin, "action_sha256": sha,
            "action_enabled": enable.get("action_pin") if enable.get("enabled") else None,
            "action_enabled_sha256": enabled_sha,
            "action_changed": bool(enabled_sha and sha and enabled_sha != sha)}


def _labels() -> dict:
    return {m["pub"]: m["label"] for m in machines.fleet()}


def _inventory(principal) -> dict:
    """The read-only entries. This machine's crontab is the operator's
    alone: an organization session or member sees the catalogue only."""
    if principal.global_authority:
        text, how = builtins.read_crontab()
    else:
        text, how = None, "the host's crontab is shown to the operator only"
    return builtins.inventory(text, how, builtins.live_librarian_types())


def overview(request: Request) -> dict:
    now = _now()
    labels = _labels()
    tasks = []
    for org in read_scopes(request):
        defs = store().tasks(org)
        enables = store().enables(org)
        for task in sorted(set(defs) | {k for k, v in enables.items() if v.get("enabled")}):
            runs = store().runs(org, task)
            tasks.append(task_view(org, task, defs.get(task), enables.get(task), runs,
                                   labels, now))
    principal = principal_from_request(request)
    inv = _inventory(principal)
    return {
        "generated_at": _iso(now),
        "orgs": read_scopes(request),
        "tasks": tasks,
        "builtins": inv["entries"], "crontab": inv["crontab"],
        "machines": machines.fleet() if principal.global_authority else [],
        "events": {k: {"label": v["label"], "filters": v["filters"], "source": v["source"]}
                   for k, v in model.EVENTS.items()},
        "can_enable": principal.kind is ApiPrincipalKind.OPERATOR_COOKIE,
    }


# ── handlers ───────────────────────────────────────────────────────────────


async def get_overview(request: Request) -> JSONResponse:
    return JSONResponse(await asyncio.to_thread(overview, request))


async def get_task(request: Request) -> JSONResponse:
    task = request.path_params["task"]

    def read():
        org = owning_org(request, task)
        if org is None:
            return None
        runs = store().runs(org, task)
        view = task_view(org, task, store().task(org, task), store().enable(org, task),
                         runs, _labels(), _now())
        view["runs"] = [{"key": k, **v} for k, v in sorted(runs.items(), reverse=True)][:RUNS_SHOWN]
        return view

    view = await asyncio.to_thread(read)
    if view is None:
        return _error(f"no task {task}", 404)
    return JSONResponse(view)


async def _body(request: Request) -> dict | None:
    try:
        body = await request.json()
    except Exception:
        return None
    return body if isinstance(body, dict) else None


async def put_task(request: Request) -> JSONResponse:
    task = request.path_params["task"]
    if not model.TASK_ID_RE.match(task):
        return _error("a task id is [a-z0-9][a-z0-9-]{2,63}", 400)
    body = await _body(request)
    if body is None:
        return _error("the body is the task definition (a JSON object)", 400)

    def write():
        org = write_org(request, task)
        if org is None:
            return _error("select an organization (X-Graph-Org) for a new task", 400)
        existing = store().task(org, task) or {}
        who = identity(request, org)
        payload = {k: v for k, v in body.items() if k not in model.STAMPS}
        payload["created_by"] = existing.get("created_by") or who
        payload["created_at"] = existing.get("created_at") or _iso(_now())
        payload["updated_by"] = who
        payload["updated_at"] = _iso(_now())
        try:
            store().put_task(org, task, payload)
        except (SchemaValidationError, model.TaskInvalid, ValueError) as exc:
            return _error(str(exc), 400)
        enable = store().enable(org, task) or {}
        return JSONResponse({
            "ok": True, "org": org, "id": task, "task_sha256": model.task_sha(payload),
            "enabled": bool(enable.get("enabled")),
            "pending_change": bool(enable.get("enabled"))
            and enable.get("task_sha256") != model.task_sha(payload),
            "problems": problems(org, payload),
        })

    return await asyncio.to_thread(write)


async def delete_task(request: Request) -> JSONResponse:
    task = request.path_params["task"]

    def remove():
        org = owning_org(request, task)
        if org is None:
            return _error(f"no task {task}", 404)
        if (store().enable(org, task) or {}).get("enabled"):
            return _error("the task is enabled; disable it first", 409)
        store().remove_task(org, task)
        return JSONResponse({"ok": True, "org": org, "id": task})

    return await asyncio.to_thread(remove)


#: Enable and disable rows prepared and waiting for the operator's persona
#: signature, by (org, task): ``(pending write, expires at)``.
_PENDING: dict[tuple[str, str], tuple[object, float]] = {}
PENDING_TTL_S = 300


def _operator_only(request: Request, verb: str) -> JSONResponse | None:
    if principal_from_request(request).kind is not ApiPrincipalKind.OPERATOR_COOKIE:
        return _error(f"{verb} a task is the operator's act, signed in their browser: open "
                      "/scheduler (an agent or session may write the task, not "
                      f"{verb.lower()} it)", 403)
    return None


def _sign_or_commit(org: str, task: str, build, body: dict) -> JSONResponse:
    """The persona-signed write of a task's enable row (``scheduler.enable``
    is ``@signer("persona")``). Without ``signature``: *build()* makes the
    row (or returns a refusal), it is prepared, and the record the
    operator's persona must sign is returned (202 ``{sign}``). With it: the
    prepared row is committed under that signature, which the substrate
    verifies (a missing, invalid or non-persona signature writes nothing)."""
    import time

    if body.get("signature") is None:
        built = build()
        if isinstance(built, JSONResponse):
            return built
        pending = store().prepare_enable(org, task, built)
        _PENDING[(org, task)] = (pending, time.monotonic() + PENDING_TTL_S)
        return JSONResponse({"sign": pending.record}, status_code=202)
    waiting = _PENDING.pop((org, task), None)
    if waiting is None or waiting[1] < time.monotonic():
        return _error("nothing is waiting for a signature on this task; press the button "
                      "again", 409)
    if not isinstance(body["signature"], str):
        return _error("signature must be hex", 400)
    try:
        store().commit_enable(waiting[0], body["signature"])
    except EnableRefused as refused:
        return JSONResponse({"error": f"the signature was refused ({refused.reason})",
                             "reason": refused.reason}, status_code=403)
    row = waiting[0].record.get("payload") or {}
    return JSONResponse({"ok": True, "org": org, "id": task, "enabled": row.get("enabled"),
                         "host": row.get("host"), "task_sha256": row.get("task_sha256")})


async def enable_task(request: Request) -> JSONResponse:
    task = request.path_params["task"]
    if (refused := _operator_only(request, "Enabling")) is not None:
        return refused
    body = await _body(request) or {}

    def enable():
        org = owning_org(request, task)
        payload = store().task(org, task) if org else None
        if payload is None:
            return _error(f"no task {task}", 404)

        def build():
            sha = model.task_sha(payload)
            if body.get("task_sha256") != sha:
                return _error("the task changed since you looked at it; review it again", 409)
            found = problems(org, payload)
            if found:
                return _error("cannot enable: " + "; ".join(found), 409)
            fleet = {m["pub"]: m for m in machines.fleet()}
            host = str(body.get("host") or payload.get("host") or machines.local_pub() or "")
            if host not in fleet:
                return _error("the host must be one of your own machines", 400)
            at = _now()
            now = _iso(at)
            row = store().enable(org, task) or {}
            moved = bool(row.get("enabled") and row.get("host") and row["host"] != host)
            history = list(row.get("history") or [])
            history.append({"act": "enabled", "by": identity(request, org), "at": now,
                            "task_sha256": sha, "host": host})
            enable_row = {
                "enabled": True, "host": host, "task_sha256": sha,
                "pinned": model.definition(payload), "enabled_at": now,
                "fire_after": _iso(at + MOVE_DELAY) if moved else now, "history": history}
            if (payload.get("target") or {}).get("type") == "agent_action":
                pin = action_pin(org, payload["target"]["action"])
                if pin is None:
                    return _error(f"no agent action {payload['target']['action']!r} in {org}",
                                  409)
                # The operator enables the action they were shown, or nothing.
                if body.get("action_sha256") != model.canonical_sha(pin):
                    return _error("the agent action changed since you looked at it (or was "
                                  "not shown); review it again", 409)
                enable_row["action_pin"] = pin
                enable_row["action_sha256"] = model.canonical_sha(pin)
            return enable_row

        return _sign_or_commit(org, task, build, body)

    return await asyncio.to_thread(enable)


async def disable_task(request: Request) -> JSONResponse:
    task = request.path_params["task"]
    if (refused := _operator_only(request, "Disabling")) is not None:
        return refused
    body = await _body(request) or {}

    def disable():
        org = owning_org(request, task)
        if org is None:
            return _error(f"no task {task}", 404)
        row = store().enable(org, task) or {}
        if not row.get("enabled"):
            return JSONResponse({"ok": True, "org": org, "id": task, "already": True})

        def build():
            history = list(row.get("history") or [])
            history.append({"act": "disabled", "by": identity(request, org), "at": _iso(_now()),
                            "task_sha256": row.get("task_sha256", ""),
                            "host": row.get("host", "")})
            return {**row, "enabled": False, "history": history}

        return _sign_or_commit(org, task, build, body)

    return await asyncio.to_thread(disable)


async def get_runs(request: Request) -> JSONResponse:
    task = request.path_params["task"]

    def read():
        org = owning_org(request, task)
        if org is None:
            return None
        runs = store().runs(org, task)
        return {"org": org, "id": task,
                "runs": [{"key": k, **v} for k, v in sorted(runs.items(), reverse=True)][:RUNS_SHOWN]}

    out = await asyncio.to_thread(read)
    return JSONResponse(out) if out is not None else _error(f"no task {task}", 404)


async def get_builtins(request: Request) -> JSONResponse:
    principal = principal_from_request(request)
    return JSONResponse(await asyncio.to_thread(_inventory, principal))


def _ambiguity_is_409(handler):
    async def wrapped(request: Request) -> JSONResponse:
        try:
            return await handler(request)
        except Ambiguous as exc:
            return _error(str(exc), 409)
    wrapped.__name__ = handler.__name__
    return wrapped


get_task, put_task, delete_task, enable_task, disable_task, get_runs = (
    _ambiguity_is_409(h) for h in (get_task, put_task, delete_task, enable_task,
                                    disable_task, get_runs))

routes = [
    Route("/api/scheduler/overview", get_overview, methods=["GET"]),
    Route("/api/scheduler/builtins", get_builtins, methods=["GET"]),
    Route("/api/scheduler/tasks/{task}", get_task, methods=["GET"]),
    Route("/api/scheduler/tasks/{task}", put_task, methods=["PUT"]),
    Route("/api/scheduler/tasks/{task}", delete_task, methods=["DELETE"]),
    Route("/api/scheduler/tasks/{task}/enable", enable_task, methods=["POST"]),
    Route("/api/scheduler/tasks/{task}/disable", disable_task, methods=["POST"]),
    Route("/api/scheduler/tasks/{task}/runs", get_runs, methods=["GET"]),
]
