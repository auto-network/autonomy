"""A settings delegate does not outlive the member key that granted it
(finding N4, auto-q54q5).

A member's process key (the organization storage delegate, 90-day TTL in
production, its private half in the personal audited vault on every fleet
machine) is granted by the member's key of the moment. When that key is taken
away from the persona, by a recovery rekey (which revokes the key it leaves)
or by the root revoking the key outright, the property asserted here is that
the delegate it granted signs no organization Settings row as that persona:
not at the write boundary, not at the sync-ingest verdict. Storage acceptance
already refuses the delegate in that state.

What is not exercised: the fleet kick of a machine. A kick is a personal
fleet-roster action and writes nothing to the organization ledger; the
org-side consequence the operator relies on after a kick is the recovery
rekey, which is what these tests perform.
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
from tools.network.ledger.events import sign_rekey_recovery
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.ledger.store import org_ledger_db_path
from tools.network.settingskit import authority
from tools.network.settingskit.boundary import check_signer
from tools.network.storagekit import storage_delegate_scopes
from tools.network.storagekit.acceptance import resolve_member_key

LONG_TTL = 10**9   # stands in for the 90-day production TTL: never the limit here


def _store_fold():
    conn = sqlite3.connect(org_ledger_db_path(ORG))
    try:
        authority.forget()
        return authority.store_fold(conn)
    finally:
        conn.close()


def _enrolled_member_with_delegate(founded):
    """A member of the storage role with an enrolled recovery key and a
    long-lived process delegate granted by its persona key. Returns
    (persona, recovery, delegate); the events are in the store."""
    sim = founded.sim
    persona, recovery, delegate = KeyPair.generate(), KeyPair.generate(), KeyPair.generate()
    sim.claim(sim.invite(sim.root, "member", invite_key=persona), persona, persona,
              recovery={"policy": "recovery-key", "recovery_pub": recovery.public_hex})
    scopes = storage_delegate_scopes(organization_content_domain_id(sim.genesis_id))
    grant = sim.delegate(persona, delegate, scopes, ttl=LONG_TTL)
    assert sim.fold().valid[grant] is True, sim.fold().reasons.get(grant)
    founded.sync()
    authority.forget()
    return persona, recovery, delegate


def _recovery_rekey(founded, persona, recovery):
    """The owner moves the persona to a fresh key with the recovery key
    (what follows a kick of a compromised machine). Returns the new key."""
    sim = founded.sim
    new_key = KeyPair.generate()
    sig = sign_rekey_recovery(recovery, sim.genesis_id, persona.public_hex,
                              persona.public_hex, new_key.public_hex)
    event = sim.rekey(new_key, persona, persona, new_key, recovery_sig=sig)
    assert sim.fold().valid[event] is True, sim.fold().reasons.get(event)
    founded.sync()
    authority.forget()
    return new_key


def _row(signing_key, key="arriving"):
    return {"signing_key": signing_key, "set_id": SET_ID, "schema_revision": 1, "key": key}


def test_after_a_recovery_rekey_the_old_keys_delegate_writes_nothing(founded_org):
    persona, recovery, delegate = _enrolled_member_with_delegate(founded_org)
    settings_ops.install_signer_provider(_provider_for(founded_org, delegate, persona.public_hex))
    # Control: the delegate writes before the recovery.
    settings_ops.add_setting(SET_ID, 1, "before", {"label": "ok"}, org=ORG)
    new_key = _recovery_rekey(founded_org, persona, recovery)
    fold = _store_fold()
    # Controls: the recovery took effect — the persona moved, the old key is
    # revoked and refused when it signs itself, the new key signs, and
    # storage acceptance already refuses the delegate.
    assert fold.members[persona.public_hex].current_key == new_key.public_hex
    assert fold.key_revoked(persona.public_hex)
    assert authority.judge_row(fold, _row(persona.public_hex)).reason in (
        "signer_key_revoked", "signer_key_superseded")
    assert authority.judge_row(fold, _row(new_key.public_hex)).ok
    assert resolve_member_key(fold, delegate.public_hex) is None
    # The property.
    with pytest.raises(settings_ops.SettingsSignerRefused):
        settings_ops.add_setting(SET_ID, 1, "after", {"label": "as the persona"}, org=ORG)
    assert [r["key"] for r in _rows(ORG)] == ["before"]


def test_after_a_recovery_rekey_the_old_keys_delegate_is_refused_at_ingest(founded_org):
    persona, recovery, delegate = _enrolled_member_with_delegate(founded_org)
    assert authority.judge_row(_store_fold(), _row(delegate.public_hex)).ok   # control
    _recovery_rekey(founded_org, persona, recovery)
    verdict = authority.judge_row(_store_fold(), _row(delegate.public_hex))
    assert not verdict.ok, f"sync ingest accepts the old key's delegate as the persona: {verdict}"


def test_after_the_root_revokes_a_member_key_its_delegate_is_refused(founded_org):
    persona, _recovery, delegate = _enrolled_member_with_delegate(founded_org)
    founded_org.sim.revoke_key(founded_org.sim.root, persona)
    founded_org.sync()
    fold = _store_fold()
    assert fold.key_revoked(persona.public_hex)   # control: the revocation took effect
    assert not check_signer(fold, signing_key=persona.public_hex, set_id=SET_ID,
                            key_strategy="delegate", row_key="x").ok   # control
    verdict = check_signer(fold, signing_key=delegate.public_hex, set_id=SET_ID,
                           key_strategy="delegate", row_key="x")
    assert not verdict.ok, f"a revoked member key's delegate still signs: {verdict}"

