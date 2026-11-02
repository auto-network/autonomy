"""Audience workspaces: R2 at save, launch scoping, runner refusal (L2).

Bead B5 (auto-nowqu), design of record graph://912cc9da-fb3 §2e, §2b, D5.
Operator: "We need accessibility of the workspace and the secret to be
unified. A secret group sharing secrets used by their secret workspace";
R2 ("Exactly that"): a workspace may only use secrets whose audience
includes everyone who can launch it. A group workspace is a row inside its
private group (B4's write API); its audience is where it lives. Each test
drives the real write API, the real workspace composition, the real launch
resolver and the real runner launch route, as each member's own dashboard.
"""

from __future__ import annotations

import asyncio

import pytest

from agents import session_launcher, workspace_settings
from tools.graph import settings_ops
from agents.workspace_settings import MOUNT_SET_ID
from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID
from tools.graph.schemas.vault_definition import SET_ID as DEFINITION_SET_ID
from tools.graph.schemas.workspace import WORKSPACE_SET_ID
from tools.graph.settings_ops import WorkspaceAudienceRefused
from tools.vault.tests.org_vault_harness import ORG, LifecycleOrg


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
    workspace_settings.invalidate_caches()
    try:
        yield world
    finally:
        workspace_settings.invalidate_caches()
        world.close()
        GraphDB.close_all_pooled()


def _pair(org):
    """O founds; A charters private {A, B}; C is in the organization only.
    A's group holds the audited secret ``zebra-token``."""
    a, b, c = org.admit(), org.admit(), org.admit()
    org.act_as(a)
    charter = org.charter_private(a, "quokka-crew", [a, b])
    org.write_audited("zebra-token", "zebra-value", group=charter.group_id)
    return a, b, c, charter.group_id


def _workspace(env=None, vault_links=None):
    payload = {"name": "w", "image": "autonomy-session-platform"}
    if env:
        payload["env"] = env
    if vault_links:
        payload["vault_links"] = vault_links
    return payload


def _save(key, payload, group=None):
    return settings_ops.write_by_key(WORKSPACE_SET_ID, 2, key, payload, org=ORG,
                                     vault_group_id=group)


def _workspaces():
    workspace_settings.invalidate_caches()
    return workspace_settings._workspaces_in_org(ORG)


_GROUP_ENV = {"TOKEN": f"credential:{ORG}:zebra-token"}


# -- R2 at save ---------------------------------------------------------------------


def test_an_organization_workspace_using_a_group_secret_is_refused_at_save(org):
    """§2e, acceptance 1: every save path of an organization workspace refuses
    a group's secret by env value or vault link; the same row saves inside
    that group."""
    _a, _b, _c, gid = _pair(org)
    with pytest.raises(WorkspaceAudienceRefused, match="zebra-token"):
        _save("org-ws", _workspace(env=_GROUP_ENV))
    with pytest.raises(WorkspaceAudienceRefused, match="zebra-token"):
        _save("org-ws", _workspace(vault_links=[{"vault": "zebra-token", "path": "/tmp/z"}]))
    with pytest.raises(WorkspaceAudienceRefused):
        settings_ops.add_setting(WORKSPACE_SET_ID, 2, "org-ws", _workspace(env=_GROUP_ENV),
                                 org=ORG)
    assert "org-ws" not in _workspaces()

    # An override that adds the group's secret is judged on the merged row.
    setting_id = _save("org-ws", _workspace())
    with pytest.raises(WorkspaceAudienceRefused):
        settings_ops.override_setting(setting_id, {"env": _GROUP_ENV}, org=ORG)
    assert _workspaces()["org-ws"].env == {}

    _save("group-ws", _workspace(env=_GROUP_ENV), group=gid)
    assert _workspaces()["group-ws"].audience == gid


def test_a_group_workspace_uses_its_group_the_organization_and_each_members_own(org):
    """R2: a group workspace may name its own group's secret, an organization
    secret, a member-scope definition and an undefined name (each member's own
    vault, ruling R-2); another group's secret is refused."""
    a, b, _c, gid = _pair(org)
    org.write_audited("org-token", "org-value")
    settings_ops.write_by_key(DEFINITION_SET_ID, 1, "own-token", {
        "title": "Own", "description": "d", "kind": "password", "scope": "member",
        "tier": "audited", "access": "session"}, org=ORG)
    other = org.charter_private(a, "wombat-crew", [a])
    org.write_audited("wombat-token", "wombat-value", group=other.group_id)

    _save("group-ws", _workspace(env={
        "A": f"credential:{ORG}:zebra-token", "B": f"credential:{ORG}:org-token",
        "C": f"credential:{ORG}:own-token", "D": f"credential:{ORG}:never-defined",
        "E": "credential:another-org:anything", "F": "plain literal"}), group=gid)
    with pytest.raises(WorkspaceAudienceRefused, match="wombat-token"):
        _save("group-ws-2", _workspace(env={"W": f"credential:{ORG}:wombat-token"}), group=gid)
    # The organization workspace takes the same organization and member names.
    _save("org-ws", _workspace(env={"B": f"credential:{ORG}:org-token",
                                    "C": f"credential:{ORG}:own-token"}))


def test_a_row_sealed_to_another_audience_in_the_organization_store_is_refused(org):
    """A secret of the organization store sealed to a (public) group's domain
    is not an organization secret: no workspace of the private group or the
    organization may name it."""
    a, b, _c, gid = _pair(org)
    public = org.charter(a, "legacy-public", [a, b])
    org.act_as(a)
    org.write_audited("legacy-token", "legacy-value", group=public)
    for group in (None, gid):
        with pytest.raises(WorkspaceAudienceRefused, match="legacy-token"):
            _save("ws", _workspace(env={"L": f"credential:{ORG}:legacy-token"}), group=group)


def test_a_definitions_payload_audience_does_not_decide_a_secrets_audience(org):
    """Placement decides a secret's audience: an organization-homed definition
    whose payload names a group, with no row stored, is not that group's
    secret, so an organization workspace may name it (each member's own until
    a row is stored)."""
    _a, _b, _c, gid = _pair(org)
    settings_ops.write_by_key(DEFINITION_SET_ID, 1, "crew-def", {
        "title": "Crew", "description": "d", "kind": "password", "scope": "organization",
        "tier": "audited", "audience": gid, "access": "session"}, org=ORG)
    _save("org-ws", _workspace(env={"T": f"credential:{ORG}:crew-def"}))
    assert _workspaces()["org-ws"].env == {"T": f"credential:{ORG}:crew-def"}


# -- members only --------------------------------------------------------------------


def test_a_group_workspace_and_its_mount_compose_for_its_members_only(org):
    """§2b: the workspace and its own mount row live inside the group; each
    member's dashboard composes them, with the group as the audience; a
    non-member's composes nothing of them; the organization store holds no
    row of them."""
    a, b, c, gid = _pair(org)
    _save("crew-ws", _workspace(env=_GROUP_ENV), group=gid)
    settings_ops.write_by_key(MOUNT_SET_ID, 3, "crew-ws:data", {
        "container_path": "/data", "kind": "dir"}, org=ORG, vault_group_id=gid)

    for member in (a, b):
        org.act_as(member)
        workspace = _workspaces()["crew-ws"]
        assert workspace.audience == gid
        assert set(workspace.mounts) == {"crew-ws:data"}
    org.act_as(c)
    assert "crew-ws" not in _workspaces()
    assert not settings_ops.read_set(WORKSPACE_SET_ID, org=ORG, peers=[]).members
    assert not settings_ops.read_set(MOUNT_SET_ID, org=ORG, peers=[]).members


def test_opening_the_private_view_refreshes_the_cached_workspaces(org, monkeypatch):
    """A member's group workspaces appear once the view is built at sign-in,
    not after the next unrelated settings change."""
    from tools.dashboard import unlock_routes

    a, _b, _c, gid = _pair(org)
    _save("crew-ws", _workspace(), group=gid)
    view = org.view
    monkeypatch.setattr(settings_ops, "_private_writer", None)
    workspace_settings.invalidate_caches()
    assert "crew-ws" not in workspace_settings.load_workspaces()
    org.act_as(a)                         # the writer and view are back ...
    monkeypatch.setitem(unlock_routes._VAULT_CACHE, "private_views", {ORG: view})
    monkeypatch.setitem(unlock_routes._VAULT_CACHE, "cache", org.cache)
    assert "crew-ws" not in workspace_settings.load_workspaces()   # ... but cached
    p = org.principals[a.public_hex]
    unlock_routes._open_private_view(ORG, {p["credential"]["kem_key_id"]: p["kem_private"]})
    assert "crew-ws" in workspace_settings.load_workspaces()


# -- launch scoping ---------------------------------------------------------------------


@pytest.fixture
def warm(monkeypatch):
    """The launcher's cold-vault guard sees a registered key holder."""
    monkeypatch.setattr(settings_ops, "_vault_key_holder", object(), raising=False)


def test_a_group_workspace_launch_opens_its_group_audited_secret(org, warm):
    """§2e launch: the group's audited secret opens unattended for its
    workspace, as a vault link too, and again at a re-delivery; without the
    group it is no organization secret and resolves nothing."""
    _a, _b, _c, gid = _pair(org)
    key = f"{ORG}:zebra-token"
    assert session_launcher._resolve_credential(key, group_id=gid) == "zebra-value"
    assert session_launcher._resolve_credential(key) is None

    link = workspace_settings.VaultLink(key=key, vault="zebra-token", path="/run/z")
    payloads, _dests, accounts = session_launcher._vault_link_payloads((link,), None, gid)
    assert payloads == {"vault.zebra-token": b"zebra-value"}
    account = accounts["vault.zebra-token"]
    assert session_launcher._open_signin("vault.zebra-token", account) == b"zebra-value"


def test_a_group_secret_for_the_dashboard_only_is_never_delivered(org, warm):
    _a, _b, _c, gid = _pair(org)
    settings_ops.write_by_key(ORG_VAULT_AUDITED_SET_ID, 1, "dash-only", {"value": "d"},
                              org=ORG, vault_group_id=gid, vault_access="dashboard")
    assert session_launcher._resolve_credential(f"{ORG}:dash-only", group_id=gid) is None


def test_an_organization_row_sealed_to_a_group_is_not_read_for_a_launch(org, monkeypatch):
    """§2e: the organization search reads only rows whose locator domain is
    the organization's; a row of the store sealed to a group is skipped
    before it is opened, though this member (in that group) could open it.
    A's dashboard holds a real key holder, so the organization's own row
    opens."""
    from tools.vault.key_holder import register_key_holder

    a, b, _c, _gid = _pair(org)
    public = org.charter(a, "legacy-public", [a, b])
    org.act_as(a)
    org.write_audited("legacy-token", "legacy-value", group=public)
    org.write_audited("org-token", "org-value")
    monkeypatch.setattr(settings_ops, "_vault_key_holder", settings_ops._vault_key_holder)
    register_key_holder(org.cache)
    assert session_launcher._resolve_credential(f"{ORG}:legacy-token") is None
    assert session_launcher._resolve_credential(f"{ORG}:org-token") == "org-value"


# -- the runner refusal -------------------------------------------------------------------


def _runner_launch(monkeypatch, workspace, runner):
    from tools.dashboard import remote_api, server

    carried, sent = [], []
    monkeypatch.setattr(workspace_settings, "_workspaces_in_org",
                        lambda slug: {workspace.id: workspace})
    monkeypatch.setattr(server, "_member_launch_credentials",
                        lambda *a, **k: carried.append(a) or {"credentials": {}})

    async def call_json(*a, **k):
        sent.append(a)
        return 202, {"tmux_name": "auto-1102-000000"}, {}

    monkeypatch.setattr(remote_api, "call_json", call_json)
    response = asyncio.run(server._launch_on_org_runner(
        {"project": workspace.id, "type": "container"}, runner))
    return response, carried, sent


def test_a_group_workspace_is_not_carried_to_a_non_members_runner(org, monkeypatch):
    """§2e, acceptance 3: a launch of a group workspace on a runner whose
    owner is not in the group is refused before anything is opened or sent;
    a member's runner proceeds."""
    import json

    _a, b, c, gid = _pair(org)
    _save("crew-ws", _workspace(env=_GROUP_ENV), group=gid)
    workspace = _workspaces()["crew-ws"]

    def runner(persona):
        return {"org": ORG, "persona_pub": persona.public_hex, "machine_pub": "ab" * 32}

    response, carried, sent = _runner_launch(monkeypatch, workspace, runner(c))
    assert response.status_code == 409
    assert json.loads(response.body)["refusal"] == "audience-refused"
    assert carried == [] and sent == []

    response, carried, sent = _runner_launch(monkeypatch, workspace, runner(b))
    assert response.status_code == 202 and len(carried) == 1 and len(sent) == 1


# -- D5 ---------------------------------------------------------------------------------


def test_a_group_workspace_session_records_itself_in_the_personal_store_only(org, monkeypatch):
    """D5: the session's token organization is the member's personal store,
    and the organization's presence rows leave it out (they would name the
    workspace to every member); an organization workspace's session is
    unchanged."""
    from tools.dashboard import server, session_presence

    a, _b, _c, gid = _pair(org)
    _save("crew-ws", _workspace(), group=gid)
    _save("org-ws", _workspace())
    workspaces = _workspaces()
    # The harness has no organization inventory: every workspace is this org's.
    monkeypatch.setattr(workspace_settings, "load_workspaces", lambda: workspaces)
    assert server._session_token_org(workspaces["crew-ws"]) == "personal"
    assert server._session_token_org(workspaces["org-ws"]) == ORG

    live = [{"tmux_name": "auto-1102-000001", "project": "crew-ws", "type": "container"},
            {"tmux_name": "auto-1102-000002", "project": "org-ws", "type": "container"}]
    sink = session_presence.OrgSink(ORG, "cd" * 32, a.public_hex)
    rows = session_presence.desired_rows("ef" * 32, live, sink=sink)
    assert set(rows) == {"auto-1102-000002"}
    assert all(r.get("project") != "crew-ws" for r in rows.values())
