"""An organization is called differently on different computers, and its rows
are everybody's: they name its images and secrets with their writer's name for
it. Here each means this organization's own (seen on a Mac, 2026-12-24: two
workspaces that could not start). Rows written at 'tools', read at 'harbor'."""

from __future__ import annotations

import pytest

from agents import image_builder, workspace_settings
from agents.tests.test_image_builder import FakeDocker
from tools.graph import settings_ops
from tools.graph.db import GraphDB

PLAIN = "FROM autonomy-session-platform\nRUN true\n"
ON_DESK = ("# built FROM tools/desk\nfrom --platform=linux/arm64 tools/desk AS base\nCOPY --from=tools/desk /a /a\n"
           "RUN --mount=type=bind,from=tools/desk,target=/x echo FROM tools/desk\nFROM base\n")


def _store(tmp_path, monkeypatch, org):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    for name in ("GRAPH_DB", "GRAPH_API"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AUTONOMY_CONTAINER", "0")
    GraphDB.create_org_db(org, type_="shared").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    def put(set_id, key, payload, rev=1):
        settings_ops.add_setting(set_id, rev, key, payload, org=org, state="raw")

    def workspace(key, image, dockerfile=None, **more):
        put("autonomy.workspace", key, {"name": key, "image": image, "harness": "claude", **more})
        if dockerfile:
            put("autonomy.workspace.provision", key, {"dockerfile": dockerfile})
    return workspace


@pytest.fixture
def harbor(tmp_path, monkeypatch):
    yield _store(tmp_path, monkeypatch, "harbor")
    GraphDB.close_all_pooled()


def _loaded(org="harbor"):
    return workspace_settings._workspaces_in_org(org)


def _dockerfile(key, org="harbor"):
    return workspace_settings.resolve_provision(key, org=org)["dockerfile"]


def test_a_workspace_starts_the_image_that_is_built_for_it_here(harbor):
    harbor("desk", "tools/desk", PLAIN)
    harbor("desk-large", "tools/desk", PLAIN)       # starts another one's
    harbor("site", "tools/site")                    # nobody builds this one here
    harbor("photo", "library/python")
    spaces = _loaded()
    assert {k: w.image for k, w in spaces.items()} == {
        "desk": image_builder.derive_image_name("harbor", "desk"), "desk-large": "harbor/desk",
        "site": "tools/site", "photo": "library/python"}


def test_an_image_built_on_another_is_built_on_the_one_that_is_here(harbor, tmp_path):
    harbor("desk", "tools/desk", PLAIN)
    harbor("late", "tools/late", ON_DESK)
    assert _dockerfile("late") == ON_DESK.replace(" tools/desk AS", " harbor/desk AS").replace(
        "--from=tools/desk", "--from=harbor/desk").replace(",from=tools/desk", ",from=harbor/desk")
    docker = FakeDocker()
    docker.missing = {"tools/desk"}
    docker.ids = {"harbor/desk": "sha256:desk"}
    built = image_builder.build_workspace("harbor", "late", repo_root=tmp_path, runner=docker)
    assert (built.action, built.image) == ("built", "harbor/late") and "DRIFT" not in built.detail
    assert image_builder.image_staleness("harbor", "late", runner=docker) is None


def test_somebody_elses_image_stays_as_it_is(harbor):
    """A workspace called like the public image it is built on, a registry,
    and a name that no workspace of the organization has."""
    recipe = "FROM grafana/grafana\nCOPY --from=ghcr.io/grafana /a /a\n"
    harbor("grafana", "grafana/grafana", recipe)
    harbor("chart", "tools/chart", "FROM grafana/grafana\nCOPY --from=tools/unknown /a /a\n")
    assert _dockerfile("grafana") == recipe
    assert _dockerfile("chart") == "FROM grafana/grafana\nCOPY --from=tools/unknown /a /a\n"
    assert _loaded()["grafana"].image == "grafana/grafana"


def test_where_the_names_are_equal_nothing_changes(tmp_path, monkeypatch):
    put = _store(tmp_path, monkeypatch, "tools")
    put("desk", "tools/desk", PLAIN)
    put("late", "tools/late", ON_DESK)
    put("new", "harbor/new", PLAIN)                 # written at the other computer
    assert _dockerfile("late", "tools") == ON_DESK
    assert {k: w.image for k, w in _loaded("tools").items()} == {
        "desk": "tools/desk", "late": "tools/late", "new": "tools/new"}
    GraphDB.close_all_pooled()


def test_a_key_in_its_settings_is_the_organizations_own(harbor):
    harbor("desk", "x", env={"API_KEY": "credential:tools:api-key", "OWN": "credential:grok.api-key",
                             "URL": "tools:80", "HERE": "credential:harbor:other"})
    assert _loaded()["desk"].env == {"API_KEY": "credential:harbor:api-key", "OWN": "credential:grok.api-key",
                                     "URL": "tools:80", "HERE": "credential:harbor:other"}
    assert settings_ops._workspace_credential_names(
        "harbor", {"env": {"API_KEY": "credential:tools:api-key", "OWN": "credential:grok.api-key"}}) == [
            ("env API_KEY", "api-key")]


def test_a_members_start_carries_its_secrets_under_the_senders_name(harbor):
    from tools.dashboard.server import _carried_from_body

    carried = _carried_from_body({"credentials": {"tools:api-key": "v", "grok.api-key": "g"}}, "harbor")
    assert carried.credentials == {"harbor:api-key": "v", "grok.api-key": "g"}


def test_the_organizations_rules_reach_its_sessions(harbor, monkeypatch):
    """Without them a session started and nothing said so. Its Getting Started
    words stay in their own section there."""
    from agents import primer_renderer

    harbor("desk", "x")
    for key, more in (("tools", {}), ("tools:words", {"order": 1}), ("harbor:here", {"order": 2}),
                      ("tools:off", {"enabled": False}), ("tools:getting-started", {"order": 3})):
        settings_ops.add_setting("autonomy.org.primer", 1, key, {"markdown": f"### Rule {key}", **more},
                                 org="harbor", state="raw")
    said = primer_renderer.render_workspace_primer(_loaded()["desk"])
    at = [said.index(f"### Rule {key}\n") for key in ("tools:words", "harbor:here")]
    assert at == sorted(at) and "### Rule tools\n" in said and "tools:off" not in said
    # a new member's session, which runs in their own organization
    [section] = primer_renderer.getting_started_sections(_loaded()["desk"])
    assert section == {"org": "harbor", "markdown": "### Rule tools:getting-started"}
