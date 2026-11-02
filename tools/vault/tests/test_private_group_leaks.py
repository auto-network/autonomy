"""What a dashboard outside a group is told of it (bead B7, auto-zatod).

Design of record graph://912cc9da-fb3 §2d items 3 and 5, §2f; coordinator
rulings 2026-11-02 (Q1: a manager who is not a member is outside; Q2: org
reads ignore every row whose locator domain is not the organization's).
Each test drives the dashboard's real routes as each member's own
dashboard (``LifecycleOrg.act_as``).
"""

from __future__ import annotations

import json
import urllib.request

import pytest

from tools.graph import settings_ops
from tools.network.storagekit import groups as _groups
from tools.vault.tests.org_vault_harness import _HLC0, ORG, LifecycleOrg


@pytest.fixture
def org(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    # Importing the dashboard server opens its log channels: not the checkout's data/.
    monkeypatch.setenv("DASHBOARD_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    world = LifecycleOrg(tmp_path, monkeypatch)
    try:
        yield world
    finally:
        world.close()
        GraphDB.close_all_pooled()


def _secured_layer(org) -> dict:
    """GET /api/vault/secured-layer as the acting dashboard's browser."""
    with urllib.request.urlopen(f"{org.base}/api/vault/secured-layer?org={ORG}") as response:
        return json.loads(response.read())


def _audience_ids(org, persona) -> set:
    org.act_as(persona)
    return {a["audience_id"] for a in _secured_layer(org)["audiences"]}


def test_a_private_groups_manager_who_is_no_member_is_offered_no_such_audience(org):
    """§2d item 3, Q1: A charters private {B} as its only admin. A's view
    opens the group (its roster key is sealed to managers and members), but
    A's browser is offered only the audiences A is in; B's is offered it."""
    a, b = org.admit(), org.admit()
    org.act_as(a)
    charter = _groups.create_charter(a, "managed", [a.public_hex], [b.public_hex], _HLC0)
    org._emit_private(a, charter)
    org.act_as(a)
    assert charter.group_id in org.view.seams()[0].groups, "the manager's view opens it"
    genesis = org.fold().genesis_id
    assert _audience_ids(org, a) == {genesis}
    assert _audience_ids(org, b) == {genesis, charter.group_id}


def test_a_public_group_is_offered_only_to_its_members(org):
    """§2d item 3: the organization audience and the viewer's own groups;
    a non-member's browser is not handed a group's roster and recipients."""
    a, b, c = org.admit(), org.admit(), org.admit()
    group = org.charter(a, "pair", [a, b])
    genesis = org.fold().genesis_id
    assert _audience_ids(org, c) == {genesis}
    assert _audience_ids(org, b) == {genesis, group}
    org.act_as(c)
    assert group not in json.dumps(_secured_layer(org))


# -- §2d item 5: an organization read is the organization's audience only ----------


def test_an_organization_read_ignores_a_row_sealed_to_another_audience(org):
    """Q2 (a): a row of the organization's vaulted set whose locator names a
    group's domain (the residue of a retired public group) is no row of the
    organization: a listing, a named read and a launch skip it, and the
    drop is accounted. The organization's own row is read as before."""
    from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID
    from tools.vault.key_holder import register_key_holder

    from agents import session_launcher

    a, b = org.admit(), org.admit()
    public = org.charter(a, "legacy-public", [a, b])
    org.act_as(a)
    org.write_audited("legacy-token", "legacy-value", group=public)
    org.write_audited("org-token", "org-value")
    listed = settings_ops.read_set(ORG_VAULT_AUDITED_SET_ID, org=ORG, peers=[])
    assert [m.key for m in listed.members] == ["org-token"]
    assert "outside_organization" not in listed.dropped.to_dict()   # no drop counter of its own
    named = settings_ops.read_set(ORG_VAULT_AUDITED_SET_ID, org=ORG, peers=[],
                                  key_equals="legacy-token")
    assert named.members == []
    register_key_holder(org.cache)
    assert session_launcher._resolve_credential(f"{ORG}:legacy-token") is None
    assert session_launcher._resolve_credential(f"{ORG}:org-token") == "org-value"


def test_an_organization_row_that_is_no_locator_fails_the_read(org):
    """Q2 (a), the plain domain comparison: a row of the organization's
    vaulted set that is not a locator names no domain, so the read refuses
    it rather than retaining it as the organization's; a launch resolving
    that name gets nothing."""
    import sqlite3

    from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID
    from tools.network.ledger.store import org_ledger_db_path
    from tools.vault.key_holder import register_key_holder
    from tools.vault.storage_object import VaultError

    from agents import session_launcher

    a = org.admit()
    org.act_as(a)
    org.write_audited("org-token", "org-value")
    conn = sqlite3.connect(org_ledger_db_path(ORG))
    try:
        conn.execute("UPDATE settings SET payload=? WHERE set_id=? AND key=?",
                     (json.dumps("not-a-locator"), ORG_VAULT_AUDITED_SET_ID, "org-token"))
        conn.commit()
    finally:
        conn.close()
    with pytest.raises(VaultError):
        settings_ops.held_in_organization("not-a-locator")
    with pytest.raises(VaultError):
        settings_ops.read_set(ORG_VAULT_AUDITED_SET_ID, org=ORG, peers=[])
    register_key_holder(org.cache)
    assert session_launcher._resolve_credential(f"{ORG}:org-token") is None


def _with_domain(locator: str, domain_id: str) -> str:
    """*locator* re-encoded naming *domain_id*."""
    import base64

    from tools.vault.storage_object import LOCATOR_PREFIX, parse_locator

    data = {**parse_locator(locator), "domain_id": domain_id}
    encoded = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
    forged = LOCATOR_PREFIX + encoded
    assert parse_locator(forged)["domain_id"] == domain_id
    return forged


def test_an_organization_row_naming_a_private_groups_domain_is_refused(org):
    """Regression for §2d item 5 at the write API and at ingest: both judge
    an organization secret against the replicated (public) fold, in which a
    private group's domain is no audience, so a row whose locator names it
    is refused before it can reach any store."""
    from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID
    from tools.network.settingskit.authority import (
        REFUSED_NOT_AUDIENCE, organization_write_refused,
    )

    a, b = org.admit(), org.admit()
    org.act_as(a)
    charter = org.charter_private(a, "pair", [a, b])
    org.write_audited("org-token", "org-value")
    forged = _with_domain(org.locator(ORG_VAULT_AUDITED_SET_ID, "org-token"),
                          _groups.group_content_domain_id(org.gen, charter.group_id))
    fold = org.fold()
    reason = organization_write_refused(
        fold, set_id=ORG_VAULT_AUDITED_SET_ID, schema_revision=1, key="pair.token",
        signer_persona=a.public_hex, incoming=forged, held=None, fold_at=lambda heads: fold)
    assert reason == REFUSED_NOT_AUDIENCE


# -- §2f: GET /api/orgs/{slug}/audiences -----------------------------------------------


def _audiences(org) -> list:
    """GET /api/orgs/{slug}/audiences as the acting dashboard's browser,
    whose key cache is the acting member's."""
    from tools.dashboard import unlock_routes

    org._monkeypatch.setitem(unlock_routes._VAULT_CACHE, "cache", org.cache)
    with urllib.request.urlopen(f"{org.base}/api/orgs/{ORG}/audiences") as response:
        body = json.loads(response.read())
    assert body["org"] == ORG
    return body["audiences"]


def _crew(org):
    """O founds; A, B, C, D join. The organization holds ``org-token`` (used
    by the organization workspace ``org-ws``) and defines ``org-wanted``. A
    charters private "quokka-crew" {A, B} admin A, holding ``crew-token``
    (used by its workspace ``crew-ws``, which also uses ``org-token``) and
    defining ``crew-token`` and ``crew-wanted``. D charters private
    "managed" {B} as its admin only; it holds ``managed-token``."""
    from tools.graph.schemas.vault_definition import SET_ID as DEFINITION_SET_ID
    from tools.graph.schemas.workspace import WORKSPACE_SET_ID

    from agents import workspace_settings

    o = org.founder
    a, b, c, d = org.admit(), org.admit(), org.admit(), org.admit()
    org.act_as(a)
    org.write_audited("org-token", "org-value")
    settings_ops.write_by_key(DEFINITION_SET_ID, 1, "org-wanted", {
        "title": "Wanted", "description": "d", "kind": "password", "scope": "organization",
        "tier": "audited"}, org=ORG)
    settings_ops.write_by_key(WORKSPACE_SET_ID, 2, "org-ws", {
        "name": "Org workspace", "image": "autonomy-session-platform",
        "env": {"T": f"credential:{ORG}:org-token"}}, org=ORG)
    charter = org.charter_private(a, "quokka-crew", [a, b])
    gid = charter.group_id
    org.write_audited("crew-token", "crew-value", group=gid)
    for name in ("crew-token", "crew-wanted"):
        settings_ops.write_by_key(DEFINITION_SET_ID, 1, name, {
            "title": name.title(), "description": "d", "kind": "password",
            "scope": "organization", "tier": "audited"}, org=ORG, vault_group_id=gid)
    settings_ops.write_by_key(WORKSPACE_SET_ID, 2, "crew-ws", {
        "name": "Crew workspace", "image": "autonomy-session-platform",
        "env": {"T": f"credential:{ORG}:crew-token", "O": f"credential:{ORG}:org-token"}},
        org=ORG, vault_group_id=gid)
    org.act_as(d)
    managed = _groups.create_charter(d, "managed", [d.public_hex], [b.public_hex], _HLC0)
    org._emit_private(d, managed)
    org.act_as(b)
    org.write_audited("managed-token", "m-value", group=managed.group_id)
    workspace_settings.invalidate_caches()
    return o, a, b, c, d, gid, managed.group_id


def test_the_audiences_a_member_is_in_with_their_workspaces_and_secrets(org):
    """§2f for a member of the organization and of quokka-crew."""
    _o, a, _b, _c, _d, gid, _managed = _crew(org)
    org.act_as(a)
    organization, crew = _audiences(org)
    genesis = org.fold().genesis_id
    assert organization["audience"] == {"kind": "organization", "id": genesis,
                                        "name": ORG, "description": ""}
    assert organization["workspaces"] == [{"id": "org-ws", "title": "Org workspace"}]
    assert organization["secrets"] == [{"name": "org-token", "tier": "audited", "access": "all",
                                        "defined": False, "used_by": ["crew-ws", "org-ws"]}]
    assert organization["definitions_unfilled"] == [
        {"name": "org-wanted", "title": "Wanted", "tier": "audited"}]
    assert crew["audience"] == {"kind": "group", "id": gid, "name": "quokka-crew",
                                "description": ""}
    assert crew["workspaces"] == [{"id": "crew-ws", "title": "Crew workspace"}]
    assert crew["secrets"] == [{"name": "crew-token", "tier": "audited", "access": "all",
                                "defined": True, "used_by": ["crew-ws"]}]
    assert crew["definitions_unfilled"] == [
        {"name": "crew-wanted", "title": "Crew-Wanted", "tier": "audited"}]
    assert crew["key"] is None and organization["key"] is None   # no secured layer yet


def test_the_audiences_name_no_person(org):
    """§2f, §7.2 7a: no persona, member or recipient is in the reply."""
    o, a, b, c, d, _gid, _managed = _crew(org)
    org.act_as(b)
    text = json.dumps(_audiences(org))
    for persona in (o, a, b, c, d):
        assert persona.public_hex not in text


def test_a_group_is_no_audience_of_its_manager_or_of_a_non_member(org):
    """Q1 and §2d: D manages "managed" without being in it, C is in neither
    group: each is offered the organization only. B, a member of both,
    is offered both."""
    _o, _a, b, c, d, gid, managed = _crew(org)
    for persona in (c, d):
        org.act_as(persona)
        assert [s["audience"]["kind"] for s in _audiences(org)] == ["organization"]
        assert gid not in json.dumps(_audiences(org)) and managed not in json.dumps(_audiences(org))
    org.act_as(b)
    assert [s["audience"]["name"] for s in _audiences(org)] == [ORG, "managed", "quokka-crew"]


def test_an_audience_without_an_openable_generation_is_not_listed(org):
    """§2f, R6: a member whose dashboard holds no key of the group's content
    generation (its key cache is empty) is offered no section to fill."""
    from tools.vault.key_holder import VaultKeyCache

    _o, a, *_rest = _crew(org)
    org.act_as(a)
    org.cache = VaultKeyCache()
    assert _audiences(org) == []


def test_the_audiences_key_is_the_secured_layers_current_generation(org):
    """§2f key: the generation, when it was cycled, and whether a cycle is pending."""
    import shutil

    if shutil.which("node") is None:
        pytest.skip("node is not installed")
    _o, a, _b, _c, _d, gid, _managed = _crew(org)
    org.act_as(a)
    org.ensure_generation(gid)
    crew = next(s for s in _audiences(org) if s["audience"]["id"] == gid)
    assert crew["key"]["generation"] == 1 and crew["key"]["cycle_pending"] is False
    assert crew["key"]["cycled_at"]


# -- Q3: an organization session is told nothing of a private group ------------------


def _client(org, kind, *, subject="auto-1102-000000"):
    """The dashboard's routes behind a stand-in for ApiIdentityMiddleware
    that stamps one principal: *kind* (an ``ApiPrincipalKind``) of ORG."""
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, server, vault_routes
    from tools.dashboard.plugins.primers.entrypoints import api as primers

    principal = api_auth.ApiPrincipal(
        kind, subject=subject, org=ORG if kind is api_auth.ApiPrincipalKind.ORG_SESSION else None)

    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {}).update(
                    api_principal=principal, api_organization=ORG)
            await self.app(scope, receive, send)

    app = Starlette(routes=[Route("/api/projects", server.api_projects), *primers.routes,
                            *vault_routes.ROUTES])
    return TestClient(Stamp(app))


def _session_and_member(org):
    from tools.dashboard.api_auth import ApiPrincipalKind

    return (_client(org, ApiPrincipalKind.ORG_SESSION),
            _client(org, ApiPrincipalKind.OPERATOR_COOKIE))


def test_a_session_lists_no_private_groups_workspace(org):
    """E3: /api/projects and /api/primers/workspaces on B's dashboard list
    the group workspace to B (the operator) and not to an org session."""
    _o, _a, b, *_rest = _crew(org)
    org.act_as(b)
    session, member = _session_and_member(org)
    for path, field in (("/api/projects", "projects"), ("/api/primers/workspaces", "workspaces")):
        assert "crew-ws" in {w["id"] for w in member.get(path).json()[field]}
        listed = {w["id"] for w in session.get(path).json()[field]}
        assert "crew-ws" not in listed and "org-ws" in listed


def test_a_session_renders_only_its_own_group_workspaces_primer(org, monkeypatch):
    """E3: a group workspace's primer is unknown to an org session, exactly
    as an id nobody holds, unless the session was launched from it."""
    from tools.dashboard.dao import dashboard_db

    _o, _a, b, *_rest = _crew(org)
    org.act_as(b)
    session, _member = _session_and_member(org)
    launched = {"auto-1102-000000": "org-ws"}
    monkeypatch.setattr(dashboard_db, "get_session",
                        lambda name: {"project": launched[name]} if name in launched else None)
    hidden = session.get("/api/primers/workspace/crew-ws")
    absent = session.get("/api/primers/workspace/nobodys-ws")
    assert hidden.status_code == absent.status_code == 404
    assert hidden.json()["error"].replace("crew-ws", "X") == absent.json()["error"].replace(
        "nobodys-ws", "X")
    launched["auto-1102-000000"] = "crew-ws"
    assert session.get("/api/primers/workspace/crew-ws").status_code != 404


def test_a_sessions_to_names_a_private_group_as_it_names_no_group(org, monkeypatch):
    """E4: an org session naming a private group in ``to`` is refused with
    the same text as a name no group carries, unless its launching
    workspace lives in that group (its own primer already names it)."""
    from tools.dashboard.dao import dashboard_db

    _o, _a, b, *_rest = _crew(org)
    org.act_as(b)
    session, _member = _session_and_member(org)
    launched = {"auto-1102-000000": "org-ws"}
    monkeypatch.setattr(dashboard_db, "get_session",
                        lambda name: {"project": launched[name]} if name in launched else None)

    def seal(client, to):
        return client.post("/api/vault/org-seal", json={
            "name": "probe", "value": "v", "tier": "audited", "to": to})

    private, absent = seal(session, "quokka-crew"), seal(session, "no-such-crew")
    assert private.status_code == absent.status_code == 400
    assert private.json()["error"].replace("quokka-crew", "X") == absent.json()["error"].replace(
        "no-such-crew", "X")
    assert "managed" in seal(session, "managed").json()["error"]   # B's other group: no
    launched["auto-1102-000000"] = "crew-ws"
    from agents import workspace_settings

    workspace_settings.invalidate_caches()
    own = seal(session, "quokka-crew")
    assert own.status_code == 201, own.text
    assert "no secret group" in seal(session, "managed").json()["error"]


def test_a_sessions_deposit_and_open_see_no_private_definition_or_row(org, monkeypatch):
    """E4: the deposit planner reads a session's definitions from the
    organization's registry only, and vault_open finds a private group's
    secured row only for a session launched from that group's workspace."""
    from tools.dashboard import vault_open_approvals
    from tools.graph.schemas.vault_definition import read_definition

    _o, _a, b, _c, _d, gid, _managed = _crew(org)
    org.act_as(b)
    assert read_definition(ORG, "crew-wanted")["audience"] == gid
    assert read_definition(ORG, "crew-wanted", private=False) is None
    calls = []
    monkeypatch.setattr(vault_open_approvals, "_private_secured",
                        lambda *a: calls.append(a) or "row")
    from agents import workspace_settings

    workspace_settings.invalidate_caches()
    assert vault_open_approvals._session_private_secured(ORG, "s", "k", "org-ws") is None
    assert calls == []
    assert vault_open_approvals._session_private_secured(ORG, "s", "k", "crew-ws") == "row"
    assert calls == [(ORG, "s", "k", gid)]


def test_a_compatibility_caller_is_told_nothing_of_a_private_group_while_the_gate_is_open(
        org, monkeypatch):
    """Q3: only global authority sees a private group. Compatibility traffic
    is not the member, open human gate or not."""
    from tools.dashboard import unlock_routes
    from tools.dashboard.api_auth import ApiPrincipalKind

    _o, _a, b, *_rest = _crew(org)
    org.act_as(b)
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: False)
    compat = _client(org, ApiPrincipalKind.COMPATIBILITY)
    for path, field in (("/api/projects", "projects"), ("/api/primers/workspaces", "workspaces")):
        listed = {w["id"] for w in compat.get(path).json()[field]}
        assert "crew-ws" not in listed and "org-ws" in listed
