"""Audience workspaces: R2 at save, launch scoping, runner refusal (L2).

Bead B5 (auto-nowqu), design of record graph://912cc9da-fb3 §2e, §2b.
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
import threading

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
    """A secret of the organization store sealed to a group's domain (the
    residue of a retired public group) is not an organization secret: no
    workspace of the private group or the organization may name it."""
    a, b, _c, gid = _pair(org)
    org.act_as(a)
    org.write_residue(a, "legacy-token", "legacy-value", [a, b])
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
    org.act_as(a)
    org.write_residue(a, "legacy-token", "legacy-value", [a, b])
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


# -- a write into a group while the workspaces are read -----------------------------


def test_a_write_into_a_group_never_waits_for_a_reading_of_the_workspaces(org, monkeypatch):
    """The reading waits for the group's view, which the write holds: were the
    write to wait for the reading as well, both would stand still for good."""
    _a, _b, _c, gid = _pair(org)
    _save("group-ws", _workspace(env=_GROUP_ENV), group=gid)
    reads, tells = threading.Event(), threading.Event()
    whole = workspace_settings._load_workspaces_uncached

    def reading():
        reads.set()
        assert tells.wait(20)
        return whole()

    def told(*, operation, snapshot, org):
        if operation == "delete":                        # the replaced row goes, under the view's lock
            tells.set()
            reads.wait(20)
        workspace_settings.invalidate_for_setting(snapshot["set_id"])

    workspace_settings.invalidate_caches()
    monkeypatch.setattr(workspace_settings, "_load_workspaces_uncached", reading)
    monkeypatch.setattr(settings_ops, "_emit_hook", told)
    found = {}
    kept = workspace_settings._cache_lock                # two that stand still keep one of their own
    workspace_settings._cache_lock = threading.RLock()
    reader = threading.Thread(target=lambda: found.update(workspace_settings.load_workspaces()), daemon=True)
    reader.start()
    assert reads.wait(20)
    writer = threading.Thread(target=lambda: org.write_audited("zebra-token", "new-value", group=gid), daemon=True)
    writer.start()
    writer.join(20), reader.join(5)
    workspace_settings._cache_lock = kept
    assert tells.is_set() and not writer.is_alive() and not reader.is_alive()
    assert found["group-ws"].audience == gid
