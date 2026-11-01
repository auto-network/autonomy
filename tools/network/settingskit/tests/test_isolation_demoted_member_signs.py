"""A member demoted to no role cannot sign organization Settings (finding N3,
auto-6w3yb).

The operator's demotion tool is ``role.revoke``. After it strips a member's
only role, the member is still a claimed persona in the fold but holds no
role at all. The property asserted here: such a member signs nothing under the
``delegate`` key strategy, neither with its own key nor through its storage
delegate, at the write boundary or at the sync-ingest verdict. Storage
acceptance already treats a role-less member as outside the domain.
"""

from __future__ import annotations

import sqlite3

import pytest

from tools.graph import settings_ops
from tools.graph.tests.settings_signing_harness import (  # noqa: F401 - fixture
    ORG,
    SET_ID,
    _provider_for,
    _rows,
    founded_org,
)
from tools.network.idkit import KeyPair
from tools.network.ledger.store import org_ledger_db_path
from tools.network.ledger.tests.conftest import Sim
from tools.network.settingskit import authority
from tools.network.settingskit.boundary import check_signer
from tools.network.storagekit.acceptance import resolve_member_key

OTHER_SET = "autonomy.dashboard.agent-actions"


def _store_fold():
    conn = sqlite3.connect(org_ledger_db_path(ORG))
    try:
        authority.forget()
        return authority.store_fold(conn)
    finally:
        conn.close()


def _demote(founded):
    """The operator revokes the member's only role (the invite's role)."""
    founded.sim.role_revoke(founded.sim.root, founded.member, "member")
    founded.sync()
    authority.forget()


# ── the fold-level property ─────────────────────────────────────────────────


def test_a_member_demoted_to_no_role_cannot_sign_with_its_own_key():
    sim = Sim()
    sim.role_define(sim.root, "member", scope_set=())
    member = KeyPair.generate()
    sim.claim(sim.invite(sim.root, "member", invite_key=member), member, member)
    before = check_signer(sim.fold(), signing_key=member.public_hex, set_id=OTHER_SET,
                          key_strategy="delegate", row_key="x")
    assert before.ok, before   # control: the plain member signs by default
    sim.role_revoke(sim.root, member, "member")
    fold = sim.fold()
    # The demotion took effect and left a role-less member, the state in question.
    assert member.public_hex in fold.members and fold.members[member.public_hex].roles == ()
    after = check_signer(fold, signing_key=member.public_hex, set_id=OTHER_SET,
                         key_strategy="delegate", row_key="x")
    assert not after.ok, f"a member with no role still signs settings: {after}"


# ── the write boundary and the ingest verdict, on a real founded store ────


def test_a_demoted_members_delegate_writes_no_org_setting(founded_org):
    settings_ops.install_signer_provider(_provider_for(founded_org))
    # Control: before the demotion, the delegate writes a signed row.
    settings_ops.add_setting(SET_ID, 1, "before", {"label": "ok"}, org=ORG)
    assert [r["key"] for r in _rows(ORG)] == ["before"]
    _demote(founded_org)
    fold = _store_fold()
    assert fold.members[founded_org.member.public_hex].roles == ()
    # Control: storage acceptance already refuses this delegate.
    assert resolve_member_key(fold, founded_org.delegate.public_hex) is None
    with pytest.raises(settings_ops.SettingsSignerRefused):
        settings_ops.add_setting(SET_ID, 1, "after", {"label": "demoted"}, org=ORG)
    assert [r["key"] for r in _rows(ORG)] == ["before"]


def test_a_demoted_members_row_is_refused_at_ingest(founded_org):
    row = {"signing_key": founded_org.delegate.public_hex, "set_id": SET_ID,
           "schema_revision": 1, "key": "arriving"}
    assert authority.judge_row(_store_fold(), row).ok   # control: accepted before
    _demote(founded_org)
    verdict = authority.judge_row(_store_fold(), row)
    assert not verdict.ok, f"sync ingest accepts a row from a member with no role: {verdict}"

