"""A session reaches only its own organization's sessions: their worktrees,
uploads and output, and every route that changes one."""
from __future__ import annotations

import io
from types import SimpleNamespace
from urllib.parse import unquote

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard import server as srv
from tools.dashboard.dao import dashboard_db

OPERATOR = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid")
ALPHA = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1", org="alpha")
WORKTREE_ROUTES = [r for r in srv.routes if isinstance(r, Route) and r.path.startswith("/api/worktrees/{session}")]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    orgs = {"auto-1": "alpha", "auto-1-10": "beta", "auto-b": "beta"}
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: {"tmux_name": name, "project": orgs[name]}
                        if name in orgs else None)
    monkeypatch.setattr("tools.dashboard.org_identity.session_org_slug", lambda row: row["project"])
    monkeypatch.setattr(srv, "AGENT_RUNS_DIR", tmp_path / "agent-runs")
    monkeypatch.setattr(srv, "HOST_UPLOADS_DIR", tmp_path / "host")
    for name in orgs:
        out = tmp_path / "agent-runs" / f"{name}-20261222-000000"
        out.mkdir(parents=True)
        (out / "note.txt").write_text(f"written by {name}")

    def make(principal, routes=None):
        class Stamp:
            def __init__(self, app):
                self.app = app

            async def __call__(self, scope, receive, send):
                if scope["type"] == "http":
                    scope.setdefault("state", {}).update(
                        api_principal=principal, api_organization=principal.org if principal.org_bound else None)
                await self.app(scope, receive, send)
        app = Starlette(routes=routes if routes is not None else srv.routes)
        app.add_middleware(Stamp)
        return TestClient(app, raise_server_exceptions=False)
    return make


def _url(route, session):
    return (route.path.replace("{session}", session).replace("{repo}", "repo").replace("{sha}", "a" * 40))


def test_there_are_worktree_routes_to_check():
    assert len(WORKTREE_ROUTES) >= 15


@pytest.mark.parametrize("route", WORKTREE_ROUTES, ids=lambda r: f"{sorted(r.methods)[-1]} {r.path}")
def test_every_worktree_route_is_closed_to_another_organization(client, route):
    c = client(ALPHA)
    method = next(m for m in route.methods if m != "HEAD")
    theirs, never = (c.request(method, _url(route, s), json={}) for s in ("auto-b", "auto-none"))
    assert (theirs.status_code, theirs.json()) == (404, {"error": "worktree not found"})
    assert (never.status_code, never.content) == (theirs.status_code, theirs.content)


def test_the_guard_covers_a_route_added_later_and_lets_the_owner_and_operator_in(client):
    async def reached(request):
        return srv.JSONResponse({"reached": request.path_params["session"]})
    routes = srv._guard_sessions([Route("/api/worktrees/{session}/{repo}/new", reached, methods=["POST"])])
    assert client(ALPHA, routes).post("/api/worktrees/auto-b/r/new").status_code == 404
    assert client(ALPHA, routes).post("/api/worktrees/auto-1/r/new").json() == {"reached": "auto-1"}
    assert client(OPERATOR, routes).post("/api/worktrees/auto-b/r/new").json() == {"reached": "auto-b"}


def test_a_session_always_reaches_itself(client, monkeypatch):
    async def reached(request):
        return srv.JSONResponse({"reached": True})
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: None)      # not registered yet
    routes = srv._guard_sessions([Route("/api/worktrees/{session}/{repo}/x", reached)])
    assert client(ALPHA, routes).get("/api/worktrees/auto-1/r/x").json() == {"reached": True}
    assert client(ALPHA, routes).get("/api/worktrees/auto-b/r/x").status_code == 404


HERE, ELSEWHERE = "b1" * 32, "a1" * 32
#: Every way to write "on this machine", as it goes into a URL.
THIS_MACHINE = {"bare": "{}", "label": "{}@SJC", "label in another case": "{}@sJc", "key": "{}@" + HERE,
                "key prefix": "{}@" + HERE[:12], "encoded": "{}%40%53JC", "spaced": "{}@%20SJC%20"}


@pytest.fixture
def fleet(client, monkeypatch):
    """Two machines, names matched by the real rules; this one is SJC."""
    from tools.dashboard import remote_api, session_presence
    monkeypatch.setattr(session_presence, "local_machine", lambda: session_presence.LocalMachine(HERE, "b2" * 32))
    monkeypatch.setattr(session_presence, "_active_roster", lambda: {HERE: "b2" * 32, ELSEWHERE: "a2" * 32})
    monkeypatch.setattr(session_presence, "_machine_names", lambda: {"b2" * 32: "SJC", "a2" * 32: "Home"})
    monkeypatch.setattr(remote_api, "_org_runner", lambda named: None)
    sent = []

    async def forward(request, target, **kw):
        sent.append(target)
        return srv.JSONResponse({"forwarded": True})
    monkeypatch.setattr(remote_api, "forward", forward)
    client.sent = sent
    return client


@pytest.fixture
def bundles(monkeypatch):
    read = []
    monkeypatch.setattr(srv, "get_session_worktree_bundle", lambda session, repo: read.append(session) or b"bundle")
    return read


@pytest.mark.parametrize("form", THIS_MACHINE.values(), ids=THIS_MACHINE)
def test_a_worktree_named_on_this_machine_in_any_form_is_checked(fleet, bundles, form):
    c = fleet(ALPHA)
    theirs, never = (c.get(f"/api/worktrees/{form.format(s)}/repo/bundle") for s in ("auto-b", "auto-none"))
    assert (theirs.status_code, theirs.json()) == (404, {"error": "worktree not found"})
    assert never.content == theirs.content and bundles == []
    assert c.get(f"/api/worktrees/{form.format('auto-1')}/repo/bundle").content == b"bundle"
    assert fleet(OPERATOR).get(f"/api/worktrees/{form.format('auto-b')}/repo/bundle").content == b"bundle"
    assert bundles == ["auto-1", "auto-b"] and fleet.sent == []


@pytest.mark.parametrize("machine", ["Home", "home", ELSEWHERE, ELSEWHERE[:12], "no-such-machine", "@SJC"])
def test_a_worktree_named_on_another_machine_is_refused_before_anything_is_sent(fleet, bundles, machine):
    c = fleet(ALPHA)
    answers = {(r.status_code, r.content) for r in (
        c.get(f"/api/worktrees/{s}@{machine}/repo/bundle") for s in ("auto-b", "auto-1", "auto-none"))}
    assert len(answers) == 1 and answers.pop()[0] in (403, 404)
    assert bundles == [] and fleet.sent == []


def test_a_malformed_address_names_no_session(fleet, bundles):
    c = fleet(ALPHA)
    for address in ("auto-b@", "@SJC", "@", "auto-b@SJC@SJC", "auto-b%2540SJC"):
        assert c.get(f"/api/worktrees/{address}/repo/bundle").status_code == 404, address
    assert bundles == []


def test_the_guard_keeps_the_remote_rule_of_a_route():
    marks = {k: v for k, v in vars(srv.api_worktree_bundle).items() if k != "__wrapped__"}
    guarded = srv._only_own_organization(srv.api_worktree_bundle, "session", {})
    assert marks and marks.items() <= vars(guarded).items()


def test_the_worktree_lists_hold_only_the_callers_organization(client, monkeypatch):
    rows = [{"session_name": s, "org": {"slug": o}, "commits": [1], "is_dirty": False}
            for s, o in (("auto-1", "alpha"), ("auto-b", "beta"), ("x", ""))]
    monkeypatch.setattr(srv, "worktree_monitor", SimpleNamespace(
        get_all=lambda: rows, get_rendered_json=lambda org="": None))
    monkeypatch.setattr(srv, "_worktree_state_json", lambda row: row)
    c = client(ALPHA)
    for path in ("/api/worktrees", "/api/worktrees?org=beta", "/api/worktrees?org="):
        assert [r["session_name"] for r in c.get(path).json()] == ["auto-1"], path
    assert [o["slug"] for o in c.get("/api/worktrees/orgs").json()] == ["alpha"]
    op = client(OPERATOR)
    assert len(op.get("/api/worktrees").json()) == 3
    assert [r["session_name"] for r in op.get("/api/worktrees?org=beta").json()] == ["auto-b"]
    assert len(op.get("/api/worktrees/orgs").json()) == 3


def test_output_is_read_only_from_the_sessions_own_folders(client):
    c = client(ALPHA)
    assert c.get("/api/session/auto-1/output/note.txt").text == "written by auto-1"
    theirs, never = (c.get(f"/api/session/{s}/output/note.txt") for s in ("auto-b", "auto-none"))
    assert theirs.status_code == 404 and theirs.content == never.content


def test_a_name_that_begins_anothers_reads_none_of_its_files(client, tmp_path):
    (tmp_path / "agent-runs" / "auto-1-10-20261222-000000" / "secret.txt").write_text("beta's")
    assert client(ALPHA).get("/api/session/auto-1/output/secret.txt").status_code == 404
    assert client(OPERATOR).get("/api/session/auto-1-10/output/secret.txt").text == "beta's"


def test_uploads_reach_only_the_callers_organization(client, monkeypatch):
    c = client(ALPHA)
    read = []
    monkeypatch.setattr(srv.settings_ops, "read_set", lambda *a, **k: read.append(k) or SimpleNamespace(members=[]))
    assert c.get("/api/session/auto-b/uploads").content == c.get("/api/session/auto-none/uploads").content
    assert read == []
    for path, kw in (("uploads", {"json": {"uploads": []}}), ("upload", {"files": {"file": io.BytesIO(b"x")}})):
        theirs, never = (c.post(f"/api/session/{s}/{path}", **kw) for s in ("auto-b", "auto-none"))
        assert (theirs.status_code, theirs.content) == (404, never.content)


def _upload(c, **data):
    return c.post("/api/upload", data=data, files={"file": ("f.txt", b"hello")})


def test_a_file_goes_only_to_a_session_of_the_callers_organization(client, tmp_path, monkeypatch):
    delivered = []

    async def deliver(session, path):
        delivered.append(session)
        return path
    monkeypatch.setattr(srv, "_deliver_file", deliver)
    c = client(ALPHA)
    theirs, never = _upload(c, tmux_session="auto-b"), _upload(c, tmux_session="auto-none")
    assert theirs.status_code == never.status_code == 404
    assert theirs.text.replace("auto-b", "X") == never.text.replace("auto-none", "X")
    assert not list((tmp_path / "agent-runs").glob("auto-b-*/.uploads"))
    assert _upload(c, tmux_session="auto-1").status_code == 200
    assert delivered == ["auto-1"] and list((tmp_path / "agent-runs").glob("auto-1-2*/.uploads/*"))


def test_an_attachment_of_another_organizations_store_reads_as_missing(client, monkeypatch):
    asked = []
    monkeypatch.setattr("tools.graph.cross_org.all_store_slugs", lambda: ["alpha", "beta"])
    monkeypatch.setattr(srv.graph_ops, "get_attachment", lambda *a, **k: asked.append(k.get("org")))
    c = client(ALPHA)
    for org in ("beta", "personal", "no-such"):
        r = c.get(f"/api/attachment/abc123?org={org}")
        assert (r.status_code, r.json()) == (404, {"error": "attachment not found"})
    assert asked == []
    c.get("/api/attachment/abc123?org=alpha")
    client(OPERATOR).get("/api/attachment/abc123?org=beta")
    assert asked == ["alpha", "beta"]


CONTROL_ROUTES = [r for r in srv.routes if isinstance(r, Route) and srv._ONE_SESSION.match(r.path)
                  and set(r.methods or ()) - {"GET", "HEAD"}]


def test_the_control_routes_are_the_ones_known():
    """Fails when one is added or removed, so that someone looks at it. A new
    one is already closed; this list is only for the reader."""
    assert sorted({r.path.rsplit("/", 1)[1] for r in CONTROL_ROUTES}) == [
        "background", "dispatch-nag", "group", "input", "interrupt", "kill", "label", "nag", "rename",
        "request-identity-refresh", "restart", "resume", "retry", "role", "topics", "upload", "uploads"]


@pytest.mark.parametrize("route", CONTROL_ROUTES, ids=lambda r: f"{sorted(r.methods)[-1]} {r.path}")
def test_no_session_changes_another_organizations(client, route):
    c = client(ALPHA)
    method = next(m for m in route.methods if m not in ("GET", "HEAD"))
    theirs, never = (c.request(method, srv._ONE_SESSION.sub(f"/api/x/{s}/", route.path).replace(
        "/api/x/", "/api/terminal/" if "/terminal/" in route.path else "/api/session/"), json={"label": "x"})
        for s in ("auto-b", "auto-none"))
    assert (theirs.status_code, theirs.json()) == (404, {"error": "no such session"})
    assert never.content == theirs.content


def test_the_operator_and_the_same_organization_still_reach_the_control_routes(client):
    async def reached(request):
        return srv.JSONResponse({"reached": True})
    routes = srv._guard_sessions([Route("/api/session/{tmux_name}/label", reached, methods=["PUT"]),
                                  Route("/api/session/{tmux_name}/tail", reached)])
    assert client(OPERATOR, routes).put("/api/session/auto-b/label").json() == {"reached": True}
    assert client(ALPHA, routes).put("/api/session/auto-1/label").json() == {"reached": True}
    assert client(ALPHA, routes).put("/api/session/auto-b/label").status_code == 404


@pytest.fixture
def typed(monkeypatch):
    lines = []

    async def send(name, message):
        lines.append(name)
    monkeypatch.setattr(srv, "tmux_send", send)
    monkeypatch.setattr(srv, "_tmux_session_exists", lambda name: name != "auto-none")
    return lines


SEND = ["/api/session/send", "/api/session/p/s/send"]


@pytest.mark.parametrize("path", SEND)
@pytest.mark.parametrize("form", THIS_MACHINE.values(), ids=THIS_MACHINE)
def test_text_is_typed_only_into_the_callers_organizations_sessions(fleet, typed, path, form):
    def send(who, session):
        return fleet(who).post(path, json={"tmux_session": unquote(form).format(session), "message": "hello"})
    theirs, never = send(ALPHA, "auto-b"), send(ALPHA, "auto-none")
    assert (theirs.status_code, theirs.json()) == (404, {"error": "no such session"})
    assert never.content == theirs.content and typed == []
    assert send(ALPHA, "auto-1").status_code == 200
    assert send(OPERATOR, "auto-b").status_code == 200
    assert typed == ["auto-1", "auto-b"] and fleet.sent == []


@pytest.mark.parametrize("path", SEND)
def test_a_send_that_names_no_session_or_another_machines_types_nothing(fleet, typed, path):
    c = fleet(ALPHA)
    for body in ({"message": "x"}, {"tmux_session": ["auto-b"], "message": "x"}, {"tmux_session": None}, [], "auto-b",
                 {"tmux_session": "auto-b@Home", "message": "x"}, {"tmux_session": " auto-b ", "message": "x"}):
        assert c.post(path, json=body).status_code in (403, 404), body
    assert c.post(path, content=b"{").status_code == 404
    assert typed == [] and fleet.sent == []


@pytest.mark.parametrize("form", THIS_MACHINE.values(), ids=THIS_MACHINE)
def test_a_session_is_not_stopped_by_another_organization_in_any_form(fleet, monkeypatch, form):
    stopped = []

    async def kill(request):
        stopped.append(request.path_params["id"])
        return srv.JSONResponse({"ok": True})
    routes = srv._guard_sessions([Route("/api/terminal/{id}/kill", kill, methods=["POST"])])
    assert fleet(ALPHA, routes).post(f"/api/terminal/{form.format('auto-b')}/kill").status_code == 404
    assert stopped == []
    assert fleet(ALPHA, routes).post(f"/api/terminal/{form.format('auto-1')}/kill").status_code == 200
