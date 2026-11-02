"""The private-group envelope pool as a Settings set (auto-lx8bh,
graph://912cc9da-fb3 §2a): its rows are written unsigned even by a process
holding the organization's delegate, the signing pass leaves them so, they are
never removed, and a non-member's database holds no name the rows carry.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path

import pytest

from tools.graph import schemas, settings_ops
from tools.graph.db import GraphDB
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


def _sealed_row() -> bytes:
    world = World(member_count=1)
    epoch = pe.mint_epoch(
        KeyPair.generate(), group_id="ab" * 32,
        recipients=[world.principals[world.member(0).public_hex]["credential"]],
        cited_heads=world.frontier(),
    )
    return epoch.rows[0]


def test_the_set_declares_sealed_permanent_and_random_keys():
    assert schemas.declared_signer(POOL, 1) == "sealed"
    assert schemas.declared_permanent(POOL, 1)
    assert schemas.declared_home(POOL) == "organization"
    with pytest.raises(schemas.SchemaValidationError):
        schemas.validate_key(POOL, 1, "release")
    with pytest.raises(schemas.SchemaValidationError):   # not a bucket size
        schemas.validate_payload(POOL, 1, {"ct": base64.b64encode(b"x" * 600).decode()})
    with pytest.raises(schemas.SchemaValidationError):   # nothing beside the ciphertext
        schemas.validate_payload(POOL, 1, {"ct": base64.b64encode(b"x" * 512).decode(), "g": "release"})


def test_a_pool_row_is_written_unsigned_while_the_delegate_signs_other_rows(founded_org):
    settings_ops.install_signer_provider(_provider_for(founded_org))
    sealed = _sealed_row()
    key = private_pool.append(ORG, sealed)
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

    private_pool.append(ORG, _sealed_row())      # no signer held yet
    settings_ops.add_setting(SET_ID, 1, "k1", {"label": "one"}, org=ORG)
    settings_ops.install_signer_provider(_provider_for(founded_org))

    report = settings_signing_pass.sign_org_store(ORG, apply=True)

    assert report["sealed_tier"] == 1 and report["signed"] == 1
    [row] = _rows(ORG, POOL)
    assert all(row[c] is None for c in _SIGNER_COLUMNS)
    assert _rows(ORG, SET_ID)[0]["signature"]


def test_a_pool_row_is_never_removed_hidden_or_replaced(founded_org):
    private_pool.append(ORG, _sealed_row())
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
        private_pool.append(ORG, sealed)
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
    keys = [private_pool.append(ORG, _sealed_row()) for _ in range(3)]
    db = GraphDB(org_ledger_db_path(ORG))
    try:
        assert [k for k, _ in private_pool.rows(db.conn)] == keys
        assert json.loads(db.conn.execute(
            "SELECT payload FROM settings WHERE set_id=?", (POOL,)).fetchone()[0]).keys() == {"ct"}
    finally:
        db.close()
