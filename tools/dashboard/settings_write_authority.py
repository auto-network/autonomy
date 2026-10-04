"""Who may write a Settings set through the dashboard's settings routes.

A schema that declares :func:`@operator_writes
<tools.graph.schemas.registry.operator_writes>` is written only by the
operator in person -- the dashboard cookie or a host terminal
(:func:`tools.dashboard.vault_routes.is_operator_terminal`). Every other
caller, an agent session's bearer included, is refused with 403 before the
handler runs, so nothing is stored.

The set is the schema's to declare; this module only reads it. Each write
route names where its set comes from: the request body (create), the path
(migrate), or the stored row it addresses by id (override, exclude, promote,
deprecate, undeprecate, delete), looked up in the same store the handler
acts on.
"""

from __future__ import annotations

import functools
from typing import Literal

from starlette.responses import JSONResponse

SetFrom = Literal["body", "path", "row"]


async def _set_id(request, set_from: SetFrom) -> str | None:
    if set_from == "path":
        return request.path_params.get("set_id")
    if set_from == "body":
        try:
            body = await request.json()   # cached on the request for the handler
        except Exception:
            return None
        set_id = body.get("set_id") if isinstance(body, dict) else None
        return set_id if isinstance(set_id, str) else None
    from tools.dashboard import api_auth
    from tools.graph import ops as graph_ops

    org = api_auth.organization_scope_from_request(request)
    try:
        return graph_ops.setting_set_id(
            request.path_params["id"], org=org or graph_ops.CALLER_ORG,
        )
    except Exception:
        return None   # the handler reports the store's own refusal


def refusal(set_id: str) -> JSONResponse:
    return JSONResponse(
        {"error": f"{set_id} is written only by the operator in person "
                  f"(the dashboard, or a host terminal on this machine)"},
        status_code=403,
    )


def guard_write(handler, *, set_from: SetFrom):
    """Refuse a write to an operator-only set from anyone else."""

    @functools.wraps(handler)
    async def guarded(request):
        from tools.graph import schemas

        set_id = await _set_id(request, set_from)
        if set_id and schemas.declared_operator_writes(set_id):
            from tools.dashboard import api_auth
            from tools.dashboard.vault_routes import is_operator_terminal

            if not is_operator_terminal(api_auth.principal_from_request(request)):
                return refusal(set_id)
        return await handler(request)

    return guarded
