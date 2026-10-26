"""Read a session's pull-request tracking as the operator sees it; runs in a
test node's dashboard (ACC_PASSWORD in the environment).

argv: session repo branch org. Runs the operator's Refresh for the org
(git sweep + host-mode pull-request discovery), then the row's own Refresh,
and reports the pull requests each shows for the row, plus the review
bindings stored for the row's branch in the org's store.
"""
import json
import os
import sys

os.environ["DASHBOARD_API"] = "https://localhost:8080"
from tools.vault import warm_client as w  # noqa: E402

session, repo, branch, org = sys.argv[1:5]
w.unlock(os.environ["ACC_PASSWORD"])


def reviews(payload):
    rows = payload if isinstance(payload, list) else [payload]
    for row in rows:
        if isinstance(row, dict) and row.get("session_name") == session and row.get("repo_name") == repo:
            sc = row.get("source_control") or {}
            return {"branch": row.get("branch"), "state": sc.get("state"), "reason": sc.get("reason"),
                    "details": sc.get("details"),
                    "reviews": [x.get("number") for x in sc.get("reviews") or []]}
    return {"row": None, "response": str(payload)[:600]}


org_refresh = reviews(w.call(f"/api/worktrees/refresh?org={org}", {}))
row_refresh = reviews(w.call(f"/api/worktrees/{session}/{repo}/refresh", {}))
from tools.graph import settings_ops  # noqa: E402
bindings = sorted(settings_ops.read_set("autonomy.worktree.review_binding",
                                        prefix=f"{session}:{repo}:{branch}", org=org).to_dict())
print(json.dumps({"org_refresh": org_refresh, "row_refresh": row_refresh, "bindings": bindings}))
