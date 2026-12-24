"""Which workspace a session goes on in: the one of its own organization, also
when another organization on this computer has one of the same name."""

from __future__ import annotations

import sqlite3

import pytest

from agents import workspace_settings
from tools.dashboard import api_auth, server
from tools.dashboard.dao import auth_db, dashboard_db
from tools.graph import ops
from tools.graph.db import GraphDB


@pytest.fixture
def two(tmp_path, monkeypatch):
    """``desk`` in two organizations, ``till`` in one of them."""
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    GraphDB.close_all_pooled()
    for org in ("library", "bakery"):
        GraphDB.create_org_db(org).close()
        for key in ("desk", *(["till"] if org == "bakery" else [])):
            ops.write_by_key("autonomy.workspace", 1, key, {
                "name": f"{org}'s {key}", "image": "autonomy-session-platform", "repos": []}, org=org)
    workspace_settings.invalidate_caches()
    tokens = {}
    monkeypatch.setattr(auth_db, "first_org_for_session", tokens.get)
    yield tokens
    GraphDB.close_all_pooled()
    workspace_settings.invalidate_caches()


def row(project, **kw):
    return {"tmux_name": "auto-1", "type": "container", "project": project, "state": "ENDED", **kw}


def test_a_session_goes_on_in_the_workspace_of_its_own_organization(two):
    with pytest.raises(KeyError):  # what it asked before
        workspace_settings.get_workspace("desk")
    for org in ("library", "bakery"):
        two["auto-1"] = org
        assert api_auth.workspace_of(row("desk")).name == f"{org}'s desk"
    assert api_auth.workspace_of(row("desk", launch_choices='{"workspace_org": "library"}')).name == "library's desk"


def test_never_in_another_organizations(two):
    two["auto-1"] = "library"
    assert api_auth.workspace_of(row("till")) is None
    two.clear()
    assert api_auth.workspace_of(row("desk")) is None  # not known whose: not guessed
    assert api_auth.workspace_of(row("till")).name == "bakery's till"


@pytest.mark.parametrize("project", ["till", "desk"])
def test_locked_is_not_gone(two, tmp_path, project):
    """Its store is here and somebody holds it: nothing is said about the
    workspace, nor is another one taken, and a moment later it is there."""
    two["auto-1"] = "bakery"
    held = sqlite3.connect(tmp_path / "orgs" / "bakery.db", isolation_level=None)
    GraphDB.close_all_pooled()
    held.execute("PRAGMA locking_mode=EXCLUSIVE")
    held.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(api_auth.WorkspaceUnread, match="Try again in a moment"):
            api_auth.workspace_of(row(project))
        with pytest.raises(api_auth.WorkspaceUnread):
            server._build_session_relaunch_config(row(project), attempt=2, event_loop=None)
    finally:
        held.execute("ROLLBACK")
        held.close()
        GraphDB.close_all_pooled()
    assert api_auth.workspace_of(row(project)).name == f"bakery's {project}"


@pytest.mark.parametrize("project", ["till", "desk"])
def test_when_its_organization_has_left_this_computer_nothing_is_started(two, project):
    """Also when just one other organization has a workspace of that name."""
    two["auto-1"] = "left-since"
    assert workspace_settings.get_workspace("till").name == "bakery's till"
    assert api_auth.workspace_of(row(project)) is None
    config, refused = server._build_session_relaunch_config(row(project), attempt=2, event_loop=None)
    assert config is None and f"\u201c{project}\u201d" in refused


@pytest.mark.parametrize("project, ran_in_one", [
    ("desk", True), ("gone", True), ("[gone]", True),
    ("library", False), ("personal", False), ("", False), ("-workspace-repo", False)])
def test_which_sessions_had_a_workspace(two, project, ran_in_one):
    assert server._ran_in_a_workspace(row(project)) is ran_in_one


def test_another_try_of_a_start_asks_there_too_and_says_when_it_is_gone(two, monkeypatch):
    two["auto-1"] = "library"
    config, refused = server._build_session_relaunch_config(row("desk"), attempt=2, event_loop=None)
    assert refused is None and config["project_id"] == "desk"
    config, refused = server._build_session_relaunch_config(row("till"), attempt=2, event_loop=None)
    assert config is None and "\u201ctill\u201d" in refused


def test_its_first_start_says_whose_it_is(tmp_path):
    auth_db.init_db(tmp_path / "auth.db")
    for n, (name, org) in enumerate([("auto-1", None), ("auto-1", "library"), ("auto-1", "desk"), ("auto-2", "bakery")]):
        auth_db.insert_token(f"h{n}", name, org)
    assert auth_db.first_org_for_session("auto-1") == "library"
    assert auth_db.first_org_for_session("auto-3") is None


def test_a_private_groups_session_isnt_started_from_outside_also_when_the_name_is_taken_twice(two, monkeypatch):
    """Which group a name belongs to can't be told when two have it: its own
    organization's workspace says so."""
    from types import SimpleNamespace

    two["auto-1"] = "library"
    monkeypatch.setattr(api_auth, "workspace_of", lambda session: SimpleNamespace(audience="group-7"))
    asked = []
    monkeypatch.setattr(api_auth, "_admitted", lambda request, group: asked.append(group) or group is None)
    assert api_auth.may_start_again(None, row("desk")) is False
    assert asked == [None, "group-7"]


@pytest.mark.parametrize("operator, may", [(True, True), (False, False), (None, False)])
def test_when_whose_it_is_cant_be_read_only_the_operator_starts_it(two, monkeypatch, operator, may):
    from types import SimpleNamespace

    def busy(session):
        raise RuntimeError("database is locked")
    monkeypatch.setattr(api_auth, "workspace_of", busy)
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: SimpleNamespace(global_authority=operator))
    assert api_auth.may_start_again(None if operator is None else object(), row("desk")) is may
    monkeypatch.setattr(api_auth, "workspace_of", lambda session: None)  # it isn't here: Resume says so
    assert api_auth.may_start_again(object(), row("desk")) is True


def test_the_plain_workspace_named_like_its_organization_is_missed_too(two):
    assert server._ran_in_a_workspace(row("library", launch_choices="{}")) is True
    config, refused = server._build_session_relaunch_config(
        row("library", launch_choices="{}"), attempt=2, event_loop=None)
    assert config is None and "\u201clibrary\u201d" in refused


@pytest.mark.parametrize("beside", [True, False])
@pytest.mark.parametrize("listed", [True, False])
def test_a_session_of_the_own_space_goes_on(two, tmp_path, beside, listed):
    """With the store where an installation makes it today, beside the others'
    folder, and where it was before; also one that has no row about itself, so
    that the list of organizations leaves it out."""
    from tools.graph import org_ops

    store = tmp_path / "personal.db" if beside else tmp_path / "orgs" / "personal.db"
    made = GraphDB.create_org_db("personal", type_="personal", path=store)
    if not listed:
        made.conn.execute("DELETE FROM orgs")
        made.conn.commit()
    made.close()
    GraphDB.close_all_pooled()
    ops.write_by_key("autonomy.workspace", 1, "notes", {
        "name": "My notes", "image": "autonomy-session-platform", "repos": []}, org="personal")
    workspace_settings.invalidate_caches()
    assert ("personal" in [ref.slug for ref in org_ops.list_orgs()]) is listed
    two["auto-1"] = "personal"
    assert api_auth.workspace_of(row("notes")).name == "My notes"
    config, refused = server._build_session_relaunch_config(row("notes"), attempt=2, event_loop=None)
    assert refused is None and config["project_id"] == "notes"
