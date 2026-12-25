"""A session goes on running when the person leaves its organization. What it
asks for its notes by its own token then gets one plain answer, whichever way
the route reads or writes, and it gets its notes again once they are back."""
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard import server as srv
from tools.graph import client as graph_client
from tools.graph import ops as graph_ops
from tools.graph import org_ops
from tools.graph.db import GraphDB

SAYS = "This organization isn't on this computer any more."
ID = "11111111-0000-4000-8000-000000000001"
KIND = api_auth.ApiPrincipalKind
SESSION = api_auth.ApiPrincipal(KIND.ORG_SESSION, subject="auto-a", org="boatlore")
NOTE = {"content": "The ladders are counted", "tags": "ladder"}
ASKED = [
    ("POST", "/api/graph/note", NOTE),
    ("POST", "/api/graph/thought", {"content": "Count them again"}),
    ("GET", "/api/graph/sources", None),
    ("GET", "/api/graph/notes", None),
    ("GET", "/api/graph/source/abcdef12", None),
    ("GET", "/api/graph/search?q=ladders", None),
    ("GET", "/api/graph/attention", None),
    ("GET", "/api/graph/attention/lines", None),
    ("GET", "/api/graph/attention/lines/tcador-817301", None),
    ("GET", "/api/graph/settings/autonomy.workspace", None),
]


@pytest.fixture
def ask(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("AUTONOMY_DATA_DIR", str(tmp_path))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    GraphDB.close_all_pooled()
    for name in ("personal", "machine"):
        GraphDB.create_org_db(name, type_="personal").close()
    org_ops.create_org("boatlore", org_id=ID)

    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {}).update(api_principal=SESSION, api_organization=SESSION.org)
            token = graph_ops.set_caller_org(SESSION.org)
            try:
                await self.app(scope, receive, send)
            finally:
                graph_ops.reset_caller_org(token)

    app = Starlette(routes=srv.routes, exception_handlers=srv.app.exception_handlers)
    app.add_middleware(Stamp)
    client = TestClient(app, raise_server_exceptions=False)
    yield lambda method, path, body=None: client.request(method, path, json=body)
    GraphDB.close_all_pooled()


def test_it_is_told_so_in_one_sentence_everywhere(ask, tmp_path):
    assert ask("POST", "/api/graph/note", NOTE).status_code < 300
    org_ops.remove_org("boatlore", everywhere=True)
    GraphDB.close_all_pooled()
    for method, path, body in ASKED:
        answer = ask(method, path, body)
        assert (path, answer.status_code, answer.json()) == (path, 409, {"error": SAYS})
        assert str(graph_client._translate_http_error(409, answer.json())) == SAYS     # what the command line prints
    assert not (tmp_path / "orgs" / "boatlore.db").exists()

    org_ops.create_org(org_ops.local_slug_for_org("Boatlore", ID), org_id=ID)
    assert ask("POST", "/api/graph/note", NOTE).status_code < 300
    assert "ladders" in ask("GET", "/api/graph/search?q=ladders").text


def test_a_write_that_gets_as_far_as_the_store_says_the_same(ask, monkeypatch):
    org_ops.remove_org("boatlore", everywhere=True)
    GraphDB.close_all_pooled()
    monkeypatch.setattr("tools.graph.db.refuse_left", lambda _org: None)
    answer = ask("POST", "/api/graph/note", NOTE)
    assert (answer.status_code, answer.json()) == (409, {"error": SAYS})
