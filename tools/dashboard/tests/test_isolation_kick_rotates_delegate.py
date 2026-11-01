"""A fleet kick retires the organization storage delegate the kicked machine
holds (finding N4, auto-q54q5).

The delegate's private key sits in the personal audited vault, which every
fleet machine holds, and a kick writes nothing to the organization ledger.
The kick ceremony therefore hands the dashboard, per organization, the
persona's revoke of the current delegate and a re-minted delegate whose grant
cites it; ``org_storage_delegate.rotate`` applies them. The property: after
rotation the old delegate signs no organization Setting, at the write
boundary or at sync ingest, and the new one does.

Real ledger (``found_org_ledger``) and real signed events; Settings rows are
in memory, as in test_org_storage_delegate_replay.
"""
import copy
import time

import pytest

from tools.dashboard import org_storage_delegate as osd
from tools.network.idkit import KeyPair, derive_persona
from tools.network.ledger import HLC, LedgerStore, make_event, mint_grant_nonce, sign_delegate_proof
from tools.network.ledger.found import found_org_ledger
from tools.network.settingskit import authority
from tools.network.settingskit.boundary import check_signer

SET_ID = "autonomy.dashboard.agent-actions"


@pytest.fixture
def org(tmp_path, monkeypatch):
    path = tmp_path / "org.db"
    seed = bytes.fromhex(KeyPair.generate().private_hex)
    with LedgerStore(path) as store:
        founded = found_org_ledger(store, org_id="org", org_root=KeyPair.generate(),
                                   personal_root_seed=seed, now=int(time.time() * 1000) - 1000)
    persona = derive_persona(seed, founded.genesis_id)
    monkeypatch.setattr(osd, "org_ledger_db_path", lambda org: path)
    rows = {}

    def read(set_id, key, **kwargs):
        return copy.deepcopy(rows.get((set_id, key)))

    def write(set_id, revision, key, payload, **kwargs):
        rows[set_id, key] = {"id": key, "payload": dict(payload)}

    def override(row_id, patch, **kwargs):
        next(row for row in rows.values() if row["id"] == row_id)["payload"].update(patch)

    monkeypatch.setattr(osd.settings_ops, "read_set_key", read)
    monkeypatch.setattr(osd.settings_ops, "chain_setting", read)
    monkeypatch.setattr(osd.settings_ops, "add_setting", write)
    monkeypatch.setattr(osd.settings_ops, "upsert_by_key", write)
    monkeypatch.setattr(osd.settings_ops, "override_setting", override)
    return path, founded.genesis_id, persona


def _next_ts(path):
    with LedgerStore(path) as store:
        return max(int(time.time() * 1000), max(e.hlc.ts for e in store.events()) + 1)


def _mint(path, genesis_id, persona, parents):
    """The re-mint prepareStorageDelegate produces, citing *parents*."""
    key = KeyPair.generate()
    scope = osd.prepare("org")["scope"]
    nonce = mint_grant_nonce()
    event = make_event(persona, {
        "type": "delegate", "child_pub": key.public_hex, "scope": scope,
        "can_redelegate": False, "ttl": osd.TTL_MS, "grant_nonce": nonce,
        "proof": sign_delegate_proof(key, genesis_id, persona.public_hex, scope,
                                     can_redelegate=False, ttl=osd.TTL_MS, grant_nonce=nonce),
    }, parents, HLC(_next_ts(path), 0))
    return key, {"organization": "org", "action": "new", "private_key": key.private_hex,
                 "event": event.to_json().decode()}


def _signs(path, key):
    with LedgerStore(path) as store:
        fold = store.fold(now=int(time.time() * 1000))
    boundary = check_signer(fold, signing_key=key.public_hex, set_id=SET_ID,
                            key_strategy="delegate", row_key="x")
    ingest = authority.judge_row(fold, {"signing_key": key.public_hex, "set_id": SET_ID,
                                        "schema_revision": 1, "key": "x"})
    return boundary.ok, ingest.ok


def test_a_kick_rotation_retires_the_old_delegate_and_the_new_one_signs(org):
    path, genesis_id, persona = org
    old, first = _mint(path, genesis_id, persona, osd.prepare("org")["parents"])
    osd.accept(first)
    assert _signs(path, old) == (True, True)   # the delegate the kicked machine holds
    revoke = make_event(persona, {"type": "revoke", "target_key": old.public_hex},
                        osd.prepare("org")["parents"], HLC(_next_ts(path), 0))
    new, second = _mint(path, genesis_id, persona, [revoke.event_id])
    osd.rotate({"organization": "org", "revoke": revoke.to_json().decode(), "delegate": second})
    assert _signs(path, old) == (False, False), "the kicked machine's delegate still signs"
    assert _signs(path, new) == (True, True)
