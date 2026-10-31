"""No settings read returns a vaulted payload inline (auto-u0q28, rule 1).

For any set whose schema is ``@vaulted`` (``declared_vault_tier`` is not
None), the settings read routes reply with each row's metadata and no
payload, to every caller: a vaulted value leaves the dashboard only as a
delivery into the caller's own ramfs (``POST /api/vault/credential/...``
for the audited tier, the ``vault_open`` approval for the secured tier),
and the reply is the path. Keyed on the schema, never on a set's name.
"""

from __future__ import annotations

import functools
import json

from starlette.responses import JSONResponse

from tools.graph import schemas


def _vaulted(set_id: object) -> bool:
    return isinstance(set_id, str) and schemas.declared_vault_tier(set_id) is not None


def withhold(value, *, vaulted: bool = False):
    """*value* with the payload of every vaulted row set to None. A dict is
    a vaulted row when it names a vaulted ``set_id``, or when it sits inside
    one (*vaulted*: a chain's layers name no set of their own)."""
    if isinstance(value, list):
        return [withhold(v, vaulted=vaulted) for v in value]
    if not isinstance(value, dict):
        return value
    # Only a row's own string set_id names a set: a payload may carry a
    # field that is merely called set_id (a JSON schema's properties do).
    inside = vaulted or _vaulted(value.get("set_id"))
    out = {}
    for k, v in value.items():
        out[k] = None if (inside and k == "payload") else withhold(v, vaulted=inside)
    return out


def guard_read(handler):
    """Withhold vaulted payloads from a settings read's JSON reply."""

    @functools.wraps(handler)
    async def guarded(request):
        response = await handler(request)
        if not isinstance(response, JSONResponse):
            return response
        try:
            data = json.loads(response.body)
        except ValueError:
            return response
        cleaned = withhold(data, vaulted=_vaulted(request.path_params.get("set_id")))
        if cleaned == data:
            return response
        return JSONResponse(cleaned, status_code=response.status_code)

    return guarded
