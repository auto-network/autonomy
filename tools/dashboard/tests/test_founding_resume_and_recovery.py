"""The local half of founding an organization: a resumed founding re-sends the
identical batch, and the sealed recovery key is stored only as declared.

The browser re-sends the batch to ``POST /api/network/ledger/found``, which is
a no-op success on a ledger that already holds it (auto-awyxd D2) and records
the founder persona again. Founding itself asks the registry nothing
(auto-za800).
"""

from __future__ import annotations

import time

from tools.dashboard import network_routes
from tools.dashboard.tests.test_network_identity_routes import (  # noqa: F401 (fixtures)
    ORG,
    env,
    registry_app,
    root,
)
from tools.graph import org_ops
from tools.network.idkit import KeyPair
from tools.network.ledger.found import found_org_ledger
from tools.network.ledger.store import LedgerStore

PERSONAL_SEED = bytes(range(32))


def _batch(org_id: str, org_root: KeyPair, recovery_pub=None):
    with LedgerStore() as store:
        founded = found_org_ledger(store, org_id=org_id, org_root=org_root,
                                   personal_root_seed=PERSONAL_SEED,
                                   now=int(time.time()), recovery_pub=recovery_pub)
        ids = (founded.genesis_id, founded.role_define_id,
               founded.founding_invite_id, founded.founder_claim_id)
        wires = [store.get(i).to_json().decode("utf-8") for i in ids]
    return founded, wires


# ── resuming the local half (D2) ────────────────────────────────────────


def _local_org_with_id():
    return org_ops.get_org(ORG).id


def test_resending_the_identical_batch_to_a_founded_ledger_is_success(env, root):
    org_id = _local_org_with_id()
    _founded, wires = _batch(org_id, root)
    first = env.post("/api/network/ledger/found", json={"org": ORG, "events": wires})
    assert first.status_code == 200, first.text
    again = env.post("/api/network/ledger/found", json={"org": ORG, "events": wires})
    assert again.status_code == 200, again.text
    assert again.json()["resumed"] is True
    assert again.json()["event_ids"] == first.json()["event_ids"]
    assert again.json()["persona_recorded"] is True


def test_a_different_batch_on_a_founded_ledger_is_still_409(env, root):
    org_id = _local_org_with_id()
    _f, wires = _batch(org_id, root)
    assert env.post("/api/network/ledger/found",
                    json={"org": ORG, "events": wires}).status_code == 200
    _g, other = _batch(org_id, KeyPair.generate())
    r = env.post("/api/network/ledger/found", json={"org": ORG, "events": other})
    assert r.status_code == 409


def test_routes_are_registered():
    paths = {getattr(r, "path", None) for r in network_routes.ROUTES}
    assert "/api/network/org-recovery-key" in paths
    # Founding is local: no route takes a founding to the registry (auto-za800).
    assert not [p for p in paths if p and p.startswith("/api/network/founding/")]


# ── the sealed recovery key (auto-60mc9) ────────────────────────────────


def _recovery_body(genesis_id, recovery_pub):
    return {"org": ORG, "genesis_id": genesis_id, "recovery_pub": recovery_pub,
            "recipient_public_key": "ab" * 32, "sealed_recovery_key": "01" + "cd" * 80}


def test_the_declared_recovery_key_is_stored_in_the_personal_store(env, root):
    from tools.graph import settings_ops
    from tools.graph.schemas.network_identity import NETWORK_ORG_RECOVERY_KEY_SET_ID

    recovery = KeyPair.generate()
    founded, wires = _batch(_local_org_with_id(), root, recovery_pub=recovery.public_hex)
    assert env.post("/api/network/ledger/found",
                    json={"org": ORG, "events": wires}).status_code == 200
    r = env.post("/api/network/org-recovery-key",
                 json=_recovery_body(founded.genesis_id, recovery.public_hex))
    assert r.status_code == 200, r.text
    row = settings_ops.read_set_key(NETWORK_ORG_RECOVERY_KEY_SET_ID, founded.genesis_id,
                                    org=None, peers=[])
    assert row["payload"]["recovery_pub"] == recovery.public_hex


def test_a_recovery_key_the_genesis_does_not_declare_is_refused(env, root):
    founded, wires = _batch(_local_org_with_id(), root, recovery_pub=KeyPair.generate().public_hex)
    assert env.post("/api/network/ledger/found",
                    json={"org": ORG, "events": wires}).status_code == 200
    r = env.post("/api/network/org-recovery-key",
                 json=_recovery_body(founded.genesis_id, KeyPair.generate().public_hex))
    assert r.status_code == 409


def test_no_recovery_key_is_stored_before_the_ledger_is_founded(env, root):
    r = env.post("/api/network/org-recovery-key",
                 json=_recovery_body("ee" * 32, KeyPair.generate().public_hex))
    assert r.status_code == 409


def test_a_plaintext_seed_is_refused_by_the_schema(env, root):
    recovery = KeyPair.generate()
    founded, wires = _batch(_local_org_with_id(), root, recovery_pub=recovery.public_hex)
    env.post("/api/network/ledger/found", json={"org": ORG, "events": wires})
    body = _recovery_body(founded.genesis_id, recovery.public_hex)
    body["sealed_recovery_key"] = recovery.private_hex
    assert env.post("/api/network/org-recovery-key", json=body).status_code == 400
