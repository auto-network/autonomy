"""What the request in Central reads when it is opened."""
from __future__ import annotations

import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth, remote_api

ASK_S = 5


def _refused(request: Request) -> JSONResponse | None:
    kind = api_auth.principal_from_request(request).kind
    allowed = (api_auth.ApiPrincipalKind.OPERATOR_COOKIE, api_auth.ApiPrincipalKind.REMOTE_MACHINE)
    return None if kind in allowed else JSONResponse({"error": "operator authority required"}, status_code=403)


@remote_api.remote(remote_api.FLEET)
async def get_shown_here(request: Request) -> JSONResponse:
    """The line of a result whose text lies on this computer, with stars."""
    if denied := _refused(request):
        return denied
    from tools.dashboard.plugins.librarians import service
    line = await asyncio.to_thread(service.desk().shown, request.path_params["finding"])
    return JSONResponse({"error": "not_found"} if line is None else {"line": line}, status_code=404 if line is None else 200,
                        headers={"Cache-Control": "no-store"})


async def get_shown(request: Request) -> JSONResponse:
    """The same from whichever of the operator's computers has it."""
    here = await get_shown_here(request)
    if here.status_code != 404:
        return here
    from urllib.parse import quote

    from tools.dashboard import fleet_machines
    path = "/api/librarians/shown-here/" + quote(request.path_params["finding"], safe="")

    async def ask(machine: dict):
        try:
            status, data, _record = await remote_api.call_json((remote_api.FLEET, machine["machine_pub"]), "GET", path, timeout=ASK_S)
            return data if status == 200 and isinstance(data, dict) else None
        except Exception:  # noqa: BLE001 -- a computer that is away has no answer now
            return None
    got = await asyncio.gather(*(ask(m) for m in await asyncio.to_thread(fleet_machines.other_machines)))
    line = next((d for d in got if d), None)
    return JSONResponse(line or {"error": "not_found"}, status_code=200 if line else 404, headers={"Cache-Control": "no-store"})


routes = [Route("/api/librarians/shown/{finding}", get_shown, methods=["GET"]),
          Route("/api/librarians/shown-here/{finding}", get_shown_here, methods=["GET"])]
