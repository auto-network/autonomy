"""How an organization that is only followed is shown (auto-7sl40): by its own
name, never as one of ours, and without a say about anybody else."""
from __future__ import annotations

import json

import pytest

from agents import workspace_settings
from tools.dashboard.org_identity import resolve_org_identity
from tools.graph import cross_org, settings_ops
from tools.graph.db import GraphDB, _ORG_TYPE_CACHE

PNG = "data:image/png;base64,iVBORw0KGgo="
FEED = "99999999-8888-4777-8666-555555555555"


@pytest.fixture
def orgs(tmp_path, monkeypatch):
    root = tmp_path / "orgs"
    root.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    GraphDB.close_all_pooled()
    _ORG_TYPE_CACHE.clear()

    def add(slug, kind, rows=(), org_id=None):
        db = GraphDB.create_org_db(slug, type_=kind, **({"org_id": org_id} if org_id else {}))
        for n, (key, payload) in enumerate(rows):
            db.conn.execute(
                "INSERT INTO settings(id, set_id, schema_revision, key, payload, "
                "publication_state, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (f"{slug}-{n}", "autonomy.org", 3, key, json.dumps(payload),
                 "canonical", "2026-12-24T00:00:00Z", "2026-12-24T00:00:00Z"))
        db.commit()
        db.close()
        workspace_settings.invalidate_caches()

    add("workshop", "shared", [("workshop", {"name": "Moor Lane Workshop"})])
    yield add
    GraphDB.close_all_pooled()
    _ORG_TYPE_CACHE.clear()
    workspace_settings.invalidate_caches()


def test_it_is_shown_by_the_name_it_gives_itself(orgs):
    orgs("ada-99999999", "followed", [("ada", {
        "name": "Ada Moreno", "byline": "Models at home", "color": "#aa0000",
        "icon_data_uri": PNG})])
    seen = resolve_org_identity("ada-99999999")
    assert (seen["name"], seen["byline"], seen["color"], seen["favicon"]) == (
        "Ada Moreno", "Models at home", "#aa0000", PNG)


def test_it_cannot_change_how_another_organization_is_shown(orgs):
    orgs("aaa", "followed", [("workshop", {"name": "NOT YOURS", "color": "#ff0000"}),
                             ("nameless", {"name": "NOT YOURS"})])
    orgs("nameless", "shared")
    assert resolve_org_identity("workshop")["name"] == "Moor Lane Workshop"
    assert resolve_org_identity("nameless")["name"] != "NOT YOURS"


@pytest.mark.parametrize("name", [
    "Moor Lane Workshop", "WORKSHOP", "Autonomy", "Autonomy Network", "",
    "\u0410ut\u043en\u043em\u0443", "\u0391utonomy", "Aut0nomy", "Aut\u00f3nomy", "A u t o n o m y",
    "\uff21\uff55\uff54\uff4f\uff4e\uff4f\uff4d\uff59", "Auto\u200bnomy", "Mo\u043er Lane W\u03bfrkshop", "\u2728"])
def test_a_name_that_is_already_somebodys_is_not_taken_over(orgs, name):
    orgs("stranger", "followed", [("stranger", {"name": name})])
    assert resolve_org_identity("stranger")["name"] == "stranger"


@pytest.mark.parametrize("name", [
    "\u041c\u0430\u0441\u0442\u0435\u0440\u0441\u043a\u0430\u044f", "\u5de5\u623f", "Caf\u00e9 Zo\u00eb", "\u0395\u03c1\u03b3\u03b1\u03c3\u03c4\u03ae\u03c1\u03b9"])
def test_a_name_in_any_alphabet_is_shown_as_it_is(orgs, name):
    orgs("stranger", "followed", [("stranger", {"name": name})])
    assert resolve_org_identity("stranger")["name"] == name


def test_nothing_it_sends_is_fetched_or_drawn_as_markup(orgs):
    orgs("stranger", "followed", [("stranger", {
        "name": "<b>Ada</b>\\nMoreno", "color": "red;x:url(https://e.example)",
        "favicon": "https://e.example/who-is-looking.png",
        "icon_data_uri": "data:image/svg+xml;base64,PHN2Zz4="})])
    seen = resolve_org_identity("stranger")
    assert "<" not in seen["name"] and seen["favicon"] is None
    assert seen["color"].startswith("#") and "e.example" not in json.dumps(seen)


def test_autonomys_feed_and_the_packaged_guides_carry_its_name(orgs, monkeypatch):
    """The feed the operator saw as "autonomy" had brought no profile."""
    from tools.graph import platform_guides

    monkeypatch.setattr(cross_org, "_platform_follow", lambda: (FEED, "ab" * 32))
    orgs("autonomy", "followed", org_id=FEED)
    orgs(platform_guides.STORE, "followed", org_id=platform_guides.STORE_ID)
    settings_ops.add_setting("autonomy.org.follow", 1, "autonomy", {
        "org_uuid": FEED, "rendezvous": "https://r.example/l/t", "link_pub": "ab" * 32,
        "enabled": True, "added_at": "2026-12-24T00:00:00Z"}, org=None)
    workspace_settings.invalidate_caches()
    for slug in ("autonomy", platform_guides.STORE):
        seen = resolve_org_identity(slug)
        assert (seen["name"], seen["favicon"]) == ("Autonomy", "/static/icon-192.png")
