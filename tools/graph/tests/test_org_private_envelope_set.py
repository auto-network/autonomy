"""The private-group envelope pool as a Settings set (auto-lx8bh,
graph://912cc9da-fb3 §2a, §2(h)): its rows are written unsigned even by a
process holding the organization's delegate, the signing pass leaves them so,
each carries the deletion lock of its epoch, no generic route removes one, a
verified deletion record does, and a non-member's database holds no name the
rows carry.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path

import pytest

from tools.graph import schemas, settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_REVISION
from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_SET_ID as POOL
from tools.graph.tests.settings_signing_harness import (  # noqa: F401 - fixture
    ORG,
    SET_ID,
    _provider_for,
    _rows,
    founded_org,
)
from tools.network.idkit import KeyPair, canonical_json
from tools.network.ledger.store import org_ledger_db_path
from tools.network.storagekit import private_envelope as pe
from tools.network.storagekit import private_pool
from tools.network.storagekit.tests.conftest import World

_SIGNER_COLUMNS = ("signed_at", "signing_key", "signature", "witness", "terminal_persona")


GENESIS = "9e" * 32
_EPOCH = {}


def _minted():
    if "m" not in _EPOCH:
        world = World(member_count=1)
        _EPOCH["m"] = pe.mint_epoch(
            KeyPair.generate(), group_id="ab" * 32,
            recipients=[world.principals[world.member(0).public_hex]["credential"]],
            cited_heads=world.frontier(),
        )
    return _EPOCH["m"]


def _sealed_row() -> bytes:
    return _minted().rows[0]


def _append(sealed=None) -> str:
    return private_pool.append(ORG, sealed or _sealed_row(), roster_key=_minted().roster_key)


def test_the_set_declares_sealed_random_keys_and_its_deletion_lock():
    from tools.graph.schemas.org_private_deletion import PRIVATE_DELETION_SET_ID

    rev = PRIVATE_ENVELOPE_REVISION
    assert schemas.declared_signer(POOL, rev) == "sealed"
    assert schemas.declared_deletion_lock(POOL, rev) == PRIVATE_DELETION_SET_ID
    assert not schemas.declared_permanent(POOL, rev)
    assert schemas.declared_home(POOL) == "organization"
    assert [s.schema_revision for s in schemas.registered_schemas(POOL)] == [rev]
    ct = base64.b64encode(b"x" * 512).decode()
    with pytest.raises(schemas.SchemaValidationError):
        schemas.validate_key(POOL, rev, "release")
    with pytest.raises(schemas.SchemaValidationError):   # not a bucket size
        schemas.validate_payload(POOL, rev, {"ct": base64.b64encode(b"x" * 600).decode(),
                                             "del": "00" * 32})
    with pytest.raises(schemas.SchemaValidationError):   # no deletion lock
        schemas.validate_payload(POOL, rev, {"ct": ct})
    with pytest.raises(schemas.SchemaValidationError):   # nothing beside ciphertext and lock
        schemas.validate_payload(POOL, rev, {"ct": ct, "del": "00" * 32, "g": "release"})


def test_a_pool_row_is_written_unsigned_while_the_delegate_signs_other_rows(founded_org):
    settings_ops.install_signer_provider(_provider_for(founded_org))
    sealed = _sealed_row()
    key = _append(sealed)
    settings_ops.add_setting(SET_ID, 1, "k1", {"label": "one"}, org=ORG)

    [row] = _rows(ORG, POOL)
    assert row["key"] == key and len(key) == 64
    assert all(row[c] is None for c in _SIGNER_COLUMNS), {c: row[c] for c in _SIGNER_COLUMNS}
    [signed] = _rows(ORG, SET_ID)
    assert signed["signature"] and signed["terminal_persona"] == founded_org.member.public_hex
    db = GraphDB(org_ledger_db_path(ORG))
    try:
        assert private_pool.rows(db.conn) == [(key, sealed)]
    finally:
        db.close()


def test_the_signing_pass_leaves_pool_rows_unsigned(founded_org):
    from tools.dashboard import settings_signing_pass

    _append()      # no signer held yet
    settings_ops.add_setting(SET_ID, 1, "k1", {"label": "one"}, org=ORG)
    settings_ops.install_signer_provider(_provider_for(founded_org))

    report = settings_signing_pass.sign_org_store(ORG, apply=True)

    assert report["sealed_tier"] == 1 and report["signed"] == 1
    [row] = _rows(ORG, POOL)
    assert all(row[c] is None for c in _SIGNER_COLUMNS)
    assert _rows(ORG, SET_ID)[0]["signature"]


def test_no_generic_route_removes_hides_or_replaces_a_pool_row(founded_org):
    _append()
    [row] = _rows(ORG, POOL)
    attempts = {
        "remove": lambda: settings_ops.remove_setting(row["id"], org=ORG),
        "deprecate": lambda: settings_ops.deprecate_setting(row["id"], org=ORG),
        "exclude": lambda: settings_ops.exclude_setting(row["id"], org=ORG),
        "override": lambda: settings_ops.override_setting(row["id"], {"ct": row["payload"]}, org=ORG),
    }
    for name, attempt in attempts.items():
        with pytest.raises((PermissionError, ValueError)):
            attempt()
        assert [r["id"] for r in _rows(ORG, POOL)] == [row["id"]], name
        assert [r for r in _rows(ORG, POOL) if r["deprecated"]] == [], name


def test_a_non_members_database_holds_no_name_the_rows_carry(founded_org):
    """Everything a private group would put in the pool, written through the
    real path; then the store's bytes, WAL included, are searched."""
    settings_ops.install_signer_provider(_provider_for(founded_org))
    world = World(member_count=2)
    credentials = [world.principals[world.member(i).public_hex]["credential"] for i in (0, 1)]
    name = "zebra-release-7f3"
    group_id = hashlib.sha256(name.encode()).hexdigest()
    minter = KeyPair.generate()
    first = pe.mint_epoch(minter, group_id=group_id, recipients=credentials[:1],
                          cited_heads=world.frontier())
    epoch = pe.mint_epoch(minter, group_id=group_id, recipients=credentials,
                          cited_heads=world.frontier(), prev=(first.epoch_id, first.roster_key))
    charter = canonical_json({"type": "group.charter", "name": name, "group_id": group_id,
                              "members": [c.persona for c in credentials],
                              "visibility": "private"})
    secret = canonical_json({"set_id": "autonomy.org.vault.audited", "key": "zebra-ghcr-token",
                             "payload": {"value": "zebra-super-secret-value"}})
    rows = list(first.rows) + list(epoch.rows) + [
        pe.seal_under_epoch(pe.LOG_EVENT, epoch.epoch_id, epoch.roster_key, charter),
        pe.seal_under_epoch(pe.CONTENT_OBJECT, epoch.epoch_id, epoch.roster_key, secret),
    ]
    for sealed in rows:
        private_pool.append(ORG, sealed, roster_key=epoch.roster_key)
    GraphDB.close_all_pooled()

    path = Path(org_ledger_db_path(ORG))
    stored = b"".join(p.read_bytes() for p in path.parent.glob(path.name + "*"))
    needles = [name, "zebra", group_id, first.epoch_id, epoch.epoch_id, minter.public_hex,
               "zebra-ghcr-token", "zebra-super-secret-value", '"visibility":"private"']
    needles += [c.persona for c in credentials] + [c.kem_key_id for c in credentials]
    needles += [c.kem_public_key for c in credentials]
    assert len(_rows(ORG, POOL)) == len(rows)
    found = [n for n in needles if n.encode() in stored]
    assert found == []
    # ... and a member still reads it all from those very rows.
    db = GraphDB(path)
    try:
        reader = pe.PoolReader(world.principals[world.member(1).public_hex]["kem_private"])
        bodies = {o.body for o in reader.ingest(private_pool.rows(db.conn))}
    finally:
        db.close()
    assert charter in bodies and secret in bodies


def test_rows_read_back_in_arrival_order(founded_org):
    keys = [_append() for _ in range(3)]
    db = GraphDB(org_ledger_db_path(ORG))
    try:
        assert [k for k, _ in private_pool.rows(db.conn)] == keys
        assert json.loads(db.conn.execute(
            "SELECT payload FROM settings WHERE set_id=?", (POOL,)).fetchone()[0]).keys() \
            == {"ct", "del"}
    finally:
        db.close()


# ── the deletion lock (graph://912cc9da-fb3 §2(h); auto-2yzly) ─────────────


def _pool_payload(key):
    [row] = [r for r in _rows(ORG, POOL) if r["key"] == key]
    return json.loads(row["payload"])


def test_every_row_stores_the_lock_its_epoch_and_key_derive(founded_org):
    keys = [_append() for _ in range(2)]
    locks = [_pool_payload(k)["del"] for k in keys]
    assert locks == [private_pool.deletion_lock(_minted().roster_key, k) for k in keys]
    assert locks[0] != locks[1]          # the row key salts it: no two rows share a lock
    other = os.urandom(32)
    assert private_pool.deletion_lock(other, keys[0]) != locks[0]


def test_a_row_without_a_lock_is_refused_at_write(founded_org):
    ct = base64.b64encode(bytes(512)).decode()
    with pytest.raises(schemas.SchemaValidationError):
        settings_ops.add_setting(POOL, PRIVATE_ENVELOPE_REVISION, private_pool.new_key(),
                                 {"ct": ct}, org=ORG)
    assert _rows(ORG, POOL) == []


def test_the_epochs_key_deletes_a_row_with_a_record_that_outlives_it(founded_org):
    from tools.graph.schemas.org_private_deletion import PRIVATE_DELETION_SET_ID

    key, kept = _append(), _append()
    private_pool.delete_row(ORG, key, roster_key=_minted().roster_key, genesis_id=GENESIS)
    assert [r["key"] for r in _rows(ORG, POOL)] == [kept]
    [record] = _rows(ORG, PRIVATE_DELETION_SET_ID)
    payload = json.loads(record["payload"])
    assert payload["row"] == key
    assert private_pool.verifies(private_pool.deletion_lock(_minted().roster_key, key),
                                 GENESIS, key, payload["sig"])
    # Deleting again writes no second record.
    private_pool.delete_row(ORG, key, roster_key=_minted().roster_key, genesis_id=GENESIS)
    assert len(_rows(ORG, PRIVATE_DELETION_SET_ID)) == 1


def test_another_epochs_key_or_organization_deletes_nothing(founded_org):
    key = _append()
    with pytest.raises(PermissionError):
        private_pool.delete_row(ORG, key, roster_key=os.urandom(32), genesis_id=GENESIS)
    with pytest.raises(PermissionError):     # signed for another organization
        settings_ops.delete_locked_row(POOL, key, org=ORG, genesis_id="77" * 32)
    assert [r["key"] for r in _rows(ORG, POOL)] == [key]


def test_a_record_under_another_records_key_is_refused(founded_org):
    from tools.graph.schemas.org_private_deletion import (
        PRIVATE_DELETION_REVISION,
        PRIVATE_DELETION_SET_ID,
    )

    record = private_pool.sign_deletion(_minted().roster_key, GENESIS, "aa" * 32)
    with pytest.raises(schemas.SchemaValidationError):
        settings_ops.add_setting(PRIVATE_DELETION_SET_ID, PRIVATE_DELETION_REVISION,
                                 "bb" * 32, record, org=ORG)
