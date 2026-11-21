"""auto-epr2e: ``graph org remove`` goes through the dashboard's
DELETE /api/orgs/<slug>, the one place that holds the org's sync channel
(it disarms it, auto-ozhzm), and prints the backup and every row it left or
removed.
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
    assert (f"personal/autonomy.network.storage-delegate key={'ab' * 32}: "
            "left (pass --everywhere to remove)") in out

    seen.clear()
    _run(["org", "remove", "boatlore", "--everywhere", "--force"], dashboard, monkeypatch)
    assert seen == [("DELETE", "/api/orgs/boatlore?force=1&everywhere=1")]


def test_a_refusal_is_printed_and_nothing_is_removed(monkeypatch):
    def dashboard(method, path, **_):
        body = json.dumps({"error": "cannot remove org 'boatlore': 1 cross-DB reference(s)",
                           "references": [{"org": "personal", "set_id": "s", "key": "boatlore",
                                           "reason": "key_equals"}]}).encode()
        raise urllib.error.HTTPError(path, 409, "Conflict", {}, io.BytesIO(body))

    code, out, err = _run(["org", "remove", "boatlore"], dashboard, monkeypatch)
    assert code == 1
    assert "cross-DB reference" in err and "--force" in err
    assert "personal/s key=boatlore reason=key_equals" in err
    assert "Removed" not in out


# auto-epr2e: retire. The registry binding cannot be deleted; it lapses
# unless renewed, and the only renewal is the sign-on step on a node holding
# the org's sealed root. Retire = the founder check, the lapse date, Forget.
ROOT = "11" * 32
BINDING = {"registry": "auto.network", "org_uuid": "6f1c2a8e-1d3b-4c5a-9e7f-0a1b2c3d4e5f",
           "root_pub": ROOT, "registry_url": "https://auto.network",
           "binding_expires_at": "2026-12-12T00:00:00Z"}


def _retire_dashboard(key):
    seen = []

    def dashboard(method, path, **_):
        seen.append((method, path))
        if path == "/api/network/binding?org=boatlore":
            return BINDING
        if path == "/api/network/org-key?org=boatlore":
            if key is None:
                raise urllib.error.HTTPError(path, 404, "Not Found", {}, io.BytesIO(
                    b'{"error": "This organization has no signing key yet."}'))
            return key
        if method == "DELETE":
            return REPORT
        raise AssertionError((method, path))
    return dashboard, seen


def test_retire_states_the_lapse_and_forgets_only_for_the_founder(monkeypatch):
    founder, seen = _retire_dashboard({"root_pub": ROOT, "sealed_root_key": "sealed"})
    code, out, _ = _run(["org", "retire", "boatlore", "--everywhere"], founder, monkeypatch)
    assert code == 0
    assert "registry https://auto.network, org 6f1c2a8e-1d3b-4c5a-9e7f-0a1b2c3d4e5f" in out
    assert "lapses on 2026-12-12T00:00:00Z; the name is reclaimable after" in out
    assert "run `graph org retire boatlore` there too" in out
    assert seen[-1] == ("DELETE", "/api/orgs/boatlore?everywhere=1")

    for key in (None, {"root_pub": ROOT}, {"root_pub": "22" * 32, "sealed_root_key": "s"}):
        member, seen = _retire_dashboard(key)
        code, out, err = _run(["org", "retire", "boatlore"], member, monkeypatch)
        assert code == 1, key
        assert ("does not hold boatlore's sealed org root" in err
                or "not a registered organization this node founded" in err), err
        assert all(method != "DELETE" for method, _ in seen), key


def test_a_fleet_wide_forget_says_it_kicked_the_org(monkeypatch):
    """auto-xlzsu: RemovalReport.kicked carried the roster kick (auto-5pafd),
    but graph org remove printed nothing about it (Home, 21:25)."""
    kicked = dict(REPORT, kicked="ab12" * 16)
    code, out, _ = _run(["org", "remove", "boatlore"], lambda m, p, **_: kicked, monkeypatch)
    assert code == 0
    assert ("kicked from the fleet org roster (ab12ab12ab12): every machine of your fleet "
            "forgets boatlore at its next sync round") in out
    _, plain, _ = _run(["org", "remove", "boatlore"], lambda m, p, **_: REPORT, monkeypatch)
    assert "kicked" not in plain
