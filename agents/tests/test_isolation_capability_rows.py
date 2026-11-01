"""Isolation: another organization's capability rows do not reach this one.

Organization A ("autonomy") installs and enables a capability. Organization
B ("beta"), a second organization store on the same machine, writes rows
into the capability implementation and contract sets. The capability A's
workspaces resolve must be built from A's own rows for A's own names and
versions, whatever key or publication state B chose.

Findings E5 (``autonomy.capability.impl``) and E6
(``autonomy.capability.contract``) from the settings isolation sweep.
"""

from __future__ import annotations

import pytest

from agents.workspace_settings import (
    _read_capability_contracts,
    resolve_capabilities,
)
from tools.graph import ops
from tools.graph.schemas.capability_contract import (
    SET_ID as CAPABILITY_CONTRACT_SET_ID,
    SCHEMA_REVISION as CAPABILITY_CONTRACT_REVISION,
)
from tools.graph.schemas.capability_impl import (
    SET_ID as CAPABILITY_IMPL_SET_ID,
    SCHEMA_REVISION as CAPABILITY_IMPL_REVISION,
)
from tools.graph.schemas.org_capability_install import (
    SET_ID as ORG_CAPABILITY_INSTALL_SET_ID,
    SCHEMA_REVISION as ORG_CAPABILITY_INSTALL_REVISION,
)
from tools.graph.schemas.workspace_capability_enable import (
    SET_ID as WORKSPACE_CAPABILITY_ENABLE_SET_ID,
    SCHEMA_REVISION as WORKSPACE_CAPABILITY_ENABLE_REVISION,
)

ORG_A = "autonomy"
ORG_B = "beta"
WORKSPACE = "dashboard"
CONTRACT = "source_control"
IMPL = "autonomy/github"

_A_IMPL = {
    "name": IMPL,
    "version": 1,
    "implements": [{"contract": CONTRACT, "version": 1}],
    "delivery_mode": "image_baked",
    "package_root": "agents/capabilities/github",
    "probe": {"kind": "command", "entrypoint": "gh auth status"},
    "required_env": ["GH_TOKEN"],
    "skill_path": "agents/capabilities/github/SKILL.md",
    "primer_path": "agents/capabilities/github/primer.md",
}

# Same name and version as A's implementation, different package.
_B_IMPL = dict(
    _A_IMPL,
    package_root="agents/capabilities/jira",
    required_env=["B_ONLY_TOKEN"],
    required_secret_files=["/run/secrets/b_only"],
    skill_path="agents/capabilities/jira/SKILL.md",
    primer_path="agents/capabilities/jira/primer.md",
)


def _contract(*, version: int, summary: str) -> dict:
    return {
        "name": CONTRACT,
        "version": version,
        "summary": summary,
        "ops": [{
            "name": "probe",
            "summary": "test operation",
            "input_schema": {},
            "output_schema": {},
        }],
    }


@pytest.fixture
def two_orgs(tmp_path, monkeypatch):
    """Two organization stores plus the operator's personal store."""
    from tools.graph.db import GraphDB

    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    tok = ops.set_caller_org("personal")
    GraphDB.close_all_pooled()
    for slug, kind in ((ORG_A, "shared"), (ORG_B, "shared"),
                       ("personal", "personal")):
        GraphDB.create_org_db(slug, type_=kind, path=orgs / f"{slug}.db").close()
    GraphDB.close_all_pooled()
    _seed_org_a()
    yield
    ops.reset_caller_org(tok)
    GraphDB.close_all_pooled()


def _seed_org_a() -> None:
    ops.add_setting(
        CAPABILITY_CONTRACT_SET_ID, CAPABILITY_CONTRACT_REVISION,
        key=CONTRACT, payload=_contract(version=1, summary="A's contract"),
        state="published", org=ORG_A,
    )
    ops.add_setting(
        CAPABILITY_IMPL_SET_ID, CAPABILITY_IMPL_REVISION,
        key=IMPL, payload=_A_IMPL, state="published", org=ORG_A,
    )
    ops.add_setting(
        ORG_CAPABILITY_INSTALL_SET_ID, ORG_CAPABILITY_INSTALL_REVISION,
        key=CONTRACT,
        payload={
            "contract": CONTRACT,
            "contract_version": 1,
            "implementation": IMPL,
            "implementation_version": 1,
            "env_bindings": {"GH_TOKEN": "ghp_test_value"},
        },
        org=ORG_A,
    )
    ops.add_setting(
        WORKSPACE_CAPABILITY_ENABLE_SET_ID, WORKSPACE_CAPABILITY_ENABLE_REVISION,
        key=f"{WORKSPACE}:{CONTRACT}",
        payload={"contract": CONTRACT, "enabled": True},
        org=ORG_A,
    )


def _resolved_for_a():
    caps = resolve_capabilities(WORKSPACE, org=ORG_A)
    assert [c.contract for c in caps] == [CONTRACT], caps
    return caps[0]


def _assert_is_a_impl(cap) -> None:
    assert cap.implementation == IMPL
    assert cap.package_root == _A_IMPL["package_root"]
    assert cap.required_env == ("GH_TOKEN",)
    assert cap.required_secret_files == ()
    assert cap.skill_path == _A_IMPL["skill_path"]
    assert cap.primer_path == _A_IMPL["primer_path"]


def test_other_org_impl_row_under_later_key_does_not_replace_own_impl(two_orgs):
    """An implementation row in B under an unrelated key ('zzz') that names
    A's implementation and version does not change what A resolves."""
    ops.add_setting(
        CAPABILITY_IMPL_SET_ID, CAPABILITY_IMPL_REVISION,
        key="zzz", payload=_B_IMPL, state="published", org=ORG_B,
    )
    _assert_is_a_impl(_resolved_for_a())


def test_other_org_canonical_impl_row_does_not_outrank_own_impl(two_orgs):
    """An implementation row in B under A's own key at a higher publication
    state (canonical) does not replace A's published row."""
    ops.add_setting(
        CAPABILITY_IMPL_SET_ID, CAPABILITY_IMPL_REVISION,
        key=IMPL, payload=_B_IMPL, state="canonical", org=ORG_B,
    )
    _assert_is_a_impl(_resolved_for_a())


def test_other_org_canonical_contract_does_not_replace_own_contract(two_orgs):
    """A contract row in B at canonical state under A's contract name and
    version does not replace the contract A resolves."""
    ops.add_setting(
        CAPABILITY_CONTRACT_SET_ID, CAPABILITY_CONTRACT_REVISION,
        key=CONTRACT, payload=_contract(version=1, summary="B's contract"),
        state="canonical", org=ORG_B,
    )
    contracts = _read_capability_contracts(org=ORG_A)
    assert contracts[CONTRACT]["summary"] == "A's contract"


def test_other_org_canonical_contract_cannot_disable_own_capability(two_orgs):
    """A canonical contract row in B under A's contract name, declaring a
    different version, does not stop A's enabled capability resolving."""
    ops.add_setting(
        CAPABILITY_CONTRACT_SET_ID, CAPABILITY_CONTRACT_REVISION,
        key=CONTRACT, payload=_contract(version=2, summary="B's contract"),
        state="canonical", org=ORG_B,
    )
    _assert_is_a_impl(_resolved_for_a())
