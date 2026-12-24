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


@pytest.fixture
def run(client, tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "_session_not_the_callers", lambda request, name: False)

    async def delivered(session, host_path, **_kw):
        return host_path
    monkeypatch.setattr(srv, "_deliver_file", delivered)
    run = tmp_path / "data" / "agent-runs" / "auto-1-20260101-100000"
    run.mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    return run


def _upload(client, name="a.txt"):
    return client.post("/api/upload", data={"tmux_session": "auto-1"}, files={"file": (name, b"x")})


def test_a_sessions_file_lands_in_its_run_directory(client, run):
    assert [_upload(client).json()["files"][0]["rel_path"] for _ in range(3)] == [".uploads/a.txt", ".uploads/a_1.txt", ".uploads/a_2.txt"]
    assert _files(run) == [".uploads/a.txt", ".uploads/a_1.txt", ".uploads/a_2.txt"]


def test_and_nowhere_else_wherever_its_folder_leads(client, run, tmp_path):
    for target in (tmp_path / "elsewhere", "../../../elsewhere", tmp_path / "not-there"):
        (run / ".uploads").symlink_to(target)
        assert _upload(client).status_code == 409
        (run / ".uploads").unlink()
    (run / ".uploads").write_text("a file")
    assert _upload(client).status_code == 409
    assert _files(tmp_path / "elsewhere") == [] and not (tmp_path / "not-there").exists()


def test_a_name_that_is_a_link_is_taken(client, run, tmp_path):
    (run / ".uploads").mkdir()
    (run / ".uploads" / "a.txt").symlink_to(tmp_path / "elsewhere" / "a.txt")
    assert _upload(client).json()["filename"] == "a_1.txt"
    assert _files(tmp_path / "elsewhere") == []


def test_what_is_handed_on_is_what_was_stored(run, tmp_path, monkeypatch):
    """The session's folder may be another one by then."""
    from types import SimpleNamespace

    (tmp_path / "elsewhere" / "a.txt").write_text("kept")
    (run / ".uploads").symlink_to(tmp_path / "elsewhere")
    handed = []

    def docker(argv, **_kw):
        if argv[:2] == ["docker", "cp"]:
            handed.append((open(argv[2]).read(), argv[3]))
        return SimpleNamespace(returncode=0, stdout="true\n", stderr="")
    monkeypatch.setattr(srv.subprocess, "run", docker)
    assert srv._deliver_file_to_session("auto-1", str(run / ".uploads" / "a.txt"), data=b"stored") == "/tmp/a.txt"
    assert handed == [("stored", "auto-1:/tmp/a.txt")]
