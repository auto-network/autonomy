"""``graph harness`` — the account/usage diagnostic, read from any seat.

Bead auto-177b8. Two defects are pinned here.

The command used to default ``--org`` to ``personal`` and send it as
``X-Graph-Org``. The rows are ``@home("personal")``, but a container seat's
bearer names its own organization, and the dashboard refuses a request whose
bearer and header disagree — so every session saw "no harness accounts are
known" while the dashboard was serving the rows. Sending no org at all lets
the server resolve the declared home.

Live session counts came from ``/api/dao/recent_sessions``, which
deliberately excludes live sessions; the rows it does return include agentic
runs with no ``harness``, which is where ``--json``'s ``None:None`` key came
from.
"""
from __future__ import annotations

import argparse
import io
import json
from contextlib import redirect_stdout

import logging

import pytest

from tools.graph import harness_cmd


@pytest.fixture(autouse=True)
def _no_dashboard_stdout_logging():
    """`graph harness` runs in a process that never installs the dashboard's
    log channels. In a broad xdist run, a dashboard test module that imports
    tools.dashboard.server configures them at collection time, and their
    stdout handler then writes warnings into the JSON these tests parse
    (auto-hc9gy). Detach the dashboard's tagged root handlers for the test
    and put them back after, so the command runs as it does in production."""
    try:
        from tools.dashboard import log_channels
        tag = log_channels._TAG
    except Exception:
        yield
        return
    root = logging.getLogger()
    detached = [h for h in root.handlers if getattr(h, tag, None) is not None]
    for handler in detached:
        root.removeHandler(handler)
    try:
        yield
    finally:
        for handler in detached:
            if handler not in root.handlers:
                root.addHandler(handler)


def _capture(args, *, responses) -> tuple[str, list[tuple[str, str | None]]]:
    """Run cmd_harness_status against canned API responses.

    Returns the printed output and every (path, org) the command asked for,
    so a test can assert on what went over the wire as well as what printed.
    """
    asked: list[tuple[str, str | None]] = []

    def _fake_get_json(path, *, org=None, timeout=30):
        asked.append((path, org))
        for prefix, payload in responses.items():
            if path.startswith(prefix):
                return payload
        raise AssertionError(f"unexpected request: {path}")

    original = harness_cmd._get_json
    harness_cmd._get_json = _fake_get_json
    try:
        out = io.StringIO()
        with redirect_stdout(out):
            harness_cmd.cmd_harness_status(args)
        return out.getvalue(), asked
    finally:
        harness_cmd._get_json = original


def _usage_member(*, harness, alias=None, account_id=None, used=10.0):
    return {"payload": {
        "harness": harness, "alias": alias, "account_id": account_id,
        "identity_label": alias or "default", "status": "ok",
        "source": "probe_headers", "updated_at": "2026-09-07T21:00:00Z",
        "windows": {"long": {"used_percent": used, "window_minutes": 10080,
                             "resets_at": 4102444800}},
    }}


_TWO_CLAUDE_ACCOUNTS = {
    "/api/graph/settings/dashboard.harness.usage": {"members": [
        _usage_member(harness="claude", alias="gmail", account_id="org-G"),
        _usage_member(harness="claude", alias="auto-network", account_id="org-A"),
    ]},
    "/api/dao/session_status": {"rows": []},
}


def test_harness_status_sends_no_org_by_default():
    _, asked = _capture(
        argparse.Namespace(org=None, json=False), responses=_TWO_CLAUDE_ACCOUNTS,
    )
    settings_calls = [(p, o) for p, o in asked if "/settings/" in p]
    assert settings_calls, "expected at least one Settings read"
    assert all(org is None for _, org in settings_calls)


def test_harness_status_sends_an_org_only_when_asked():
    _, asked = _capture(
        argparse.Namespace(org="personal", json=False),
        responses=_TWO_CLAUDE_ACCOUNTS,
    )
    assert all(org == "personal" for p, org in asked if "/settings/" in p)


def test_live_counts_come_from_session_status_not_recent_sessions():
    _, asked = _capture(
        argparse.Namespace(org=None, json=False), responses=_TWO_CLAUDE_ACCOUNTS,
    )
    paths = [p for p, _ in asked]
    assert any("/api/dao/session_status" in p for p in paths)
    assert not any("recent_sessions" in p for p in paths)


def _with_sessions(rows):
    return {**_TWO_CLAUDE_ACCOUNTS, "/api/dao/session_status": {"rows": rows}}


def test_live_sessions_are_keyed_by_the_credential_they_launched_with():
    out, _ = _capture(argparse.Namespace(org=None, json=True), responses=_with_sessions([
        {"tmux_name": "host-1", "harness": "claude",
         "harness_token": "org-G", "state": "ACTIVE"},
        {"tmux_name": "host-2", "harness": "claude",
         "harness_token": "org-G", "state": "ACTIVE"},
        {"tmux_name": "host-3", "harness": "claude",
         "harness_token": "org-A", "state": "ACTIVE"},
    ]))
    live = json.loads(out)["live_sessions"]
    assert live == {"claude:gmail": 2, "claude:auto-network": 1}


def test_no_none_none_key_from_agentic_and_stub_rows():
    """The rows that produced ``None:None``: an agentic run and a
    half-populated stub, neither of which is an ACTIVE session."""
    out, _ = _capture(argparse.Namespace(org=None, json=True), responses=_with_sessions([
        {"title": "Refresh Preview", "harness": None, "harness_token": None},
        {"tmux_name": "old", "harness": "codex", "harness_token": None,
         "state": "ENDED", "activity_state": "dead"},
    ]))
    assert json.loads(out)["live_sessions"] == {}


def test_a_session_with_no_recorded_credential_is_reported_not_attributed():
    out, _ = _capture(argparse.Namespace(org=None, json=False), responses=_with_sessions([
        {"tmux_name": "auto-1", "harness": "claude",
         "harness_token": None, "state": "ACTIVE"},
        {"tmux_name": "auto-2", "harness": "claude",
         "harness_token": None, "state": "ACTIVE"},
        {"tmux_name": "host-1", "harness": "claude",
         "harness_token": "org-G", "state": "ACTIVE"},
    ]))
    assert "2 live claude session(s) are not attributed" in out
    # The attributable account still shows its own count, not the total.
    gmail_line = next(ln for ln in out.splitlines() if "gmail" in ln)
    assert gmail_line.split()[-1] == "1"


def test_json_names_an_unattributed_bucket_rather_than_null():
    out, _ = _capture(argparse.Namespace(org=None, json=True), responses=_with_sessions([
        {"tmux_name": "auto-1", "harness": "claude",
         "harness_token": None, "state": "ACTIVE"},
    ]))
    assert json.loads(out)["live_sessions"] == {"claude:unattributed": 1}


def test_refresh_error_prints_under_a_refreshing_account(monkeypatch):
    """A Codex account's last refresh error is part of its vault record
    (tools/graph/harness_credentials.py), read beside the usage rows."""
    from tools.graph import harness_credentials as hv
    monkeypatch.setattr(
        hv, "list_accounts",
        lambda harness, **kw: [hv.Account("codex", "acct-C", {
            "alias": "default", "error": "refresh_token_reused",
        })] if harness == "codex" else [],
    )
    responses = {
        "/api/graph/settings/dashboard.harness.usage": {"members": [
            _usage_member(harness="codex", alias="default", account_id="acct-C"),
        ]},
        "/api/dao/session_status": {"rows": []},
    }
    out, _ = _capture(argparse.Namespace(org=None, json=False), responses=responses)
    assert "refresh error: refresh_token_reused" in out


def test_claude_refresh_error_is_not_printed(monkeypatch):
    """Claude credentials are no longer refreshed (auto-n9tdh), so a stored
    refresh error is stale and must not ask the operator to sign in."""
    from tools.graph import harness_credentials as hv
    monkeypatch.setattr(
        hv, "list_accounts",
        lambda harness, **kw: [hv.Account("claude", "org-G", {
            "alias": "gmail", "error": "invalid_grant: Refresh token expired",
        })] if harness == "claude" else [],
    )
    out, _ = _capture(argparse.Namespace(org=None, json=False), responses=_TWO_CLAUDE_ACCOUNTS)
    assert "refresh error" not in out


def test_dashboard_unreachable_reports_unknown_rather_than_zero():
    def _boom(path, *, org=None, timeout=30):
        raise OSError("connection refused")

    original = harness_cmd._get_json
    harness_cmd._get_json = _boom
    try:
        out = io.StringIO()
        with redirect_stdout(out):
            harness_cmd.cmd_harness_status(argparse.Namespace(org=None, json=False))
        assert "no harness accounts are known" in out.getvalue()
    finally:
        harness_cmd._get_json = original
