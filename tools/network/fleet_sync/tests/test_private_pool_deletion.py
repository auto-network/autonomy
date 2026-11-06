"""Fleet-sync deletion of private-group pool rows (auto-2yzly;
graph://912cc9da-fb3 §2(h), graph://cf0d6b23-7ee §8 "Receivers", TLA+
PrivateSlotSync ``Deliver``).

Between real stores through the real catalog and ``materialize``: a pool row
without its lock is refused; a row's removal is applied only when a deletion
record the receiver admits verifies against the lock the receiver stores; a
record that arrives before its row makes the row's later arrival refused;
and a copy of a deleted row is refused forever.
"""

from __future__ import annotations

import base64
import json
import os
import uuid

import pytest

from tools.graph.schemas.org_private_deletion import (
    PRIVATE_DELETION_REVISION as RECORD_REV,
    PRIVATE_DELETION_SET_ID as RECORDS,
    record_key,
)
from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_REVISION as REV
from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_SET_ID as POOL
from tools.network.fleet_sync import materialize as materialize_module
from tools.network.fleet_sync.tests.test_signed_settings_boundary import (  # noqa: F401 - fixtures
    _exchange,
    _fresh_fold_cache,
    _member,
    _open,
    _quarantine,
    _write_ledger,
    pair,
)
from tools.network.ledger.tests.conftest import Sim
from tools.network.storagekit import private_pool

A, B, C = "a" * 64, "b" * 64, "c" * 64
CT = base64.b64encode(bytes(512)).decode()


@pytest.fixture
def org(pair, monkeypatch):
    """Two stores of one organization, both holding its ledger, the
    unsigned refusal on; returns (a_db, a, b_db, b, sim, R_e)."""
    a_db, a, b_db, b = pair
    sim = Sim()
    _member(sim, "member")
    _write_ledger(a_db, a, 10, sim)
    _write_ledger(b_db, b, 11, sim)
    monkeypatch.setattr(materialize_module, "REQUIRE_SIGNED_ORG_ROWS", True)
    return a_db, a, b_db, b, sim, os.urandom(32)


def _insert(conn, set_id, revision, key, payload):
    conn.execute(
        "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
        " VALUES (?,?,?,?,?,'raw')",
        (str(uuid.uuid4()), set_id, revision, key, json.dumps(payload)),
    )


def _write_row(db, catalog, ts, roster_key, key=None, *, payload=None):
    key = key or private_pool.new_key()
    with catalog.transaction(ts, f"row-{ts}"):
        _insert(db.conn, POOL, REV, key,
                payload or {"ct": CT, "del": private_pool.deletion_lock(roster_key, key)})
    return key


def _remove_row(db, catalog, ts, key):
    with catalog.transaction(ts, f"remove-{ts}"):
        db.conn.execute("DELETE FROM settings WHERE set_id=? AND key=?", (POOL, key))


def _delete(db, catalog, ts, roster_key, genesis, key, *, record_key_=None, revision=RECORD_REV):
    """What private_pool.delete_row does on its writer: the record stored and
    the row removed in ONE transaction. *record_key_* and *revision* forge it."""
    record = private_pool.sign_deletion(roster_key, genesis, key)
    with catalog.transaction(ts, f"delete-{ts}"):
        _insert(db.conn, RECORDS, revision,
                record_key_ or record_key(record["row"], record["sig"]), record)
        db.conn.execute("DELETE FROM settings WHERE set_id=? AND key=?", (POOL, key))


def _pool(db):
    return sorted(r[0] for r in db.conn.execute("SELECT key FROM settings WHERE set_id=?", (POOL,)))


def test_a_pool_row_without_its_lock_is_refused_at_ingest(org):
    a_db, a, b_db, b, _sim, _r = org
    with a.transaction(100, "lockless-100"):
        _insert(a_db.conn, POOL, REV, private_pool.new_key(), {"ct": CT})
    with a.transaction(101, "rev1-101"):
        _insert(a_db.conn, POOL, 1, private_pool.new_key(), {"ct": CT})
    _exchange(a, A, b)
    assert _pool(b_db) == []
    assert ("settings_sealed_row_invalid", 0) in _quarantine(b_db)


def test_a_verified_deletion_reaches_the_other_store(org):
    a_db, a, b_db, b, sim, roster = org
    key = _write_row(a_db, a, 100, roster)
    kept = _write_row(a_db, a, 101, roster)
    _exchange(a, A, b)
    assert _pool(b_db) == sorted([key, kept])

    _delete(a_db, a, 200, roster, sim.genesis_id, key)
    _exchange(a, A, b)

    assert _pool(b_db) == [kept]
    assert b_db.conn.execute("SELECT COUNT(*) FROM settings WHERE set_id=?",
                             (RECORDS,)).fetchone()[0] == 1
    assert _quarantine(b_db) == []


@pytest.mark.parametrize("forger", ["no record", "another epoch", "another organization"])
def test_a_removal_no_record_verifies_deletes_nothing(org, forger):
    a_db, a, b_db, b, sim, roster = org
    key = _write_row(a_db, a, 100, roster)
    _exchange(a, A, b)
    if forger == "no record":
        _remove_row(a_db, a, 200, key)
    else:
        signer = os.urandom(32) if forger == "another epoch" else roster
        genesis = sim.genesis_id if forger == "another epoch" else "77" * 32
        _delete(a_db, a, 200, signer, genesis, key)
    _exchange(a, A, b)

    assert _pool(b_db) == [key]
    assert ("settings_deletion_unverified", 0) in _quarantine(b_db)


@pytest.mark.parametrize("forgery", ["another key", "unknown revision"])
def test_a_record_the_store_would_not_admit_deletes_nothing(org, forgery):
    """A compromised peer sends a VALID signature for row s as a record under
    a key that is not its digest, or at an unregistered revision, together
    with s's removal, in one transaction: s stays."""
    a_db, a, b_db, b, sim, roster = org
    key = _write_row(a_db, a, 100, roster)
    _exchange(a, A, b)
    forged = {"record_key_": "bb" * 32} if forgery == "another key" else {"revision": 7}
    _delete(a_db, a, 200, roster, sim.genesis_id, key, **forged)
    _exchange(a, A, b)

    assert _pool(b_db) == [key]
    assert b_db.conn.execute("SELECT COUNT(*) FROM settings WHERE set_id=?",
                             (RECORDS,)).fetchone()[0] == 0
    assert ("settings_deletion_unverified", 0) in _quarantine(b_db)


def test_a_row_arriving_beside_a_record_the_store_would_not_admit_lands(org):
    a_db, a, b_db, b, sim, roster = org
    key = private_pool.new_key()
    record = private_pool.sign_deletion(roster, sim.genesis_id, key)
    with a.transaction(100, "row-and-forgery-100"):
        _insert(a_db.conn, POOL, REV, key,
                {"ct": CT, "del": private_pool.deletion_lock(roster, key)})
        _insert(a_db.conn, RECORDS, RECORD_REV, "bb" * 32, record)
    _exchange(a, A, b)

    assert _pool(b_db) == [key]


def test_a_record_that_arrives_before_its_row_refuses_the_row(org, tmp_path):
    """C writes a row; A deletes it; B hears A's deletion before C's row."""
    a_db, a, b_db, b, sim, roster = org
    c_db, c = _open(tmp_path / "c.db", C)
    try:
        _write_ledger(c_db, c, 12, sim)
        key = _write_row(c_db, c, 100, roster)
        _exchange(c, C, a)
        _delete(a_db, a, 200, roster, sim.genesis_id, key)

        _exchange(a, A, b)
        assert _pool(b_db) == []
        _exchange(c, C, b)

        assert _pool(b_db) == []
        assert ("settings_row_deleted", 0) in _quarantine(b_db)
    finally:
        c_db.close()


def test_a_copy_of_a_deleted_row_is_refused_forever(org):
    a_db, a, b_db, b, sim, roster = org
    key = _write_row(a_db, a, 100, roster)
    _exchange(a, A, b)
    _delete(a_db, a, 200, roster, sim.genesis_id, key)
    _exchange(a, A, b)
    assert _pool(b_db) == []

    _write_row(a_db, a, 300, roster, key)        # re-injected later, same key and lock
    _exchange(a, A, b)

    assert _pool(b_db) == []
    assert ("settings_row_deleted", 0) in _quarantine(b_db)


def test_a_record_under_another_records_key_is_refused(org):
    a_db, a, b_db, b, sim, roster = org
    key = _write_row(a_db, a, 100, roster)
    record = private_pool.sign_deletion(roster, sim.genesis_id, key)
    with a.transaction(200, "squat-200"):
        _insert(a_db.conn, RECORDS, RECORD_REV, "bb" * 32, record)
    _exchange(a, A, b)
    assert b_db.conn.execute("SELECT COUNT(*) FROM settings WHERE set_id=?",
                             (RECORDS,)).fetchone()[0] == 0
    assert ("settings_sealed_row_invalid", 0) in _quarantine(b_db)
