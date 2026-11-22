"""After a root rotation, the dashboard follows the organization's CURRENT
root, and a registry binding that disagrees with it is a named refusal
(auto-1k1rf).

Ruled 2026-11-21 (host-1006-005829, from the operator's record: auto.network
is a blind facilitator, never the sovereign identity arbiter): the current
root is the local fold's verified chain, the genesis root advanced by every
key.rotate that verifies under the declared policy. The registry binding
must AGREE with it. A disagreement is the typed refusal
``binding-root-disagrees-with-ledger``, never a silent follow of either side.

Each site gets a rotated-ledger fixture: an organization founded with a
declared recovery key, then one valid dual-signed key.rotate.
"""

from __future__ import annotations

import time

import pytest

from tools.dashboard import network_routes
from tools.dashboard.tests.test_network_identity_routes import (  # noqa: F401 (fixtures)
    ORG,
    ORG_UUID,
    REGISTRY_URL,
    _registration_envelope,
    _sealed,
    env,
    registry_app,
    root,
)
from tools.graph import org_ops, settings_ops
from tools.graph.schemas.network_identity import (
    NETWORK_BINDING_REVISION_2,
    NETWORK_BINDING_SET_ID,
)
from tools.network.idkit import KeyPair
from tools.network.ledger.events import (
    HLC, make_event, sign_rotate_continuity, sign_rotate_recovery,
)
from tools.network.ledger.found import found_org_ledger
from tools.network.ledger.install import BindingRootDisagrees, verify_bootstrap
from tools.network.ledger.store import LedgerStore, org_ledger_db_path
from tools.network.registry.signing import sign_request

PERSONAL_SEED = bytes(range(32))
REFUSAL = "binding-root-disagrees-with-ledger"


def _founded_with_recovery(org_root: KeyPair, recovery: KeyPair):
    """The local org's ledger, founded under *org_root* with *recovery*
    declared."""
    org_id = org_ops.get_org(ORG).id
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        return found_org_ledger(store, org_id=org_id, org_root=org_root,
                                personal_root_seed=PERSONAL_SEED,
                                now=int(time.time() * 1000),
                                recovery_pub=recovery.public_hex)


def _rotate(old: KeyPair, recovery: KeyPair, genesis_id: str, *, co_sign=True) -> KeyPair:
    new = KeyPair.generate()
    payload = {"type": "key.rotate", "old_pub": old.public_hex, "new_pub": new.public_hex,
               "continuity": sign_rotate_continuity(new, old.public_hex)}
    if co_sign:
        payload["recovery_continuity"] = sign_rotate_recovery(
            recovery, genesis_id, old.public_hex, new.public_hex)
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        store.append(make_event(old, payload, list(store.heads()),
                                HLC(int(time.time() * 1000) + 5, 0)))
        store.refresh_projections()
    return new


@pytest.fixture
def rotated(env, root, registry_app):
    """Founded under *root* with a recovery key, registered and bound, then
    rotated to a new root at the ledger and at the registry; the local sealed
    key and binding row still name the old root."""
    recovery = KeyPair.generate()
    # The sealed key is stored before the fold, as founding does.
    assert env.post("/api/network/org-key/sealed", json={"org": ORG, **_sealed(root)}).status_code == 200
    founding = _founded_with_recovery(root, recovery)
    reg = env.post("/api/network/register", json={"org": ORG, "envelope": _registration_envelope(
        root, recovery="recovery-key", recovery_pub=recovery.public_hex)})
    assert reg.status_code == 200, reg.text
    new_root = _rotate(root, recovery, founding.genesis_id)
    store = registry_app.state.store
    binding = store.get_org(ORG_UUID)
    assert store.rebind_with_policy(ORG_UUID, root.public_hex, new_root.public_hex,
                                    binding.recovery_policy, binding.recovery_pub,
                                    expected_epoch=binding.policy_epoch, now=int(time.time()))
    return {"old": root, "new": new_root, "recovery": recovery, "genesis_id": founding.genesis_id}


def _local_binding():
    return network_routes._first_member(NETWORK_BINDING_SET_ID, ORG)


def _bind_locally_to(root_pub: str):
    member = _local_binding()
    settings_ops.upsert_by_key(NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION_2, member.key,
                               {**member.payload, "root_pub": root_pub}, org=ORG)


def _reseal_to(root: KeyPair, signer: KeyPair):
    sealed = _sealed(root)
    payload = {k: sealed[k] for k in ("root_pub", "sealed_root_key", "owner_kem_pub", "seal_purpose")}
    return payload, signer.sign_hex(org_ops.reseal_input(ORG, payload))


# ── the current root ──────────────────────────────────────────────────


def test_the_current_root_is_the_fold_s_verified_chain(rotated):
    assert network_routes._current_root_pub(ORG) == rotated["new"].public_hex


def test_a_rotation_the_fold_refuses_leaves_the_genesis_root_current(env, root):
    recovery = KeyPair.generate()
    founding = _founded_with_recovery(root, recovery)
    _rotate(root, recovery, founding.genesis_id, co_sign=False)
    assert network_routes._current_root_pub(ORG) == root.public_hex


# ── site 2: re-seal the current root ────────────────────────────────────


def test_after_a_rotation_the_new_root_is_resealed_signed_by_itself(rotated):
    payload, signature = _reseal_to(rotated["new"], rotated["new"])
    org_ops.reseal_org_key(ORG, payload, signature)
    assert org_ops._current_sealed_org_key(ORG)["root_pub"] == rotated["new"].public_hex


def test_the_old_root_cannot_authorize_sealing_its_successor(rotated):
    payload, signature = _reseal_to(rotated["new"], rotated["old"])
    with pytest.raises(Exception):
        org_ops.reseal_org_key(ORG, payload, signature)
    assert org_ops._current_sealed_org_key(ORG)["root_pub"] == rotated["old"].public_hex


def test_a_root_outside_the_chain_is_never_sealed(rotated):
    stranger = KeyPair.generate()
    payload, signature = _reseal_to(stranger, stranger)
    with pytest.raises(org_ops.OrgError):
        org_ops.reseal_org_key(ORG, payload, signature)


# ── site 3: the once-founded store ──────────────────────────────────────


def test_the_founded_store_accepts_only_the_current_root(rotated):
    with pytest.raises(org_ops.OrgExistsError):
        org_ops.store_sealed_org_key(ORG, _sealed(KeyPair.generate()))
    with pytest.raises(org_ops.OrgExistsError):
        org_ops.store_sealed_org_key(ORG, _sealed(rotated["old"]))
    org_ops.store_sealed_org_key(ORG, _sealed(rotated["new"]))
    assert org_ops._current_sealed_org_key(ORG)["root_pub"] == rotated["new"].public_hex


def test_the_founded_store_still_refuses_any_replacement_without_a_rotation(env, root):
    assert env.post("/api/network/org-key/sealed", json={"org": ORG, **_sealed(root)}).status_code == 200
    _founded_with_recovery(root, KeyPair.generate())
    with pytest.raises(org_ops.OrgExistsError):
        org_ops.store_sealed_org_key(ORG, _sealed(KeyPair.generate()))


# ── sites 1 and 4: registration and the local binding row ───────────────


def _register(env, key, recovery):
    return env.post("/api/network/register", json={"org": ORG, "envelope": sign_request(
        key, "POST", "/v1/orgs", {"org_uuid": ORG_UUID, "root_pub": key.public_hex,
                                  "recovery_policy": "recovery-key",
                                  "recovery_pub": recovery.public_hex},
        ts=int(time.time()))})


def test_registration_follows_the_current_root_when_the_binding_agrees(env, rotated):
    payload, signature = _reseal_to(rotated["new"], rotated["new"])
    org_ops.reseal_org_key(ORG, payload, signature)
    _bind_locally_to(rotated["new"].public_hex)
    r = _register(env, rotated["new"], rotated["recovery"])
    assert r.status_code == 200, r.text
    assert _local_binding().payload["root_pub"] == rotated["new"].public_hex


def test_registration_of_the_genesis_root_after_a_rotation_is_refused(env, rotated):
    _bind_locally_to(rotated["new"].public_hex)
    r = _register(env, rotated["old"], rotated["recovery"])
    assert r.status_code == 409, r.text


def test_a_local_binding_that_disagrees_with_the_ledger_is_a_named_refusal(env, rotated):
    payload, signature = _reseal_to(rotated["new"], rotated["new"])
    org_ops.reseal_org_key(ORG, payload, signature)
    # The local binding row still names the old root; the fold says new.
    before = dict(_local_binding().payload)
    r = _register(env, rotated["new"], rotated["recovery"])
    assert r.status_code == 409, r.text
    assert r.json()["refusal"] == REFUSAL
    assert _local_binding().payload == before


# ── site 5: a joiner's bootstrap ────────────────────────────────────────


def _bundle():
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        return [e.to_json().decode("utf-8") for e in store.events()], store.fold()


def _founder_persona(state):
    return next(iter(state.members))


def test_a_joiner_accepts_a_binding_naming_the_current_root(rotated):
    wires, state = _bundle()
    verified = verify_bootstrap(wires, org_uuid=ORG_UUID, genesis_id=rotated["genesis_id"],
                                persona_pub=_founder_persona(state),
                                binding={"org_uuid": ORG_UUID, "root_pub": rotated["new"].public_hex,
                                         "registry_url": REGISTRY_URL})
    assert verified.root_pub == rotated["new"].public_hex


def test_a_joiner_refuses_a_binding_naming_a_superseded_root_by_name(rotated):
    wires, state = _bundle()
    with pytest.raises(BindingRootDisagrees) as refused:
        verify_bootstrap(wires, org_uuid=ORG_UUID, genesis_id=rotated["genesis_id"],
                         persona_pub=_founder_persona(state),
                         binding={"org_uuid": ORG_UUID, "root_pub": rotated["old"].public_hex,
                                  "registry_url": REGISTRY_URL})
    assert refused.value.code == REFUSAL
