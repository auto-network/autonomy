"""Asked over the dashboard's own routes, as a session's assistant and as the
person on their page: a note, a comment and a new version say who the person is
in the organization the note lies in (org_ops.persona_in_store)."""
import sqlite3

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard import server as srv
from tools.graph import ops as graph_ops
from tools.graph.db import GraphDB, _org_db_path
from tools.graph.tests.test_persona_record_scope import _found, orgs_env  # noqa: F401

KIND = api_auth.ApiPrincipalKind


@pytest.mark.parametrize("kind", [KIND.ORG_SESSION, KIND.OPERATOR_COOKIE])
def test_written_over_the_routes(orgs_env, kind):  # noqa: F811
    first, second = (_found(orgs_env, slug).founder_persona_pub for slug in ("boatlore", "ember"))
    GraphDB.close_all_pooled()
    who = api_auth.ApiPrincipal(kind, subject="auto-a", org="ember" if kind is KIND.ORG_SESSION else None, persona_id=first)

    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {}).update(api_principal=who, api_organization="ember")
            token = graph_ops.set_caller_org("ember")
            try:
                with graph_ops.agent_reading(kind is KIND.ORG_SESSION):
                    await self.app(scope, receive, send)
            finally:
                graph_ops.reset_caller_org(token)

    app = Starlette(routes=srv.routes, exception_handlers=srv.app.exception_handlers)
    app.add_middleware(Stamp)
    client = TestClient(app)
    made = client.post("/api/graph/note", json={"content": "The ladders are counted", "tags": "ladder"})
    assert made.status_code < 300, made.text
    note = made.json().get("source_id") or made.json()["id"]
    said = client.post("/api/graph/comment", json={"source_id": note, "content": "Ten, not nine"})
    assert said.status_code < 300, said.text
    with sqlite3.connect(_org_db_path("ember")) as conn:
        got = {t: {r[0] for r in conn.execute(f"SELECT persona_id FROM {t}")} for t in ("sources", "note_versions", "note_comments")}
    assert got == {t: {second} for t in got}
    GraphDB.close_all_pooled()
