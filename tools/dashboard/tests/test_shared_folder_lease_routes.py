"""The session-facing lease and commit routes: the session and organization
come from the authenticated request, never the body."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.testclient import TestClient

from tools.dashboard import api_auth, shared_folder_host, shared_folder_routes
from tools.dashboard.shared_folder_host import FolderLeaseError


class FakeHost:
    def __init__(self):
        self.calls = []

    async def acquire(self, org, folder, session, *, wait_s):
        self.calls.append(("acquire", org, folder, session, wait_s))
        return {"ok": True, "state": "held"}

    async def release(self, org, folder, session, *, discard_uncommitted):
        self.calls.append(("release", org, folder, session, discard_uncommitted))
        raise FolderLeaseError("uncommitted_changes", "commit first", 409)

    async def prepare(self, org, folder, session, *, release):
        self.calls.append(("prepare", org, folder, session, release))
        return {"ok": True, "state": "prepared", "commit_id": "c-1", "commit_bytes": 5}

    async def confirm(self, org, folder, session, commit_id, *, principal, wait_s):
        self.calls.append(("confirm", commit_id, principal.subject))
        return {"ok": True, "state": "awaiting_approval", "approval_id": "ap-1"}


def _client(principal, org="autonomy"):
    class Identity(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            request.state.api_principal = principal
            request.state.api_organization = org
            return await call_next(request)

    app = Starlette(routes=shared_folder_routes.ROUTES)
    app.add_middleware(Identity)
    return TestClient(app)


SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1", org="autonomy")


@pytest.fixture
def host(monkeypatch):
    fake = FakeHost()
    monkeypatch.setattr(shared_folder_host, "_host", fake)
    return fake


def test_acquire_uses_the_bearers_session_and_organization(host):
    r = _client(SESSION).post("/api/shared-folders/librarian-db/lease",
                              json={"action": "acquire", "session": "someone-else",
                                    "org": "other", "wait_seconds": 999})
    assert r.status_code == 200 and r.json()["state"] == "held"
    assert host.calls == [("acquire", "autonomy", "librarian-db", "auto-1", 60.0)]


def test_a_refusal_carries_its_code_and_status(host):
    r = _client(SESSION).post("/api/shared-folders/librarian-db/lease", json={"action": "release"})
    assert r.status_code == 409 and r.json()["error"] == "uncommitted_changes"


def test_prepare_then_confirm_over_the_limit_answers_202(host):
    client = _client(SESSION)
    prepared = client.post("/api/shared-folders/librarian-db/commit", json={"action": "prepare"})
    assert prepared.json()["commit_bytes"] == 5
    r = client.post("/api/shared-folders/librarian-db/commit",
                    json={"action": "confirm", "commit_id": "c-1"})
    assert r.status_code == 202 and r.json()["approval_id"] == "ap-1"
    assert ("confirm", "c-1", "auto-1") in host.calls


@pytest.mark.parametrize("principal,status", [
    (api_auth.COMPATIBILITY_PRINCIPAL, 403),
    (api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="op"), 403),
])
def test_only_a_session_may_ask(host, principal, status):
    r = _client(principal).post("/api/shared-folders/librarian-db/lease", json={"action": "acquire"})
    assert r.status_code == status and host.calls == []


def test_a_request_without_an_organization_or_with_a_bad_folder_is_refused(host):
    assert _client(SESSION, org=None).post(
        "/api/shared-folders/librarian-db/lease", json={}).status_code == 400
    assert _client(SESSION).post(
        "/api/shared-folders/Not..Valid/lease", json={}).status_code == 404
