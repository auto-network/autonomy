"""GET /api/software/running names the code of the process that answers, not
the checkout it was started from (a landing moves the checkout first)."""
from __future__ import annotations

import subprocess

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, remote_api, server, unlock_routes


def _get(monkeypatch, principal):
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)

    class Identity:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http" and principal is not None:
                scope.setdefault("state", {})["api_principal"] = principal
            await self.app(scope, receive, send)

    app = Starlette(routes=[Route("/api/software/running", server.api_software_running)],
                    middleware=[Middleware(Identity), Middleware(remote_api.RemoteTargetGuard)])
    with TestClient(app) as client:
        return client.get("/api/software/running")


SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1", org="autonomy")


def test_it_keeps_the_commit_the_process_started_on(monkeypatch, tmp_path):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.email=t@t", "-c", "user.name=t",
                               "-c", "commit.gpgsign=false", *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "one")
    monkeypatch.setattr(server, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(server, "_RUNNING_CODE", server._code_at_start())
    started_on = git("rev-parse", "HEAD")
    git("commit", "-q", "--allow-empty", "-m", "landed while it runs")

    body = _get(monkeypatch, SESSION).json()

    assert body["commit"] == started_on != git("rev-parse", "HEAD")
    assert set(body) == {"commit", "pid", "started_at"}


def test_a_checkout_without_git_answers_with_no_commit(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_REPO_ROOT", tmp_path / "absent")
    assert server._code_at_start()["commit"] == ""


def test_an_organizations_session_may_ask_another_machine():
    assert remote_api.scoped_fleet_allowed(server.api_software_running.__remote__)


@pytest.mark.parametrize("principal", [None])
def test_a_caller_without_identity_is_refused(monkeypatch, principal):
    assert _get(monkeypatch, principal).status_code == 401
