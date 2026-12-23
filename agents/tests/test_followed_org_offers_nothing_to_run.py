"""A followed organization's rows are material to read: no workspace is offered
and no image is built from them (graph://b2aebf55, F1)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agents import image_builder, workspace_settings
from tools.graph.db import GraphDB, _ORG_TYPE_CACHE


@pytest.fixture
def orgs(tmp_path, monkeypatch):
    root = tmp_path / "orgs"
    root.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    GraphDB.close_all_pooled()
    _ORG_TYPE_CACHE.clear()
    for slug, kind in (("mine", "shared"), ("feed", "followed")):
        db = GraphDB.create_org_db(slug, type_=kind)
        for n, set_id, payload in (
            (1, workspace_settings.WORKSPACE_SET_ID,
             {"name": slug, "description": "d", "image": "autonomy-session"}),
            (2, image_builder.PROVISION_SET_ID, {"startup_script": "true"}),
        ):
            db.conn.execute(
                "INSERT INTO settings(id, set_id, schema_revision, key, payload, "
                "publication_state, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (f"{slug}-{n}", set_id, 1, f"{slug}-ws", json.dumps(payload),
                 "raw", "2026-12-23T00:00:00Z", "2026-12-23T00:00:00Z"))
        db.commit()
        db.close()
    yield
    GraphDB.close_all_pooled()
    _ORG_TYPE_CACHE.clear()


def test_no_image_is_built_from_a_followed_organization(orgs, monkeypatch):
    built = []
    monkeypatch.setattr(image_builder, "build_workspace",
                        lambda org, key, **_: built.append((org, key)))
    image_builder.sweep(repo_root=Path("."))
    assert built == [("mine", "mine-ws")]
    built.clear()
    image_builder.sweep(repo_root=Path("."), orgs=["feed", "mine"])
    assert built == [("mine", "mine-ws")]


def test_no_workspace_is_offered_from_a_followed_organization(orgs, monkeypatch):
    asked = []
    monkeypatch.setattr(workspace_settings, "_workspaces_in_org",
                        lambda slug: asked.append(slug) or {})
    workspace_settings._load_workspaces_uncached()
    assert "mine" in asked and "feed" not in asked
