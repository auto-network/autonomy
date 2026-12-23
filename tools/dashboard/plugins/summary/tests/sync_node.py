"""One dashboard of test_real_sync.py, in its own process: the plugin's real
routes over real Settings in this machine's own organization database, which a
fleet-sync worker replicates. One JSON command a line on stdin, one reply on
stdout. Left out: signatures (this harness has no membership ledger), the
librarian's model, and delivery into a terminal, which is written down instead.

    sync_node.py ORGS_DIR ORG NAME SKEW_SECONDS
"""
import json
import os
import sqlite3
import sys
import time

orgs, ORG, NAME, SKEW = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])
os.environ["AUTONOMY_ORGS_DIR"] = orgs
os.environ.pop("DASHBOARD_MOCK", None)
_time, _time_ns = time.time, time.time_ns
time.time = lambda: _time() + SKEW                          # this machine's clock, for the engine's stamps too
time.time_ns = lambda: _time_ns() + int(SKEW * 1e9)

from starlette.applications import Starlette  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from tools.dashboard import api_auth  # noqa: E402
from tools.dashboard.plugins.summary import activity, asks, librarian, page_orgs, runtime  # noqa: E402
from tools.dashboard.plugins.summary.entrypoints import api, schemas  # noqa: E402,F401
from tools.graph import settings_ops  # noqa: E402

from tools.network.fleet_sync.compaction import WatermarkError  # noqa: E402

heard: list[str] = []
refused: list[int] = []
who = {"kind": "operator"}


def rows(org, set_id, key_prefix=None, key=None, strict=False, only=None):
    """runtime.own_rows without the signature check."""
    db = settings_ops._open_read(org, set_id)
    try:
        found = db.conn.execute("SELECT key, payload FROM settings WHERE set_id=? AND deprecated=0 AND supersedes IS NULL "
                                "AND excludes IS NULL" + (f" AND ({only[0]})" if only else "") + " ORDER BY created_at, rowid",
                                (set_id, *(only[1] if only else ()))).fetchall()
    finally:
        db.close()
    out = {r[0]: json.loads(r[1]) for r in found if (key is None or r[0] == key)
           and (not key_prefix or r[0].startswith(key_prefix + ":"))}
    return sorted((k, runtime.key_wins(set_id, k, v)) for k, v in out.items())


def principal(request):
    kinds = api_auth.ApiPrincipalKind
    return api_auth.ApiPrincipal({"operator": kinds.OPERATOR_COOKIE, "machine": kinds.REMOTE_MACHINE}[who["kind"]], subject="x")


async def tell_owner(org, key, op):                         # the test decides whether the other machine is told
    return False


import contextlib  # noqa: E402
runtime.MOCK, api.MOCK = False, False
runtime.orgs_now = lambda: page_orgs.Orgs(shown=(ORG,), members=(ORG,), unattended=(ORG,))
if ORG != "personal":                                       # nothing is signed in the operator's own space
    runtime.own_rows = rows
    settings_ops.signed_only, settings_ops.signature_missing = contextlib.nullcontext, lambda org: None  # tested in test_unsigned.py
runtime.machine_label = lambda: NAME
librarian.machine_tag = lambda: NAME
ended: set[str] = set()                                     # sessions that are not running


def deliver(ref, text, cid):
    if ref.partition("@")[0] in ended:
        return False
    heard.append(text)
    to.append(ref)
    return True


to: list[str] = []
runtime.deliver = deliver
runtime.session_ended = lambda name: name in ended
runtime.session_is_of = lambda org, name: True
runtime.my_persona = lambda org: "me"
runtime.session_state = lambda ref: "idle"
runtime.live_session_rows = lambda org: []
runtime.notify = lambda ref, text: True
runtime.reviewer = lambda org: None
runtime.tell_owner = tell_owner
activity.record_review = lambda **kw: None
api_auth.principal_from_request = principal
api._caller_session = lambda request: (who.get("session", "s1"), ORG)
api._session_label = lambda session: "Builder"
http = TestClient(Starlette(routes=api.routes))
service = runtime.ask_service()
now_iso = asks.now_iso
asks.now_iso = lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time()))


def run(c: dict):
    do = c["do"]
    if do == "post":
        who["kind"], who["session"] = c.get("as", "operator"), c.get("session", "s1")
        r = http.post("/api/summary/" + c["path"], json=c["body"])
        return {"status": r.status_code, "body": r.json()}
    if do == "tick":
        return service.tick(ORG, owner=f"@{NAME}:")
    if do == "card":
        read = getattr(service, "card", None) or service.store.get
        return read(ORG, c["key"])
    if do == "mine":                                        # the operator's own row, where there is one
        return service.answers.get(ORG, c["key"]) if hasattr(service, "answers") else None
    if do == "pass":                                        # the asks loop's, in its order (entrypoints/api.py)
        service.tick(ORG, owner=f"@{NAME}:")
        runtime.succession().tick(ORG)
        return runtime.message_service().tick(ORG, f"@{NAME}:")
    if do == "ended":
        return ended.add(c["session"])
    if do == "write":                                       # what post_message does once the page has named the session
        return runtime.message_service().send(ORG, to=c["to"], text=c["text"], place={"kind": "section", "ref": "a", "about": ""},
                                              by="op", machine_tag=NAME)
    if do == "messages":
        return runtime.message_service().for_page(ORG, {}, lambda ref: ref)
    if do == "answers":                                     # who answers here, as an approval would write it
        return runtime.answering_store().write(ORG, "me", {"session": c["ref"], "at": asks.now_iso()})
    if do == "talk":
        return runtime.page_talk(ORG)
    if do == "to":
        return to
    if do == "heard":
        return heard
    if do == "refused":
        return len(refused)
    raise ValueError(do)


print(json.dumps({"ready": NAME}), flush=True)
for line in sys.stdin:
    for attempt in range(8):
        try:
            out = {"ok": run(json.loads(line))}
            break
        except sqlite3.OperationalError as exc:             # the worker is writing too; production shares one process
            out = {"error": f"{type(exc).__name__}: {exc}"}
            time.sleep(0.05 * (attempt + 1))
        except WatermarkError as exc:                       # this clock is behind a row that arrived: the engine refuses until
            out = {"error": f"{type(exc).__name__}: {exc}"}  # it has caught up; the page says "didn't send", the loop comes back
            refused.append(1)
            time.sleep(0.5)
        except Exception as exc:  # noqa: BLE001
            out = {"error": f"{type(exc).__name__}: {exc}"}
            break
    print(json.dumps(out), flush=True)
