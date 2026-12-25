"""graph attention end to end: the route, what the dashboard adds, and the
command. Each organization's session gets its own words only. All invented."""
import json
import sys
from datetime import datetime, timedelta, timezone

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth, operator_words
from tools.dashboard import server as srv
from tools.dashboard.dao import dashboard_db
from tools.graph import cli, org_ops
from tools.graph import client as graph_client
from tools.graph import ops as graph_ops
from tools.graph.db import GraphDB
from tools.graph.models import Source, Thought

KIND = api_auth.ApiPrincipalKind
MID = "0a1b2c3d"


def _ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.250Z")


def _said(org, name, *texts):
    db = GraphDB.open_org_db(org, mode="rw")
    src = Source(type="session", platform="claude", title=name,
                 metadata={"session_id": f"uuid-{name}", "container_name": name, "session_type": "terminal"})
    db.insert_source(src)
    for n, text in enumerate(texts, 1):
        db.insert_thought(Thought(source_id=src.id, content=text, role="user", turn_number=n, created_at=_ago(30 - n)))
    db.commit()
    db.close()


@pytest.fixture
def ask(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("AUTONOMY_DATA_DIR", str(tmp_path))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    GraphDB.close_all_pooled()
    for name in ("personal", "machine"):
        GraphDB.create_org_db(name, type_="personal").close()
    org_ops.create_org("boatlore", org_id="11111111-0000-4000-8000-000000000001")
    org_ops.create_org("beekeeping", org_id="11111111-0000-4000-8000-000000000002")
    monkeypatch.setattr(dashboard_db, "DB_PATH", tmp_path / "dashboard.db", raising=False)
    monkeypatch.setattr(operator_words, "_machine", lambda: "Shed")
    monkeypatch.setattr(operator_words, "_sessions", lambda: ({"auto-2"}, {"auto-3"}))
    _said("boatlore", "auto-1", "Tar the hull", f"Message from the operator, written on their front page: Mend the sail\n"
          f"Your reply shows there, under what they wrote. graph ask reply {MID} \"...\"")
    _said("boatlore", "auto-2", "You mend sails. Begin.", "Use the blue thread")
    _said("boatlore", "auto-3", "Another member's words")
    _said("beekeeping", "auto-9", "Count the hives")
    rows = {"boatlore": [(f"auto-1@tag:{MID}", {"to": "auto-1@Shed", "text": "Mend the sail", "at": _ago(29), "place": {"kind": "section", "about": "Sails"}})]}
    real = graph_ops.read_set

    def read_set(set_id, *a, org=None, **k):
        if set_id not in ("session.message", "session.ask.answer"):
            return real(set_id, *a, org=org, **k)
        members = rows.get(org, []) if set_id == "session.message" else []
        return type("Members", (), {"members": [type("Row", (), {"key": key, "payload": row}) for key, row in members]})

    monkeypatch.setattr(graph_ops, "read_set", read_set)
    who = {"org": "boatlore"}

    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                kind = KIND.ORG_SESSION if who["org"] else KIND.OPERATOR_COOKIE
                scope.setdefault("state", {}).update(
                    api_principal=api_auth.ApiPrincipal(kind, subject="auto-1", org=who["org"]), api_organization=who["org"])
            await self.app(scope, receive, send)

    app = Starlette(routes=srv.routes, exception_handlers=srv.app.exception_handlers)
    app.add_middleware(Stamp)
    client = TestClient(app)

    def get(path, org="boatlore", **params):
        who["org"] = org
        return client.get("/api/graph/attention/lines" + path, params=params)

    get.client = client
    yield get
    GraphDB.close_all_pooled()


def _texts(answer):
    assert answer.status_code == 200, answer.text
    return [x["text"] for x in answer.json()["lines"]]


def test_a_session_gets_its_own_organizations_words_only(ask):
    assert _texts(ask("", since="1h")) == ["Mend the sail", "Tar the hull", "Use the blue thread"]
    assert _texts(ask("", org="beekeeping", since="1h")) == ["Count the hives"]
    theirs = ask("", org="beekeeping", since="1h").json()["lines"][0]["id"]
    assert ask(f"/{theirs}").status_code == 404 and ask(f"/{theirs}", org="beekeeping").status_code == 200


def test_the_operator_gets_all_of_theirs_each_with_its_organization(ask):
    got = ask("", org=None, since="1h").json()["lines"]
    assert {(x["text"], x["org"]) for x in got} >= {("Tar the hull", "boatlore"), ("Count the hives", "beekeeping")}


def test_what_was_left_out_can_be_seen_with_the_reason(ask):
    got = {x["text"]: x.get("left_out") for x in ask("", since="1h", all="1").json()["lines"]}
    assert got["You mend sails. Begin."] == "brief" and got["Another member's words"] == "another member" and got["Tar the hull"] is None


def test_a_wrong_question_gets_a_plain_answer(ask):
    for wrong in ({"since": "soon"}, {"last": "0"}, {"last": "x"}, {"where": "moon"}):
        assert ask("", **wrong).status_code == 400
    assert ask("/zz-000000", tokens="0").status_code == 400


def test_the_command(ask, monkeypatch, capsys):
    client = graph_client.HttpClient("http://testserver")

    def request(method, path, *, params=None, **_):
        answer = ask.client.request(method, path, params={k: v for k, v in (params or {}).items() if v is not None})
        if answer.status_code >= 400:
            raise graph_client.NotFoundError(answer.json()["error"])
        return answer.json()

    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr(cli, "get_client", lambda: client)

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["graph", "attention", *argv])
        try:
            cli.main()
            code = 0
        except SystemExit as exc:
            code = exc.code or 0
        got = capsys.readouterr()
        return code, got.out, got.err

    code, out, _ = run("--since", "1h", "--where", "page")
    line = next(x for x in out.splitlines() if "-> " in x)
    assert code == 0 and "page \u201cSails\u201d  -> auto-1@Shed t2" in line and "\n    Mend the sail\n" in out and "Tar the hull" not in out
    ref = line.split()[0]
    code, out, _ = run("show", ref, "--turns", "1")
    assert code == 0 and "t1  operator" in out and "    Tar the hull" in out and f">>> {ref}" in out
    assert json.loads(run("show", ref, "--json", "--tokens", "5")[1])["lines"][0]["before"] == []
    assert [x["text"] for x in json.loads(run("--search", "hull thread", "--or", "--json")[1])["lines"]] == ["Tar the hull", "Use the blue thread"]
    assert run("--short", "--last", "1")[1].splitlines()[0].endswith("Use the blue thread")
    assert run("show", "zz-000000")[0] == 1 and run("show")[0] == 2
