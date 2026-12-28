"""``graph org create``: queue the org_create Central approval, wait, report.

The command never creates anything itself and takes no password: the
operator's approval runs the one creation path. These tests replace the
dashboard transport (link_cmd._api_request) and check the exact request, the
held wait, and every outcome the command reports.
"""

from __future__ import annotations

import io
import json
import sys
import urllib.error
from contextlib import redirect_stderr, redirect_stdout

import pytest

from tools.graph import cli, link_cmd

FOUNDED = {
    "approved": True,
    "execution": {
        "ok": True,
        "org": {"id": "0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b", "slug": "ember",
                "type": "shared", "created_at": "2026-10-26T22:00:00Z", "db_path": "x"},
        "identity": {"root_pub": "ab" * 32, "genesis_id": "cd" * 32,
                     "founder_persona_pub": "ef" * 32, "event_ids": ["cd" * 32, "1" * 64,
                                                                     "2" * 64, "3" * 64]},
    },
}


class Dashboard:
    """Answers the approvals API the way the bridge does."""

    def __init__(self, results, *, refuse=None):
        self.calls = []
        self.results = list(results)
        self.refuse = refuse

    def __call__(self, method, path, *, body=None, timeout=None):
        self.calls.append((method, path, body))
        if method == "POST" and path == "/api/approvals":
            if self.refuse:
                raise urllib.error.HTTPError(path, 400, "Bad Request", {},
                                             io.BytesIO(json.dumps(self.refuse).encode()))
            return {"id": "central-abc"}
        if method == "GET":
            item = self.results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return {"id": "central-abc", "kind": "org_create", "result": item}
        if method == "POST" and path.endswith("/cancel"):
            return {"id": "central-abc"}
        raise AssertionError((method, path))


def _run(argv, dashboard, monkeypatch):
    monkeypatch.setattr(link_cmd, "_api_request", dashboard)
    monkeypatch.setattr("time.sleep", lambda _s: None)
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


def test_queues_the_exact_request_and_reports_the_founding(monkeypatch, tmp_path):
    identity = tmp_path / "ember.json"
    identity.write_text(json.dumps({"name": "Ember", "color": "#2D7DD2"}))
    dashboard = Dashboard([None, None, FOUNDED])  # two holds elapse undecided
    code, out, err = _run(["org", "create", "ember", "--identity", str(identity)],
                          dashboard, monkeypatch)
    assert code == 0, err
    assert dashboard.calls[0] == ("POST", "/api/approvals", {
        "kind": "org_create",
        "request": {"slug": "ember", "type": "shared",
                    "identity": {"name": "Ember", "color": "#2D7DD2"}},
    })
    assert [c[1] for c in dashboard.calls[1:]] == ["/api/approvals/central-abc?wait=55"] * 3
    assert "central-abc queued" in err
    printed = json.loads(out[out.index("{"):out.rindex("}") + 1])      # a busy store may warn before it
    assert printed == {"org": FOUNDED["execution"]["org"],
                       "identity": FOUNDED["execution"]["identity"]}
    assert "✓ Org founded: ember" in out


def test_transport_hiccups_keep_waiting(monkeypatch):
    dashboard = Dashboard([urllib.error.URLError("restarting"),
                           urllib.error.HTTPError("x", 503, "busy", {}, io.BytesIO(b"{}")),
                           FOUNDED])
    code, _out, err = _run(["org", "create", "ember"], dashboard, monkeypatch)
    assert code == 0, err


def test_decline_exits_1_and_says_nothing_was_created(monkeypatch):
    dashboard = Dashboard([{"approved": False, "outcome": "declined"}])
    code, out, err = _run(["org", "create", "ember"], dashboard, monkeypatch)
    assert code == 1
    assert "declined; nothing was created" in err
    assert out == ""


def test_failed_execution_exits_2(monkeypatch):
    dashboard = Dashboard([{"approved": True, "execution": {"ok": False, "error": "boom"}}])
    code, _out, err = _run(["org", "create", "ember"], dashboard, monkeypatch)
    assert code == 2 and "boom" in err


def test_refusal_shows_the_dashboards_reason(monkeypatch):
    dashboard = Dashboard([], refuse={"error": "invalid_request",
                                      "detail": "an organization named 'ember' already exists"})
    code, _out, err = _run(["org", "create", "ember"], dashboard, monkeypatch)
    assert code == 2
    assert "already exists" in err
    assert len(dashboard.calls) == 1


def test_interrupt_withdraws_the_request(monkeypatch):
    dashboard = Dashboard([KeyboardInterrupt()])
    code, _out, err = _run(["org", "create", "ember"], dashboard, monkeypatch)
    assert code == 130
    assert dashboard.calls[-1] == ("POST", "/api/approvals/central-abc/cancel", {})
    assert "withdrawn" in err


@pytest.mark.parametrize("argv", [
    ["org", "create", "ember", "--password-stdin"],
    ["org", "create", "ember", "--password-fd", "3"],
    ["org", "create", "ember", "--type", "bogus"],
])
def test_no_password_options(argv, monkeypatch):
    dashboard = Dashboard([FOUNDED])
    code, _out, _err = _run(argv, dashboard, monkeypatch)
    assert code == 2  # argparse usage error
    assert dashboard.calls == []


def test_type_is_passed_through_for_the_dashboard_to_judge(monkeypatch):
    dashboard = Dashboard([], refuse={"error": "invalid_request", "detail": "type must be shared"})
    code, _out, err = _run(["org", "create", "ember", "--type", "personal"],
                           dashboard, monkeypatch)
    assert code == 2 and "type must be shared" in err
    assert dashboard.calls[0][2]["request"]["type"] == "personal"
