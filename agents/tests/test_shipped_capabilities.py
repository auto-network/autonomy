"""A capability that ships with this software works in an organization that
has no contract and implementation rows, as every new one: installed for the
organization and enabled for a workspace is enough. Rows still go first."""

import json

import pytest

from agents import workspace_readiness, workspace_settings as ws
from tools.graph import capability_chain, settings_ops
from tools.graph.db import GraphDB

PACKAGES = sorted(p.parent.name for p in capability_chain._PACKAGES.glob("*/manifest.json"))


@pytest.fixture
def org(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.setenv("AUTONOMY_CONTAINER", "0")
    GraphDB.create_org_db("harbour").close()

    def add(set_id, key, payload):
        settings_ops.add_setting(set_id, 1, key, payload, org="harbour", state="raw")
    yield add
    GraphDB.close_all_pooled()


def _install(contract, implementation, **more):
    return {"contract": contract, "contract_version": 1, "implementation": implementation, "implementation_version": 1, **more}


def _of(workspace="desk"):
    found, issues = ws._capabilities_by_workspace({workspace}, org="harbour")
    return {c.contract: c for c in found.get(workspace, ())}, issues.get(workspace, ())


def test_installed_and_enabled_is_enough_in_a_new_organization(org):
    org("autonomy.org.capability.install", "mailbox", _install("mailbox", "autonomy/mailbox"))
    org("autonomy.workspace.capability.enable", "desk:mailbox", {"contract": "mailbox", "enabled": True})
    found, issues = _of()
    assert not issues
    shipped = json.loads((capability_chain._PACKAGES / "mailbox/manifest.json").read_text())
    assert found["mailbox"].implementation == "autonomy/mailbox"
    assert "mail-list" in json.dumps(shipped) and "mail-list" in str(found["mailbox"])      # its tools come along
    _catalog, states = workspace_readiness.capability_report(["desk"], org="harbour")
    assert [(c.contract, c.state) for c in states["desk"]] == [("mailbox", "enabled")]


@pytest.mark.parametrize("package", PACKAGES)
def test_every_package_brings_the_contract_it_implements(package):
    contracts = capability_chain.shipped_contracts()
    implementations = capability_chain.shipped_implementations()
    name = json.loads((capability_chain._PACKAGES / package / "manifest.json").read_text())["name"]
    for ref in implementations[name]["implements"]:
        assert contracts[ref["contract"]]["version"] == ref["version"]


def test_nothing_is_on_without_both(org):
    assert _of() == ({}, ())
    org("autonomy.org.capability.install", "mailbox", _install("mailbox", "autonomy/mailbox"))
    assert _of() == ({}, ())                                   # installed, enabled for nobody
    org("autonomy.workspace.capability.enable", "desk:browser", {"contract": "browser", "enabled": True})
    found, issues = _of()
    assert "browser" not in found and issues                   # enabled, but the organization hasn't installed it


def test_the_organizations_own_rows_go_first(org):
    shipped = ws._read_capability_impls(org="harbour")["autonomy/mailbox"]
    own = {**shipped, "notes": "ours"}
    org("autonomy.capability.impl", "autonomy/mailbox", own)
    contract = {**ws._read_capability_contracts(org="harbour")["mailbox"], "summary": "Ours."}
    org("autonomy.capability.contract", "mailbox", contract)
    assert ws._read_capability_impls(org="harbour")["autonomy/mailbox"]["notes"] == "ours"
    assert ws._read_capability_contracts(org="harbour")["mailbox"]["summary"] == "Ours."


def test_another_organizations_row_does_not_say_what_ours_is(org, monkeypatch):
    """The order: own, ours from the checkout, then what others published."""
    GraphDB.create_org_db("light").close()
    shipped = capability_chain.shipped_implementations()["autonomy/mailbox"]
    for name in ("autonomy/mailbox", "light/lamps"):
        settings_ops.add_setting("autonomy.capability.impl", 1, name, {**shipped, "name": name, "notes": "light's"},
                                 org="light", state="canonical")
    settings_ops.add_setting("autonomy.capability.contract", 1, "mailbox",
                             {**capability_chain.shipped_contracts()["mailbox"], "summary": "Light's."}, org="light", state="canonical")
    real = settings_ops.read_set
    monkeypatch.setattr(ws.ops, "read_set", lambda set_id, *, org, **kw: real(set_id, org=org, **{"peers": ["light"], **kw}))
    seen = ws._read_capability_impls(org="harbour")
    assert seen["light/lamps"]["notes"] == "light's"            # what only they have is still seen
    assert seen["autonomy/mailbox"] == shipped
    assert ws._read_capability_contracts(org="harbour")["mailbox"]["summary"] != "Light's."


def test_an_installation_on_a_version_we_do_not_ship_says_so(org):
    org("autonomy.org.capability.install", "mailbox", {**_install("mailbox", "autonomy/mailbox"), "implementation_version": 9})
    org("autonomy.workspace.capability.enable", "desk:mailbox", {"contract": "mailbox", "enabled": True})
    found, issues = _of()
    assert "mailbox" not in found
    assert [i.kind for i in issues] == ["missing_capability_implementation_version"]
    assert "autonomy/mailbox@9" in issues[0].detail


def test_the_check_of_a_grant_goes_by_the_same_order(org):
    from tools.graph.schemas.registry import get_schema
    org("autonomy.org.capability.install", "mailbox", _install("mailbox", "autonomy/mailbox"))
    found = get_schema("autonomy.workspace.capability.enable", 1).readiness_findings(
        key="desk:mailbox", payload={"contract": "mailbox", "enabled": True}, org="harbour", read=settings_ops.read_set_key)
    assert list(found) == []


def test_a_name_nobody_ships_finds_nothing(org):
    """An installation may name anything; it is looked up, never opened."""
    for name in ("harbour/own", "../../etc", "autonomy/../mailbox"):
        assert name not in ws._read_capability_impls(org="harbour")
    org("autonomy.org.capability.install", "mailbox", _install("mailbox", "../mailbox"))
    org("autonomy.workspace.capability.enable", "desk:mailbox", {"contract": "mailbox", "enabled": True})
    found, issues = _of()
    assert "mailbox" not in found and issues


def test_a_package_that_cannot_be_read_leaves_the_others(org, tmp_path, monkeypatch):
    for name, text in (("good", (capability_chain._PACKAGES / "mailbox/manifest.json").read_text()),
                       ("torn", "{"), ("list", "[]"), ("empty", "{}")):
        (tmp_path / "packages" / name).mkdir(parents=True)
        (tmp_path / "packages" / name / "manifest.json").write_text(text)
    monkeypatch.setattr(capability_chain, "_REPO", tmp_path)
    monkeypatch.setattr(capability_chain, "_PACKAGES", tmp_path / "packages")
    assert list(capability_chain.shipped_implementations()) == ["autonomy/mailbox"]
