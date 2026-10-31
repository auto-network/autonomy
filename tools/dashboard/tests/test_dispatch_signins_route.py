"""auto-u0q28 step 1: the dispatcher's launcher asks the dashboard to choose
an account before docker run and to deliver its sign-ins into the container
after; replies carry names only, and the dispatcher's scoped token holds
these routes and no settings read."""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("starlette")

from starlette.requests import Request  # noqa: E402

from tools.dashboard import api_auth  # noqa: E402

CHOOSE = "/api/monitor/dispatch-signins/choose"
DELIVER = "/api/monitor/dispatch-signins/deliver"
DISPATCHER = api_auth.ApiPrincipal(
    api_auth.ApiPrincipalKind.EXTERNAL_SERVICE, subject="dispatcher-monitor",
    api_capabilities=(("POST", CHOOSE), ("POST", DELIVER)),
    application_scope="dispatcher-monitor", resource_audience="dashboard-local")
SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="auto-x")


def _call(handler, path, principal, body):
    raw = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    request = Request({"type": "http", "method": "POST", "path": path, "headers": [],
                       "query_string": b"", "state": {"api_principal": principal}},
                      receive)
    response = asyncio.run(handler(request))
    return response.status_code, json.loads(response.body)


@pytest.fixture
def launcher(monkeypatch):
    from agents import session_launcher as sl

    delivered = []
    monkeypatch.setattr(sl, "choose_launch_signins", lambda harness, account_id: (
        "org-A", [sl.CLAUDE_BUNDLE_FILENAME],
        {"harness": "claude", "account_id": "org-A", "method": "headroom",
         "candidates": ["org-A", "org-B"], "excluded": []}))
    monkeypatch.setattr(sl, "open_launch_signins", lambda harness, account_id: {
        sl.CLAUDE_BUNDLE_FILENAME: b"SECRET-BUNDLE"})
    monkeypatch.setattr(sl, "deliver_signins", lambda container, payloads, **k:
                        delivered.append((container, payloads)) or [])
    return delivered


def test_the_choice_names_the_account_and_files_and_delivers_nothing(launcher):
    from tools.dashboard import server

    status, body = _call(server.api_monitor_dispatch_signin_choose, CHOOSE, DISPATCHER,
                         {"harness": "claude"})
    assert status == 200
    assert body["account_id"] == "org-A"
    assert body["signins"] == ["claude-credentials.json"]
    assert body["selection"]["candidates_count"] == 2
    assert "candidates" not in body["selection"]
    assert launcher == []


def test_delivery_goes_to_the_named_container_and_only_names_come_back(launcher):
    from tools.dashboard import server

    status, body = _call(server.api_monitor_dispatch_signin_deliver, DELIVER, DISPATCHER,
                         {"container": "0123abcd", "harness": "claude",
                          "account_id": "org-A"})
    assert status == 200
    assert "SECRET" not in json.dumps(body)
    assert body == {"delivered": ["claude-credentials.json"]}
    assert launcher == [("0123abcd", {"claude-credentials.json": b"SECRET-BUNDLE"})]


@pytest.mark.parametrize("handler, path", [
    ("api_monitor_dispatch_signin_choose", CHOOSE),
    ("api_monitor_dispatch_signin_deliver", DELIVER)])
def test_a_session_bearer_is_refused(launcher, handler, path):
    from tools.dashboard import server

    status, _ = _call(getattr(server, handler), path, SESSION,
                      {"container": "c", "harness": "claude", "account_id": "org-A"})
    assert status == 403 and launcher == []


def test_the_dispatcher_token_holds_the_routes_and_no_settings_read(tmp_path, monkeypatch):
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
    assert CHOOSE in paths and DELIVER in paths
    assert not any(p.startswith("/api/graph/settings") for p in paths)
