"""A rebind and its recovery-policy change commit together or not at all
(auto-my7mb).

The registry recovery-policy contract (graph://ddd75894-67c, "KNOWN DEFECT -
rebind/policy atomicity") names the defect: rebind_org committed the new root
and then compare-and-swapped the policy in a second transaction, so a /policy
landing in between left a rebind reporting a policy that was never applied.
Both writes, and the policy_epoch bump that serializes them against /policy,
are now one transaction conditioned on the epoch the rebind authorized at.
"""

from __future__ import annotations

from tools.network.idkit import KeyPair
from tools.network.registry import app as registry_app

from .conftest import ORG, rebind_cosigned


def _race_a_policy_update_into(monkeypatch, store, competing_pub):
    """Run a competing /policy write after the rebind was authorized at the
    epoch it read, and before the rebind commits."""
    original = registry_app._apply_rebind

    def racing(store_, binding, *args, **kwargs):
        store_.update_recovery_policy(
            binding.org_uuid, "recovery-key", competing_pub,
            expected_epoch=binding.policy_epoch, new_epoch=binding.policy_epoch + 1)
        return original(store_, binding, *args, **kwargs)
    monkeypatch.setattr(registry_app, "_apply_rebind", racing)


def test_a_policy_update_racing_a_rebind_leaves_no_split_state(
        app, client, clock, root, recovery, bound_org, monkeypatch):
    store = app.state.store
    new_root, new_recovery, competing = (KeyPair.generate() for _ in range(3))
    _race_a_policy_update_into(monkeypatch, store, competing.public_hex)
    response = rebind_cosigned(client, clock, recovery, root, {
        "new_root_pub": new_root.public_hex, "recovery_policy": "recovery-key",
        "recovery_pub": new_recovery.public_hex})
    binding = store.get_org(ORG)
    # Either the rebind applied whole or not at all, never the new root with
    # someone else's policy.
    assert (binding.root_pub, binding.recovery_pub) in {
        (new_root.public_hex, new_recovery.public_hex),
        (root.public_hex, competing.public_hex)}
    # Here the competitor won the epoch, so the rebind is refused and says so.
    assert response.status_code == 409, response.text
    assert binding.root_pub == root.public_hex


def test_a_rebind_that_keeps_the_policy_still_bumps_the_epoch(
        app, client, clock, root, recovery, bound_org):
    """The epoch is the shared counter of policy and rebind (contract Part B):
    every rebind advances it, so a policy envelope signed before it is stale."""
    store = app.state.store
    before = store.get_org(ORG).policy_epoch
    rebind_cosigned(client, clock, recovery, root,
                    {"new_root_pub": KeyPair.generate().public_hex}, expect=200)
    assert store.get_org(ORG).policy_epoch == before + 1


def test_an_applied_rebind_is_recorded_once(app, client, clock, root, recovery, bound_org):
    new_root = KeyPair.generate()
    rebind_cosigned(client, clock, recovery, root,
                    {"new_root_pub": new_root.public_hex}, expect=200)
    history = app.state.store.rebind_history(ORG)
    assert [h["new_root_pub"] for h in history] == [new_root.public_hex]
