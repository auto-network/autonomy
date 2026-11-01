"""Isolation: another organization's capability rows do not replace this one's.

Organization ``autonomy`` installs and enables a capability (the existing
capability seeds of test_workspace_settings, written with the caller bound
to it). Another organization store on the same machine, ``beta``, writes rows
into the capability implementation and contract sets. The capability the organization's
workspaces resolve must be built from the organization's own rows for its own names
and versions, whatever key or publication state the other organization chose.

Findings E5 (``autonomy.capability.impl``) and E6
(``autonomy.capability.contract``) from the settings isolation sweep.
"""

from __future__ import annotations

import pytest

from agents.tests.test_workspace_settings import (  # noqa: F401 - fixture
    _GITHUB_IMPL,
    _enable_capability,
    _seed_github_install,
    graph_db_env,
)
from agents.workspace_settings import _read_capability_contracts, resolve_capabilities
from tools.graph import ops
from tools.graph.schemas.capability_contract import (
    SET_ID as CAPABILITY_CONTRACT_SET_ID,
    SCHEMA_REVISION as CAPABILITY_CONTRACT_REVISION,
)
from tools.graph.schemas.capability_impl import (
    SET_ID as CAPABILITY_IMPL_SET_ID,
    SCHEMA_REVISION as CAPABILITY_IMPL_REVISION,
)

OWN_ORG = "autonomy"     # an organization store in graph_db_env's tree
OTHER_ORG = "beta"
WORKSPACE = "dashboard"
CONTRACT = "source_control"
IMPL = _GITHUB_IMPL["name"]

# Same name and version as the organization's implementation, different package.
_OTHER_IMPL = dict(
    _GITHUB_IMPL,
    package_root="agents/capabilities/jira",
    required_env=["B_ONLY_TOKEN"],
    required_secret_files=["/run/secrets/b_only"],
    skill_path="agents/capabilities/jira/SKILL.md",
    primer_path="agents/capabilities/jira/primer.md",
)


def _contract(*, version: int, summary: str) -> dict:
    return {
        "name": CONTRACT, "version": version, "summary": summary,
        "ops": [{"name": "probe", "summary": "test operation",
                 "input_schema": {}, "output_schema": {}}],
    }


@pytest.fixture
def two_orgs(graph_db_env):
    """graph_db_env's tree plus a second organization store; the seeds write
    into the first (the caller is bound to it)."""
    from tools.graph.db import GraphDB

    GraphDB.create_org_db(OTHER_ORG, type_="shared", path=graph_db_env.parent / f"{OTHER_ORG}.db").close()
    GraphDB.close_all_pooled()
    token = ops.set_caller_org(OWN_ORG)
    yield
    ops.reset_caller_org(token)


def _own_install():
    _seed_github_install()
    _enable_capability(WORKSPACE, CONTRACT)


def _assert_is_own_impl() -> None:
    caps = resolve_capabilities(WORKSPACE, org=OWN_ORG)
    assert [c.contract for c in caps] == [CONTRACT], caps
    cap = caps[0]
    assert cap.implementation == IMPL
    assert cap.package_root == _GITHUB_IMPL["package_root"]
    assert cap.required_env == ("GH_TOKEN",)
    assert cap.required_secret_files == ()
    assert cap.skill_path == _GITHUB_IMPL["skill_path"]
    assert cap.primer_path == _GITHUB_IMPL["primer_path"]


def test_other_org_impl_row_under_later_key_does_not_replace_own_impl(two_orgs):
    """An implementation row in another organization under an unrelated key
    ('zzz') that names the organization's implementation and version does not
    change what the organization resolves."""
    _own_install()
    ops.add_setting(CAPABILITY_IMPL_SET_ID, CAPABILITY_IMPL_REVISION,
                    key="zzz", payload=_OTHER_IMPL, state="published", org=OTHER_ORG)
    _assert_is_own_impl()


def test_other_org_canonical_impl_row_does_not_outrank_own_impl(two_orgs):
    """An implementation row in another organization under the organization's own
    key at a higher publication state (canonical) does not replace the
    organization's published row."""
    _own_install()
    ops.add_setting(CAPABILITY_IMPL_SET_ID, CAPABILITY_IMPL_REVISION,
                    key=IMPL, payload=_OTHER_IMPL, state="canonical", org=OTHER_ORG)
    _assert_is_own_impl()


def test_other_org_canonical_contract_does_not_replace_own_contract(two_orgs):
    """A contract row in another organization at canonical state under the
    organization's contract name and version does not replace the contract the
    caller resolves."""
    _own_install()
    ops.add_setting(CAPABILITY_CONTRACT_SET_ID, CAPABILITY_CONTRACT_REVISION,
                    key=CONTRACT, payload=_contract(version=1, summary="other org's contract"),
                    state="canonical", org=OTHER_ORG)
    assert _read_capability_contracts(org=OWN_ORG)[CONTRACT]["summary"] != "other org's contract"


def test_other_org_canonical_contract_cannot_disable_own_capability(two_orgs):
    """A canonical contract row in another organization under the organization's
    contract name, declaring a different version, does not stop the
    organization's enabled capability resolving."""
    _own_install()
    ops.add_setting(CAPABILITY_CONTRACT_SET_ID, CAPABILITY_CONTRACT_REVISION,
                    key=CONTRACT, payload=_contract(version=2, summary="other org's contract"),
                    state="canonical", org=OTHER_ORG)
    _assert_is_own_impl()
