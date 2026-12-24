"""A page gets the operator's switches from the reader the server itself uses:
the personal store, where a new row is raw. Asked for as its organization, a
page would not see it, since another store's row is shown only once published."""
from __future__ import annotations

import json
import sqlite3

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, feature_flags
from tools.dashboard import server as srv
from tools.graph.db import GraphDB, _org_db_path

OPERATOR = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid")
SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1", org="library")


@pytest.fixture
def row(tmp_path, monkeypatch):
    root = tmp_path / "orgs"
    root.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.setenv("GRAPH_ORG", "library")          # as a dashboard runs
    for name in ("GRAPH_DB", "GRAPH_API", "DASHBOARD_MOCK"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(srv, "_dashboard_default_org", lambda: "library")
    GraphDB.close_all_pooled()
    GraphDB(_org_db_path("machine")).close()
    for org, kind in (("library", "shared"), ("personal", "personal")):
        GraphDB.create_org_db(org, type_=kind, path=root / f"{org}.db").close()
    feature_flags.invalidate_cache(all_orgs=True)

    def write(org, key, on, state="raw"):
        conn = sqlite3.connect(_org_db_path(org))
        conn.execute("INSERT INTO settings (id, set_id, schema_revision, key, payload, publication_state, deprecated, created_at, updated_at) "
                     "VALUES (?, 'dashboard.feature_flags', 1, ?, ?, ?, 0, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
                     (f"{org}/{key}", key, json.dumps({"enabled": on, "description": "x", "owner": "x"}), state))
        conn.commit()
        conn.close()
    yield write
    GraphDB.close_all_pooled()
    feature_flags.invalidate_cache(all_orgs=True)


def ask(principal):
    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {}).update(api_principal=principal, api_organization=principal.org if principal.org_bound else None)
            await self.app(scope, receive, send)
    route = next(r for r in srv.routes if isinstance(r, Route) and r.path == "/api/feature-flags")
    app = Starlette(routes=[Route(route.path, route.endpoint, methods=["GET"])])
    app.add_middleware(Stamp)
    return TestClient(app).get("/api/feature-flags", headers={"X-Graph-Org": "library"})


def test_a_page_sees_each_switch_as_the_server_does(row):
    row("personal", "page.just_set", True)              # raw, as every new row
    row("personal", "voice.client_enabled", True, "canonical")
    row("personal", "voice.audio_capture", False, "canonical")
    row("personal", "page.both", False)
    row("library", "page.both", True)
    flags = ask(OPERATOR).json()["flags"]
    assert flags == {"page.just_set": True, "voice.client_enabled": True, "voice.audio_capture": False, "page.both": False}
    assert flags == {name: feature_flags.is_enabled(name) for name in flags}


def test_a_switch_that_only_the_organization_has_stays_as_the_page_saw_it(row):
    row("library", "voice.voiceover_enabled", True)
    assert ask(OPERATOR).json() == {"flags": {"voice.voiceover_enabled": True}}


def test_a_change_is_seen_at_the_next_question(row):
    row("personal", "page.first", True)
    assert ask(OPERATOR).json()["flags"] == {"page.first": True}
    row("personal", "page.later", True)                 # written by a sync, which tells this process nothing
    assert ask(OPERATOR).json()["flags"] == {"page.first": True, "page.later": True}


def test_only_the_operator_gets_them(row):
    row("personal", "page.just_set", True)
    refused = ask(SESSION)
    assert refused.status_code == 403 and "just_set" not in refused.text
