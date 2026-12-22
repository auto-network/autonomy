"""API tests for the Settings primitive endpoints.

Exercises every route exposed by the dashboard server, plus the structured
400 from validation failures. Spec: graph://0d3f750f-f9c.
"""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from tools.graph import ops, schemas, settings_ops
from tools.graph.schemas.registry import SCHEMAS, UPCONVERTERS, SchemaValidationError


@pytest.fixture
def graph_db_env(tmp_path, monkeypatch):
    # Orgs-tree, NO pin: the server's request paths write at 'autonomy'
    # (the caller org) AND 'personal' (boot/identity scope) — no single
    # pin can agree with both, so any pin conflicts under the fail-loud
    # resolver. Both org DBs exist in the per-test tree.
    from tools.graph.db import GraphDB
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("autonomy").close()
    db_path = orgs / "autonomy.db"
    monkeypatch.delenv("GRAPH_API", raising=False)
    # The suite DECLARES its scope: bind the caller contextvar to
    # 'autonomy' — the same org the server's request paths write at — via
    # the mechanism the identity middleware uses for a real caller. Seeds
    # at CALLER_ORG then resolve through the production sentinel path;
    # nothing leans on an internal default (none exists for Settings).
    from tools.graph import ops as _ops
    _tok = _ops.set_caller_org("autonomy")
    yield db_path
    _ops.reset_caller_org(_tok)


@pytest.fixture(autouse=True)
def _isolate_schema_registry():
    schemas_snap = dict(SCHEMAS)
    upcon_snap = dict(UPCONVERTERS)
    try:
        yield
    finally:
        SCHEMAS.clear()
        SCHEMAS.update(schemas_snap)
        UPCONVERTERS.clear()
        UPCONVERTERS.update(upcon_snap)


@pytest.fixture
def example_schema():
    class V1(schemas.SettingSchema):
        set_id = "autonomy.test.api"
        schema_revision = 1
    schemas.register_schema("autonomy.test.api", 1, V1)
    return V1


@pytest.fixture
def machine_homed_schema():
    """A set that pins `machine` as its home, registered for this test only.

    Declared rather than imported: the autouse fixture above restores SCHEMAS
    around every test, and re-importing an already-imported module does not
    re-register its classes — so an imported schema's presence depends on
    which test ran first. Returns the set_id."""
    from tools.graph.schemas.registry import home

    @home("machine")
    class MachineHomedV1(schemas.SettingSchema):
        set_id = "autonomy.test.machine-homed"
        schema_revision = 1

    schemas.register_schema("autonomy.test.machine-homed", 1, MachineHomedV1)
    return "autonomy.test.machine-homed"


@pytest.fixture
def strict_schema():
    class StrictV1(schemas.SettingSchema):
        set_id = "autonomy.test.strict"
        schema_revision = 1

        @classmethod
        def validate(cls, payload):
            super().validate(payload)
            if "name" not in payload:
                raise SchemaValidationError("name required")
    schemas.register_schema("autonomy.test.strict", 1, StrictV1)
    return StrictV1


@pytest.fixture
def client(test_app):
    # The request-side selection: the real SPA stamps X-Graph-Org from the
    # shell's default-org meta on every fetch (auto-t0auy); for a local
    # caller the header is a SELECTION. The suite's client selects the same
    # org its seeds declare.
    with TestClient(test_app, headers={"X-Graph-Org": "autonomy"}) as c:
        yield c


@pytest.fixture
def operator_client(test_app):
    """No org selected: the operator writing the personal store. A vault set
    is personal-homed and org-partitioned, so naming an org without a bearer
    that proves it is refused (auto-ha7se)."""
    with TestClient(test_app) as c:
        yield c


# ── Read endpoints ─────────────────────────────────────────


def test_get_settings_list_empty(graph_db_env, example_schema, client):
    r = client.get("/api/graph/settings/autonomy.test.api")
    assert r.status_code == 200
    body = r.json()
    assert body["members"] == []
    assert "dropped" in body


def test_get_settings_list_with_rows(graph_db_env, example_schema, client):
    sid = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api")
    assert r.status_code == 200
    body = r.json()
    assert len(body["members"]) == 1
    assert body["members"][0]["id"] == sid
    assert body["members"][0]["payload"] == {"x": 1}


def test_get_setting_by_key(graph_db_env, example_schema, client):
    ops.add_setting("autonomy.test.api", 1, "alpha", {"x": 1}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api/alpha")
    assert r.status_code == 200
    assert r.json()["key"] == "alpha"


def test_get_setting_by_key_404(graph_db_env, example_schema, client):
    r = client.get("/api/graph/settings/autonomy.test.api/missing")
    assert r.status_code == 404


def test_get_setting_by_id(graph_db_env, example_schema, client):
    sid = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    r = client.get(f"/api/graph/setting/{sid}")
    assert r.status_code == 200
    assert r.json()["id"] == sid


def test_create_forwards_secured_policy_class_to_the_write_seam(
    graph_db_env, operator_client, monkeypatch,
):
    from tools.dashboard import server

    captured = {}

    def write_by_key(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return "setting-secured-1"

    monkeypatch.setattr(server.graph_ops, "write_by_key", write_by_key)
    monkeypatch.setattr(server.graph_ops, "take_shadowed_write", lambda *_: None)
    response = operator_client.post("/api/graph/setting", json={
        "set_id": "autonomy.vault.secured",
        "schema_revision": 1,
        "key": "mac.ssh",
        "payload": {"value": "fake-private-key"},
        "vault_policy_class_id": "class-1",
    })

    assert response.status_code == 201
    assert captured["kwargs"]["vault_policy_class_id"] == "class-1"


def test_secured_create_failure_never_echoes_the_secret(
    graph_db_env, operator_client, monkeypatch,
):
    from tools.dashboard import server

    def locked(*_args, **_kwargs):
        raise server.VaultSealerNotReady("vault storage author is unavailable")

    monkeypatch.setattr(server.graph_ops, "write_by_key", locked)
    secret = "-----BEGIN OPENSSH PRIVATE KEY-----\nfake\n"
    response = operator_client.post("/api/graph/setting", json={
        "set_id": "autonomy.vault.secured",
        "schema_revision": 1,
        "key": "mac.ssh",
        "payload": {"value": secret},
        "vault_policy_class_id": "class-1",
    })

    assert response.status_code == 423
    assert secret not in response.text
    assert response.json() == {"error": "vault storage author is unavailable"}


def test_a_pinned_home_beats_the_requests_ambient_org(
    graph_db_env, client, monkeypatch, machine_homed_schema,
):
    """THE ONE THAT MATTERS for machine-homed sets written from the browser.

    This route's org is AMBIENT — it is whatever org the page is scoped to,
    not a caller choosing a store. `_assert_home` refuses a mismatch rather
    than routing it, so before this fix an org-scoped viewer posting a
    machine-homed row got a 400. The fixture's caller org is 'autonomy'; the
    write must still be aimed at the machine store.

    Both halves are asserted, because either alone would pass while broken:
    the org CHOSEN, and that the substrate actually accepts it.

    The schema is DECLARED HERE rather than imported from
    `session_upload_settings`, which is the set that motivated the fix. The
    autouse registry-isolation fixture restores SCHEMAS around every test, and
    a module already in `sys.modules` does not re-register on a second import —
    so an imported schema is present or absent depending on collection order.
    Declaring it makes the test about the ROUTING LAW, which is what changed."""
    from tools.dashboard import server

    captured = {}
    monkeypatch.setattr(
        server.graph_ops, "write_by_key",
        lambda *a, **kw: captured.update(kwargs=kw) or "setting-1")
    monkeypatch.setattr(server.graph_ops, "take_shadowed_write", lambda *_: None)

    response = client.post("/api/graph/setting", json={
        "set_id": machine_homed_schema,
        "schema_revision": 1,
        "key": "row-1",
        "payload": {"x": 1},
    })

    assert response.status_code == 201
    assert captured["kwargs"]["org"] == "machine"
    # Not merely different from the ambient org — legal. A value the substrate
    # would refuse is the bug this test exists to catch.
    settings_ops._assert_home(machine_homed_schema, captured["kwargs"]["org"])


@pytest.fixture
def org_sliced_machine_schema():
    """A machine-homed set that declares the org-owned slice of its keys --
    the machine primer's shape -- registered for this test only (see
    ``machine_homed_schema`` for why it is declared rather than imported)."""
    from tools.graph.schemas.registry import (
        home, keyed_per_entity, org_writeback_namespace,
    )

    @home("machine")
    @keyed_per_entity(key_strategy="org_slug[:block_name]")
    @org_writeback_namespace(suffix="block_name")
    class OrgSlicedMachineV1(schemas.SettingSchema):
        set_id = "autonomy.test.machine-per-org"
        schema_revision = 1

    schemas.register_schema("autonomy.test.machine-per-org", 1, OrgSlicedMachineV1)
    return "autonomy.test.machine-per-org"


def _org_bound_setting_request(body: dict, *, org: str):
    """A POST /api/graph/setting as the identity middleware binds it for an
    ORGANIZATION session: the principal is org-bound and the approved
    organization is the bearer's own."""
    import asyncio
    from starlette.requests import Request
    from tools.dashboard import server
    from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind

    payload = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    scope = {
        "type": "http", "method": "POST", "path": "/api/graph/setting",
        "headers": [],
        "state": {
            "api_principal": ApiPrincipal(
                ApiPrincipalKind.ORG_SESSION, subject="auto-writer", org=org,
            ),
            "api_organization": org,
        },
    }
    return asyncio.run(server.api_graph_setting_create(Request(scope, receive=receive)))


def _machine_keys(set_id):
    return sorted(m.key for m in settings_ops.read_set(
        set_id, org="machine", peers=[]).members)


def test_an_org_session_writes_its_own_block_of_a_machine_homed_set(
    graph_db_env, org_sliced_machine_schema,
):
    """The org-bound caller keeps its org through the route, and the generic
    write path files the row under the bearer's prefix in the MACHINE store:
    the key changes, the destination does not (the auto-wilkh routing holds)."""
    response = _org_bound_setting_request({
        "set_id": org_sliced_machine_schema, "schema_revision": 1,
        "key": "merges", "payload": {"x": 1},
    }, org="autonomy")

    assert response.status_code == 201, response.body
    assert _machine_keys(org_sliced_machine_schema) == ["autonomy:merges"]
    # Nothing reached the organization's own, replicating database.
    import sqlite3
    conn = sqlite3.connect(str(graph_db_env))
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM settings WHERE set_id = ?",
            (org_sliced_machine_schema,)).fetchone()[0] == 0
    finally:
        conn.close()
    # And the organization reads its own block back (home wins on reads;
    # the namespace filter shows it only its own rows).
    assert [m.key for m in settings_ops.read_set(
        org_sliced_machine_schema, org="autonomy", peers=[]).members
    ] == ["autonomy:merges"]


@pytest.mark.parametrize("key", ["anchore:merges", "autonomy:merges"])
def test_an_org_session_cannot_name_a_prefix_in_a_machine_homed_set(
    graph_db_env, org_sliced_machine_schema, key,
):
    """Another organization's block -- or its own, spelled with the prefix --
    is refused before anything is written. Before this an org session could
    write any key of a machine-homed set, including another org's primer
    block, which folds into every session of that org on this machine."""
    response = _org_bound_setting_request({
        "set_id": org_sliced_machine_schema, "schema_revision": 1,
        "key": key, "payload": {"x": 1},
    }, org="autonomy")

    assert response.status_code == 400, response.body
    assert b"derives the organization namespace" in response.body
    # The refusal names the suffix the schema declares, not a vault term.
    assert b"unprefixed block name" in response.body
    assert _machine_keys(org_sliced_machine_schema) == []


def _org_bound_setting_mutation(handler, setting_id: str, *, org: str, body: dict | None = None):
    """A Settings mutation route addressed by row id, as the identity
    middleware binds it for an ORGANIZATION session."""
    import asyncio
    from starlette.requests import Request
    from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind

    payload = json.dumps(body or {}).encode()

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    scope = {
        "type": "http", "method": "POST", "path": f"/api/graph/setting/{setting_id}",
        "headers": [], "path_params": {"id": setting_id},
        "state": {
            "api_principal": ApiPrincipal(
                ApiPrincipalKind.ORG_SESSION, subject="auto-writer", org=org,
            ),
            "api_organization": org,
        },
    }
    return asyncio.run(handler(Request(scope, receive=receive)))


@pytest.mark.parametrize("route, body", [
    ("api_graph_setting_deprecate", {}),
    ("api_graph_setting_undeprecate", {}),
    ("api_graph_setting_override", {"payload": {"x": 2}}),
    ("api_graph_setting_exclude", {}),
    ("api_graph_setting_promote", {"to_state": "curated"}),
    ("api_graph_setting_delete", {}),
])
def test_an_org_session_acting_on_another_orgs_machine_row_is_refused_not_a_server_error(
    graph_db_env, org_sliced_machine_schema, route, body,
):
    """Every id-addressed mutation of another organization's row answers a
    refusal (404 when the row is not visible, 409 when it is another store's
    content) -- never a 500 -- and the row is untouched."""
    from tools.dashboard import server

    row_id = settings_ops.upsert_by_key(
        org_sliced_machine_schema, 1, "personal:merges", {"x": 1}, org="machine")
    row_id = getattr(row_id, "id", row_id)
    before = settings_ops.read_set(org_sliced_machine_schema, org="machine", peers=[]).members

    response = _org_bound_setting_mutation(
        getattr(server, route), str(row_id), org="autonomy", body=body)

    assert response.status_code in (404, 409), (route, response.status_code, response.body)
    after = settings_ops.read_set(org_sliced_machine_schema, org="machine", peers=[]).members
    assert [(m.key, m.payload) for m in after] == [(m.key, m.payload) for m in before]


def test_an_org_session_cannot_reach_another_orgs_bare_key(
    graph_db_env, org_sliced_machine_schema,
):
    """``anchore`` from an autonomy session is autonomy's block named
    ``anchore`` -- never anchore's base row."""
    response = _org_bound_setting_request({
        "set_id": org_sliced_machine_schema, "schema_revision": 1,
        "key": "anchore", "payload": {"x": 1},
    }, org="autonomy")

    assert response.status_code == 201, response.body
    assert _machine_keys(org_sliced_machine_schema) == ["autonomy:anchore"]


def test_an_org_session_is_refused_by_a_machine_homed_set_with_no_org_slice(
    graph_db_env, machine_homed_schema,
):
    """A machine-homed set that declares no @org_writeback_namespace has no
    key an organization may own; the write is refused loudly rather than
    landing in the machine store under whatever key the session named."""
    response = _org_bound_setting_request({
        "set_id": machine_homed_schema, "schema_revision": 1,
        "key": "row-1", "payload": {"x": 1},
    }, org="autonomy")

    assert response.status_code == 400, response.body
    assert b"never leaves it" in response.body
    assert _machine_keys(machine_homed_schema) == []


def test_an_org_session_is_refused_by_a_personal_homed_set_with_no_org_slice(
    graph_db_env,
):
    """auto-dksc1: the route used to discard the session's organization and
    write the row into the operator's own store."""
    from tools.graph.schemas.registry import home, keyed_per_entity, publication_band

    @home("personal")
    @publication_band(max="raw")
    @keyed_per_entity(key_strategy="row_name")
    class PersonalV1(schemas.SettingSchema):
        set_id = "autonomy.test.personal-homed"
        schema_revision = 1

    schemas.register_schema("autonomy.test.personal-homed", 1, PersonalV1)
    response = _org_bound_setting_request({
        "set_id": "autonomy.test.personal-homed", "schema_revision": 1,
        "key": "row-1", "payload": {},
    }, org="autonomy")

    assert response.status_code == 400, response.body
    assert b"operator's own database" in response.body
    assert settings_ops.read_set(
        "autonomy.test.personal-homed", org="personal", peers=[]).members == []


def test_the_operator_still_writes_any_key_of_an_org_sliced_machine_set(
    graph_db_env, client, org_sliced_machine_schema,
):
    """The operator's ambient page org (the fixture client selects
    'autonomy') is discarded as before: the dashboard addresses every key of
    the machine store directly, bare org keys and other orgs' blocks alike."""
    for key in ("anchore", "anchore:merges", "autonomy:merges"):
        response = client.post("/api/graph/setting", json={
            "set_id": org_sliced_machine_schema, "schema_revision": 1,
            "key": key, "payload": {"x": 1},
        })
        assert response.status_code == 201, response.text
    assert _machine_keys(org_sliced_machine_schema) == [
        "anchore", "anchore:merges", "autonomy:merges"]


def test_an_unpinned_set_still_follows_the_requests_org(
    graph_db_env, example_schema, client, monkeypatch,
):
    """NEGATIVE CONTROL: the redirect applies ONLY to a set that pins a single
    home. Everything else keeps resolving through the caller cascade, or the
    fix would silently re-home every org-owned setting the dashboard writes."""
    from tools.dashboard import server

    captured = {}
    monkeypatch.setattr(
        server.graph_ops, "write_by_key",
        lambda *a, **kw: captured.update(kwargs=kw) or "setting-2")
    monkeypatch.setattr(server.graph_ops, "take_shadowed_write", lambda *_: None)

    response = client.post("/api/graph/setting", json={
        "set_id": "autonomy.test.api",
        "schema_revision": 1,
        "key": "k",
        "payload": {"x": 1},
    })

    assert response.status_code == 201
    assert captured["kwargs"]["org"] != "machine"


def test_get_setting_by_id_404(graph_db_env, example_schema, client):
    r = client.get("/api/graph/setting/00000000-0000-0000-0000-000000000000")
    assert r.status_code == 404


def test_get_set_ids(graph_db_env, example_schema, client):
    ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/sets")
    assert r.status_code == 200
    body = r.json()
    assert "autonomy.test.api" in body["set_ids"]
    assert "sets" not in body


def test_get_set_ids_summary(graph_db_env, example_schema, client):
    base = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    ops.override_setting(base, {"label": "edited"}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/sets?summary=1")
    assert r.status_code == 200
    body = r.json()
    assert "autonomy.test.api" in body["set_ids"]
    row = next(
        item for item in body["sets"]
        if item["set_id"] == "autonomy.test.api"
    )
    assert row["set_id"] == "autonomy.test.api"
    assert row["count"] == 1
    assert row["member_count"] == 1
    assert row["stored_row_count"] == 2
    assert row["stored_key_count"] == 1
    assert row["deprecated_row_count"] == 0
    assert row["payload_bytes"] > 0
    assert row["latest_updated_at"] is not None
    assert row["vaulted"] is None


def test_set_summary_carries_the_schema_vault_tier(graph_db_env, client):
    """A set's summary row names its schema's @vaulted tier (auto-3842r), so
    the Settings page shows its rows read-only from the schema alone."""
    from tools.dashboard import server
    from tools.graph.schemas.registry import vaulted

    @vaulted("secured")
    class VaultedV1(schemas.SettingSchema):
        set_id = "autonomy.test.vaulted"
        schema_revision = 1

    schemas.register_schema("autonomy.test.vaulted", 1, VaultedV1)
    row = server._settings_set_summary_row(
        "autonomy.test.vaulted", org=ops.CALLER_ORG, storage_by_set={},
    )
    assert row["vaulted"] == "secured"


# ── Read flag plumbing ─────────────────────────────────────


def test_get_settings_target_revision(graph_db_env, client):
    class V1(schemas.SettingSchema):
        set_id = "autonomy.test.api"
        schema_revision = 1
    class V2(schemas.SettingSchema):
        set_id = "autonomy.test.api"
        schema_revision = 2
    schemas.register_schema("autonomy.test.api", 1, V1)
    schemas.register_schema("autonomy.test.api", 2, V2,
                            upconvert_from_prev=lambda p: {**p, "v2": True})

    ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api?target_revision=2")
    assert r.status_code == 200
    member = r.json()["members"][0]
    assert member["payload"] == {"x": 1, "v2": True}
    assert member["target_revision"] == 2


def test_get_settings_min_revision(graph_db_env, client):
    class V1(schemas.SettingSchema):
        set_id = "autonomy.test.api"
        schema_revision = 1
    class V2(schemas.SettingSchema):
        set_id = "autonomy.test.api"
        schema_revision = 2
    schemas.register_schema("autonomy.test.api", 1, V1)
    schemas.register_schema("autonomy.test.api", 2, V2)
    ops.add_setting("autonomy.test.api", 1, "k1", {"x": 1}, org=ops.CALLER_ORG)
    ops.add_setting("autonomy.test.api", 2, "k2", {"x": 2}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api?min_revision=2")
    assert r.status_code == 200
    body = r.json()
    keys = {m["key"] for m in body["members"]}
    assert keys == {"k2"}
    assert body["dropped"]["below_min_revision"] == 1


def test_get_settings_invalid_revision_returns_400(graph_db_env, client):
    r = client.get("/api/graph/settings/autonomy.test.api?target_revision=abc")
    assert r.status_code == 400
    assert "target_revision" in r.json()["error"]


# ── Write endpoints ────────────────────────────────────────


def test_post_setting_creates(graph_db_env, example_schema, client):
    r = client.post("/api/graph/setting", json={
        "set_id": "autonomy.test.api",
        "schema_revision": 1,
        "key": "alpha",
        "payload": {"x": 1},
    })
    assert r.status_code == 201
    sid = r.json()["id"]
    got = ops.get_setting(sid, org=ops.CALLER_ORG)
    assert got is not None and got.payload == {"x": 1}


def test_post_setting_missing_field_returns_400(graph_db_env, example_schema, client):
    r = client.post("/api/graph/setting", json={
        "set_id": "autonomy.test.api",
        "schema_revision": 1,
        # missing key + payload
    })
    assert r.status_code == 400
    assert "missing fields" in r.json()["error"]


def test_post_setting_validation_failure_structured_400(graph_db_env, strict_schema, client):
    r = client.post("/api/graph/setting", json={
        "set_id": "autonomy.test.strict",
        "schema_revision": 1,
        "key": "k",
        "payload": {"x": 1},  # missing 'name'
    })
    assert r.status_code == 400
    body = r.json()
    assert body["error"] == "schema validation failed"
    assert "name" in body["detail"]


def test_post_override(graph_db_env, example_schema, client):
    base = ops.add_setting("autonomy.test.api", 1, "k", {"a": 1, "b": 2}, org=ops.CALLER_ORG)
    r = client.post(f"/api/graph/setting/{base}/override", json={
        "payload": {"b": 99},
    })
    assert r.status_code == 201
    members = ops.read_set("autonomy.test.api", org=ops.CALLER_ORG).members
    assert members[0].payload == {"a": 1, "b": 99}


def test_post_override_missing_target_404(graph_db_env, example_schema, client):
    r = client.post("/api/graph/setting/00000000-0000-0000-0000-000000000000/override",
                    json={"payload": {"x": 1}})
    assert r.status_code == 404


def test_post_exclude(graph_db_env, example_schema, client):
    base = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1},
                           state="canonical", org=ops.CALLER_ORG)
    r = client.post(f"/api/graph/setting/{base}/exclude", json={})
    assert r.status_code == 201
    assert ops.read_set("autonomy.test.api", org=ops.CALLER_ORG).members == []


def test_post_promote(graph_db_env, example_schema, client):
    sid = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    r = client.post(f"/api/graph/setting/{sid}/promote", json={"to_state": "canonical"})
    assert r.status_code == 200
    assert ops.get_setting(sid, org=ops.CALLER_ORG).state == "canonical"


def test_post_promote_invalid_state_400(graph_db_env, example_schema, client):
    sid = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    r = client.post(f"/api/graph/setting/{sid}/promote", json={"to_state": "garbage"})
    assert r.status_code == 400


def test_post_promote_missing_to_state_400(graph_db_env, example_schema, client):
    sid = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    r = client.post(f"/api/graph/setting/{sid}/promote", json={})
    assert r.status_code == 400


def test_post_deprecate(graph_db_env, example_schema, client):
    sid = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    r = client.post(f"/api/graph/setting/{sid}/deprecate", json={})
    assert r.status_code == 200
    assert ops.get_setting(sid, org=ops.CALLER_ORG).deprecated is True


def test_post_undeprecate(graph_db_env, example_schema, client):
    sid = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    client.post(f"/api/graph/setting/{sid}/deprecate", json={})
    r = client.post(f"/api/graph/setting/{sid}/undeprecate", json={})
    assert r.status_code == 200
    assert ops.get_setting(sid, org=ops.CALLER_ORG).deprecated is False


def test_delete_setting(graph_db_env, example_schema, client):
    sid = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    r = client.delete(f"/api/graph/setting/{sid}")
    assert r.status_code == 200
    assert ops.get_setting(sid, org=ops.CALLER_ORG) is None


def test_delete_canonical_blocked_400(graph_db_env, example_schema, client):
    sid = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1},
                           state="canonical", org=ops.CALLER_ORG)
    r = client.delete(f"/api/graph/setting/{sid}")
    assert r.status_code == 400


@pytest.fixture
def permanent_schema():
    """A permanent append-only log, declared for this test only (auto-fiavo)."""
    @schemas.append_only_log(key="natural", strict=True, permanent=True)
    class PermanentV1(schemas.SettingSchema):
        set_id = "autonomy.test.permanent"
        schema_revision = 1
    schemas.register_schema("autonomy.test.permanent", 1, PermanentV1)
    return "autonomy.test.permanent"


@pytest.mark.parametrize("method,suffix", [
    ("delete", ""), ("post", "/deprecate"),
])
def test_removing_a_permanent_row_is_403(
    graph_db_env, permanent_schema, client, method, suffix,
):
    sid = ops.add_setting(permanent_schema, 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    url = f"/api/graph/setting/{sid}{suffix}"
    r = client.delete(url) if method == "delete" else client.post(url, json={})
    assert r.status_code == 403
    assert "permanent" in r.json()["error"]
    row = ops.get_setting(sid, org=ops.CALLER_ORG)
    assert row is not None and row.deprecated is False


# ── Resolve / chain endpoints (auto-xhimi) ─────────────────


def test_setting_resolve_unique_prefix(graph_db_env, example_schema, client):
    sid = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    r = client.get(f"/api/graph/setting-resolve/{sid[:8]}")
    assert r.status_code == 200
    assert r.json()["id"] == sid


def test_setting_resolve_full_id(graph_db_env, example_schema, client):
    sid = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    r = client.get(f"/api/graph/setting-resolve/{sid}")
    assert r.status_code == 200
    assert r.json()["id"] == sid


def test_setting_resolve_404(graph_db_env, example_schema, client):
    r = client.get("/api/graph/setting-resolve/no-such-prefix-xyz")
    assert r.status_code == 404


def test_setting_resolve_409_ambiguous(graph_db_env, example_schema, client, monkeypatch):
    import tools.graph.settings_ops as so
    forced = ["abcd5678-aaaa-aaaa-aaaa-000000000001",
              "abcd5678-bbbb-bbbb-bbbb-000000000002"]
    counter = iter(forced)
    monkeypatch.setattr(so, "uuid4", lambda: next(counter))
    ops.add_setting("autonomy.test.api", 1, "k1", {"x": 1}, org=ops.CALLER_ORG)
    ops.add_setting("autonomy.test.api", 1, "k2", {"x": 2}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/setting-resolve/abcd5678")
    assert r.status_code == 409
    candidates = r.json()["candidates"]
    assert {c["id"] for c in candidates} == set(forced)


def test_settings_chain_returns_layers(graph_db_env, example_schema, client):
    base = ops.add_setting(
        "autonomy.test.api", 1, "k", {"name": "B", "v": 1}, state="canonical",
     org=ops.CALLER_ORG)
    ov = ops.override_setting(base, {"name": "O"}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api/k/chain")
    assert r.status_code == 200
    body = r.json()
    assert body["set_id"] == "autonomy.test.api"
    assert body["key"] == "k"
    assert len(body["layers"]) == 2
    assert body["layers"][0]["id"] == base
    assert body["layers"][1]["id"] == ov
    assert body["final"] == {"name": "O", "v": 1}


def test_settings_chain_404(graph_db_env, example_schema, client):
    r = client.get("/api/graph/settings/autonomy.test.api/missing/chain")
    assert r.status_code == 404


# ── Diag throughput endpoint ───────────────────────────────


def test_diag_settings_counts_direct_and_http_traffic(
    graph_db_env, example_schema, client,
):
    settings_ops.reset_settings_api_stats()
    sid = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    assert ops.get_setting(sid, org=ops.CALLER_ORG) is not None

    r = client.get("/api/graph/settings/autonomy.test.api")
    assert r.status_code == 200

    diag = client.get("/api/diag/settings")
    assert diag.status_code == 200
    body = diag.json()

    # Server background pollers (claude credentials refresh, operator
    # activity) issue their own settings calls concurrently, so global
    # totals/last_call are not hermetic. Assert on this test's own
    # set_id breakdown and on operation kinds no background task uses.
    ops_counts = body["totals"]["operations"]
    assert ops_counts.get("add_setting", 0) >= 1
    assert ops_counts.get("get_setting", 0) >= 1
    assert ops_counts.get("read_set", 0) >= 1

    row = next(
        item for item in body["last_60s"]["top_sets"]
        if item["set_id"] == "autonomy.test.api"
    )
    assert row == {
        "set_id": "autonomy.test.api",
        "calls": 3,
        "reads": 2,
        "writes": 1,
        "upserts": 0,
    }
    totals_row = next(
        item for item in body["totals"]["top_sets"]
        if item["set_id"] == "autonomy.test.api"
    )
    assert totals_row["calls"] == 3
    assert set(body["last_60s"]["latency_ms"]) == {"p50", "p95", "p99"}
    assert body["last_60s"]["latency_ms"]["p50"] is not None
    assert body["last_60s"]["latency_ms"]["p95"] is not None
    assert body["last_60s"]["latency_ms"]["p99"] is not None
    assert body["last_10s"]["calls_per_second"] == round(
        body["last_10s"]["calls"] / 10, 3,
    )
    assert body["last_60s"]["calls_per_second"] == round(
        body["last_60s"]["calls"] / 60, 3,
    )


def test_diag_settings_counts_errors(graph_db_env, example_schema, client):
    settings_ops.reset_settings_api_stats()

    with pytest.raises(LookupError):
        ops.promote_setting(
            "00000000-0000-0000-0000-000000000000", "canonical",
         org=ops.CALLER_ORG)

    diag = client.get("/api/diag/settings")
    assert diag.status_code == 200
    body = diag.json()

    # Global totals race with background poller reads — assert on the
    # promote_setting operation (which no background task performs).
    assert body["totals"]["errors"] >= 1
    assert body["totals"]["operations"].get("promote_setting") == 1
    assert body["last_error"]["operation"] == "promote_setting"
    assert body["last_error"]["ok"] is False


def test_diag_settings_latency_percentiles(graph_db_env, client, monkeypatch):
    # The app's own startup work (plugin reconcile, background loops) keeps
    # recording Settings calls into the process-wide stats after any reset,
    # so the endpoint is served from a private recorder holding only these.
    stats = settings_ops.SettingsApiStats()
    monkeypatch.setattr(settings_ops, "settings_api_stats_snapshot", stats.snapshot)
    for duration_ms in (10, 20, 30, 40):
        stats.record(
            operation="synthetic_read",
            set_id="autonomy.test.synthetic",
            org=None,
            kind="read",
            ok=True,
            duration_ms=duration_ms,
            result_count=1,
        )

    diag = client.get("/api/diag/settings")
    assert diag.status_code == 200
    body = diag.json()

    assert body["totals"]["calls"] == 4
    assert body["totals"]["latency_ms"] == {
        "p50": 20,
        "p95": 40,
        "p99": 40,
    }


def test_diag_settings_sets_attributes_read_duration_by_org(graph_db_env, client):
    settings_ops.reset_settings_api_stats()
    stats = settings_ops._SETTINGS_API_STATS
    stats.record(
        operation="synthetic_read", set_id="autonomy.test.lagging",
        org="autonomy", kind="read", ok=True,
        duration_ms=100.125, result_count=1,
    )
    stats.record(
        operation="synthetic_failed_read", set_id="autonomy.test.lagging",
        org="autonomy", kind="read", ok=False,
        duration_ms=25.25, result_count=0,
    )
    stats.record(
        operation="synthetic_write", set_id="autonomy.test.lagging",
        org="autonomy", kind="write", ok=True,
        duration_ms=999.0, result_count=1,
    )
    stats.record(
        operation="other_org_read", set_id="autonomy.test.lagging",
        org="other-org", kind="read", ok=True,
        duration_ms=500.0, result_count=1,
    )
    stats.record(
        operation="anonymous_set_read", set_id=None,
        org="autonomy", kind="read", ok=True,
        duration_ms=300.0, result_count=1,
    )

    response = client.get("/api/diag/settings/sets")
    assert response.status_code == 200
    row = next(
        item for item in response.json()["sets"]
        if item["set_id"] == "autonomy.test.lagging"
    )
    assert row["activity"]["totals"] == {
        "calls": 3,
        "reads": 2,
        "writes": 1,
        "upserts": 0,
        "read_duration_ms": 125.375,
        "avg_read_duration_ms": 62.688,
    }
    assert row["activity"]["last_60s"]["read_duration_ms"] == 125.375
    assert row["activity"]["last_10s"]["avg_read_duration_ms"] == 62.688


def test_settings_activity_adapter_defaults_duration_metrics():
    from tools.dashboard import server

    windows = server._settings_activity_windows_for_set(
        {"totals": {}}, "missing.set",
    )
    assert windows["totals"] == {
        "calls": 0,
        "reads": 0,
        "writes": 0,
        "upserts": 0,
        "read_duration_ms": 0.0,
        "avg_read_duration_ms": 0.0,
    }


def test_settings_read_duration_rolls_up_across_time_windows(monkeypatch):
    clock = {"now": 1_000.0}
    monkeypatch.setattr(settings_ops.time, "time", lambda: clock["now"])
    stats = settings_ops.SettingsApiStats()

    for recorded_at, duration_ms in (
        (930.0, 100.0),
        (950.0, 50.0),
        (995.0, 10.0),
    ):
        clock["now"] = recorded_at
        stats.record(
            operation="synthetic_read", set_id="autonomy.test.windows",
            org="autonomy", kind="read", ok=True,
            duration_ms=duration_ms, result_count=1,
        )

    clock["now"] = 1_000.0
    snapshot = stats.set_metrics_snapshot(org="autonomy")
    assert snapshot["totals"]["autonomy.test.windows"] == {
        "calls": 3, "reads": 3, "writes": 0, "upserts": 0,
        "read_duration_ms": 160.0,
        "avg_read_duration_ms": 53.333,
    }
    assert snapshot["last_60s"]["autonomy.test.windows"] == {
        "calls": 2, "reads": 2, "writes": 0, "upserts": 0,
        "read_duration_ms": 60.0,
        "avg_read_duration_ms": 30.0,
    }
    assert snapshot["last_10s"]["autonomy.test.windows"] == {
        "calls": 1, "reads": 1, "writes": 0, "upserts": 0,
        "read_duration_ms": 10.0,
        "avg_read_duration_ms": 10.0,
    }


def test_diag_settings_sets_summary_and_detail(
    graph_db_env, example_schema, client,
):
    settings_ops.reset_settings_api_stats()
    base = ops.add_setting("autonomy.test.api", 1, "k", {"x": 1}, org=ops.CALLER_ORG)
    ops.override_setting(base, {"label": "edited"}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api")
    assert r.status_code == 200

    summary = client.get("/api/diag/settings/sets")
    assert summary.status_code == 200
    body = summary.json()
    assert body["windows"] == ["totals", "last_10s", "last_60s"]
    row = next(
        item for item in body["sets"]
        if item["set_id"] == "autonomy.test.api"
    )
    assert row["member_count"] == 1
    assert row["stored_row_count"] == 2
    assert row["stored_key_count"] == 1
    assert row["payload_bytes"] > 0
    activity = row["activity"]["totals"]
    assert {
        key: activity[key]
        for key in ("calls", "reads", "writes", "upserts")
    } == {
        "calls": 3,
        "reads": 1,
        "writes": 2,
        "upserts": 0,
    }
    assert activity["read_duration_ms"] > 0
    assert activity["avg_read_duration_ms"] == activity["read_duration_ms"]

    detail = client.get("/api/diag/settings/sets/autonomy.test.api")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["set"]["set_id"] == "autonomy.test.api"
    assert detail_body["set"]["member_count"] == 1
    assert len(detail_body["keys"]) == 1
    key_row = detail_body["keys"][0]
    assert key_row["key"] == "k"
    assert key_row["member_present"] is True
    assert key_row["stored_row_count"] == 2
    assert key_row["payload_bytes"] > 0
    assert key_row["latest_state"] == "raw"


# ── Contested slots (auto-y2ubq) ───────────────────────────


def test_contested_route_empty_set(graph_db_env, example_schema, client):
    r = client.get("/api/graph/settings/autonomy.test.api/contested")
    assert r.status_code == 200
    assert r.json() == {"set_id": "autonomy.test.api", "contested": []}


def test_contested_route_reports_slots(graph_db_env, example_schema, client):
    """Two members' signed slots at one address surface with exactly one
    marked as the resolving one. Route order matters: /contested must not
    be captured by the {set_id}/{key} member route."""
    import sqlite3 as _sqlite3
    import uuid as _uuid

    conn = _sqlite3.connect(graph_db_env)
    try:
        with conn:
            for persona, signed_at in (("aa" * 32, 2_000), ("bb" * 32, 1_000)):
                conn.execute(
                    "INSERT INTO settings (id, set_id, schema_revision, key,"
                    " payload, publication_state, signed_at, signing_key,"
                    " signature, terminal_persona)"
                    " VALUES (?, 'autonomy.test.api', 1, 'k', '{}',"
                    " 'published', ?, ?, ?, ?)",
                    (str(_uuid.uuid4()), signed_at, persona, "ab" * 64, persona),
                )
    finally:
        conn.close()

    r = client.get("/api/graph/settings/autonomy.test.api/contested")
    assert r.status_code == 200
    contested = r.json()["contested"]
    # Resolution reads no ledger (b52c1a19): both signed slots are eligible,
    # so the key is contested and the later signature is the one resolving.
    assert [c["key"] for c in contested] == ["k"]
    slots = contested[0]["slots"]
    assert [s["terminal_persona"] for s in slots] == ["aa" * 32, "bb" * 32]
    assert [s["resolves"] for s in slots] == [True, False]
    assert all("payload" not in s for s in slots)


# ── exact-key endpoint parity (indexed key_equals narrowing) — auto-x0xsu ──
#
# GET /api/graph/settings/<set_id>/<key> now routes through the resolver's
# indexed key_equals seam instead of materializing the whole set. The
# response must stay byte-identical to the prior full-read-then-filter
# ResolvedSetting.to_dict() for every resolution shape. Spec:
# graph://7d588dfa-429 §4.


def _endpoint_reference(set_id, key, *, target=None, minrev=None):
    """The prior behavior: full read (server org scope 'autonomy'), filter to
    the key, serialize the member — the exact shape the endpoint returned."""
    members = ops.read_set(
        set_id, org="autonomy", target_revision=target, min_revision=minrev)
    for m in members.members:
        if m.key == key:
            return json.loads(json.dumps(m.to_dict()))
    return None


def test_get_setting_by_key_matches_full_read_base(
    graph_db_env, example_schema, client,
):
    ops.add_setting("autonomy.test.api", 1, "alpha", {"x": 1}, org=ops.CALLER_ORG)
    ops.add_setting("autonomy.test.api", 1, "beta", {"x": 2}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api/alpha")
    assert r.status_code == 200
    assert r.json() == _endpoint_reference("autonomy.test.api", "alpha")


def test_get_setting_by_key_matches_full_read_override(
    graph_db_env, example_schema, client,
):
    base = ops.add_setting(
        "autonomy.test.api", 1, "alpha",
        {"name": "A", "color": "blue"}, org=ops.CALLER_ORG)
    ops.override_setting(base, {"color": "red"}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api/alpha")
    assert r.status_code == 200
    body = r.json()
    assert body["payload"] == {"name": "A", "color": "red"}
    assert body == _endpoint_reference("autonomy.test.api", "alpha")


def test_get_setting_by_key_exclusion_is_404(
    graph_db_env, example_schema, client,
):
    canonical = ops.add_setting(
        "autonomy.test.api", 1, "alpha", {"x": 1},
        state="canonical", org=ops.CALLER_ORG)
    ops.exclude_setting(canonical, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api/alpha")
    assert r.status_code == 404
    assert _endpoint_reference("autonomy.test.api", "alpha") is None


def test_get_setting_by_key_target_revision(graph_db_env, client):
    class V1(schemas.SettingSchema):
        set_id = "autonomy.test.api"
        schema_revision = 1

    class V2(schemas.SettingSchema):
        set_id = "autonomy.test.api"
        schema_revision = 2

    schemas.register_schema("autonomy.test.api", 1, V1)
    schemas.register_schema(
        "autonomy.test.api", 2, V2,
        upconvert_from_prev=lambda p: {**p, "v2": True})
    ops.add_setting("autonomy.test.api", 1, "alpha", {"x": 1}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api/alpha?target_revision=2")
    assert r.status_code == 200
    body = r.json()
    assert body["payload"] == {"x": 1, "v2": True}
    assert body["target_revision"] == 2
    assert body == _endpoint_reference("autonomy.test.api", "alpha", target=2)


def test_get_setting_by_key_min_revision_drops_to_404(graph_db_env, client):
    class V1(schemas.SettingSchema):
        set_id = "autonomy.test.api"
        schema_revision = 1

    class V2(schemas.SettingSchema):
        set_id = "autonomy.test.api"
        schema_revision = 2

    schemas.register_schema("autonomy.test.api", 1, V1)
    schemas.register_schema("autonomy.test.api", 2, V2)
    ops.add_setting("autonomy.test.api", 1, "alpha", {"x": 1}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api/alpha?min_revision=2")
    assert r.status_code == 404
    assert _endpoint_reference("autonomy.test.api", "alpha", minrev=2) is None


def test_get_setting_by_key_declared_defaults(graph_db_env, client):
    from tools.graph.schemas.registry import field

    class DefV1(schemas.SettingSchema):
        set_id = "autonomy.test.api"
        schema_revision = 1
        color: str = field(default="blue")

    schemas.register_schema("autonomy.test.api", 1, DefV1)
    ops.add_setting("autonomy.test.api", 1, "alpha", {}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api/alpha")
    assert r.status_code == 200
    body = r.json()
    assert body["payload"] == {"color": "blue"}
    assert body == _endpoint_reference("autonomy.test.api", "alpha")


def test_get_setting_by_key_invalid_revision_returns_400(
    graph_db_env, example_schema, client,
):
    r = client.get("/api/graph/settings/autonomy.test.api/alpha?target_revision=abc")
    assert r.status_code == 400
    assert "target_revision" in r.json()["error"]


def test_get_setting_by_key_forwards_key_equals_to_resolver(
    graph_db_env, example_schema, client, monkeypatch,
):
    """The endpoint must ask the resolver to narrow by key (indexed seek),
    not materialize the whole set and filter in Python."""
    from tools.dashboard import server

    key_equals_seen = []
    real = server.graph_ops.read_set

    def spy(set_id, **kwargs):
        if "key_equals" in kwargs:
            key_equals_seen.append(kwargs["key_equals"])
        return real(set_id, **kwargs)

    monkeypatch.setattr(server.graph_ops, "read_set", spy)
    ops.add_setting("autonomy.test.api", 1, "alpha", {"x": 1}, org=ops.CALLER_ORG)
    r = client.get("/api/graph/settings/autonomy.test.api/alpha")
    assert r.status_code == 200
    assert key_equals_seen == ["alpha"]
