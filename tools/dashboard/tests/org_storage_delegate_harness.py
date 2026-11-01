"""The organization storage delegate test seam: a real founded ledger,
the derived persona, in-memory Settings adapters and delegate minting.
Shared by the delegate handoff tests; a module, not a test file, so it is
imported once (see 7df02c162).
"""
import copy
import time
from types import SimpleNamespace

import pytest

from tools.dashboard import org_storage_delegate as osd
from tools.network.idkit import KeyPair, derive_persona
from tools.network.ledger import HLC, LedgerStore, make_event, mint_grant_nonce, sign_delegate_proof
from tools.network.ledger.found import found_org_ledger


@pytest.fixture
def handoff(tmp_path, monkeypatch):
    path = tmp_path / "org.db"
    root = KeyPair.generate()
    seed = bytes.fromhex(KeyPair.generate().private_hex)
    with LedgerStore(path) as store:
        founded = found_org_ledger(store, org_id="org", org_root=root,
                                  personal_root_seed=seed, now=int(time.time() * 1000) - 1000)
    persona = derive_persona(seed, founded.genesis_id)
    monkeypatch.setattr(osd, "org_ledger_db_path", lambda org: path)
    rows, writes = {}, []

    def read(set_id, key, **kwargs):
        return copy.deepcopy(rows.get((set_id, key)))

    def add(set_id, revision, key, payload, **kwargs):
        assert (set_id, key) not in rows, "duplicate secret write"
        rows[set_id, key] = {"id": key, "payload": dict(payload)}
        writes.append(("add", set_id, key))

    def override(row_id, patch, **kwargs):
        next(row for row in rows.values() if row["id"] == row_id)["payload"].update(patch)
        writes.append(("override", row_id))

    def upsert(set_id, revision, key, payload, **kwargs):
        rows[set_id, key] = {"id": key, "payload": dict(payload)}
        writes.append(("upsert", set_id, key))

    monkeypatch.setattr(osd.settings_ops, "read_set_key", read)
    monkeypatch.setattr(osd.settings_ops, "chain_setting", read)
    monkeypatch.setattr(osd.settings_ops, "add_setting", add)
    monkeypatch.setattr(osd.settings_ops, "override_setting", override)
    monkeypatch.setattr(osd.settings_ops, "upsert_by_key", upsert)
    monkeypatch.setattr(osd.settings_ops, "read_owned_set", lambda set_id, org=None: SimpleNamespace(
        members=[SimpleNamespace(payload=row["payload"]) for (sid, _), row in rows.items()
                 if sid == set_id]))

    def mint(scope=None, parents=None):
        context = osd.prepare("org")
        key = KeyPair.generate()
        nonce = mint_grant_nonce()
        scope = sorted(scope) if scope is not None else context["scope"]
        with LedgerStore(path) as store:
            ts = max(int(time.time() * 1000), max(e.hlc.ts for e in store.events()) + 1)
        event = make_event(persona, {
            "type": "delegate", "child_pub": key.public_hex, "scope": scope,
            "can_redelegate": False, "ttl": osd.TTL_MS, "grant_nonce": nonce,
            "proof": sign_delegate_proof(key, founded.genesis_id, persona.public_hex, scope,
                                         can_redelegate=False, ttl=osd.TTL_MS, grant_nonce=nonce),
        }, context["parents"] if parents is None else parents, HLC(ts, 0))
        return {"organization": "org", "action": "new", "private_key": key.private_hex,
                "event": event.to_json().decode()}

    return SimpleNamespace(path=path, rows=rows, writes=writes, mint=mint,
                           genesis=founded.genesis_id, persona=persona)
