"""M14 and S9 for a private group at L3 (bead B3 auto-sngit).

The same scenario as the L2 run (``org_vault_harness.run_private_group``),
with membership also carried by this package's real stack: after every
admission the organization's root commits a membership checkpoint to the
registry SUBPROCESS, and the registry admits that member's identity over a
real tunnel, so the ledger the private group's fold cascades from and the
registry's view never diverge.
"""

from __future__ import annotations

import shutil

import pytest

from tools.vault.tests.org_vault_harness import (
    LifecycleOrg, run_private_group, run_private_group_review,
)

from ..test_link_serving_tunnel import ORG_UUID
from ._harness import Org, Registry, identity_admitted


@pytest.fixture
def registry(tmp_path):
    reg = Registry(tmp_path)
    try:
        yield reg
    finally:
        reg.stop()


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_private_group_at_l3(registry, tmp_path, monkeypatch):
    from tools.graph import settings_ops
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)

    seq = iter(range(1_000))

    def on_membership(org, persona, admitted):
        at = next(seq)
        if at == 0:                                   # the founding: bind the root first
            registry.register(org.sim.root)
        registry.commit_checkpoint(org.sim, seq=at)
        seen = identity_admitted(registry, Org(sim=org.sim, founder=persona), persona, seq=at)
        assert seen is admitted, ("admitted" if admitted else "removed") + " member, registry disagrees"

    org = LifecycleOrg(tmp_path, monkeypatch, org_uuid=ORG_UUID, on_membership=on_membership)
    try:
        run_private_group(org)
    finally:
        org.close()
        GraphDB.close_all_pooled()


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_a_non_members_copy_names_nothing_of_the_group_at_l3(registry, tmp_path, monkeypatch):
    """B7 acceptance at L3 (auto-zatod): the review scenario
    (``run_private_group_review``) with membership carried by the registry
    subprocess, including the organization removal of a group member."""
    import os

    from tools.graph import settings_ops
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("DASHBOARD_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)

    seq = iter(range(1_000))

    def on_membership(org, persona, admitted):
        at = next(seq)
        if at == 0:
            registry.register(org.sim.root)
        registry.commit_checkpoint(org.sim, seq=at)
        seen = identity_admitted(registry, Org(sim=org.sim, founder=persona), persona, seq=at)
        assert seen is admitted, ("admitted" if admitted else "removed") + " member, registry disagrees"

    org = LifecycleOrg(tmp_path, monkeypatch, org_uuid=ORG_UUID, on_membership=on_membership)
    out = os.path.join(os.environ["B7_REVIEW_OUT"], "L3") if os.environ.get("B7_REVIEW_OUT") \
        else tmp_path / "review"
    try:
        result = run_private_group_review(org, out)
    finally:
        org.close()
        GraphDB.close_all_pooled()
    assert result["hits"] == [], [h.__dict__ for h in result["hits"][:10]]
    assert result["api_hits"] == {}
