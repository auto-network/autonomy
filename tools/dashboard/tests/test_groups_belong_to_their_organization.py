"""Who may change a session group (/api/groups, `graph group`).

An organization's session changes what is only its organization's. Any other
group is, to it, one that does not exist. The operator changes any, and so does
a session of their ``personal`` organization, which Auto-organize runs as.
"""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, session_board_settings as groups, session_presence
from tools.dashboard import server as srv
from tools.graph import db as graph_db

HERE, THERE = "a1" * 32, "c3" * 32
ORGS = {"auto-a": "alpha", "auto-a2": "alpha", "auto-b": "beta", "auto-p": None}       # None: personal or unknown
FAR = {"far-a": "alpha", "far-b": "beta"}
KIND = api_auth.ApiPrincipalKind
REAL_THERE = session_presence.organization_there


@pytest.fixture
def as_(tmp_path, monkeypatch):
    """``as_("auto-a")``: a client for that session; ``as_("operator")``: the operator's browser."""
    orgs = tmp_path / "data" / "orgs"
    orgs.mkdir(parents=True)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG", "DASHBOARD_MOCK"):
        monkeypatch.delenv(name, raising=False)
    graph_db.GraphDB.close_all_pooled()
    monkeypatch.setattr(groups, "_local_pub", lambda: HERE)
    monkeypatch.setattr(srv.dashboard_db, "get_session", lambda n: {"tmux_name": n, "org": ORGS[n]} if n in ORGS else None)
    monkeypatch.setattr(srv.dashboard_db, "get_live_sessions", lambda **kw: [{"tmux_name": n} for n in ORGS])
    monkeypatch.setattr(session_presence, "session_org", lambda row: row["org"])
    monkeypatch.setattr(session_presence, "organization_there", lambda pub, name: FAR.get(name) if pub == THERE else None)
    monkeypatch.setattr("tools.dashboard.org_identity.session_org_slug", lambda row: row["org"] or "personal")
    monkeypatch.setattr(srv, "_crosstalk_sender", lambda request: api_auth.principal_from_request(request).subject)

    async def quiet():
        return None
    monkeypatch.setattr(srv, "_broadcast_registry", quiet)
    routes = [r for r in srv.routes if isinstance(r, Route) and (
        r.path.startswith("/api/groups") or r.path in ("/api/session/{tmux_name}/group", "/api/session-board/layout"))]

    def client(who):
        if who == "operator":
            principal = api_auth.ApiPrincipal(KIND.OPERATOR_COOKIE)
        else:
            principal = api_auth.ApiPrincipal(KIND.ORG_SESSION, subject=who, org=ORGS[who] or "personal")

        class Stamp:
            def __init__(self, app):
                self.app = app

            async def __call__(self, scope, receive, send):
                if scope["type"] == "http":
                    scope.setdefault("state", {}).update(api_principal=principal, api_organization=principal.org)
                await self.app(scope, receive, send)
        app = Starlette(routes=[Route(r.path, r.endpoint, methods=list(r.methods)) for r in routes])
        app.add_middleware(Stamp)
        return TestClient(app)
    yield client
    graph_db.GraphDB.close_all_pooled()


def _make(client, slug, *members, **fields):
    r = client.post("/api/groups", json={"name": slug.title(), "slug": slug, "members": list(members), **fields})
    assert r.status_code == 201, r.text


def _changes(client, slug):
    """Every way to change *slug*, as (status, body)."""
    return {what: (r.status_code, r.json()) for what, r in {
        "rename": client.put(f"/api/groups/{slug}", json={"name": "Taken"}),
        "board": client.put(f"/api/groups/{slug}/board", json={"board": "Nowhere"}),
        "dissolve": client.delete(f"/api/groups/{slug}")}.items()}


def test_an_organization_changes_its_own_group(as_):
    _make(as_("auto-a"), "lane", "auto-a")
    a2 = as_("auto-a2")
    assert a2.put("/api/groups/lane", json={"name": "New", "coordinator_session": "auto-a"}).json()["group"]["name"] == "New"
    assert a2.put("/api/session/auto-a2/group", json={"group": "lane"}).status_code == 200
    assert a2.delete("/api/groups/lane").json()["released"] == 2


def test_anothers_group_answers_like_one_that_does_not_exist(as_):
    _make(as_("auto-b"), "theirs", "auto-b")
    before = groups._rows()["theirs"]
    assert _changes(as_("auto-a"), "theirs") == _changes(as_("auto-a"), "nothing")
    join = as_("auto-a").put("/api/session/auto-a/group", json={"group": "theirs"})
    none = as_("auto-a").put("/api/session/auto-a/group", json={"group": "nothing"})
    assert (join.status_code, join.text.replace("theirs", "X")) == (none.status_code, none.text.replace("nothing", "X")) \
        and join.status_code == 404
    assert groups._rows()["theirs"] == before


def test_creating_over_anothers_group_changes_and_tells_nothing(as_):
    _make(as_("auto-b"), "theirs", "auto-b", why="secret work")
    before = groups._rows()["theirs"]
    r = as_("auto-a").post("/api/groups", json={"name": "Mine", "slug": "theirs", "members": ["auto-a"]})
    assert (r.status_code, r.json()) == (409, {"error": "that group name is not available"})
    assert groups._rows() == {"theirs": before}


@pytest.mark.parametrize("creator, changed_by", [("auto-a", {"auto-a", "auto-a2"}), ("operator", set())])
def test_an_empty_group_is_its_creators(as_, creator, changed_by):
    for who in ("auto-a", "auto-a2", "auto-b"):
        _make(as_(creator), "empty")
        assert (as_(who).put("/api/groups/empty", json={"name": "X"}).status_code == 200) == (who in changed_by), who
        as_("operator").delete("/api/groups/empty")


def test_an_empty_group_whose_creator_cannot_be_told_is_the_operators(as_):
    groups.upsert_group("old", {"name": "Old"}, created_by="auto-a")          # as rows were before creators named a machine
    assert as_("auto-a").delete("/api/groups/old").status_code == 404
    assert as_("operator").delete("/api/groups/old").status_code == 200


def test_a_session_may_join_an_empty_group_the_operator_made(as_):
    _make(as_("operator"), "column")
    assert as_("auto-a").put("/api/session/auto-a/group", json={"group": "column"}).status_code == 200
    assert as_("auto-b").put("/api/session/auto-b/group", json={"group": "column"}).status_code == 404


def test_a_group_of_two_organizations_is_the_operators_and_a_session_may_leave_it(as_):
    _make(as_("operator"), "mixed", "auto-a", "auto-b")
    assert {status for status, _body in _changes(as_("auto-a"), "mixed").values()} == {403}
    assert as_("auto-a").put("/api/session/auto-a/group", json={"group": "mixed", "tab": "x"}).status_code == 200    # stays
    assert as_("auto-a").put("/api/session/auto-a/group", json={"group": None}).status_code == 200
    assert groups.group_members("mixed", live_only=False) == [f"auto-b@{HERE}"]


@pytest.mark.parametrize("name", ["auto-b", f"auto-b@{HERE}", f"far-b@{THERE}", "auto-p", "nobody", f"far-x@{THERE}"])
def test_only_its_own_sessions_can_be_placed_or_named(as_, name):
    a = as_("auto-a")
    assert a.post("/api/groups", json={"name": "Lane", "slug": "lane", "members": ["auto-a", name]}).status_code == 404
    assert a.post("/api/groups", json={"name": "Lane", "slug": "lane", "coordinator_session": name}).status_code == 404
    assert groups._rows() == {}                                               # nothing was written first
    _make(a, "lane", "auto-a")
    assert a.put("/api/groups/lane", json={"coordinator_session": name}).status_code == 404
    for group in ("lane", None):
        assert a.put(f"/api/session/{name}/group", json={"group": group}).status_code == 404


def test_a_colleague_on_another_machine_counts(as_):
    _make(as_("auto-a"), "lane", "auto-a", f"far-a@{THERE}")
    assert as_("auto-a").put("/api/groups/lane", json={"name": "Still ours"}).status_code == 200
    groups.set_session_group(f"far-b@{THERE}", "lane")
    assert as_("auto-a").put("/api/groups/lane", json={"name": "No"}).status_code == 403


def test_who_placed_a_session_comes_from_the_credential(as_):
    _make(as_("auto-a"), "lane")
    by = lambda: {m["session"].split("@")[0]: m["joined_by"] for m in groups._rows()["lane"]["members"]}
    as_("auto-a").put("/api/session/auto-a/group", json={"group": "lane", "joined_by": "operator"})
    as_("auto-a").put("/api/session/auto-a2/group", json={"group": "lane", "joined_by": "self"})
    assert by() == {"auto-a": "self", "auto-a2": "auto-a"}
    as_("operator").put("/api/session/auto-a2/group", json={"group": "lane"})
    assert by()["auto-a2"] == "operator"


@pytest.mark.parametrize("who", ["operator", "auto-p"])
def test_the_operator_and_auto_organize_arrange_everyones(as_, who):
    """Auto-organize's own commands: create, rename, board, join and leave
    others' sessions, here and on another machine, and dissolve."""
    _make(as_("auto-b"), "theirs", "auto-b")
    c = as_(who)
    assert c.put("/api/session-board/layout", json={"boards": [{"id": "b1", "name": "One"}, {"id": "b2", "name": "Two"}]}).status_code == 200
    _make(c, "lane", why="one effort")
    for name in ("auto-a", "auto-b", f"far-b@{THERE}"):
        assert c.put(f"/api/session/{name}/group", json={"group": "lane"}).status_code == 200, name
    assert c.put("/api/groups/lane", json={"name": "Renamed"}).status_code == 200
    assert c.put("/api/groups/lane/board", json={"board": "Two"}).json()["board"]["id"] == "b2"
    assert c.put("/api/session/auto-a/group", json={"group": None}).status_code == 200
    assert c.delete("/api/groups/lane").json()["released"] == 2


def test_the_layout_of_the_board_is_the_operators(as_):
    assert as_("auto-a").put("/api/session-board/layout", json={"active_board": "x"}).status_code == 403


def test_an_ended_session_elsewhere_still_says_whose_it_was(as_, monkeypatch):
    """The presence rows as the other machine writes and retires them."""
    from tools.graph import settings_ops
    monkeypatch.setattr(session_presence, "organization_there", REAL_THERE)
    for name, org in (("far-a", "alpha"), ("far-old", "alpha"), ("far-p", None)):
        settings_ops.add_setting(
            session_presence.PERSONAL_SESSION_PRESENCE_SET_ID, session_presence.PERSONAL_SESSION_PRESENCE_REVISION,
            f"{THERE}:{name}", {"machine_id": "d4" * 32, "state": "ACTIVE", "since": 1, **({"org": org} if org else {})}, org="personal")
    ended = next(r for r in settings_ops.rows_including_deprecated(session_presence.PERSONAL_SESSION_PRESENCE_SET_ID, org="personal")
                 if r["key"].endswith("far-old"))
    settings_ops.deprecate_setting(ended["id"], org="personal")
    monkeypatch.setattr(session_presence, "_whose", (float("-inf"), {}))
    assert [session_presence.organization_there(THERE, n) for n in ("far-a", "far-old", "far-p", "never")] == ["alpha", "alpha", None, None]
    _make(as_("operator"), "lane", "auto-a", f"far-old@{THERE}")
    assert as_("auto-a2").put("/api/session/auto-a2/group", json={"group": "lane"}).status_code == 200
    assert as_("auto-a2").put("/api/groups/lane", json={"name": "Ours"}).status_code == 200


def test_a_member_nobody_can_tell_blocks_changes_and_not_joining(as_):
    _make(as_("operator"), "lane", "auto-a", f"long-gone@{THERE}")
    a2 = as_("auto-a2")
    assert a2.put("/api/session/auto-a2/group", json={"group": "lane"}).status_code == 200
    answer = a2.put("/api/groups/lane", json={"name": "X"})
    assert answer.status_code == 403 and "is known to be your organization's" in answer.json()["error"]
    assert as_("auto-b").put("/api/session/auto-b/group", json={"group": "lane"}).status_code == 404
    _make(as_("operator"), "strangers", f"long-gone@{THERE}")
    assert a2.put("/api/session/auto-a2/group", json={"group": "strangers"}).status_code == 404       # nobody known to be its own
