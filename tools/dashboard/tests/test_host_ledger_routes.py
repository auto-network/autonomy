"""auto-jydk0: the organization's ledger events are served to its hosts and
to no one else (the coordinator's condition: host caller only, event wires
only)."""

import asyncio
import json
import os
import time

from starlette.applications import Starlette

from tools.dashboard import host_ledger_routes, remote_api
from tools.network.idkit import KeyPair
from tools.network.ledger import LedgerStore, org_ledger_db_path
from tools.network.ledger.found import found_org_ledger


def _get(app, caller):
    async def go():
        reply = await remote_api.dispatch(
            app, {"method": "GET", "path": host_ledger_routes.PATH, "query": "after=0",
                  "headers": {}}, caller, None)
        if isinstance(reply, dict):
            return reply, None
        pieces = [piece async for piece in reply]
        return json.loads(pieces[0]), json.loads(b"".join(pieces[1:]) or b"null")
    return asyncio.run(go())


def test_the_ledger_is_served_to_a_host_caller_and_refused_to_an_ordinary_member(
        tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path))
    with LedgerStore(org_ledger_db_path("hosted")) as store:
        found_org_ledger(store, org_id="018f6b2a-7c4d-7e11-8a3b-9d5c1e2f4a6b",
                         org_root=KeyPair.generate(), personal_root_seed=os.urandom(32),
                         now=int(time.time() * 1000))
        wires = [e.to_json().decode("utf-8") for e in store.events()]
    app = Starlette(routes=host_ledger_routes.ROUTES)
    who = {"machine_pub": "11" * 32, "persona": "22" * 32, "org": "hosted"}

    record, body = _get(app, remote_api.RemoteCaller(remote_api.HOST, **who))
    assert record["result"]["status"] == 200 and body == {"events": wires, "more": False}

    record, body = _get(app, remote_api.RemoteCaller(remote_api.ORG, **who))
    assert record.get("refusal") == remote_api.SCOPE_REFUSED or \
        (record.get("result") or {}).get("status") == 403, (record, body)
    assert not body or "events" not in body
