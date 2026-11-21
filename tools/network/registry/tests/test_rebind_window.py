"""A rebind signed by the recovery key alone is announced and windowed;
one co-signed by the current root applies at once (auto-4zwwg).

The ratified contract (graph://ddd75894-67c, the completeness principle) and
the recovery protocol (graph://714ffa62-e20): a permanent authority
transition may be instant only when every declared factor signs. The
recovery key alone is one of two, so its rebind is a pending declaration
that anyone can read, that the current root can cancel, and that the
registry completes after the 7-day window (REGISTRY-AFTER-WINDOW).
"""

from __future__ import annotations

from tools.network.idkit import KeyPair

from .conftest import DAY, ORG, rebind_cosigned, signed

WINDOW = 7 * DAY


def _recovery_only(client, clock, recovery, new_root, **extra):
    return signed(client, "POST", f"/v1/orgs/{ORG}/rebind", recovery,
                  {"new_root_pub": new_root.public_hex, **extra}, clock)


def _root(app):
    return app.state.store.get_org(ORG).root_pub


def test_recovery_only_rebind_is_pending_and_announced(app, client, clock, root, recovery, bound_org):
    new_root = KeyPair.generate()
    response = _recovery_only(client, clock, recovery, new_root)
    assert response.status_code == 202, response.text
    pending = response.json()["pending"]
    assert pending["new_root_pub"] == new_root.public_hex
    assert pending["completes_at"] == pending["declared_at"] + WINDOW
    assert _root(app) == root.public_hex
    announced = client.get(f"/v1/orgs/{ORG}/rebind")
    assert announced.status_code == 200
    assert announced.json()["pending"]["new_root_pub"] == new_root.public_hex


def test_the_current_root_cancels_a_pending_rebind(app, client, clock, root, recovery, bound_org):
    new_root = KeyPair.generate()
    assert _recovery_only(client, clock, recovery, new_root).status_code == 202
    cancel = signed(client, "POST", f"/v1/orgs/{ORG}/rebind/cancel", root, {}, clock)
    assert cancel.status_code == 200, cancel.text
    assert client.get(f"/v1/orgs/{ORG}/rebind").json()["pending"] is None
    clock.advance(WINDOW + 1)
    signed(client, "POST", f"/v1/orgs/{ORG}/renew", root, {}, clock, expect=200)
    assert _root(app) == root.public_hex


def test_only_the_current_root_can_cancel(client, clock, root, recovery, bound_org):
    assert _recovery_only(client, clock, recovery, KeyPair.generate()).status_code == 202
    for stranger in (recovery, KeyPair.generate()):
        assert signed(client, "POST", f"/v1/orgs/{ORG}/rebind/cancel", stranger, {},
                      clock).status_code == 403
    assert client.get(f"/v1/orgs/{ORG}/rebind").json()["pending"] is not None


def test_an_uncancelled_rebind_completes_after_the_window(app, client, clock, root, recovery, bound_org):
    new_root = KeyPair.generate()
    assert _recovery_only(client, clock, recovery, new_root).status_code == 202
    clock.advance(WINDOW - 10)
    assert _root(app) == root.public_hex
    clock.advance(20)
    # Any read of the organization settles a due rebind.
    assert client.get(f"/v1/orgs/{ORG}/rebind").json()["pending"] is None
    assert _root(app) == new_root.public_hex
    signed(client, "POST", f"/v1/orgs/{ORG}/renew", new_root, {}, clock, expect=200)
    signed(client, "POST", f"/v1/orgs/{ORG}/renew", root, {}, clock, expect=403)
    history = app.state.store.rebind_history(ORG)
    assert history and history[-1]["new_root_pub"] == new_root.public_hex


def test_a_pending_rebind_carries_its_policy_change(app, client, clock, root, recovery, bound_org):
    new_root, new_recovery = KeyPair.generate(), KeyPair.generate()
    assert _recovery_only(client, clock, recovery, new_root, recovery_policy="recovery-key",
                          recovery_pub=new_recovery.public_hex).status_code == 202
    clock.advance(WINDOW + 1)
    client.get(f"/v1/orgs/{ORG}/rebind")
    binding = app.state.store.get_org(ORG)
    assert (binding.root_pub, binding.recovery_pub) == (new_root.public_hex, new_recovery.public_hex)


def test_a_policy_change_in_the_window_voids_the_pending_rebind(app, client, clock, root, recovery, bound_org):
    """The declaration bound the epoch it saw; anything that moves the epoch
    (a /policy update, another rebind) makes it stale, never applied."""
    assert _recovery_only(client, clock, recovery, KeyPair.generate()).status_code == 202
    other = KeyPair.generate()
    rebind_cosigned(client, clock, recovery, root,
                    {"new_root_pub": other.public_hex}, expect=200)
    clock.advance(WINDOW + 1)
    assert client.get(f"/v1/orgs/{ORG}/rebind").json()["pending"] is None
    assert _root(app) == other.public_hex


def test_a_second_recovery_only_rebind_while_one_is_pending_is_refused(client, clock, recovery, bound_org):
    assert _recovery_only(client, clock, recovery, KeyPair.generate()).status_code == 202
    assert _recovery_only(client, clock, recovery, KeyPair.generate()).status_code == 409


def test_a_root_cosigned_rebind_applies_at_once(app, client, clock, root, recovery, bound_org):
    new_root = KeyPair.generate()
    response = rebind_cosigned(client, clock, recovery, root, {"new_root_pub": new_root.public_hex})
    assert response.status_code == 200, response.text
    assert response.json()["root_pub"] == new_root.public_hex
    assert _root(app) == new_root.public_hex


def test_a_cosignature_over_another_transition_is_refused(app, client, clock, root, recovery, bound_org):
    from tools.network.registry.signing import sign_rebind_root_cosig

    binding = app.state.store.get_org(ORG)
    wanted, signed_for = KeyPair.generate(), KeyPair.generate()
    cosig = sign_rebind_root_cosig(root, ORG, signed_for.public_hex, binding.recovery_policy,
                                   binding.recovery_pub, binding.policy_epoch)
    response = signed(client, "POST", f"/v1/orgs/{ORG}/rebind", recovery,
                      {"new_root_pub": wanted.public_hex, "root_cosig": cosig}, clock)
    assert response.status_code == 403
    assert _root(app) == root.public_hex


def test_a_cosignature_is_bound_to_the_epoch(app, client, clock, root, recovery, bound_org):
    """A captured co-signature cannot be replayed after the policy moved."""
    from tools.network.registry.signing import sign_rebind_root_cosig

    binding = app.state.store.get_org(ORG)
    new_root = KeyPair.generate()
    stale = sign_rebind_root_cosig(root, ORG, new_root.public_hex, binding.recovery_policy,
                                   binding.recovery_pub, binding.policy_epoch - 1)
    response = signed(client, "POST", f"/v1/orgs/{ORG}/rebind", recovery,
                      {"new_root_pub": new_root.public_hex, "root_cosig": stale}, clock)
    assert response.status_code == 403
