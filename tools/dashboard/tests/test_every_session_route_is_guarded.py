"""Every route that changes a session, or types into one, is either guarded
against other organizations or on a short list that says why not.

The routes are read, not listed: a new one fails here until someone decides.
"""
from __future__ import annotations

import ast
import inspect
import re
import textwrap

import pytest
from starlette.applications import Starlette
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, remote_api
from tools.dashboard import server as srv
from tools.dashboard.dao import dashboard_db

#: What a path, a body or a query calls a session.
SESSION_NAMES = {"tmux_session", "tmux_name", "session", "session_name", "session_id", "session_ref", "sessions",
                 "target_session", "target_session_name", "target", "members"}
#: What handlers call the parsed request.
REQUEST_NAMES = {"body", "payload", "data", "form", "raw", "req", "query_params"}

#: Helpers that answer with the caller's own session, from its bearer. The name
#: one of them reads from the request is for the mock dashboard alone.
OWN_SESSION_HELPERS = {"_caller_session"}

#: Routes that name a session and carry no guard, each with its reason.
UNGUARDED = {
    "/api/crosstalk/send": "the message names its sender; whether it may cross organizations is the operator's call",
    "/api/agent-actions/dispatch": "Send To delivers through CrossTalk, which names its sender",
    "/api/approvals": "a request to the operator, not a change to the session; auto-ul54i takes the name from the bearer",
    "/api/groups": "checked in the handler: test_groups_belong_to_their_organization",
    "/api/graph/thread/action": "target is a thread, not a session",
    "/api/mcp/crosstalk/relay": "needs the relay's own service token",
    "/api/mcp/crosstalk/resolve": "needs the relay's own service token",
    "/api/mcp/crosstalk/status": "needs the relay's own service token",
    "/api/network/service-reservations/{reservation_id}/state": "a session changes only its own links",
    "/api/network/service-targets/{reservation_id}": "a session binds a link only to itself",
    "/api/network/service-targets/{reservation_id}/check": "a session checks only its own links",
    "/api/network/service-targets/{reservation_id}/refresh": "a session refreshes only its own links",
    "/api/plugins/testing/telemetry": "labels a row in the caller's own organization; reaches no session",
    "/api/session/create": "tmux_name is the name of the session it made, not one it was given",
    "/api/tokens/hours/local": "operator alone, also over the fleet's remote route; it reads usage and changes nothing",
    "/api/summary/attention/reset": "the operator's alone; any session is refused before the request is read: "
                                    "test_no_route_gives_a_session_anothers_or_lets_it_write_there",
    "/api/summary/took": "written into the caller's own organization's record; checked against the sessions it sees, reaches none: "
                         "test_a_named_session_is_found_only_when_its_organization_sees_it",
    "/api/summary/took/{request_id}": "as above; only the session that does it, or the one that named it, may change it",
    "/api/upload": "a form, checked in the handler: test_session_files_org_scope",
}


def _routes(routes, prefix=""):
    for r in routes:
        if isinstance(r, Mount):
            yield from _routes(r.routes or [], prefix + r.path)
        elif isinstance(r, Route):
            yield prefix + r.path, r


def _unwrapped(endpoint):
    while hasattr(endpoint, "__wrapped__"):
        endpoint = endpoint.__wrapped__
    return endpoint


def _guard(endpoint):
    while endpoint is not None:
        if hasattr(endpoint, "session_guard"):
            return endpoint.session_guard
        endpoint = getattr(endpoint, "__wrapped__", None)
    return None


def _names_read(fn, depth=2, seen=None) -> set[str]:
    """The session names *fn* reads from a request, itself or through the
    functions of its module that it calls."""
    seen = set() if seen is None else seen
    if not inspect.isfunction(fn) or fn in seen or fn.__name__ in OWN_SESSION_HELPERS:
        return set()
    seen.add(fn)
    found = set()
    for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(fn)))):
        key = holder = None
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in ("get", "pop") \
                and node.args and isinstance(node.args[0], ast.Constant):
            key, holder = node.args[0].value, node.func.value
        elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
            key, holder = node.slice.value, node.value
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and depth:
            found |= _names_read(fn.__globals__.get(node.func.id), depth - 1, seen)
        name = getattr(holder, "id", None) or getattr(holder, "attr", None)
        if key in SESSION_NAMES and name in REQUEST_NAMES:
            found.add(key)
    return found


def _names_a_session(path, route) -> set[str]:
    rule = remote_api.rule_of(route.endpoint)
    found = set(re.findall(r"\{(\w+)[:}]", path)) & SESSION_NAMES
    if path.startswith("/api/terminal/{id}/"):
        found.add("id")
    if rule is not None and rule.session_field:
        found.add(rule.session_field)
    return found | _names_read(_unwrapped(route.endpoint))


CHANGING = [(path, r) for path, r in _routes(srv.routes)
            if path.startswith("/api/") and set(r.methods or ()) - {"GET", "HEAD"} and _names_a_session(path, r)]


def test_the_search_sees_the_handlers_and_not_their_wrappers():
    found = {path for path, _r in CHANGING}
    assert len(found) > 45
    for path in ("/api/session/send", "/api/session/notify", "/api/voiceover/ask", "/api/monitor/register",
                 "/api/design/{id}/screenshot", "/api/worktrees/{session}/{repo}/merge", "/api/terminal/{id}/kill",
                 "/api/session/{session_id}/turn-corrections/{message_id}/accept", "/api/resources/{tmux_name}/refresh"):
        assert path in found, path


def test_every_route_that_changes_a_session_is_guarded():
    loose = sorted({f"{path}  names {sorted(_names_a_session(path, r))}" for path, r in CHANGING
                    if _guard(r.endpoint) is None and path not in UNGUARDED})
    assert not loose, (
        "these routes change a session, or type into one, and any organization's session can call them. Name the "
        "session in the path, add the route to _SESSION_FIELD_ROUTES in server.py, or add it to UNGUARDED here with "
        "the reason:\n  " + "\n  ".join(loose))


def test_every_reason_still_belongs_to_an_unguarded_route():
    loose = {path for path, r in CHANGING if _guard(r.endpoint) is None}
    assert set(UNGUARDED) <= loose, f"no longer needed: {sorted(set(UNGUARDED) - loose)}"


def test_the_field_a_guard_checks_is_one_the_handler_reads():
    """A guard on another field than the handler's would check nothing."""
    for path, r in CHANGING:
        guard = _guard(r.endpoint)
        if isinstance(guard, tuple) and guard[0] != "path":
            assert guard[1] in _names_a_session(path, r), path


# ── called as an outsider ──────────────────────────────────────────────────

ALPHA = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1", org="alpha")
SERVICE = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.EXTERNAL_SERVICE, subject="dispatcher")
GUARDED = [(path, r) for path, r in CHANGING if _guard(r.endpoint) is not None]


def _client(principal, routes):
    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {}).update(
                    api_principal=principal, api_organization=principal.org if principal.org_bound else None)
            await self.app(scope, receive, send)
    app = Starlette(routes=routes)
    app.add_middleware(Stamp)
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def world(monkeypatch):
    from tools.dashboard import session_presence
    orgs = {"auto-1": "alpha", "auto-b": "beta"}
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    monkeypatch.setattr(dashboard_db, "get_session",
                        lambda name: {"tmux_name": name, "project": orgs[name]} if name in orgs else None)
    monkeypatch.setattr("tools.dashboard.org_identity.session_org_slug", lambda row: row["project"])
    here = "b1" * 32
    monkeypatch.setattr(session_presence, "local_machine", lambda: session_presence.LocalMachine(here, "b2" * 32))
    monkeypatch.setattr(session_presence, "_active_roster", lambda: {here: "b2" * 32})
    monkeypatch.setattr(session_presence, "_machine_names", lambda: {"b2" * 32: "SJC"})
    monkeypatch.setattr(remote_api, "_org_runner", lambda named: None)


def _call(route, path, session, *, content_type="application/json"):
    """The route with its handler replaced by a mark that it was reached."""
    reached = []

    async def handler(request):
        reached.append(session)
        return srv.JSONResponse({})
    handler.__remote__ = remote_api.rule_of(route.endpoint)
    guard = srv._session_guard(path, set(route.methods))
    where, field = _guard(route.endpoint) if isinstance(_guard(route.endpoint), tuple) else ("body", "tmux_name")
    url = re.sub(r"\{(\w+)(:\w+)?\}", lambda m: session if where == "path" and m[1] == field else "x", path)
    client = _client(ALPHA, [Route(path, guard(handler), methods=list(route.methods))])
    method = next(m for m in route.methods if m not in ("GET", "HEAD"))
    import json
    answer = client.request(method, url, params={field: session} if where == "query" else None,
                            content=json.dumps({field: session, "message": "x"}), headers={"content-type": content_type})
    return answer, reached


@pytest.mark.parametrize("path, route", GUARDED, ids=lambda v: v if isinstance(v, str) else "")
def test_another_organizations_session_is_out_of_reach(world, path, route):
    never, _ = _call(route, path, "auto-none")
    for name in ("auto-b", "auto-b@SJC", "auto-b@sjc", "auto-b@" + "b1" * 6):
        for content_type in ("application/json", "text/plain", "image/png"):
            answer, reached = _call(route, path, name, content_type=content_type)
            assert reached == [] and answer.status_code in (403, 404), name
            assert answer.content == never.content, name
    answer, reached = _call(route, path, "auto-1")
    if isinstance(_guard(route.endpoint), tuple):
        assert reached == ["auto-1"], "its own organization's session is reachable"
    else:
        assert answer.status_code == 403 and reached == []


def test_only_the_dispatcher_and_the_operator_use_the_monitor_routes(world):
    async def handler(request):
        return srv.JSONResponse({"reached": True})
    path = "/api/monitor/register"
    routes = [Route(path, srv._session_guard(path, {"POST"})(handler), methods=["POST"])]
    assert _client(ALPHA, routes).post(path, json={"tmux_name": "auto-1"}).status_code == 403
    for who in (SERVICE, api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="host-1")):
        assert _client(who, routes).post(path, json={}).json() == {"reached": True}


def test_a_route_that_may_leave_the_session_out_still_works_without_one(world):
    async def handler(request):
        return srv.JSONResponse({"reached": True})
    for path in ("/api/graph/sessions", "/api/design/{id}/screenshot"):
        routes = [Route(path, srv._session_guard(path, {"POST"})(handler), methods=["POST"])]
        url = path.replace("{id}", "d1")
        assert _client(ALPHA, routes).post(url, json={"all": True}).json() == {"reached": True}
        assert _client(ALPHA, routes).post(url, content=b"png", headers={"content-type": "image/png"}).status_code == 200


def test_the_helper_that_names_the_caller_reads_the_request_only_in_the_mock(monkeypatch):
    from types import SimpleNamespace

    from tools.dashboard.plugins.summary.entrypoints import api
    monkeypatch.setattr(api, "MOCK", False)
    monkeypatch.setattr(srv, "authenticate_session_request", lambda request: (("auto-1", "alpha"), None))
    assert api._caller_session(SimpleNamespace(query_params={"session": "auto-b"})) == ("auto-1", "alpha")


KINDS = api_auth.ApiPrincipalKind
#: Who names a folder of this machine, or the operator's home, to be taken in.
#: Every other kind of caller is refused, one added later too.
MAY_NAME_A_FOLDER = {KINDS.OPERATOR_COOKIE, KINDS.LOCAL_SESSION, KINDS.REMOTE_MACHINE}      # the operator, on this machine or another of theirs


@pytest.fixture
def sweep(monkeypatch):
    """The route as it is served, on a dashboard that has been set up; the
    sweep itself is replaced."""
    monkeypatch.setattr("tools.dashboard.unlock_routes.gate_enforced", lambda: True)
    routes = [r for r in srv.routes if getattr(r, "path", "") == "/api/graph/sessions"]

    def ask(who, body, result=("", "", 0)):
        async def take(**kw):
            ask.taken.append(kw)
            return result
        monkeypatch.setattr(srv, "_run_graph_sessions_ingest_cli", take)
        return _client(who, routes).post("/api/graph/sessions", json=body)
    ask.taken = []
    return ask


@pytest.mark.parametrize("kind", list(KINDS))
def test_only_the_operator_and_a_host_terminal_name_a_folder_to_take_in(sweep, kind):
    for org in ("alpha", "personal") if kind in (KINDS.ORG_SESSION, KINDS.REMOTE_MEMBER) else (None,):
        who = api_auth.ApiPrincipal(kind, subject="auto-1", org=org)
        for body in ({"project": "/x"}, {"project": "/x", "all": True}, {"project": ["/x"]}, {"project": ""},
                     {"home": "say"}, {"home": "take in"}, {"home": True, "all": True}, {"home": ""}):
            said = sweep(who, body).status_code
            if kind in MAY_NAME_A_FOLDER:
                assert said == 200 and sweep.taken.pop()
            else:
                assert said == (403 if who.org_bound else 401) and sweep.taken == [], (org, body)


def test_a_session_has_the_machines_sessions_taken_in_and_is_told_numbers(world, sweep):
    said = "  + abc: 1 thoughts, 0 derivations — A PRIVATE TITLE\n\nTotal: 1 new, 2 updated, 3 refreshed, 4 skipped\n"
    host = api_auth.ApiPrincipal(KINDS.LOCAL_SESSION, subject="host-1")
    for org in ("alpha", "personal"):
        answer = sweep(api_auth.ApiPrincipal(KINDS.ORG_SESSION, subject="auto-1", org=org), {"all": True}, (said, "", 0))
        assert answer.json() == {"ok": True, "output": "Total: 1 new, 2 updated, 3 refreshed, 4 skipped",
                                 "counts": {"ingested": 1, "updated": 2, "refreshed": 3, "skipped": 4}}
        assert sweep.taken.pop() == {"all_projects": True, "project": None, "force": False, "home": None}
        assert "PRIVATE" not in sweep(ALPHA, {"all": True}, ("", "failed at A PRIVATE TITLE", 1)).text
    assert "A PRIVATE TITLE" in sweep(host, {"all": True}, (said, "", 0)).text


_OPERATORS = "asked of the operator and a host terminal alone"
_OWN_RUN = "a name inside the named session's own folder, looked at after links are followed"
_NO_FILE = "no file: "
#: Where a caller's word names a file or a folder: (module, function, field),
#: and why nothing is opened by it that the caller may not read. The folder a
#: sweep is given is called ``project``, as a workspace is, so it isn't found
#: here; the tests above ask for it.
PATHS_FROM_A_CALLER = {
    ("server.py", "api_graph_sessions", "home"): _OPERATORS,
    ("plugins/backup/entrypoints/api.py", "post_place", "folder"): _OPERATORS,
    ("server.py", "_resume_session", "file_path"): _OPERATORS + "; else it is this machine's own record",
    ("server.py", "api_monitor_register", "jsonl_path"): "the dispatcher's route",
    ("server.py", "api_monitor_register", "run_dir"): "the dispatcher's route",
    ("server.py", "api_session_output", "path"): _OWN_RUN,
    ("server.py", "_vm_output", "path"): _OWN_RUN,
    ("server.py", "api_session_share", "rel_path"): _OWN_RUN + ", when it is shown",
    ("server.py", "api_session_tail", "before_file"): "one of the session's own transcripts, by its name",
    ("server.py", "api_session_tail", "after_file"): "one of the session's own transcripts, by its name",
    ("server.py", "api_upload", "path"): "refused",
    ("server.py", "api_upload", "file"): _NO_FILE + "what is sent",
    ("server.py", "api_session_upload", "file"): _NO_FILE + "what is sent",
    ("server.py", "api_graph_attach", "file"): _NO_FILE + "what is sent",
    ("server.py", "_worktree_gh", "cwd"): "where a download goes inside the session's own worktree",
    ("server.py", "_worktree_gh", "toplevel"): "where a download goes inside the session's own worktree",
    ("github_write_central.py", "_plan", "cwd"): "as in _worktree_gh",
    ("github_write_central.py", "_plan", "toplevel"): "as in _worktree_gh",
    ("github_write_central.py", "build_request_planner", "cwd"): "as in _worktree_gh",
    ("github_write_central.py", "build_request_planner", "toplevel"): "as in _worktree_gh",
    ("server.py", "api_workspace_local_create", "working_dir"): _NO_FILE + "a stored workspace's",
    ("migrate_session_uploads_to_machine.py", "_file_is_here", "rel_path"): _NO_FILE + "a stored row's",
    ("session_harness.py", "_parse_codex_exec_end", "cwd"): _NO_FILE + "a transcript's line, shown",
    ("session_harness.py", "_upconvert_viewer_attachment", "rel_path"): _NO_FILE + "a transcript's line, shown",
    ("remote_api.py", "_dispatch", "path"): _NO_FILE + "a route",
    ("session_relay.py", "dispatch", "path"): _NO_FILE + "a route",
    ("shared_folder_commit_central.py", "_plan", "folder"): _NO_FILE + "a shared folder's id",
    ("shared_folder_routes.py", "_caller", "folder"): _NO_FILE + "a shared folder's id",
    ("shared_folder_host.py", "_declared_mount", "shared_folder"): _NO_FILE + "a shared folder's id",
    ("shared_folder_view.py", "folder_view", "shared_folder"): _NO_FILE + "a shared folder's id",
    ("shared_folder_host.py", "granted_body", "read_path"): _NO_FILE + "part of the answer",
    ("shared_folder_host.py", "granted_body", "working_path"): _NO_FILE + "part of the answer",
}


def test_every_path_a_caller_names_is_decided_on():
    """A new one: does the server open what it names? Then who may name it is
    asked first, or better, the caller sends what it holds."""
    import pathlib
    named = re.compile(r"(^|_)(path|dir|directory|folder|file|cwd|toplevel|root|home)$")
    found = set()
    base = pathlib.Path(srv.__file__).parent
    for source in base.rglob("*.py"):
        if "tests" in source.parts:
            continue
        for function in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get" and node.args:
                    of, key = node.func.value, node.args[0]
                elif isinstance(node, ast.Subscript):
                    of, key = node.value, node.slice
                else:
                    continue
                if isinstance(key, ast.Constant) and isinstance(key.value, str) and named.search(key.value) \
                        and ast.unparse(of).split(".")[-1] in ("body", "query_params", "path_params", "form", "payload", "data"):
                    found.add((str(source.relative_to(base)), function.name, key.value))
    assert found == set(PATHS_FROM_A_CALLER), (sorted(found - set(PATHS_FROM_A_CALLER)), sorted(set(PATHS_FROM_A_CALLER) - found))
