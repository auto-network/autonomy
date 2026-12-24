"""Personal decryption keys survive graceful reload through the RAM carrier.

Personal values need only the audited recipient; organization KEM keys ride
their own carrier. Neither requires a signing delegate.
"""

from __future__ import annotations

import pytest

from tools.dashboard import unlock_routes as u
from tools.graph import settings_ops
from tools.network.idkit import KeyPair
from tools.network.storagekit.memory_cache import assert_memory_backed as real_memory_guard


@pytest.fixture(autouse=True)
def _ramfs(tmp_path, monkeypatch):
    # A temp dir stands in for the ramfs key cache; neuter the ramfs guard so
    # the test runs headless (the guard itself is covered by memory_cache).
    monkeypatch.setenv("AUTONOMY_KEYCACHE_MOUNT", str(tmp_path))
    # Organization restore resolves stores under the data root; point it at
    # a temp tree.
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(
        "tools.network.storagekit.memory_cache.assert_memory_backed",
        lambda *a, **k: None,
    )
    monkeypatch.setattr(u, "_personal_member", lambda: object())  # set up
    u._VAULT_CACHE.clear()
    settings_ops.set_personal_delegate_audited_key(None)
    with _vault_store() as store:  # as a sign-in with the key "d…" does
        store.put_delegate_audited_recipient(_public("d" * 64))
    yield
    u._VAULT_CACHE.clear()
    settings_ops.set_personal_delegate_audited_key(None)


def test_a_crash_leaves_nothing_and_boots_locked(monkeypatch):
    # No warm cache (a locked or crashed process): nothing is written, and a
    # boot finds nothing to restore — the vault stays locked.
    assert u.save_vault_across_hot_reload() is False
    assert u.restore_vault_across_hot_reload() is False


def test_a_signing_key_without_a_personal_recipient_is_not_a_warm_vault(tmp_path, monkeypatch):
    # An organization signing key is not a personal decryption recipient.
    u._VAULT_CACHE["delegate"] = KeyPair.generate()
    assert u.save_vault_across_hot_reload() is False
    assert u._keycache_read("vault.hotreload.delegate") is None
    assert u._keycache_read(u._HOTRELOAD_KEM) is None


def _snapshot(private_hex="d" * 64):
    u._VAULT_CACHE["audited_delegate"] = private_hex
    assert u.save_vault_across_hot_reload() is True
    u._VAULT_CACHE.clear()  # the process ends
    settings_ops.set_personal_delegate_audited_key(None)


def _vault_store():
    from tools.graph.schemas.vault_policy_class import VAULT_POLICY_CLASS_SET_ID
    from tools.vault.key_holder import _scoped_db
    from tools.vault.store import VaultStore

    return VaultStore(_scoped_db(VAULT_POLICY_CLASS_SET_ID, None))


def _public(private_hex):
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    return X25519PrivateKey.from_private_bytes(bytes.fromhex(private_hex)).public_key().public_bytes_raw().hex()


def _kept():
    return u._keycache_read(u._HOTRELOAD_AUDITED_DELEGATE) is not None


def test_a_new_dashboard_does_not_take_over_an_erased_ones_keys(monkeypatch, caplog):
    """The key cache outlives the volumes. After the install guide's reset the
    new dashboard found the erased one's key there, published it as its own,
    and refused every identity somebody then tried to create."""
    _snapshot()
    with _vault_store() as store, store.db:
        store.db.execute("DELETE FROM delegate_recipients")
    monkeypatch.setattr(u, "_personal_member", lambda: None)
    assert u.restore_vault_across_hot_reload() is False
    assert "left alone" in caplog.text
    assert settings_ops._personal_delegate_audited_key is None
    assert u._published_audited_recipient() is None
    # An identity without a stored recipient: still not this dashboard's.
    monkeypatch.setattr(u, "_personal_member", lambda: object())
    assert u.restore_vault_across_hot_reload() is False
    assert u._published_audited_recipient() is None and _kept()
    # Somebody sets it up; the next process finds the old key and discards it.
    with _vault_store() as store:
        store.put_delegate_audited_recipient(_public("e" * 64))
    assert u.restore_vault_across_hot_reload() is False
    assert "belong to another identity" in caplog.text
    assert not _kept()
    assert settings_ops._personal_delegate_audited_key is None


def test_the_same_identitys_keys_are_restored():
    _snapshot()
    assert u.restore_vault_across_hot_reload() is True
    assert settings_ops._personal_delegate_audited_key == "d" * 64


@pytest.mark.parametrize("revision,payload,restored", [
    (99, "{}", True),       # written by a newer version: still an identity
    (1, '"broken"', False),  # looks like none: the keys are not used, and stay
])
def test_an_identity_row_this_code_does_not_understand_does_not_cost_the_keys(
        monkeypatch, revision, payload, restored):
    import sqlite3

    from tools.dashboard import identity_routes
    from tools.graph.schemas.personal_identity import PERSONAL_IDENTITY_SET_ID

    monkeypatch.setattr(u, "_personal_member", identity_routes._personal_member)
    with settings_ops.identity_write_context():
        settings_ops.upsert_by_key("autonomy.user", 1, "default", {
            "display_name": "Alex", "updated_at": "2026-12-23T07:40:00Z"}, org=None)
    db = settings_ops._open_read(None, PERSONAL_IDENTITY_SET_ID)
    path = db.conn.execute("PRAGMA database_list").fetchone()[2]
    db.close()
    with sqlite3.connect(path) as conn:
        assert conn.execute("UPDATE settings SET set_id=?, schema_revision=?, payload=?"
                            " WHERE set_id='autonomy.user'",
                            (PERSONAL_IDENTITY_SET_ID, revision, payload)).rowcount == 1
    assert (identity_routes._personal_member() is not None) is restored
    _snapshot()
    assert u.restore_vault_across_hot_reload() is restored
    assert _kept() is not restored


def test_a_store_that_cannot_be_read_does_not_cost_the_keys(monkeypatch):
    _snapshot()

    def unreadable():
        raise RuntimeError("database is locked")
    monkeypatch.setattr(u, "_published_audited_recipient", unreadable)
    assert u.restore_vault_across_hot_reload() is False
    assert _kept()


def test_personal_recipient_alone_survives_reload(tmp_path, monkeypatch, caplog):
    """Personal vaults have no ledger, signing delegate, or generation KEM."""
    import logging

    u._VAULT_CACHE["audited_delegate"] = "d" * 64
    assert u.save_vault_across_hot_reload() is True
    u._VAULT_CACHE.clear()  # the reload: the in-memory cache dies
    with caplog.at_level(logging.INFO, logger=u.logger.name):
        assert u.restore_vault_across_hot_reload() is True

    # A successful re-warm announces itself, so a "cold key" diagnosis can be
    # checked against whether a hot-reload actually succeeded (no false positive).
    assert any(
        "keys successfully hot-reloaded" in r.getMessage()
        for r in caplog.records
    )
    assert settings_ops._personal_delegate_audited_key == "d" * 64
    assert u._VAULT_CACHE.get("audited_delegate") == "d" * 64
    assert "delegate" not in u._VAULT_CACHE

    # The snapshot files are consumed on load — nothing lingers on ramfs.
    assert u._keycache_read("vault.hotreload.delegate") is None
    assert u._keycache_read(u._HOTRELOAD_KEM) is None
    assert u._keycache_read(u._HOTRELOAD_AUDITED_DELEGATE) is None


def test_org_map_survives_when_one_org_cannot_be_resolved(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from tools.graph import org_ops
    import json
    u._VAULT_CACHE['audited_delegate'] = 'd' * 64
    keys = {'a' * 64: {'b' * 64: 'c' * 64}, 'e' * 64: {'f' * 64: '1' * 64}}
    u._VAULT_CACHE['organization_kem_keys'] = keys
    monkeypatch.setattr(org_ops, 'list_orgs', lambda: [SimpleNamespace(slug='unavailable')])
    assert u.save_vault_across_hot_reload()
    assert json.loads(u._keycache_read(u._HOTRELOAD_ORGANIZATION_KEM)) == keys
    u._VAULT_CACHE.clear()
    assert u.restore_vault_across_hot_reload()
    assert settings_ops._personal_delegate_audited_key == 'd' * 64
    assert u._VAULT_CACHE['organization_kem_keys'] == keys
    assert u._VAULT_CACHE['cache'].secrets == {}  # No grants yet is normal.
    assert not (tmp_path / 'orgs/unavailable.db').exists()
    assert u._keycache_read(u._HOTRELOAD_ORGANIZATION_KEM) is None


def test_malformed_org_entry_does_not_erase_personal_or_healthy_key(monkeypatch):
    import json
    from tools.graph import org_ops
    monkeypatch.setattr(org_ops, 'list_orgs', lambda: [])
    u._VAULT_CACHE['audited_delegate'] = 'd' * 64
    u._VAULT_CACHE['organization_kem_keys'] = {'a' * 64: {'b' * 64: 'c' * 64}}
    assert u.save_vault_across_hot_reload()
    u._keycache_write(u._HOTRELOAD_ORGANIZATION_KEM, json.dumps({
        'bad-scope': {}, 'a' * 64: {'b' * 64: 'c' * 64, 'f' * 64: 'bad-private'},
    }).encode())
    u._VAULT_CACHE.clear()
    assert u.restore_vault_across_hot_reload()
    assert settings_ops._personal_delegate_audited_key == 'd' * 64
    assert u._VAULT_CACHE['organization_kem_keys'] == {'a' * 64: {'b' * 64: 'c' * 64}}


def test_org_key_snapshot_refuses_disk_with_real_memory_guard(tmp_path, monkeypatch):
    monkeypatch.setattr('tools.network.storagekit.memory_cache.assert_memory_backed', real_memory_guard)
    u._VAULT_CACHE['audited_delegate'] = 'd' * 64
    u._VAULT_CACHE['organization_kem_keys'] = {'a' * 64: {'b' * 64: 'c' * 64}}
    assert not u.save_vault_across_hot_reload()
    assert not list(tmp_path.glob('vault.hotreload.*'))


def test_one_org_store_failure_does_not_block_another_org_restore(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from tools.graph import org_ops
    from tools.vault.tests.test_unlock import _one_grant
    grant, private, descriptor, secret = _one_grant()
    u._VAULT_CACHE['audited_delegate'] = 'd' * 64
    u._VAULT_CACHE['organization_kem_keys'] = {
        descriptor.genesis_id: {grant.recipient_kem_key_id: private}}
    assert u.save_vault_across_hot_reload()
    u._VAULT_CACHE.clear()
    monkeypatch.setattr(u, '_ensure_sealed_settings_pepper', lambda: None)
    monkeypatch.setattr(org_ops, 'list_orgs', lambda: [
        SimpleNamespace(slug='broken'), SimpleNamespace(slug='healthy')])
    for slug in ('broken', 'healthy'):
        (tmp_path / 'orgs' / f'{slug}.db').touch()
    class Ledger:
        def __init__(self, path): self.ledger = SimpleNamespace(genesis_id=descriptor.genesis_id)
        def __enter__(self): return self
        def __exit__(self, *_): pass
    class Store:
        def __init__(self, path):
            if 'broken' in str(path): raise ValueError('unavailable org store')
        def __enter__(self): return self
        def __exit__(self, *_): pass
        states = {descriptor.state_id: descriptor}
        def accepted_grants(self): return (grant,)
    # Loaded now for the first time, this one would keep the stand-ins for good.
    import tools.vault.private_domain  # noqa: F401
    monkeypatch.setattr('tools.network.ledger.LedgerStore', Ledger)
    monkeypatch.setattr('tools.network.storagekit.keycontrol.KeyControlStore', Store)
    # The placeholder grant has no ledger; acceptance has its own tests (N10).
    from tools.vault import unlock as vault_unlock
    monkeypatch.setattr(u, '_fold_for', lambda slug: (None, None, None))
    monkeypatch.setattr(vault_unlock, '_admissible', lambda *_: True)
    assert u.restore_vault_across_hot_reload()
    assert settings_ops._personal_delegate_audited_key == 'd' * 64
    assert u._VAULT_CACHE['cache'].secrets == {descriptor.state_id: secret}
