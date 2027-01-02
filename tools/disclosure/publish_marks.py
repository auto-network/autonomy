"""Reviewer marks consulted before a push to the public repository."""

from __future__ import annotations

import asyncio

from starlette.responses import JSONResponse

from tools.dashboard import remote_api
from tools.graph.schemas.disclosure_mark import BLOB_ID, REVISION, SET_ID, DisclosureMarkV1
from tools.graph.schemas.disclosure_verdict import KEY_RE
from tools.landing import record, routes as landing

STATE_PATH = "/api/disclosure/publish-marks"
MARK_PATH = "/api/disclosure/mark"


class MarksUnavailable(Exception):
    """The publisher could not obtain a trusted mark inventory."""


def _state() -> dict:
    from tools.dashboard import jobs

    home = landing._home()
    machine = home.get("machine_pub")
    if not machine or machine != landing._local()[0]:
        raise MarksUnavailable("This machine does not keep publication marks.")
    genesis, rows = jobs._read_rows(landing.ORG, SET_ID, "TRUE", ())
    operator = jobs.operator_persona(genesis)
    if not operator:
        raise MarksUnavailable("The publication mark signer could not be verified.")
    marks = {}
    seen = set()
    for row, persona, _persona_signed in rows:
        key = row["key"]
        if (persona != operator or key in seen or row["schema_revision"] != REVISION
                or row["supersedes"] is not None or row["excludes"] is not None):
            raise MarksUnavailable("A publication mark could not be verified.")
        seen.add(key)
        value = jobs._payload(row)
        DisclosureMarkV1.validate_member_key(key)
        DisclosureMarkV1.validate(value)
        if value["marked"]:
            marks[key] = value["blobs"]
    return {"marks": marks, "reviewers": home.get("reviewers") or []}


async def _read() -> dict:
    keeper, here = await asyncio.gather(
        asyncio.to_thread(landing._keeper), asyncio.to_thread(landing._local),
    )
    if not keeper:
        raise MarksUnavailable("No machine keeps publication marks.")
    if keeper == here[0]:
        return await asyncio.to_thread(_state)
    status, data, _ = await remote_api.call_json((remote_api.FLEET, keeper), "GET", STATE_PATH, timeout=15)
    if (status != 200 or not isinstance(data, dict) or not isinstance(data.get("marks"), dict)
            or not isinstance(data.get("reviewers"), list)):
        raise MarksUnavailable("The machine that keeps publication marks could not be reached.")
    return data


def reader():
    """Bind the dashboard loop for the shared synchronous push transaction."""
    loop = asyncio.get_running_loop()

    def read():
        future = asyncio.run_coroutine_threadsafe(_read(), loop)
        try:
            return future.result(timeout=25)
        except Exception:
            future.cancel()
            raise

    return read


def local_reader():
    """Direct callers may read marks only on the machine that keeps them."""
    return _state()


def _set_mark(by: str, body: dict) -> dict:
    from tools.graph import settings_ops

    home = landing._home()
    if not home.get("machine_pub") or home["machine_pub"] != landing._local()[0]:
        raise record.Refused("This machine does not keep publication marks.")
    if by not in (home.get("reviewers") or []):
        raise record.Refused("Only a reviewer can set or clear a publication mark.")
    if not isinstance(body, dict) or set(body) != {"key", "marked", "blobs"}:
        raise record.Refused("Supply a disclosure scan key, a mark decision and Git blob IDs.")
    key, marked, blobs = body["key"], body["marked"], body["blobs"]
    if (not isinstance(key, str) or not KEY_RE.fullmatch(key) or type(marked) is not bool
            or not isinstance(blobs, list) or any(not isinstance(blob, str) or not BLOB_ID.fullmatch(blob)
                                                  for blob in blobs)
            or (not marked and blobs)):
        raise record.Refused("Supply a disclosure scan key, a mark decision and Git blob IDs.")
    try:
        with settings_ops.signed_only():
            settings_ops.upsert_by_key(
                SET_ID, REVISION, key,
                {"marked": marked, "blobs": sorted(set(blobs)), "reviewer": by}, org=landing.ORG,
            )
    except settings_ops.SettingsUnsigned:
        raise record.Refused("The publication mark could not be signed.") from None
    return {"marked": marked}


@remote_api.remote("fleet", "org", org_scoped=True)
async def set_mark(request):
    if not isinstance(await landing._body(request), dict):
        return JSONResponse({"error": "Supply a JSON object."}, status_code=400)
    return await landing._run(request, _set_mark)


@remote_api.remote("fleet", org_bound_forward=False)
async def marks_for_publisher(request):
    caller = request.scope.get(remote_api.SCOPE_KEY)
    if caller is None or caller.kind != remote_api.FLEET or caller.org is not None:
        return JSONResponse({"error": "Only a fleet dashboard may read publication marks."}, status_code=403)
    try:
        return JSONResponse(await asyncio.to_thread(_state))
    except Exception:
        return JSONResponse({"error": "Publication marks could not be read."}, status_code=503)
