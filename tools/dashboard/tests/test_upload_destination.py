"""POST /api/upload: files land only in the uploads folder or the named
session's run directory, whoever calls."""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard import server as srv

CALLERS = [
    api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid"),
    api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="host-1"),
    api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1", org="alpha"),
]


@pytest.fixture(params=CALLERS, ids=lambda p: p.kind.name)
def client(request, tmp_path, monkeypatch):
    principal = request.param
    monkeypatch.setattr(srv, "_REPO_ROOT", tmp_path / "repo")
    monkeypatch.setattr(srv, "DATA_ROOT", tmp_path / "data")
    monkeypatch.setattr(srv, "AGENT_RUNS_DIR", tmp_path / "data" / "agent-runs")
    (tmp_path / "repo").mkdir()

    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {})["api_principal"] = principal
            await self.app(scope, receive, send)
    app = Starlette(routes=[Route("/api/upload", srv.api_upload, methods=["POST"])])
    app.add_middleware(Stamp)
    return TestClient(app)


def _files(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


@pytest.mark.parametrize("folder", ["notes", "data/uploads", "", "../elsewhere", "/abs"])
def test_a_folder_is_refused_and_nothing_is_written(client, tmp_path, folder):
    r = client.post("/api/upload", data={"path": folder}, files={"file": ("a.txt", b"x")})
    assert (r.status_code, r.json()) == (400, {"error": "path is not accepted"})
    assert _files(tmp_path) == []


@pytest.mark.parametrize("name", ["a.txt", "../../repo/a.txt", "/abs/a.txt", "x/../../a.txt"])
def test_a_file_lands_in_the_uploads_folder_whatever_its_name(client, tmp_path, name):
    r = client.post("/api/upload", files={"file": (name, b"x")})
    assert r.status_code == 200, r.text
    (written,) = _files(tmp_path)
    assert written.startswith("data/uploads/") and written.count("/") == 2
