"""The landing record over HTTP: every machine answers, one keeps it.

``GET /api/landing``, ``POST /api/landing`` and ``POST
/api/landing/{id}/{action}``. A machine that does not keep the records hands
the call to the one that does and returns its answer; when that machine can't
be reached the call fails, so nobody believes a hold that was not placed.

Who acts is what this machine proved: the session its token names, or the
operator. It travels with the call, and the keeping machine accepts it only
from one of the operator's own machines, never from a body it got directly.
"""

from __future__ import annotations

import asyncio
import json

from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from tools.dashboard import api_auth, remote_api
from tools.landing import record

ORG = "autonomy"
_FLEET_ORG = remote_api.remote("fleet", "org", org_scoped=True)


def _no(text: str, status: int) -> JSONResponse:
    return JSONResponse({"error": text}, status_code=status)


def _keeper() -> str | None:
    """The roster key of the machine that keeps the records. The first that
    lands code, which follows no moving branch, records itself."""
    from agents.workspace_manager import moving_branch_followed
    from tools.dashboard import session_presence
    from tools.graph import settings_ops
    from tools.graph.schemas.landing import LANDING_HOME_REVISION, LANDING_HOME_SET_ID

    members = settings_ops.read_set(LANDING_HOME_SET_ID, org="personal", key_equals=ORG).members
    if members:
        return members[0].payload["machine_pub"]
    local = session_presence.local_machine()
    if local is None or moving_branch_followed() is not None:
        return None
    settings_ops.upsert_by_key(LANDING_HOME_SET_ID, LANDING_HOME_REVISION, ORG,
                               {"machine_pub": local.machine_pub}, org="personal")
    return local.machine_pub


def _local() -> tuple[str | None, str]:
    from tools.dashboard import session_presence

    local = session_presence.local_machine()
    if local is None:
        return None, "this machine"
    return local.machine_pub, session_presence._machine_names().get(local.machine_id) or local.machine_pub[:12]


def _who(request: Request, machine: str) -> str | None:
    """The caller this machine proved, ``name@machine`` or the operator."""
    principal = api_auth.principal_from_request(request)
    kinds = api_auth.ApiPrincipalKind
    if principal.kind is kinds.OPERATOR_COOKIE:
        return record.OPERATOR
    if principal.subject and (principal.kind is kinds.LOCAL_SESSION or (
            principal.kind is kinds.ORG_SESSION and principal.org == ORG)):
        return f"{principal.subject}@{machine}"
    return None


async def _body(request: Request) -> dict | None:
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


async def _run(request: Request, act) -> Response:
    """Run *act(by, body)* where the records are kept."""
    body = await _body(request) if request.method != "GET" else {}
    if body is None:
        return _no("body must be a JSON object", 400)
    caller = request.scope.get(remote_api.SCOPE_KEY)
    if caller is not None:
        by = body.pop("by", None) or request.query_params.get("by")
        if caller.kind != remote_api.FLEET or not isinstance(by, str) or not by \
                or (caller.org is not None and (caller.org != ORG or by == record.OPERATOR)):
            return _no("only the operator's own machines pass on a landing call", 403)
    else:
        pub, name = await asyncio.to_thread(_local)
        by = _who(request, name)
        if by is None:
            return _no("landing is for this organization's sessions and the operator", 403)
        body.pop("by", None)
        keeper = await asyncio.to_thread(_keeper)
        if keeper is None:
            return _no("no machine lands code yet: this one follows a published branch", 503)
        if keeper != pub:
            target = (remote_api.FLEET, keeper)
            from urllib.parse import urlencode

            get = request.method == "GET"
            status, data, why = await remote_api.call_json(
                target, request.method, request.url.path, None if get else {**body, "by": by},
                query=urlencode({**request.query_params, "by": by}) if get else "",
                acting_org=remote_api.acting_org_for(request, target))
            if status is None:
                return _no("NOT done: the machine that lands code can't be reached "
                           f"({why.get('detail') or why.get('refusal')})", 502)
            return JSONResponse(data, status_code=status)
    try:
        return JSONResponse(await asyncio.to_thread(act, by, body))
    except record.Refused as exc:
        return _no(str(exc), 409)


def _shown(records: dict[str, dict]) -> list[dict]:
    from tools.disclosure import verdicts

    waiting = [commit["key"] for item in records.values() if item["state"] == "waiting" for commit in item["commits"]]
    found = verdicts.read(waiting[:500], ORG)
    return [{"id": key, **item, "missing": record.missing(item, found) if item["state"] == "waiting" else []}
            for key, item in sorted(records.items())]


@_FLEET_ORG
async def api_landing_list(request: Request) -> Response:
    state = request.query_params.get("state") or ""

    def act(_by, _body):
        return {"requests": _shown({k: v for k, v in record.read_all(ORG).items() if not state or v["state"] == state})}

    return await _run(request, act)


@_FLEET_ORG
async def api_landing_request(request: Request) -> Response:
    from tools.graph.schemas.disclosure_verdict import KEY_RE

    def act(by, body):
        commits, repo, note = body.get("commits"), body.get("repo"), body.get("note") or ""
        if repo != "autonomy" or not isinstance(note, str):
            raise record.Refused("only the autonomy repository is landed")
        if not isinstance(commits, list) or not 1 <= len(commits) <= 100 or not all(
                isinstance(c, dict) and set(c) == {"sha", "key", "title"} and all(isinstance(v, str) for v in c.values())
                and len(c["sha"]) == 40 and KEY_RE.fullmatch(c["key"]) and len(c["title"]) <= 500 for c in commits):
            raise record.Refused("a request names 1 to 100 commits, each {sha, key, title}")
        request_id = record.request(ORG, by, repo, commits, note)
        return _shown({request_id: record.read_all(ORG)[request_id]})[0]

    return await _run(request, act)


@_FLEET_ORG
async def api_landing_act(request: Request) -> Response:
    request_id, action = request.path_params["request_id"], request.path_params["action"]
    return await _run(request, lambda by, body: _shown({request_id: record.act(ORG, by, request_id, action, body)})[0])
