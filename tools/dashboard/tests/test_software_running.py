"""GET /api/software/running names the code of the process that answers, not
the checkout it was started from (a landing moves the checkout first)."""
from __future__ import annotations

import subprocess

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, remote_api, server, software_update, unlock_routes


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


@pytest.fixture
def checkout(monkeypatch, tmp_path):
    """A checkout with one commit, and a process that started on it."""
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), "-c", "user.email=t@t", "-c", "user.name=t",
                               "-c", "commit.gpgsign=false", *args], check=True,
                              capture_output=True, text=True).stdout.strip()

    def land(*paths):
        for path in paths:
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_text("changed\n")
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "land")
        return git("rev-parse", "HEAD")

    git("init", "-q")
    started_on = land()
    monkeypatch.setattr(server, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(software_update, "_REPO_ROOT", tmp_path)
    monkeypatch.setattr(server, "_RUNNING_CODE", server._code_at_start())
    return started_on, land


def test_code_is_not_live_until_a_new_process_answers(monkeypatch, checkout):
    started_on, land = checkout
    landed = land("tools/dashboard/server.py", "tools/dashboard/static/app.js")

    body = _get(monkeypatch, SESSION).json()
    assert (body["commit"], body["checkout"], body["live"]) == (started_on, landed, False)
    assert body["waiting_for"] == ["tools/dashboard/server.py"]

    monkeypatch.setattr(server, "_RUNNING_CODE", server._code_at_start())     # the new process
    body = _get(monkeypatch, SESSION).json()
    assert (body["commit"], body["live"], body["waiting_for"]) == (landed, True, [])


@pytest.mark.parametrize("path", [
    "tools/dashboard/static/app.js", "tools/dashboard/plugins/summary/summary-view.html",
    "tools/dashboard/templates/base.html", "tools/dashboard/tests/test_x.py", "tools/graph/cli.py",
    "deploy/VOICE.md"])
def test_a_file_no_process_imports_is_live_at_once(monkeypatch, checkout, path):
    started_on, land = checkout
    landed = land(path)
    body = _get(monkeypatch, SESSION).json()
    assert (body["commit"], body["checkout"], body["live"]) == (started_on, landed, True)


def test_a_plugins_manifest_waits_for_a_restart(monkeypatch, checkout):
    _started_on, land = checkout
    land("tools/dashboard/plugins/summary/plugin.yaml")
    body = _get(monkeypatch, SESSION).json()
    assert (body["live"], body["waiting_for"]) == (False, ["tools/dashboard/plugins/summary/plugin.yaml"])


def test_unknown_is_not_reported_as_live(monkeypatch, checkout):
    monkeypatch.setattr(server, "_RUNNING_CODE", {"commit": ""})
    assert _get(monkeypatch, SESSION).json()["live"] is None


def test_a_checkout_without_git_answers_with_no_commit(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_REPO_ROOT", tmp_path / "absent")
    assert server._code_at_start()["commit"] == ""


def test_an_organizations_session_may_ask_another_machine():
    assert remote_api.scoped_fleet_allowed(server.api_software_running.__remote__)


@pytest.mark.parametrize("principal", [None])
def test_a_caller_without_identity_is_refused(monkeypatch, principal):
    assert _get(monkeypatch, principal).status_code == 401


def test_the_commit_is_read_before_any_of_our_code_is_imported():
    """Else a process that took an old file could answer with the new commit."""
    import ast
    from pathlib import Path

    for node in ast.parse(Path(server.__file__).read_text(encoding="utf-8")).body:
        names = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                 else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
        assert not any(name.split(".")[0] in ("tools", "agents") for name in names), ast.unparse(node)
        if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "_RUNNING_CODE":
            return
    raise AssertionError("_RUNNING_CODE is gone")
