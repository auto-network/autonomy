"""An organization's ledger events, served to its hosts (auto-jydk0).

A host service keeps its own copy of each organization's authority ledger
(tools/fleet/hostsvc/join.py writes it at join). When the registry's
checkpoint names a ledger head the host does not hold, the host asks a live
member's dashboard for the events, over the organization's member channel,
and verifies them as its join did (org_serving.HostOrgServing.pull_ledger).

This is that route. It answers the ``host`` caller only (a peer whose
persona holds the host role in this dashboard's fold, as remote_api.org_op
decides at each call), and only event wires: no checkpoint record, no
Settings row, nothing else. The host adopts checkpoints through its own
LedgerSource.offer. Paged like the join's bootstrap
(claim_service.bootstrap), in the store's stable event order.
"""

from __future__ import annotations

import asyncio

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import remote_api

PATH = "/api/org/host-ledger"


def _page(org: str, after: int) -> dict:
    from tools.dashboard.claim_service import BOOTSTRAP_EVENT_PAGE
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    with LedgerStore(org_ledger_db_path(org)) as store:
        events = store.events()
        page = events[after:after + BOOTSTRAP_EVENT_PAGE]
        return {"events": [event.to_json().decode("utf-8") for event in page],
                "more": after + len(page) < len(events)}


@remote_api.remote(remote_api.HOST)
async def api_host_ledger(request: Request) -> JSONResponse:
    """GET /api/org/host-ledger?after=N -> ``{events: [wire, ...], more}``:
    the calling host's organization's ledger events from position *N*."""
    caller = request.scope.get(remote_api.SCOPE_KEY)
    if caller is None or caller.kind != remote_api.HOST or not caller.org:
        # Not a host over its organization's channel (a local request too).
        return JSONResponse({"error": "served to an organization's hosts only"},
                            status_code=403)
    try:
        after = int(request.query_params.get("after", "0"))
    except ValueError:
        after = -1
    if after < 0:
        return JSONResponse({"error": "after must be a non-negative integer"},
                            status_code=400)
    return JSONResponse(await asyncio.to_thread(_page, caller.org, after))


ROUTES = [Route(PATH, api_host_ledger, methods=["GET"])]
