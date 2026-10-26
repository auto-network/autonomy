"""The test node's operator in Central, headless; runs in its dashboard
(ACC_PASSWORD in the environment).

The node's operator is the test identity fc-testnode onboarded; its password
unlocks it through tools/vault/warm_client exactly as the browser's password
unlock does (POST /api/identity/unlock/password), which sets the operator
cookie. Central's own routes then act with it, as the review dialog does:

  pending <scope>             the open items of application <scope>, each with
                              its review (GET /api/attention/items[/<id>])
  decide <id> <outcome>       POST /api/attention/items/<id>/approval-decision
                              {"outcome": granted|declined, "decision": {}}
                              with the page's Origin (Central's mutations are same-origin),
                              then the item's application result
  journal <set_id> <key>      a machine-homed row of this node (the execute-once journal)
  cookie                      the operator cookie, for a browser screenshot
                              (printed only; never part of a check's log)
"""
import json
import os
import sys
import urllib.error
import urllib.request

os.environ["DASHBOARD_API"] = "https://localhost:8080"
from tools.vault import warm_client as w  # noqa: E402

w.unlock(os.environ["ACC_PASSWORD"])
mode, args = sys.argv[1], sys.argv[2:]

if mode == "pending":
    items = w.call("/api/attention/items").get("items") or []
    out = []
    for it in items:
        if (it.get("application") or {}).get("scope") != args[0] \
                or it.get("attention_state") != "needs_attention":
            continue
        detail = w.call(f"/api/attention/items/{it['attention_id']}")
        review = detail.get("review") or {}
        out.append({"id": it["attention_id"], "title": it.get("title"), "summary": it.get("summary"),
                    "safe_review": review.get("safe_review"), "actions": review.get("actions"),
                    "renderer_id": review.get("renderer_id"),
                    "authority_requirement": review.get("authority_requirement")})
    print(json.dumps({"ok": True, "items": out}))
elif mode == "decide":
    aid, outcome = args
    # Central's mutations are same-origin only, as from the page itself.
    req = urllib.request.Request(
        f"{w.API}/api/attention/items/{aid}/approval-decision", method="POST",
        data=json.dumps({"outcome": outcome, "decision": {}}).encode(),
        headers={"Content-Type": "application/json", "Origin": w.API})
    try:
        r = json.loads(w._opener.open(req, timeout=60).read())
    except urllib.error.HTTPError as e:
        r = {"_status": e.code, "_body": e.read().decode()[:400]}
    after = w.call(f"/api/attention/items/{aid}")
    print(json.dumps({"ok": (r.get("resolution") or {}).get("outcome") == outcome, "decision": r,
                      "application_result": (after.get("review") or {}).get("application_result")}))
elif mode == "journal":
    from tools.graph import settings_ops
    row = settings_ops.read_set_key(args[0], args[1], org="machine", peers=[])
    print(json.dumps({"ok": row is not None, "row": (row or {}).get("payload")}, default=str))
elif mode == "cookie":
    print(json.dumps({"ok": True, "cookies": {c.name: c.value for c in w._jar}}))
else:
    sys.exit(f"unknown mode {mode}")
