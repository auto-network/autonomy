"""The organization lifecycle at L3 (auto-r2lpw.13, graph://52d41773-fb9 §8).

The same scenario as the L2 run (``org_vault_harness.run_lifecycle``: every
kind of secret through one membership ledger, with the production sealer),
with membership also carried by this package's real stack. After every
admission, re-admission and removal the organization's root commits a
membership checkpoint to the registry SUBPROCESS, and the registry admits
that member's identity over a real tunnel, or refuses it once removed, so the
ledger the vault judges against and the registry's view never diverge.
"""

from __future__ import annotations

import pytest

from tools.network.ledger.tests.conftest import Sim
from tools.vault.tests.org_vault_harness import LifecycleOrg, run_lifecycle

from ..test_link_serving_tunnel import ORG_UUID
from ._harness import Org, Registry, identity_admitted


@pytest.fixture
def registry(tmp_path):
    reg = Registry(tmp_path)
    try:
        yield reg
    finally:
        reg.stop()


def test_the_organization_lifecycle_at_l3(registry, tmp_path, monkeypatch):
    from tools.graph import settings_ops
    from tools.graph.db import GraphDB

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)

    sim = Sim(org=ORG_UUID)
    registry.register(sim.root)
    seq = iter(range(1_000))
    verdicts = []

    def on_membership(org, persona, admitted):
        at = next(seq)
        registry.commit_checkpoint(sim, seq=at)
        seen = identity_admitted(registry, Org(sim=sim, founder=persona), persona, seq=at)
        verdicts.append((admitted, seen))
        assert seen is admitted, ("admitted" if admitted else "removed") + " member, registry disagrees"

    try:
        cast = run_lifecycle(LifecycleOrg(tmp_path, sim=sim, on_membership=on_membership))
    finally:
        settings_ops.set_personal_delegate_audited_key(None)
        GraphDB.close_all_pooled()
    # Every membership change was checked: O, A, B and C admitted, B removed,
    # B re-admitted, then A and B removed.
    assert [admitted for admitted, _seen in verdicts] == \
        [True, True, True, True, False, True, False, False]
    assert cast["group"]
