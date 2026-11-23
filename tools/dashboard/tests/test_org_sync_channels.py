"""The org sync channel's membership callable (org_sync_channels._callables)
against a real org ledger: ``ledger_members`` is the member list of this
dashboard's own fold of the organization's whole ledger, and it follows the
store as events arrive."""

from __future__ import annotations

import pytest

from tools.network.idkit import KeyPair
from tools.network.ledger import membership_commitment as mc
from tools.network.ledger.tests.test_membership_commitment import add_member, org_with_owner

from tools.dashboard import org_sync_channels as osc
from tools.dashboard.tests.test_membership_checkpoint import ORG, _install_org


@pytest.fixture(autouse=True)
def _org_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    from tools.graph.db import GraphDB
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)
    GraphDB.close_all_pooled()
    # The org's file, as every org has one: the channel's ledger reads open
    # only an existing organization file (auto-ozhzm, open_org_ledger).
    GraphDB.create_org_db(ORG).close()
    GraphDB.close_all_pooled()
    try:
        yield
    finally:
        GraphDB.close_all_pooled()


def test_ledger_members_are_the_folds_members_and_follow_new_events():
    """With a real org ledger installed, the channel's ledger_members returns
    the fold's member personas; once another member's events are installed,
    the next call returns the new set (the store changed, so the cached
    answer is not reused)."""
    sim, founder = org_with_owner()
    member = add_member(sim)
    _install_org(sim)
    members = osc._callables(ORG)["ledger_members"]
    first = members()
    assert set(first) == set(mc.member_pubs(sim.fold()))
    assert set(first) == {founder.public_hex, member.public_hex}
    assert set(members()) == set(first)          # unchanged store, same answer

    newcomer = add_member(sim)
    _install_org(sim)
    assert set(members()) == {founder.public_hex, member.public_hex, newcomer.public_hex}
    assert KeyPair.generate().public_hex not in set(members())
