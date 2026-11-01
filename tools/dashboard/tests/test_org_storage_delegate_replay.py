"""Exact signed handoff replay uses the real ledger and existing Settings API.

Settings payloads are in memory here to count writes; the companion browser
ceremony regression covers real audited sealing and decryption.
"""
import copy
import time

import pytest

from tools.dashboard import org_storage_delegate as osd
from tools.dashboard.tests.org_storage_delegate_harness import handoff  # noqa: F401 - fixture
from tools.graph.schemas.network_identity import NETWORK_STORAGE_DELEGATE_SET_ID as INDEX
from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID as SECRET
from tools.network.idkit import KeyPair
from tools.network.ledger import Event, LedgerStore


def test_exact_replay_adds_no_event_secret_revision_or_metadata_write(handoff):
    item = handoff.mint()
    osd.accept(item)
    rows, writes = copy.deepcopy(handoff.rows), list(handoff.writes)
    with LedgerStore(handoff.path) as store:
        ids = store.ledger.all_ids()
    osd.accept(item)
    assert handoff.rows == rows
    assert handoff.writes == writes
    with LedgerStore(handoff.path) as store:
        assert store.ledger.all_ids() == ids


@pytest.mark.parametrize("cut", ["append", "index"])
def test_repeat_partial_handoff_keeps_old_key_consistent_then_completes(handoff, monkeypatch, cut):
    osd.accept(handoff.mint())
    old = osd.signing_key("org").public_hex
    old_index = copy.deepcopy(handoff.rows[INDEX, handoff.genesis])
    item = handoff.mint()
    with monkeypatch.context() as patch:
        def refuse(*args, **kwargs):
            raise RuntimeError("handoff stopped before " + cut)
        if cut == "append":
            patch.setattr(LedgerStore, "append", refuse)
        else:
            patch.setattr(osd.settings_ops, "upsert_by_key", refuse)
        with pytest.raises(RuntimeError, match="handoff stopped"):
            osd.accept(item)
    assert handoff.rows[INDEX, handoff.genesis] == old_index
    assert osd.signing_key("org").public_hex == old
    osd.accept(item)
    assert osd.signing_key("org").public_hex == KeyPair.from_private_hex(item["private_key"]).public_hex
    writes = list(handoff.writes)
    osd.accept(item)
    assert handoff.writes == writes


def test_old_replay_does_not_replace_newer_delegate(handoff):
    old = handoff.mint()
    osd.accept(old)
    new = handoff.mint()
    osd.accept(new)
    rows, writes = copy.deepcopy(handoff.rows), list(handoff.writes)
    osd.accept(old)
    assert handoff.rows == rows
    assert handoff.writes == writes


def test_unaccepted_sibling_still_requires_current_heads(handoff):
    first, sibling = handoff.mint(), handoff.mint()
    osd.accept(first)
    with pytest.raises(ValueError, match="current heads"):
        osd.accept(sibling)


def test_either_defined_grant_shape_is_accepted_by_the_folds_judgment(handoff):
    """Regression found by the compose simulation (sim-onboarding-01): the
    founding ceremony mints the delegate BEFORE the founder's claim exists,
    so prepare() at acceptance time (founder now a checkpointer) offered the
    three-scope shape and the two-scope grant was refused as 'incorrect key
    or terms'. Both defined shapes are accepted; whether this persona may
    hold the checkpoint scope is the fold's decision."""
    from tools.network.ledger.projections import organization_content_domain_id
    from tools.network.storagekit.delegate import storage_delegate_scopes
    domain = organization_content_domain_id(handoff.genesis)
    two = storage_delegate_scopes(domain)
    three = storage_delegate_scopes(domain, checkpointer=True)
    osd.accept(handoff.mint(scope=two))                  # founding's two-scope grant
    assert osd.signing_key("org") is not None
    osd.accept(handoff.mint(scope=three))                # the checkpointer's re-mint (owner holds `*`)
    assert osd.signing_key("org") is not None
    with pytest.raises(ValueError, match="incorrect key or terms"):
        osd.accept(handoff.mint(scope=two + ["link:publish"]))
