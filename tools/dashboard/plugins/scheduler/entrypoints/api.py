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
from tools.dashboard.plugins.scheduler.store import SettingsStore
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
    }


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


async def enable_task(request: Request) -> JSONResponse:
    task = request.path_params["task"]
    principal = principal_from_request(request)
    if principal.kind is not ApiPrincipalKind.OPERATOR_COOKIE:
        return _error("enabling a task is the operator's act: open /scheduler and press "
                      "Enable (an agent or session may write the task, not enable it)", 403)
    body = await _body(request) or {}

    def enable():
        org = owning_org(request, task)
        payload = store().task(org, task) if org else None
        if payload is None:
            return _error(f"no task {task}", 404)
        sha = model.task_sha(payload)
        if body.get("task_sha256") and body["task_sha256"] != sha:
            return _error("the task changed since you looked at it; review it again", 409)
        found = problems(org, payload)
        if found:
            return _error("cannot enable: " + "; ".join(found), 409)
        fleet = {m["pub"]: m for m in machines.fleet()}
        host = str(body.get("host") or payload.get("host") or machines.local_pub() or "")
        if host not in fleet:
            return _error("the host must be one of your own machines", 400)
        who = identity(request, org)
        at = _now()
        now = _iso(at)
        row = store().enable(org, task) or {}
        moved = bool(row.get("enabled") and row.get("host") and row["host"] != host)
        history = list(row.get("history") or [])
        history.append({"act": "enabled", "by": who, "at": now, "task_sha256": sha, "host": host})
        enable_row = {
            "enabled": True, "host": host, "task_sha256": sha,
            "pinned": model.definition(payload), "enabled_at": now,
            "fire_after": _iso(at + MOVE_DELAY) if moved else now, "history": history}
        if (payload.get("target") or {}).get("type") == "agent_action":
            pin = action_pin(org, payload["target"]["action"])
            if pin is None:
                return _error(f"no agent action {payload['target']['action']!r} in {org}", 409)
            enable_row["action_pin"] = pin
        store().put_enable(org, task, enable_row)
        return JSONResponse({"ok": True, "org": org, "id": task, "host": host,
                             "task_sha256": sha})

    return await asyncio.to_thread(enable)


async def disable_task(request: Request) -> JSONResponse:
    task = request.path_params["task"]

    def disable():
        org = owning_org(request, task)
        if org is None:
            return _error(f"no task {task}", 404)
        row = store().enable(org, task) or {}
        if not row.get("enabled"):
            return JSONResponse({"ok": True, "org": org, "id": task, "already": True})
        history = list(row.get("history") or [])
        history.append({"act": "disabled", "by": identity(request, org), "at": _iso(_now()),
                        "task_sha256": row.get("task_sha256", ""), "host": row.get("host", "")})
        store().put_enable(org, task, {**row, "enabled": False, "history": history})
        return JSONResponse({"ok": True, "org": org, "id": task})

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
