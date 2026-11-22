"""Founding goes to the registry first and stores nothing until it succeeds
(auto-awyxd, option 1, ruled 2026-11-21).

The browser builds the founding batch in memory. These routes let it:

* ``POST /api/network/founding/seed-record``: fold the batch in memory and
  return the unsigned seed (seq 0) the organization root signs. Pure.
* ``POST /api/network/founding/registry``: forward the root-signed
  registration, then the signed seed, to the server-configured registry.
  Nothing is written on this machine. Re-sending both is safe: the same
  root re-registering is idempotent, and a seed the registry already
  adopted is read back, not replayed (the registry refuses a replay).

Then the browser stores the organization. A resumed founding re-sends the
identical batch to ``POST /api/network/ledger/found``, which is a no-op
success on a ledger it already holds, and records the founder persona again.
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
from tools.graph.schemas.network_identity import NETWORK_BINDING_SET_ID
from tools.network.idkit import KeyPair
from tools.network.ledger import membership_commitment as mc
from tools.network.ledger.found import found_org_ledger
from tools.network.ledger.store import LedgerStore
from tools.network.registry.signing import sign_request

NEW_ID = "7c6b5a49-3827-4615-9a04-b3c2d1e0f9a8"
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


def _registration(org_root: KeyPair, org_id: str = NEW_ID) -> dict:
    return sign_request(org_root, "POST", "/v1/orgs",
                        {"org_uuid": org_id, "root_pub": org_root.public_hex,
                         "recovery_policy": "none"}, ts=int(time.time()))


def _signed_seed(env, org_root, wires, org_id=NEW_ID):
    r = env.post("/api/network/founding/seed-record",
                 json={"org_uuid": org_id, "events": wires})
    assert r.status_code == 200, r.text
    record = r.json()["record"]
    record["signer"] = org_root.public_hex
    record["sig"] = org_root.sign_hex(mc._signing_input(record))
    return record


def _nothing_local():
    assert all(o.id != NEW_ID for o in org_ops.list_orgs())
    assert network_routes._first_member(NETWORK_BINDING_SET_ID, ORG) is None


def test_seed_record_is_the_unsigned_seq0_of_the_in_memory_batch(env, root):
    founded, wires = _batch(NEW_ID, root)
    r = env.post("/api/network/founding/seed-record",
                 json={"org_uuid": NEW_ID, "events": wires})
    assert r.status_code == 200, r.text
    record = r.json()["record"]
    assert record["org"] == NEW_ID
    assert record["seq"] == 0
    assert record["prev"] == founded.genesis_id
    assert record["ledger_head"] == founded.founder_claim_id
    assert record["members_root"] == mc.compute_root([founded.founder_persona_pub])
    assert record["checkpointers_root"] == mc.compute_root([founded.founder_persona_pub])
    assert "sig" not in record and "signer" not in record
    _nothing_local()


def test_seed_record_refuses_a_batch_for_another_org(env, root):
    _founded, wires = _batch(NEW_ID, root)
    r = env.post("/api/network/founding/seed-record",
                 json={"org_uuid": "11111111-2222-4333-8444-555555555555", "events": wires})
    assert r.status_code == 400
    assert "genesis" in r.json()["error"]


def test_registry_step_registers_and_seeds_and_stores_nothing_here(env, root, registry_app):
    _founded, wires = _batch(NEW_ID, root)
    seed = _signed_seed(env, root, wires)
    r = env.post("/api/network/founding/registry",
                 json={"registration": _registration(root), "seed": seed})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["binding"]["org_uuid"] == NEW_ID
    assert body["binding"]["root_pub"] == root.public_hex
    assert body["checkpoint"]["seq"] == 0
    store = registry_app.state.store
    assert store.get_org(NEW_ID).root_pub == root.public_hex
    assert store.get_membership_state(NEW_ID).seq == 0
    _nothing_local()


def test_registry_step_is_safe_to_repeat(env, root, registry_app):
    _founded, wires = _batch(NEW_ID, root)
    seed = _signed_seed(env, root, wires)
    first = env.post("/api/network/founding/registry",
                     json={"registration": _registration(root), "seed": seed})
    assert first.status_code == 200, first.text
    again = env.post("/api/network/founding/registry",
                     json={"registration": _registration(root), "seed": seed})
    assert again.status_code == 200, again.text
    assert again.json()["binding"]["binding_generation"] == first.json()["binding"]["binding_generation"]


def test_a_registry_refusal_names_the_step_and_stores_nothing(env, root, registry_app):
    _founded, wires = _batch(NEW_ID, root)
    seed = _signed_seed(env, root, wires)
    # Another root already holds this id at the registry.
    other = KeyPair.generate()
    taken = env.post("/api/network/founding/registry",
                     json={"registration": _registration(other), "seed": seed})
    assert taken.status_code == 502
    assert taken.json()["step"] == "seed"  # registered `other`; the seed is signed by `root`
    refused = env.post("/api/network/founding/registry",
                       json={"registration": _registration(root), "seed": seed})
    assert refused.status_code == 502
    assert refused.json()["step"] == "registration"
    assert "409" in refused.json()["error"]
    _nothing_local()


def test_registry_step_takes_only_the_two_signed_records(env, root):
    r = env.post("/api/network/founding/registry",
                 json={"registration": _registration(root), "seed": {},
                       "registry_url": "https://evil.example"})
    assert r.status_code == 400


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
    assert {"/api/network/founding/seed-record", "/api/network/founding/registry",
            "/api/network/org-recovery-key"} <= paths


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
