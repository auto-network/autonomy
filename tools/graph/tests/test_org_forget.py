"""auto-epr2e: Forget (``graph org remove`` / DELETE /api/orgs/<slug>) on the
operator's two defunct organizations. Removing the org's file used to be the
whole act: nothing kept a copy, and the rows outside the file that exist only
for that org — the personal store's storage-delegate index and its vault key,
this machine's serving credential — were silently left behind.

Forget now copies the file beside itself first, reports every such row, and
removes them only when asked ``everywhere`` (the personal rows replicate
through fleet sync to every machine of the operator).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools import data_paths
from tools.graph import org_ops, settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.machine_serve_cert import MACHINE_SERVE_CERT_SET_ID
from tools.graph.schemas.machine_vault import MACHINE_VAULT_AUDITED_SET_ID
from tools.graph.schemas.network_identity import (
    NETWORK_BINDING_SET_ID,
    NETWORK_STORAGE_DELEGATE_SET_ID,
)
from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID

GENESIS = "ab" * 32
ORG_UUID = "6f1c2a8e-1d3b-4c5a-9e7f-0a1b2c3d4e5f"


@pytest.fixture
def orgs_root(tmp_path, monkeypatch):
    root = tmp_path / "orgs"
    root.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.close_all_pooled()
    data_paths._LEGACY_STORE_CLASSIFICATION.clear()
    yield root
    GraphDB.close_all_pooled()


class _Stores:
    """The personal and machine stores' rows, by (store, set_id, key)."""

    def __init__(self):
        self.rows = {}
        self.removed = []

    def put(self, store, set_id, key, payload=None):
        self.rows[(store, set_id, key)] = {"id": f"{store}:{set_id}:{key}", "payload": payload or {}}

    @staticmethod
    def _store(org):
        return "personal" if org is None else org

    def read_set_key(self, set_id, key, *, org):
        return self.rows.get((self._store(org), set_id, key))

    def read_set(self, set_id, *, org, key_prefix=None):
        return [SimpleNamespace(key=k, id=row["id"])
                for (store, s, k), row in sorted(self.rows.items())
                if store == self._store(org) and s == set_id and k.startswith(key_prefix or "")]

    def remove_setting(self, setting_id, *, org):
        for address, row in list(self.rows.items()):
            if row["id"] == setting_id and address[0] == self._store(org):
                del self.rows[address]
                self.removed.append(setting_id)
                return
        raise LookupError(setting_id)


@pytest.fixture
def stores(monkeypatch):
    fake = _Stores()
    for name in ("read_set_key", "read_set", "remove_setting"):
        monkeypatch.setattr(settings_ops, name, getattr(fake, name))
    fake.put("personal", NETWORK_STORAGE_DELEGATE_SET_ID, GENESIS, {"key_reference": "delegate.boatlore"})
    fake.put("personal", VAULT_AUDITED_SET_ID, "delegate.boatlore")
    fake.put("machine", MACHINE_SERVE_CERT_SET_ID, ORG_UUID)
    fake.put("machine", MACHINE_VAULT_AUDITED_SET_ID, f"serving-key.{ORG_UUID}.{'cd' * 32}")
    # Another org's rows, and one unrelated to any org, are never touched.
    fake.put("personal", NETWORK_STORAGE_DELEGATE_SET_ID, "ef" * 32, {"key_reference": "delegate.other"})
    fake.put("machine", MACHINE_VAULT_AUDITED_SET_ID, "serving-key.other-uuid.00")
    return fake


def _boatlore(orgs_root, monkeypatch):
    GraphDB.create_org_db("boatlore").close()
    GraphDB.close_all_pooled()
    monkeypatch.setattr(org_ops, "_org_identity", lambda path: (GENESIS, [ORG_UUID]), raising=False)
    return orgs_root / "boatlore.db"


OWN = [
    ("personal", NETWORK_STORAGE_DELEGATE_SET_ID, GENESIS),
    ("personal", VAULT_AUDITED_SET_ID, "delegate.boatlore"),
    ("machine", MACHINE_SERVE_CERT_SET_ID, ORG_UUID),
    ("machine", MACHINE_VAULT_AUDITED_SET_ID, f"serving-key.{ORG_UUID}.{'cd' * 32}"),
]


def test_forget_keeps_a_copy_and_reports_what_it_left(orgs_root, monkeypatch, stores):
    path = _boatlore(orgs_root, monkeypatch)
    report = org_ops.remove_org("boatlore")

    assert not path.exists()
    backup = orgs_root / report.backup.rsplit("/", 1)[-1]
    assert backup.name.startswith("boatlore.db.forgotten-") and backup.exists()
    conn = sqlite3.connect(str(backup))
    try:
        assert conn.execute("SELECT slug FROM orgs").fetchone()[0] == "boatlore"
    finally:
        conn.close()
    assert "boatlore" not in [o.slug for o in org_ops.list_orgs()]   # the copy is no org

    assert [(r.store, r.set_id, r.key, r.removed) for r in report.leftovers] == \
        [(*own, False) for own in OWN]
    assert stores.removed == []                                     # left, not removed
    assert json.loads(json.dumps(report.to_dict()))["leftovers"][0]["store"] == "personal"


def test_forget_everywhere_removes_the_orgs_own_rows_and_nothing_else(orgs_root, monkeypatch, stores):
    _boatlore(orgs_root, monkeypatch)
    report = org_ops.remove_org("boatlore", everywhere=True)

    assert all(r.removed for r in report.leftovers)
    assert sorted(stores.removed) == sorted(f"{s}:{set_id}:{key}" for s, set_id, key in OWN)
    assert sorted(stores.rows) == [
        ("machine", MACHINE_VAULT_AUDITED_SET_ID, "serving-key.other-uuid.00"),
        ("personal", NETWORK_STORAGE_DELEGATE_SET_ID, "ef" * 32),
    ]


def test_the_orgs_identity_is_read_from_its_own_file(orgs_root):
    GraphDB.create_org_db("boatlore").close()
    GraphDB.close_all_pooled()
    path = orgs_root / "boatlore.db"
    conn = sqlite3.connect(str(path))
    try:
        conn.execute(
            "INSERT INTO settings(id, set_id, schema_revision, key, payload, publication_state, "
            "created_at, updated_at) VALUES('b1', ?, 2, 'auto.network', ?, 'raw', 'now', 'now')",
            (NETWORK_BINDING_SET_ID, json.dumps({"org_uuid": ORG_UUID})),
        )
        conn.commit()
    finally:
        conn.close()
    assert org_ops._org_identity(path) == (None, [ORG_UUID])   # never founded: no genesis


def test_the_backup_is_the_shared_verified_snapshot_and_keeps_the_files_mode(orgs_root, monkeypatch, stores):
    """The copy is tools/sqlite_snapshot's: verified, and as private as the
    store it copies (an org file may be 0600)."""
    path = _boatlore(orgs_root, monkeypatch)
    path.chmod(0o600)
    report = org_ops.remove_org("boatlore")
    assert (Path(report.backup).stat().st_mode & 0o777) == 0o600


def test_serving_keys_are_found_by_the_schemas_prefix(orgs_root, monkeypatch, stores):
    """The machine-vault row names come from the schema
    (machine_vault.SERVING_KEY_PREFIX), not a copy of it."""
    from tools.graph.schemas import machine_vault

    _boatlore(orgs_root, monkeypatch)
    monkeypatch.setattr(machine_vault, "SERVING_KEY_PREFIX", "sk.")
    stores.put("machine", MACHINE_VAULT_AUDITED_SET_ID, f"sk.{ORG_UUID}.{'cd' * 32}")
    report = org_ops.remove_org("boatlore")
    assert [r.key for r in report.leftovers if r.set_id == MACHINE_VAULT_AUDITED_SET_ID] == \
        [f"sk.{ORG_UUID}.{'cd' * 32}"]


def _fleet_sync_prepared(path):
    """The shape Home's org files have: fleet sync's catalog migration adds
    an expression index over fleet_sha256_text() (fleet_sync/streaming.py)."""
    db = GraphDB(path)
    try:
        db.migrate_fleet_sync_catalog("ab" * 32)
        assert db.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE sql LIKE '%fleet_sha256_text%'").fetchone()
    finally:
        db.close()
    GraphDB.close_all_pooled()


def test_forget_backs_up_a_fleet_sync_prepared_org(orgs_root, monkeypatch, stores):
    """Home, 2026-11-21 20:20Z: both forced forgets answered HTTP 500,
    "could not snapshot SQLite store /app/data/orgs/boatlore.db: unknown
    function: fleet_sha256_text()". The copy's integrity_check ran without
    the app's SQL functions, and the failed copy was left beside the store."""
    path = _boatlore(orgs_root, monkeypatch)
    _fleet_sync_prepared(path)
    report = org_ops.remove_org("boatlore")
    assert not path.exists() and Path(report.backup).exists()


def test_a_copy_that_does_not_verify_is_removed(tmp_path, monkeypatch):
    from tools import sqlite_snapshot

    source = tmp_path / "store.db"
    sqlite3.connect(str(source)).close()

    class _Refusing(sqlite3.Connection):
        def execute(self, sql, *a):
            if sql.startswith("PRAGMA integrity_check"):
                return super().execute("SELECT 'page 2: corrupt'")
            return super().execute(sql, *a)

    real_connect = sqlite3.connect
    monkeypatch.setattr(sqlite_snapshot.sqlite3, "connect",
                        lambda target, **kw: real_connect(target, factory=_Refusing, **kw)
                        if str(target).endswith("copy.db") else real_connect(target, **kw))
    with pytest.raises(sqlite_snapshot.SnapshotError, match="integrity check failed"):
        sqlite_snapshot.snapshot(source, tmp_path / "copy.db")
    assert not (tmp_path / "copy.db").exists()
