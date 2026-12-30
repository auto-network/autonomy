"""Designs, decks and the task tracker on another computer: the operator's own
computers and their organization's sessions use them there, another member
finds what somebody finds who asks for what doesn't exist."""
from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Route

from agents import design_db
from tools.dashboard import api_auth, design_thumbnails, remote_api, server
from tools.dashboard.plugins.design_studio.entrypoints import api as studio
from tools.dashboard.plugins.presentations.entrypoints import api as decks

MEMBER = remote_api.RemoteCaller(remote_api.ORG, machine_pub="be" * 32, persona="ab" * 32, org="alpha")
OWN = remote_api.RemoteCaller(remote_api.FLEET, machine_pub="ca" * 32)
OWN_SESSION = remote_api.RemoteCaller(remote_api.FLEET, machine_pub="ca" * 32, org="alpha")
OTHER_SESSION = remote_api.RemoteCaller(remote_api.FLEET, machine_pub="ca" * 32, org="beta")

READS = {
    "/api/design-studio/designs": studio.list_designs,
    "/api/design-studio/designs/{design_id}": studio.get_design_series,
    "/api/design-studio/revisions/{revision_id}/thumbnail": studio.get_revision_thumbnail,
    "/api/presentations/deck/{design_id}": decks.get_deck,
    "/api/design/{id}": server.api_design_poll,
    "/api/design/{id}/full": server.api_design_get,
}
TRACKER = {
    "GET /api/bead/{id}": server.api_bead_show, "GET /api/bead/{id}/deps": server.api_bead_deps,
    "GET /api/bead/{id}/tree": server.api_bead_tree, "GET /api/beads/list": server.api_beads_list,
    "GET /api/beads/ready": server.api_beads_ready, "GET /api/beads/search": server.api_beads_search,
    "POST /api/beads/bd": server.api_beads_bd, "POST /api/graph/bead": server.api_graph_bead,
}
LIST = "/api/design-studio/designs"
#: What another member's computer may ask as well, for the whole organization.
ANSWERS_A_MEMBER = {
    "GET /api/landing", "POST /api/landing", "POST /api/landing/{request_id}/{action}",
    "GET /api/software/running", "POST /api/crosstalk/send",
    "GET /api/graph/attention/local",            # refuses a member itself (operator_words.not_ours)
}
MISSING = "00000000-0000-4000-8000-000000000000"


def _app():
    async def no_bearer(_token):
        return None

    return Starlette(routes=[*(Route(path, endpoint) for path, endpoint in READS.items()),
                             *(Route(name.split()[1], endpoint, methods=[name.split()[0]])
                               for name, endpoint in TRACKER.items())],
                     middleware=[Middleware(api_auth.ApiIdentityMiddleware, authenticate_bearer=no_bearer,
                                            verify_cookie=lambda _c: None, cookie_name="c")])


def _ask(route: str, design: str, caller, method: str = "GET") -> tuple[int, bytes]:
    """The status and the body of the reply, through the real dispatch."""
    async def run():
        reply = await remote_api.dispatch(
            _app(), {"method": method, "path": route.partition("{")[0] + design + route.partition("}")[2]
                     if "{" in route else route}, caller)
        assert not isinstance(reply, dict), reply
        messages = aiter(reply)
        record = json.loads(await anext(messages))
        return record["result"]["status"], b"".join([m async for m in messages])
    return asyncio.run(run())


@pytest.fixture
def design(tmp_path, monkeypatch):
    monkeypatch.setattr(design_db, "DB_PATH", tmp_path / "designs.db")
    design_db.init_db()
    monkeypatch.setattr(studio, "_all_series", lambda: studio._series_from_rows(studio._design_rows()))
    monkeypatch.setattr(studio, "_share_state", lambda *_a: {"shared": False, "grants": []})
    monkeypatch.setattr(decks, "_owner_presence", lambda _deck: {})
    picture = tmp_path / "picture.png"
    picture.write_bytes(b"\x89PNG of a pelican")
    made = design_db.create_design(title="The pelican", variants=[{"id": "main", "html": "<p>pelican</p>"}], org="alpha")
    monkeypatch.setattr(design_thumbnails, "thumbnail_path", lambda rev: picture if rev == made else None)
    return made


@pytest.mark.parametrize("route", READS)
def test_a_member_finds_what_there_is_for_a_design_that_does_not_exist(design, route):
    asked = _ask(route, design, MEMBER)
    assert asked[0] == 404 and b"pelican" not in asked[1]
    assert asked == _ask(route, MISSING, MEMBER)
    if route != LIST:
        assert asked == _ask(route, MISSING, OWN), "the route's own answer, word for word"


@pytest.mark.parametrize("route", READS)
@pytest.mark.parametrize("caller", [OWN, OWN_SESSION], ids=["my computer", "my session of the organization"])
def test_ones_own_computers_and_sessions_go_on_reading(design, route, caller):
    status, body = _ask(route, design, caller)
    assert status in (200, 202) and (b"pelican" in body or design.encode() in body)


@pytest.mark.parametrize("route", READS)
def test_a_session_of_another_organization_goes_on_finding_nothing(design, route):
    status, body = _ask(route, design, OTHER_SESSION)
    assert b"pelican" not in body and (status == 404 or json.loads(body)["designs"] == [])


@pytest.mark.parametrize("name", TRACKER)
def test_the_task_tracker_answers_a_member_as_if_there_were_none(name, monkeypatch, tmp_path):
    from starlette.responses import JSONResponse

    from tools import data_paths

    reached = []

    async def handler_runs(_request):
        reached.append(name)
        return JSONResponse({"tasks": "pelican"})
    method, route = name.split()
    monkeypatch.setattr(server.beads_home, "forward_if_elsewhere", handler_runs)
    asked = _ask(route, "auto-abcde", MEMBER, method)
    assert asked[0] == 404 and reached == []
    for caller in (OWN, OWN_SESSION):
        assert b"pelican" in _ask(route, "auto-abcde", caller, method)[1]
    assert len(reached) == 2
    if route == "/api/bead/{id}/tree":           # the answer of a computer that keeps none
        async def here(_request):
            return None
        monkeypatch.setattr(server.beads_home, "forward_if_elsewhere", here)
        monkeypatch.setattr(data_paths, "org_beads_dir", lambda _org: None)
        monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
        assert _ask(route, "auto-abcde", OWN_SESSION, method) == asked


@pytest.mark.parametrize("name", TRACKER)
@pytest.mark.parametrize("owner, finds", [(None, True), ("ab" * 32, False)], ids=["my session", "a member's session"])
def test_a_session_that_runs_here_for_a_member_finds_no_tracker(name, owner, finds, monkeypatch):
    from starlette.testclient import TestClient

    from tools.dashboard import session_visibility
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.tests.test_remote_api_authority import Principal, _org

    class Reached(Exception):
        pass

    def reached(_org_slug):
        raise Reached
    monkeypatch.setattr(dashboard_db, "get_session", lambda _name: {"owner_persona": owner})
    monkeypatch.setattr(session_visibility, "own_personas", lambda _org_slug: frozenset())
    monkeypatch.setattr(server.beads_home, "elsewhere", reached)       # the next step for one that goes on
    method, route = name.split()
    monkeypatch.setattr(Principal, "principal", _org("alpha"))
    with TestClient(Starlette(routes=[Route(route, TRACKER[name], methods=[method])],
                              middleware=[Middleware(Principal)])) as client:
        ask = lambda: client.request(method, route.replace("{id}", "auto-abcde"))  # noqa: E731
        if finds:
            with pytest.raises(Reached):
                ask()
        else:
            assert (ask().status_code, ask().json()) == (404, {"error": server.beads_home.NO_TRACKER})


def _open_to_members() -> dict[str, remote_api.RemoteRule]:
    """Every route that another member's computer reaches without naming a
    session and without the check that this one offers to run sessions."""
    routes = list(server.app.routes)
    for path in sorted((Path(server.__file__).parent / "plugins").glob("*/entrypoints/api.py")):
        module = importlib.import_module(f"tools.dashboard.plugins.{path.parts[-3]}.entrypoints.api")
        routes += getattr(module, "routes", None) or module.ROUTES
    found = {}
    for route in routes:
        rule = remote_api.rule_of(getattr(route, "endpoint", None))
        if rule and remote_api.ORG in rule.kinds and not (
                rule.session_field or rule.check_is_runner or rule.self_authorizing):
            for method in set(route.methods or ()) - {"HEAD"}:
                found[f"{method} {route.path}"] = rule
    return found


def test_every_route_that_a_member_reaches_is_decided_on():
    """For a new one: may another member's computer ask it? A design route
    belongs to those that answer a member with a 404."""
    found = _open_to_members()
    closed = {name for name, rule in found.items() if rule.missing_for_members is not None}
    assert closed == {f"GET {path}" for path in READS} | set(TRACKER)
    assert set(found) - closed == ANSWERS_A_MEMBER
