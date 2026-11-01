"""A ledger event, once appended, stays part of the organization's fold.

Isolation finding N2: the ledger-event set (``autonomy.org.ledger-event``)
is append-only but not declared permanent, and the fold reads only rows
that are not deprecated. These tests assert the behaviour the operator
expects, against a real founded ledger in a temporary organization store
(real keys, real signed events, the real fold, the real deprecate path and
the real fleet-sync ingest).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path

import pytest

from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.network.fleet_sync.catalog import MutationCatalog
from tools.network.fleet_sync.materialize import LEDGER_EVENT_SET_ID
from tools.network.idkit import KeyPair
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.ledger.settings_bridge import read_event_wires
from tools.network.ledger.store import LedgerStore, org_ledger_db_path
from tools.network.ledger.tests.conftest import Sim
from tools.network.settingskit import authority
from tools.network.storagekit import storage_delegate_scopes

ORG = "anchore"
ORG_UUID = "22222222-2222-4222-8222-222222222222"


class Scenario:
    """A founded organization in which the root granted member C the
    ``admin`` role and then revoked that grant."""

    def __init__(self, org_uuid: str = ORG_UUID):
        self.sim = Sim(org=org_uuid)
        sim = self.sim
        scopes = storage_delegate_scopes(organization_content_domain_id(sim.genesis_id))
        sim.role_define(sim.root, "member", scope_set=scopes, requires="self")
        sim.role_define(sim.root, "admin", scope_set=["role:grant:member"], requires="self")
        self.c = KeyPair.generate()
        sim.claim(sim.invite(sim.root, "member", invite_key=self.c), self.c, self.c)
        self.grant = sim.role_grant(sim.root, self.c, "admin")
        assert "admin" in sim.fold().members[self.c.public_hex].roles
        self.revoke = sim.revoke_event(sim.root, self.grant)
        assert sim.fold().valid[self.revoke] is True
        assert "admin" not in sim.fold().members[self.c.public_hex].roles


def _roles_of(fold, persona: str):
    member = fold.members.get(persona)
    return () if member is None else member.roles


def _row_id(path, event_id: str) -> str:
    conn = sqlite3.connect(path)
    try:
        (row_id,) = conn.execute(
            'SELECT id FROM settings WHERE set_id=? AND "key"=?',
            (LEDGER_EVENT_SET_ID, event_id),
        ).fetchone()
        return row_id
    finally:
        conn.close()


def _fold_of(path):
    conn = sqlite3.connect(path)
    try:
        return authority.store_fold(conn), read_event_wires(conn)
    finally:
        conn.close()


@pytest.fixture
def founded(tmp_path, monkeypatch):
    orgs_dir = tmp_path / "orgs"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("personal", type_="personal", path=orgs_dir / "personal.db").close()
    GraphDB.create_org_db(ORG, root=orgs_dir, org_id=ORG_UUID).close()
    scenario = Scenario()
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        store.append_bundle(list(scenario.sim.ledger.events()))
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(settings_ops, "_UNSIGNED_WARNED", set())
    authority.forget()
    yield scenario
    authority.forget()
    GraphDB.close_all_pooled()


def _deprecate_or_refused(row_id: str) -> bool:
    """Run the real deprecate path; True when it was refused."""
    try:
        settings_ops.deprecate_setting(row_id, org=ORG)
    except settings_ops.ProtectedSettingError:
        return True
    return False


# ── control ───────────────────────────────────────────────────────────────


def test_control_the_stored_revoke_takes_effect_in_the_store_fold(founded):
    """Before anything is deprecated, the store's fold holds the revoke and
    C does not hold the revoked admin role."""
    fold, wires = _fold_of(org_ledger_db_path(ORG))
    assert fold is not None
    assert founded.revoke in wires
    assert "member" in _roles_of(fold, founded.c.public_hex)
    assert "admin" not in _roles_of(fold, founded.c.public_hex)


# ── case 1: local deprecate path ──────────────────────────────────────────


def test_a_ledger_event_once_appended_cannot_be_deprecated_out_of_the_fold(founded):
    """A ledger event, once appended, cannot be deprecated or tombstoned in
    the organization's store: deprecating the revoke's row (the path behind
    POST /api/graph/setting/{id}/deprecate) is refused, or if accepted the
    fold still includes the revoke, so C's grant stays revoked."""
    path = org_ledger_db_path(ORG)
    _deprecate_or_refused(_row_id(path, founded.revoke))
    fold, wires = _fold_of(path)
    assert fold is not None, "the store no longer folds at all"
    assert "admin" not in _roles_of(fold, founded.c.public_hex), (
        "C's revoked admin grant is live again after the revoke row was deprecated"
    )


def test_a_deprecated_revoke_event_remains_readable_by_the_fold(founded):
    """The revoke event stays among the event wires the fold is built from."""
    path = org_ledger_db_path(ORG)
    _deprecate_or_refused(_row_id(path, founded.revoke))
    _fold, wires = _fold_of(path)
    assert founded.revoke in wires, "the revoke event is no longer read by the fold"


# ── case 2: deprecating a non-head event ──────────────────────────────────


def test_deprecating_an_earlier_ledger_event_does_not_stop_the_fold(founded):
    """Deprecating an earlier ledger event does not stop the organization's
    fold from producing a membership: the grant the revoke descends from is
    deprecated, and store_fold still returns a fold (not None)."""
    path = org_ledger_db_path(ORG)
    _deprecate_or_refused(_row_id(path, founded.grant))
    fold, _wires = _fold_of(path)
    assert fold is not None, (
        "store_fold returned None: every signed write to this org is now parked"
    )
    assert "member" in _roles_of(fold, founded.c.public_hex)
    assert "admin" not in _roles_of(fold, founded.c.public_hex)


# ── fleet variant: a deprecated row arriving by sync ──────────────────────


def _open(path: Path, origin: str):
    db = GraphDB(path)
    catalog = MutationCatalog(db.conn, origin)
    catalog.install()
    return db, catalog


def _write_ledger(db, catalog, ts: int, sim: Sim) -> None:
    with catalog.transaction(ts, f"ledger-{ts}"):
        for event in sim.ledger.events():
            db.conn.execute(
                "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
                " VALUES (?,?,?,?,?,?)",
                (str(uuid.uuid4()), LEDGER_EVENT_SET_ID, 1, event.event_id,
                 json.dumps({"wire": event.to_json().decode("utf-8")}), "published"),
            )


def _exchange(src: MutationCatalog, src_origin: str, dst: MutationCatalog) -> None:
    held = dst.origin_watermarks().get(src_origin, 0)
    position: tuple = (held, None)
    while True:
        page = src.next_transactions_for_origin(src_origin, position[0], position[1], limit=50)
        if not page:
            return
        for _ref, _timestamp, transaction_id, items in page:
            dst.apply_remote_batch(items)
            position = (_timestamp, transaction_id)


@pytest.fixture
def pair(tmp_path):
    authority.forget()
    a_db, a = _open(tmp_path / "a.db", "a" * 64)
    b_db, b = _open(tmp_path / "b.db", "b" * 64)
    try:
        yield tmp_path, a_db, a, b_db, b
    finally:
        a_db.close()
        b_db.close()
        authority.forget()


@pytest.mark.parametrize("operation", ["deprecate", "delete"])
def test_a_ledger_event_cannot_be_deprecated_or_tombstoned_by_sync(pair, operation):
    """A ledger event, once appended, cannot be deprecated or tombstoned in
    the organization's store by a row arriving over fleet sync: a peer that
    deprecates (or deletes) the revoke's row and replicates it does not
    revive C's grant on the receiving store."""
    tmp_path, a_db, a, b_db, b = pair
    scenario = Scenario()
    _write_ledger(a_db, a, 10, scenario.sim)
    _write_ledger(b_db, b, 11, scenario.sim)
    # Control: the receiving store folds the revoke.
    fold, wires = _fold_of(tmp_path / "b.db")
    assert fold is not None and scenario.revoke in wires
    assert "admin" not in _roles_of(fold, scenario.c.public_hex)
    # The peer retires the revoke row and the change replicates.
    with a.transaction(100, "retire-revoke"):
        if operation == "deprecate":
            a_db.conn.execute(
                "UPDATE settings SET deprecated=1 WHERE set_id=? AND key=?",
                (LEDGER_EVENT_SET_ID, scenario.revoke),
            )
        else:
            a_db.conn.execute(
                "DELETE FROM settings WHERE set_id=? AND key=?",
                (LEDGER_EVENT_SET_ID, scenario.revoke),
            )
    _exchange(a, "a" * 64, b)
    fold, wires = _fold_of(tmp_path / "b.db")
    assert fold is not None, "the receiving store no longer folds at all"
    assert "admin" not in _roles_of(fold, scenario.c.public_hex), (
        f"C's revoked admin grant is live again on the receiving store after a synced {operation}"
    )
    assert scenario.revoke in wires, "the revoke event is no longer read by the receiving fold"
