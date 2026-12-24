"""POST /api/graph/docs: documentation is sent as text. Whoever sends it has
read it; the dashboard opens nothing by a caller's word."""
import sqlite3

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard import server as srv
from tools.graph.db import GraphDB

KIND = api_auth.ApiPrincipalKind
TOOL = {"path": "/workspace/repo/TOOL.md", "text": "# The tool\n\nWhat it does, in a sentence."}


@pytest.fixture
def ask(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    GraphDB.close_all_pooled()
    for org in ("alpha", "beta", "personal"):
        GraphDB.create_org_db(org).close()

    def call(body, org="alpha", kind=KIND.ORG_SESSION):
        who = api_auth.ApiPrincipal(kind, subject="auto-1", org=org if kind is KIND.ORG_SESSION else None)

        class Stamp:
            def __init__(self, app):
                self.app = app

            async def __call__(self, scope, receive, send):
                if scope["type"] == "http":
                    scope.setdefault("state", {}).update(api_principal=who, api_organization=org)
                await self.app(scope, receive, send)
        app = Starlette(routes=[r for r in srv.routes if getattr(r, "path", "") == "/api/graph/docs"])
        app.add_middleware(Stamp)
        return TestClient(app, raise_server_exceptions=False).post("/api/graph/docs", json=body)

    def held(org):
        [path] = [p for p in tmp_path.rglob(f"{org}.db")]
        with sqlite3.connect(path) as conn:
            return conn.execute("SELECT type, title, file_path FROM sources").fetchall()
    call.held = held
    yield call
    GraphDB.close_all_pooled()


def test_a_sessions_documents_go_into_its_own_organization(ask):
    answer = ask({"documents": [TOOL]})
    assert answer.status_code == 200
    [result] = answer.json()["results"]
    assert (result["path"], result["status"], result["title"]) == (TOOL["path"], "ingested", "The tool")
    assert ask.held("alpha") == [("docs", "The tool", TOOL["path"])] and ask.held("beta") == ask.held("personal") == []
    assert ask({"documents": [TOOL]}).json()["results"][0]["status"] == "skipped"
    assert ask({"documents": [{**TOOL, "text": "# Another title\n\nand its text"}], "force": True}).json()["results"][0]["title"] == "Another title"
    assert len(ask.held("alpha")) == 1
    assert ask({"documents": [TOOL], "org": "beta"}).status_code == 403 and ask.held("beta") == []


def test_the_operator_says_where_they_go(ask):
    assert ask({"documents": [TOOL], "org": "beta"}, org=None, kind=KIND.LOCAL_SESSION).status_code == 200
    assert ask({"documents": [TOOL]}, org=None, kind=KIND.OPERATOR_COOKIE).status_code == 200
    assert len(ask.held("beta")) == len(ask.held("personal")) == 1 and ask.held("alpha") == []
    assert ask({"documents": [TOOL], "org": "nobody"}, org=None, kind=KIND.LOCAL_SESSION).status_code == 404


@pytest.mark.parametrize("kind", [KIND.ORG_SESSION, KIND.OPERATOR_COOKIE, KIND.LOCAL_SESSION])
def test_a_path_alone_is_nothing_to_anybody(ask, tmp_path, kind):
    """A file is there, and the answer is the same as for one that isn't."""
    (tmp_path / "there.md").write_text("# It is there\n\nand has a text")
    said = [ask(body, kind=kind) for name in ("there.md", "not-there.md") for body in (
        {"path": str(tmp_path / name)}, {"documents": [{"path": str(tmp_path / name)}]}, {"documents": [str(tmp_path / name)]})]
    assert {(a.status_code, a.text) for a in said} == {(400, said[0].text)}
    assert ask.held("alpha") == ask.held("personal") == []


@pytest.mark.parametrize("body", [{}, [], {"documents": []}, {"documents": [{**TOOL, "path": "/x/key"}]}, {"documents": [{**TOOL, "path": "TOOL.md"}]},
                                  {"documents": [{**TOOL, "text": 5}]}, {"documents": [TOOL, None]}])
def test_only_documents_are_taken(ask, body):
    assert ask(body).status_code == 400 and ask.held("alpha") == []


def test_there_is_a_limit(ask, monkeypatch):
    monkeypatch.setattr(srv, "_MAX_DOCUMENTS_CHARS", 10)
    assert ask({"documents": [TOOL]}).status_code == 413
    assert ask({"documents": [TOOL] * (srv._MAX_DOCUMENTS + 1)}).status_code == 413
