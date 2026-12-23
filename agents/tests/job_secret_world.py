"""The two processes of test_job_secret_path: ``dashboard`` and ``dispatcher``.

Each runs as its own process, with its own memory, as on a machine: only the
first holds the key of the vault. ``docker`` is a script on PATH that notes
what it was told."""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ORG, NAME = "widgets", "disclosure.denylist"


def dashboard(port: int, terms: str) -> None:
    import hashlib

    import uvicorn

    from agents import dispatch_db, librarian_db
    from tools.dashboard import server
    from tools.dashboard.dao import auth_db
    from tools.graph import harness_credentials as hv, settings_ops
    from tools.graph.db import GraphDB
    from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID
    from tools.vault import key_holder
    from tools.vault.personal_object import derive_delegate_audited_recipient
    from tools.vault.store import VaultStore

    db = Path(os.environ["AUTONOMY_DATA_ROOT"]) / "personal.db"
    key_holder._scoped_db = lambda _set_id, _org: db
    GraphDB(db).close()
    GraphDB.close_all_pooled()
    private, public = derive_delegate_audited_recipient(bytes(range(32)))
    with VaultStore(db) as store:
        store.put_delegate_audited_recipient(public)
    settings_ops.set_personal_delegate_audited_key(private)
    settings_ops.set_vault_key_holder(object())
    hv.write_account("claude", "org-A", {"setup": "SIGNIN-VALUE", "alias": "a", "scopes": "user:inference",
                                         "setup_minted_at": datetime.now(timezone.utc).isoformat()})
    if terms:
        settings_ops.write_by_key(VAULT_AUDITED_SET_ID, 1, f"{ORG}:{NAME}", {"value": terms}, org=None)
    token = "dispatcher-token"
    auth_db.insert_scoped_service_token(
        hashlib.sha256(token.encode()).hexdigest(), "dispatcher-monitor",
        capabilities=[{"method": "POST", "path": f"/api/monitor/dispatch-signins/{x}"} for x in ("choose", "deliver")],
        application_scope="dispatcher-monitor", resource_audience="dashboard-local",
        source_approval_id="test", expires_at=time.time() + 3600)
    Path(os.environ["AUTONOMY_DISPATCH_TOKEN_FILE"]).write_text(token)
    dispatch_db.init_db()
    librarian_db.enqueue("disclosure_scan", json.dumps({"org": ORG, "commits": json.loads(os.environ["COMMITS"]),
                                                        "session": "auto-1", "repo": "autonomy"}))
    uvicorn.run(server.app, host="127.0.0.1", port=port, lifespan="off", log_level="info")


def dispatcher() -> None:
    from agents import dispatcher as d
    from agents.librarian_db import dequeue
    from agents.librarians.disclosure_scanner import primer

    primer.clone_of = lambda _values: Path(os.environ["CLONE"])
    lib = d.start_librarian(dequeue(1))
    if lib is not None:
        d._record_librarian_launch(lib)
    print("LAUNCHED", lib and lib.container_id)


if __name__ == "__main__":
    dashboard(int(sys.argv[2]), sys.argv[3]) if sys.argv[1] == "dashboard" else dispatcher()
