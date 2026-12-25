"""graph attention end to end: the route, what the dashboard adds, and the
command. Each organization's session gets its own words only. All invented."""
import json
import sys
from datetime import datetime, timedelta, timezone

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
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
LOOKUP = operator_words._machines


def _ago(minutes):
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%S.250Z")


def _said(org, name, *texts):
    db = GraphDB.open_org_db(org, mode="rw")
    src = Source(type="session", platform="claude", title=name, file_path=f"/sessions/{name}.jsonl",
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
    monkeypatch.setattr(operator_words, "_machines", list)
    monkeypatch.setattr(operator_words, "_sessions", lambda org: ({"auto-2"}, {"auto-3"}))
    _said("boatlore", "auto-1", "Tar the hull", f"Message from the operator, written on their front page: Mend the sail\n"
          f"Your reply shows there, under what they wrote. graph ask reply {MID} \"...\"")
    _said("boatlore", "auto-2", "You mend sails. Begin.", "Use the blue thread")
    _said("boatlore", "auto-3", "Another member's words")
    _said("beekeeping", "auto-9", "Count the hives")
    rows = {"boatlore": [(f"auto-1@tag:{MID}", {"to": "auto-1@Shed", "text": "Mend the sail", "at": _ago(29.5), "place": {"kind": "section", "about": "Sails"}})]}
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


def test_what_was_left_out_can_be_seen_with_the_reason_but_a_members_words_only_by_the_operator(ask):
    for org, hers in (("boatlore", ""), (None, "Another member's words")):
        got = {x["text"]: x.get("left_out") for x in ask("", org=org, since="1h", all="1").json()["lines"]}
        assert got["You mend sails. Begin."] == "brief" and got[hers] == "another member" and got["Tar the hull"] is None


def test_a_session_under_a_persona_of_the_operators_own_is_theirs(monkeypatch):
    import sqlite3
    from tools.dashboard import session_visibility
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE tmux_sessions (tmux_name, launched_by, owner_persona)")
    db.executemany("INSERT INTO tmux_sessions VALUES (?, ?, ?)", [
        ("auto-1", None, None), ("auto-2", "session:auto-1", None), ("auto-3", "persona:hers", "hers"), ("auto-4", "persona:mine", "mine"), ("auto-5", "local", "")])
    monkeypatch.setattr(dashboard_db, "get_conn", lambda: db)
    monkeypatch.setattr(session_visibility, "own_personas", lambda org: {"mine"} if org == "boatlore" else set())
    assert operator_words._sessions("boatlore") == ({"auto-2"}, {"auto-3"})
    assert operator_words._sessions("beekeeping") == ({"auto-2"}, {"auto-3", "auto-4"})


def test_all_personas_the_operator_keeps_are_theirs(monkeypatch):
    from types import SimpleNamespace
    from tools.dashboard import session_visibility
    from tools.graph import settings_ops
    rows = [SimpleNamespace(payload={"persona_pub": p}) for p in ("one", "two")]
    monkeypatch.setattr(settings_ops, "read_owned_set", lambda set_id, org: SimpleNamespace(members=rows))
    monkeypatch.setattr(srv, "_org_operator_persona", lambda org: "two")
    monkeypatch.setattr(session_visibility, "own_personas", lambda org: frozenset({"three"}))
    assert operator_words._me("boatlore") == {"one", "two", "three", "operator"}
    rows.clear()
    monkeypatch.setattr(srv, "_org_operator_persona", lambda org: None)
    monkeypatch.setattr(session_visibility, "own_personas", lambda org: frozenset())
    assert operator_words._me("boatlore") == set()


def test_a_wrong_question_gets_a_plain_answer(ask):
    for wrong in ({"since": "soon"}, {"last": "0"}, {"last": "x"}, {"where": "moon"}):
        assert ask("", **wrong).status_code == 400
    assert ask("/zz-000000", tokens="0").status_code == 400


# ---- the operator's other computers ------------------------------------------

BARN = {"machine_pub": "ba" * 32, "label": "Barn"}


@pytest.fixture
def barn(ask, monkeypatch):
    """Another computer. It has a transcript this one lacks, and it runs the
    real receiving side: the caller its handshake proved, the identity check,
    the route."""
    from tools.dashboard import remote_api
    asked = []

    async def no_bearer(_token):
        return None

    app = Starlette(routes=srv.routes, exception_handlers=srv.app.exception_handlers, middleware=[Middleware(
        api_auth.ApiIdentityMiddleware, authenticate_bearer=no_bearer, verify_cookie=lambda _c: None, cookie_name="c")])
    here = operator_words.listing, operator_words.show
    theirs = {"at": _ago(10), "id": "tk0000-aaaaaa", "where": "session", "about": "", "session": "auto-7@Barn", "source_id": "s7", "turn": 3, "text": "Feed the bees", "files": []}

    async def call_json(target, method, path, *, query="", timeout=0, acting_org=None):
        asked.append((target, path, query, acting_org))
        caller = remote_api.RemoteCaller(asked_as["kind"], machine_pub="ca" * 32, persona=asked_as["persona"], org=acting_org)

        def listing(org, **how):
            return {"lines": [{**theirs, "org": org}] if org else [theirs], "more": False, "until": "2026-01-01T00:00:00Z"}

        with monkeypatch.context() as there:
            there.setattr(operator_words, "listing", listing)
            there.setattr(operator_words, "show", lambda org, ref, **how: [{**theirs, "before": [], "after": []}] if ref == theirs["id"] else [])
            reply = await remote_api.dispatch(app, {"method": method, "path": path, "query": query}, caller)
            if isinstance(reply, dict):
                return None, None, reply
            messages = aiter(reply)
            record = json.loads(await anext(messages))
            body = b"".join([m async for m in messages])
        return record["result"]["status"], json.loads(body), record

    asked_as = {"kind": remote_api.FLEET, "persona": None}
    monkeypatch.setattr(remote_api, "call_json", call_json)
    monkeypatch.setattr(operator_words, "_machines", lambda: [BARN])
    # The two computers share this process: ask here first, then there.
    real = operator_words._everybody

    async def one_after_the_other(org, query, seconds, here):
        local = here()
        return await real(org, query, seconds, lambda: local)

    monkeypatch.setattr(operator_words, "_everybody", one_after_the_other)
    assert here == (operator_words.listing, operator_words.show)
    return type("Barn", (), {"asked": asked, "asked_as": asked_as})


def test_what_was_said_on_the_other_computer_is_listed_and_shown(ask, barn):
    got = ask("", since="1h").json()
    assert "Feed the bees" in [x["text"] for x in got["lines"]] and "Tar the hull" in [x["text"] for x in got["lines"]]
    assert got["missing"] == [] and got["until"] == "2026-01-01T00:00:00Z"        # the earliest of them
    assert ask("/tk0000-aaaaaa").json()["lines"][0]["text"] == "Feed the bees"


def test_the_asking_sessions_organization_goes_along_and_is_kept_to_there(ask, barn):
    ask("", since="1h")
    ask("", org=None, since="1h")
    assert [a[3] for a in barn.asked] == ["boatlore", None]
    assert all(a[0] == ("fleet", BARN["machine_pub"]) and "since=" in a[2] and "1h" not in a[2] for a in barn.asked)
    assert [x["org"] for x in ask("", since="1h").json()["lines"] if x["text"] == "Feed the bees"] == ["boatlore"]


def test_another_members_computer_gets_nothing(ask, barn):
    barn.asked_as.update(kind="org", persona="b" * 64)
    got = ask("", since="1h").json()
    assert "Feed the bees" not in [x["text"] for x in got["lines"]]
    assert got["missing"] == [{"machine": "Barn", "error": "couldn't read its words"}]


def test_a_computer_that_gives_no_answer_is_named_and_the_next_look_begins_where_this_one_did(ask, monkeypatch):
    from tools.dashboard import remote_api
    monkeypatch.setattr(operator_words, "_machines", lambda: [BARN])
    answers = {"didn't answer": (None, None, {"refusal": "unreachable"}), "runs an older version": (None, None, {"refusal": remote_api.ROUTE_NOT_REMOTE})}
    for error, answer in answers.items():
        async def call_json(*_a, **_k):
            return answer
        monkeypatch.setattr(remote_api, "call_json", call_json)
        got = ask("", since="2026-12-01T00:00").json()
        assert got["missing"] == [{"machine": "Barn", "error": error}] and got["until"] == "2026-12-01T00:00:00Z"
        assert len(got["lines"]) == 3
        assert f"Barn {error}" in ask("/tk0000-bbbbbb").json()["error"]


@pytest.fixture
def fleet(ask, monkeypatch):
    """The real lookup of the other computers, on what is given for it."""
    from tools.dashboard import remote_api, session_presence
    monkeypatch.setattr(operator_words, "_machines", LOOKUP)

    async def nobody(*_a, **_k):
        return None, None, {"refusal": "unreachable"}
    monkeypatch.setattr(remote_api, "call_json", nobody)
    monkeypatch.setattr(session_presence, "_machine_names", lambda: {"m2": "Barn"})
    monkeypatch.setattr(session_presence, "_peer_last_success_s", dict)

    def given(local, roster):
        monkeypatch.setattr(session_presence, "local_machine", lambda: local and session_presence.LocalMachine(*local))
        monkeypatch.setattr(session_presence, "_active_roster", lambda: roster)
        listed, shown = ask("", since="1h"), ask("/tk0000-bbbbbb")
        assert _texts(listed) == ["Mend the sail", "Tar the hull", "Use the blue thread"] and shown.status_code == 404
        return listed.json()["missing"]
    return given


def test_a_computer_in_no_fleet_as_after_a_fresh_install_answers_for_itself(fleet):
    assert fleet(None, None) == [] == fleet(None, {}) and fleet(("aa", "m1"), {"aa": "m1"}) == []


def test_the_other_computers_are_named_and_not_knowing_them_is_said(fleet):
    assert fleet(("aa", "m1"), {"aa": "m1", "bb": "m2"}) == [{"machine": "Barn", "error": "didn't answer"}]
    unknown = [{"machine": "your other computers", "error": "couldn't be looked up"}]
    assert fleet(None, {"aa": "m1"}) == unknown == fleet(("aa", "m1"), None)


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
