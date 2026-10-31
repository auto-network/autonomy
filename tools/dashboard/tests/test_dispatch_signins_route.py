"""auto-u0q28 step 1: POST /api/monitor/dispatch-signins delivers a dispatched
launch's sign-ins into its container and replies with names only; the
dispatcher's scoped token holds this route and no settings read."""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("starlette")

from starlette.requests import Request  # noqa: E402

from tools.dashboard import api_auth  # noqa: E402

PATH = "/api/monitor/dispatch-signins"
DISPATCHER = api_auth.ApiPrincipal(
    api_auth.ApiPrincipalKind.EXTERNAL_SERVICE, subject="dispatcher-monitor",
    api_capabilities=(("POST", PATH),), application_scope="dispatcher-monitor",
    resource_audience="dashboard-local")
SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="auto-x")


def _call(principal, body):
    from tools.dashboard import server

    raw = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    request = Request({"type": "http", "method": "POST", "path": PATH, "headers": [],
                       "query_string": b"", "state": {"api_principal": principal}},
                      receive)
    response = asyncio.run(server.api_monitor_dispatch_signins(request))
    return response.status_code, json.loads(response.body)


@pytest.fixture
def opened(monkeypatch):
    from agents import session_launcher as sl

    delivered = []
    monkeypatch.setattr(sl, "open_launch_signins", lambda harness, account_id: (
        {sl.CLAUDE_BUNDLE_FILENAME: b"SECRET-BUNDLE"},
        {sl.CLAUDE_BUNDLE_FILENAME: "org-A"},
        {"harness": "claude", "account_id": "org-A", "method": "headroom",
         "candidates": ["org-A", "org-B"], "excluded": []}))
    monkeypatch.setattr(sl, "deliver_signins_in_background",
                        lambda container, payloads, accounts=None:
                        delivered.append((container, payloads, accounts)))
    return delivered


def test_the_signins_go_to_the_container_and_only_their_names_come_back(opened):
    status, body = _call(DISPATCHER, {"container": "auto-run-1", "harness": "claude"})
    assert status == 200
    assert "SECRET" not in json.dumps(body)
    assert body["account_id"] == "org-A"
    assert body["signins"] == ["claude-credentials.json"]
    assert body["selection"]["candidates_count"] == 2
    assert "candidates" not in body["selection"]
    assert opened == [("auto-run-1", {"claude-credentials.json": b"SECRET-BUNDLE"},
                       {"claude-credentials.json": "org-A"})]


def test_a_session_bearer_is_refused(opened):
    status, _ = _call(SESSION, {"container": "auto-x", "harness": "claude"})
    assert status == 403 and opened == []


def test_the_dispatcher_token_holds_the_route_and_no_settings_read(tmp_path, monkeypatch):
    from tools.dashboard import server
    from tools.dashboard.dao import auth_db
    from tools.network.storagekit import memory_cache

    minted = {}
    monkeypatch.setattr(memory_cache, "assert_memory_backed", lambda path, **k: None)
    monkeypatch.setattr(auth_db, "insert_scoped_service_token",
                        lambda _hash, _name, **kw: minted.update(kw))
    monkeypatch.setenv("AUTONOMY_DISPATCH_TOKEN_FILE", str(tmp_path / "dispatcher" / "token"))
    monkeypatch.setattr(server, "_LEGACY_DISPATCHER_TOKEN_FILE", tmp_path / ".dispatch_token")
    server._ensure_dispatcher_service_token()
    paths = [c["path"] for c in minted["capabilities"]]
    assert PATH in paths
    assert not any(p.startswith("/api/graph/settings") for p in paths)
