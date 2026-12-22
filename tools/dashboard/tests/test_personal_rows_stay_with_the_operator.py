"""An organization's session reads no raw row of the operator's own store or of
this machine's, on any settings read route (auto-nnfty, graph://f42db05f-7ca
invariant 2).

Every registered schema is tried, not a list: a new personal set is refused
without anyone adding it here. The rows are written straight into throwaway
databases, so no schema's payload rules get in the way.
"""
from __future__ import annotations

import collections
import importlib
import json
import re
import sqlite3
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard import server as srv
from tools.graph import schemas
from tools.graph.db import GraphDB, _org_db_path

ROOT = Path(srv.__file__).resolve().parents[2]


def _load_every_schema() -> None:
    """A set is known only once its module is imported, and some are imported
    when first used. The running dashboard has them all; so must this test."""
    for folder in ("tools", "agents"):
        for path in (ROOT / folder).rglob("*.py"):
            if "tests" in path.parts or "node_modules" in path.parts:
                continue
            if re.search(r"^class \w+\(.*SettingSchema\)", path.read_text(errors="ignore"), re.M):
                importlib.import_module(".".join(path.relative_to(ROOT).with_suffix("").parts))


_load_every_schema()

ALPHA = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1", org="alpha")
MEMBER = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.REMOTE_MEMBER, subject="m", org="alpha")
PERSONAL = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-p", org="personal")
OPERATOR = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid")

#: The settings read routes, found in the route list by what they serve.
READS = [r for r in srv.routes if isinstance(r, Route) and "GET" in (r.methods or ())
         and (r.path.startswith("/api/graph/set") or r.path.startswith("/api/diag/settings/sets"))]

#: What every planted row says of itself. A check reports a row's name.
MARK = "PLANTED"
#: Sets that declare no home open the caller's own store.
UNDECLARED = sorted(s for s in schemas.list_registered_set_ids() if schemas.declared_home(s) is None)
CLOSED = sorted(s for s in schemas.list_registered_set_ids() if schemas.declared_home(s) in ("personal", "machine"))
SLICED = [s for s in CLOSED if schemas.declared_org_writeback_key_strategy(s)]


@pytest.fixture(scope="module")
def stores(tmp_path_factory):
    """Each closed set with a raw row of the operator's, and one of alpha's own."""
    root = tmp_path_factory.mktemp("data") / "orgs"          # the machine's store sits beside this folder
    root.mkdir()
    patch = pytest.MonkeyPatch()
    patch.setenv("AUTONOMY_ORGS_DIR", str(root))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG", "DASHBOARD_MOCK"):
        patch.delenv(name, raising=False)
    GraphDB.close_all_pooled()
    GraphDB(_org_db_path("machine")).close()
    for org, kind in (("alpha", "shared"), ("beta", "shared"), ("personal", "personal")):
        GraphDB.create_org_db(org, type_=kind, path=root / f"{org}.db").close()
    for set_id in (*CLOSED, *UNDECLARED):
        revision = max(r for r in range(1, 20) if schemas.get_schema(set_id, r))
        conn = sqlite3.connect(_org_db_path(schemas.declared_home(set_id) or "personal"))
        for key, state in (("beta:theirs", "raw"), ("alpha:own", "raw"), ("told", "published")):
            conn.execute(
                "INSERT INTO settings (id, set_id, schema_revision, key, payload, publication_state, deprecated, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 0, '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')",
                (f"{set_id}/{key}", set_id, revision, key, json.dumps({"name": f"{MARK} {key}", "description": MARK}), state))
        conn.commit()
        conn.close()
    yield root
    GraphDB.close_all_pooled()
    patch.undo()


def _client(principal):
    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {}).update(
                    api_principal=principal, api_organization=principal.org if principal.org_bound else None)
            await self.app(scope, receive, send)
    app = Starlette(routes=[Route(r.path, r.endpoint, methods=["GET"]) for r in READS])
    app.add_middleware(Stamp)
    return TestClient(app, raise_server_exceptions=False)


WHOLE = [r for r in READS if "{" not in r.path]           # these answer about every set at once


def _asks(set_id, key, routes):
    """Each of *routes*, asked for *key* of *set_id*."""
    for r in routes:
        path = r.path.replace("{set_id}", set_id).replace("{key:path}", key).replace("{id}", f"{set_id}/{key}").replace(
            "{value}", f"{set_id}/{key}"[:-1])
        yield r.path, path, {"key": key, "summary": "1"}


def test_the_routes_are_found():
    paths = {r.path for r in READS}
    for path in ("/api/graph/settings/{set_id}", "/api/graph/settings-key/{set_id}", "/api/graph/settings-key/{set_id}/chain",
                 "/api/graph/settings-key/{set_id}/check", "/api/graph/settings/{set_id}/contested", "/api/graph/setting/{id}",
                 "/api/graph/setting-resolve/{value}", "/api/graph/sets"):
        assert path in paths, path
    assert len(CLOSED) >= 89 and "dashboard.tokens.rollup" in CLOSED and len(SLICED) >= 4


def _leaks(client, sets, key):
    """The routes whose answer shows the raw row *key*: its key, id or name."""
    found = collections.Counter()
    sets = list(sets)
    for i, set_id in enumerate(sets):
        for route, path, params in _asks(set_id, key, READS if i == 0 else [r for r in READS if r not in WHOLE]):
            text = client.get(path, params=params).text
            # What was asked for may be named back; what the row says may not.
            seen = any(f"{s}/{key}" in text for s in sets) if "{" not in route else False
            if seen or f"{MARK} {key}" in text or f'"id":"{set_id}/{key}"' in text or f'"key":"{key}"' in text and "missing_reference" not in text:
                found[route] += 1
    return dict(found)


@pytest.mark.parametrize("principal", [ALPHA, MEMBER], ids=["session", "member"])
def test_no_route_gives_an_organization_a_raw_row_of_the_operators(stores, principal):
    assert _leaks(_client(principal), CLOSED, "beta:theirs") == {}


def test_in_a_set_without_a_slice_not_even_a_key_with_its_own_name(stores):
    assert _leaks(_client(ALPHA), [s for s in CLOSED if s not in SLICED], "alpha:own") == {}


def test_a_set_that_declares_no_home_gives_none_of_the_operators_raw_rows(stores):
    assert UNDECLARED and _leaks(_client(ALPHA), UNDECLARED, "beta:theirs") == {}


def test_a_check_does_not_tell_a_row_that_exists_from_one_that_does_not(stores):
    client = _client(ALPHA)
    for set_id in CLOSED:
        there, not_there = (client.get(f"/api/graph/settings-key/{set_id}/check", params={"key": k}).text.replace(k, "KEY")
                            for k in ("beta:theirs", "beta:nobody"))
        assert there == not_there, set_id


def test_an_organization_reads_its_own_slice_and_no_other(stores):
    client = _client(ALPHA)
    for set_id in SLICED:
        listed = {m["key"] for m in client.get(f"/api/graph/settings/{set_id}").json()["members"]}
        assert "alpha:own" in listed and "beta:theirs" not in listed, set_id
        for path in (f"/api/graph/settings-key/{set_id}", f"/api/graph/settings-key/{set_id}/chain"):
            assert client.get(path, params={"key": "alpha:own"}).status_code == 200, path


def test_the_counts_are_of_what_the_caller_may_read(stores):
    def counts(principal):
        rows = _client(principal).get("/api/diag/settings/sets").json()["sets"]
        return {r["set_id"]: r["member_count"] for r in rows if r["set_id"] in CLOSED}
    assert all((n or 0) <= 1 for s, n in counts(ALPHA).items() if s not in SLICED), counts(ALPHA)


def test_a_kept_set_says_so_and_a_published_row_still_arrives(stores):
    client = _client(ALPHA)
    body = client.get("/api/graph/settings/dashboard.tokens.rollup").json()
    assert body["members"] == [] and body["withheld"] == "operator"
    body = client.get("/api/graph/settings/dashboard.session.group").json()         # its band allows publishing
    assert [m["key"] for m in body["members"]] == ["told"] and body["withheld"] == "operator"
    assert "withheld" not in client.get("/api/graph/settings/autonomy.vault.audited").json()


@pytest.mark.parametrize("principal", [OPERATOR, PERSONAL], ids=["operator", "personal session"])
def test_the_operator_and_their_own_sessions_read_everything(stores, principal):
    client = _client(principal)
    for set_id in CLOSED:
        keys = {m["key"] for m in client.get(f"/api/graph/settings/{set_id}").json()["members"]}
        assert {"beta:theirs", "alpha:own"} <= keys, set_id


def test_the_dashboard_reading_for_an_organization_still_finds_the_operators_rows(stores):
    """What the redirect is for: /api/sign-key?org=alpha looks up alpha's key there."""
    from tools.graph import settings_ops
    assert len(settings_ops.read_set("autonomy.commit.signing-key", org="alpha", peers=[]).members) >= 2
    with settings_ops.organization_bound_read():
        assert settings_ops.read_set("autonomy.commit.signing-key", org="alpha", peers=[]).members == []
    assert not settings_ops.organization_is_bound()
