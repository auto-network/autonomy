"""A same-root reclaim of an expired binding keeps the organization (auto-0ss7w).

Since a different root is refused even after expiry, a reclaim is always the
organization's own root coming back. It used to delete the org's links,
revocations and used-assertion nonces as though a stranger had taken the
UUID, and to replace the recovery policy with whatever the registration
carried — bypassing the old recovery key's co-signature that /policy requires.

Rule (ruled 2026-11-21): a same-root reclaim keeps links, revocations,
used-assertion nonces, the existing recovery policy and the binding's
generation; only the expiry moves.
"""

from __future__ import annotations

from .conftest import DAY, ORG, mint_link, register


def _count(store, table: str) -> int:
    return store._conn.execute(
        f"SELECT COUNT(*) FROM {table} WHERE org_uuid = ?", (ORG,)).fetchone()[0]


def _seed_state(store, now: int) -> None:
    store._conn.execute(
        "INSERT INTO consumed_assertions (nonce, org_uuid, expires_at) VALUES (?, ?, ?)",
        ("ab" * 16, ORG, now + 365 * DAY))
    store._conn.execute(
        "INSERT INTO revocations (org_uuid, revoked_key_id, record, expires_at)"
        " VALUES (?, ?, ?, ?)",
        (ORG, "cd" * 16, "{}", now + 365 * DAY))
    store._conn.commit()


def _expire_and_reclaim(client, clock, root, **policy):
    clock.advance(31 * DAY)
    reclaimed = register(client, clock, root, **policy)
    assert reclaimed.status_code == 201, reclaimed.text
    assert reclaimed.json()["outcome"] == "reclaimed_expired"
    return reclaimed.json()


def test_reclaim_by_the_same_root_keeps_links_revocations_and_nonces(
        app, client, clock, root, recovery):
    store = app.state.store
    register(client, clock, root, policy="recovery-key", recovery_pub=recovery.public_hex)
    token = mint_link(client, clock, root)["token"]
    _seed_state(store, clock.now)
    before = {t: _count(store, t) for t in ("links", "revocations", "consumed_assertions")}
    assert all(before.values()), before

    _expire_and_reclaim(client, clock, root, policy="recovery-key",
                        recovery_pub=recovery.public_hex)

    assert store.get_link(token) is not None
    assert {t: _count(store, t) for t in before} == before
    # A spent assertion stays spent: deleting nonces would reopen replay.
    assert store.assertion_consumed("ab" * 16)


def test_reclaim_keeps_the_binding_generation(app, client, clock, root):
    first = register(client, clock, root).json()
    reclaimed = _expire_and_reclaim(client, clock, root)
    assert reclaimed["binding_generation"] == first["binding_generation"]
    assert reclaimed["expires_at"] > first["expires_at"]


def test_reclaim_cannot_remove_the_recovery_key(app, client, clock, root, recovery):
    """Removing recovery needs the old recovery key's co-signature (/policy);
    a reclaim signed by the root alone keeps the existing policy."""
    register(client, clock, root, policy="recovery-key", recovery_pub=recovery.public_hex)
    reclaimed = _expire_and_reclaim(client, clock, root, policy="none")
    assert reclaimed["recovery_policy"] == {
        "mode": "recovery-key", "recovery_pub": recovery.public_hex}
    binding = app.state.store.get_org(ORG)
    assert binding.recovery_policy == "recovery-key"
    assert binding.recovery_pub == recovery.public_hex


def test_reclaim_cannot_swap_the_recovery_key(app, client, clock, root, recovery):
    from tools.network.idkit import KeyPair

    register(client, clock, root, policy="recovery-key", recovery_pub=recovery.public_hex)
    other = KeyPair.generate()
    _expire_and_reclaim(client, clock, root, policy="recovery-key",
                        recovery_pub=other.public_hex)
    assert app.state.store.get_org(ORG).recovery_pub == recovery.public_hex


def test_a_different_root_still_cannot_reclaim(client, clock, root):
    from tools.network.idkit import KeyPair

    register(client, clock, root)
    clock.advance(31 * DAY)
    assert register(client, clock, KeyPair.generate()).status_code == 409
