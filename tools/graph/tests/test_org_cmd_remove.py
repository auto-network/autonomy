"""auto-epr2e: ``graph org remove`` goes through the dashboard's
DELETE /api/orgs/<slug>, the one place that knows whether the org's sync
channel is armed, and prints the backup and every row it left or removed.
The transport (link_cmd._api_request) is stubbed; nothing touches a store."""

from __future__ import annotations

import io
import json
import sys
import urllib.error
from contextlib import redirect_stderr, redirect_stdout

from tools.graph import cli, link_cmd


def _run(argv, dashboard, monkeypatch):
    monkeypatch.setattr(link_cmd, "_api_request", dashboard)
    out, err = io.StringIO(), io.StringIO()
    saved, sys.argv = sys.argv, ["graph", *argv]
    code = 0
    try:
        with redirect_stdout(out), redirect_stderr(err):
            try:
                cli.main()
            except SystemExit as exc:
                code = int(exc.code or 0)
    finally:
        sys.argv = saved
    return code, out.getvalue(), err.getvalue()


REPORT = {
    "slug": "boatlore", "removed": True, "references": [],
    "backup": "/data/orgs/boatlore.db.forgotten-20261120T205000Z",
    "leftovers": [
        {"store": "personal", "set_id": "autonomy.network.storage-delegate", "key": "ab" * 32,
         "setting_id": "s1", "removed": False},
    ],
}


def test_remove_is_the_dashboards_delete_and_prints_what_remained(monkeypatch):
    seen = []

    def dashboard(method, path, **_):
        seen.append((method, path))
        return REPORT

    code, out, _ = _run(["org", "remove", "boatlore"], dashboard, monkeypatch)
    assert code == 0
    assert seen == [("DELETE", "/api/orgs/boatlore")]
    assert "backup: /data/orgs/boatlore.db.forgotten-20261120T205000Z" in out
    assert ("left (pass --everywhere to remove): personal/autonomy.network.storage-delegate "
            f"key={'ab' * 32}") in out

    seen.clear()
    _run(["org", "remove", "boatlore", "--everywhere", "--force"], dashboard, monkeypatch)
    assert seen == [("DELETE", "/api/orgs/boatlore?force=1&everywhere=1")]


def test_an_armed_channel_refusal_is_printed_and_nothing_is_removed(monkeypatch):
    def dashboard(method, path, **_):
        body = json.dumps({"error": "boatlore's sync channel is armed in this dashboard",
                           "refusal": "org-channel-armed"}).encode()
        raise urllib.error.HTTPError(path, 409, "Conflict", {}, io.BytesIO(body))

    code, out, err = _run(["org", "remove", "boatlore"], dashboard, monkeypatch)
    assert code == 1
    assert "sync channel is armed" in err and "--force" in err
    assert "Removed" not in out
