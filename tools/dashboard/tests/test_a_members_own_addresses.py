"""What a member publishes from their computers is decided by their own rows:
another member's row for the same address changes nothing there, and a target
of theirs that names this computer isn't one.

The store, the ledger, the signatures and the rule for arriving rows are the
real ones; only who and where this computer is, is said."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from tools.dashboard import service_publication as sp
from tools.dashboard import web_gateway_supervisor as gateway
from tools.dashboard.plugins.fleet.entrypoints import serve_icon
from tools.graph import org_ops, settings_ops
from tools.graph.db import GraphDB
from tools.network.fleet_sync.materialize import _judge_settings_row
from tools.network.fleet_sync.tests.test_signed_settings_boundary import (
    _delegate, _event_rows, _member, _signed_row,
)
from tools.network.ledger.tests.conftest import Sim
from tools.network.settingskit.authority import store_fold

ORG = "alpha"
HERE, SECOND, THEIRS = "aa" * 32, "bb" * 32, "cc" * 32
STAMP = "2026-12-29T10:00:00.000Z"
COLUMNS = ("id,set_id,schema_revision,key,payload,publication_state,deprecated,successor_id,"
           "signed_at,signing_key,signature,witness,terminal_persona")


def _target(machine=HERE, session="auto-1", port=8000, access="personal"):
    return {"kind": "session", "machine_id": machine, "session_id": session, "container_id": "c" * 64,
            "port": port, "access_mode": access, "created_at": STAMP, "updated_at": STAMP}


@pytest.fixture
def org(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db(ORG).close()
    sim = Sim()
    ann, bob = _member(sim, "member"), _member(sim, "member")
    keys = {p.public_hex: _delegate(sim, p) for p in (ann, bob)}
    this = SimpleNamespace(sim=sim, ann=ann.public_hex, bob=bob.public_hex, me=ann.public_hex,
                           here=HERE, at=int(time.time() * 1000) - 60_000)
    monkeypatch.setattr(org_ops, "persona_pub_for_org",
                        lambda genesis: this.me if genesis == sim.genesis_id else None)
    monkeypatch.setattr(sp, "_read_local_machine_id", lambda: this.here)

    def db():
        return GraphDB(tmp_path / f"{ORG}.db")

    store = db()
    store.conn.executemany(f"INSERT INTO settings({','.join(COLUMNS.split(',')[:6])}) VALUES(?,?,?,?,?,?)",
                           list(_event_rows(sim)))
    store.conn.commit()
    store.close()

    def write(who, set_id, key, payload, revision=1):
        """*who*'s newest row, as it stands in every member's store once their
        computer has it; the rule for arriving rows is asked about it."""
        this.at += 1
        row = dict(zip(COLUMNS.split(","), _signed_row(
            sim.genesis_id, keys[who], who, payload, this.at, set_id=set_id, key=key)))
        row.update(schema_revision=2 if set_id == sp.SERVICE_TARGET_SET_ID else revision, publication_state="raw")
        store = db()
        try:
            assert _judge_settings_row(store.conn, row, store_fold(store.conn)) is None
            store.conn.execute("DELETE FROM settings WHERE set_id=? AND key=? AND terminal_persona=?",
                               (set_id, key, who))
            store.conn.execute(f"INSERT INTO settings({COLUMNS}) VALUES({','.join('?' * 13)})", tuple(row.values()))
            store.conn.commit()
        finally:
            store.close()

    def gone(who):
        store = db()
        store.conn.execute("DELETE FROM settings WHERE terminal_persona=?", (who,))
        store.conn.commit()
        store.close()

    def reservation(who, app="notes", state="active", zone=None):
        key = sp.zone_reservation_key(zone, app) if zone else sp.reservation_key(who, app)
        this.write(who, sp.NAMESPACE_RESERVATION_SET_ID, key, {
            "persona_pub": who, "app_label": app, "state": state, "created_at": STAMP, "updated_at": STAMP,
            **({"zone": zone} if zone else {"persona_label": sp.normalize_persona_label("", who)})})
        return key

    this.write, this.gone, this.reservation = write, gone, reservation
    this.target = lambda who, key, **what: write(who, sp.SERVICE_TARGET_SET_ID, key, _target(**what))
    yield this
    GraphDB.close_all_pooled()


def _seen(key):
    """The address as each reader has it: the list, by its id, the gateway."""
    listed = [t for t in sp.list_service_targets(ORG) if t["reservation_id"] == key]
    one = sp._target_member_by_key(ORG, key)
    if not listed:
        assert one is None and key not in gateway._local_reservation_ids(ORG)
        return None
    assert sp.target_projection(key, one.payload) == listed[0]
    return listed[0]["session_id"], listed[0]["port"], listed[0]["access_mode"], \
        key in gateway._local_reservation_ids(ORG)


def test_an_address_stays_as_its_member_set_it(org):
    key = org.reservation(org.ann)
    org.target(org.ann, key)
    before = _seen(key)
    assert before == ("auto-1", 8000, "personal", True)
    org.target(org.bob, key, session="auto-2", port=9000, access="public")
    assert _seen(key) == before
    org.target(org.bob, key, machine=THEIRS)                 # nor is it taken to another computer
    assert _seen(key) == before
    org.gone(org.bob)
    assert _seen(key) == before


def test_a_target_of_another_member_that_names_this_computer_is_none(org):
    key = org.reservation(org.bob)
    org.target(org.bob, key, access="public")
    assert _seen(key) is None
    assert serve_icon._active_links(ORG, ["auto-1"]) == []
    org.here = THEIRS                                         # seen as any address of the organization elsewhere
    assert _seen(key) == ("auto-1", 8000, "public", False)


def test_the_members_other_computer_changes_it(org):
    key = org.reservation(org.ann)
    org.target(org.ann, key)
    org.target(org.bob, key, access="public")
    org.target(org.ann, key, machine=SECOND, port=8001)       # signed on Ann's second computer
    assert _seen(key) == ("auto-1", 8001, "personal", False)


def test_a_paused_or_released_address_is_not_opened_again_by_another_member(org):
    for state, zone in (("paused", None), ("released", None), ("paused", "apps.example.org")):
        key = org.reservation(org.ann, app="docs", state=state, zone=zone)
        org.write(org.bob, sp.NAMESPACE_RESERVATION_SET_ID, key,
                  {**sp._member_by_key(ORG, key).payload, "state": "active"})
        assert sp._member_by_key(ORG, key).payload["state"] == state
        assert {r["reservation_id"]: r["state"] for r in sp.list_reservations(ORG)}[key] == state
        with pytest.raises(sp.ServicePublicationError):
            sp._reservation_for_target(ORG, key, serving=True)


def test_an_address_in_the_organizations_zone_may_be_reserved_by_one_and_served_by_another(org):
    key = org.reservation(org.bob, zone="apps.example.org")
    org.target(org.ann, key)
    assert sp._reservation_for_target(ORG, key, serving=True).payload["persona_pub"] == org.bob
    assert _seen(key) == ("auto-1", 8000, "personal", True)


def test_another_members_layer_on_top_changes_nothing(org):
    key = org.reservation(org.ann)
    org.target(org.ann, key)
    held = sp._target_member_by_key(ORG, key)
    db = settings_ops._open(ORG)
    try:
        for column, payload in (("supersedes", {"access_mode": "public"}), ("excludes", {})):
            db.conn.execute(
                "INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state,signed_at,signing_key,"
                f"signature,{column},terminal_persona) VALUES(?,?,2,?,?,'raw',1,'k','s',?,?)",
                (column, sp.SERVICE_TARGET_SET_ID, key, json.dumps(payload), held.id, org.bob))
        db.conn.commit()
    finally:
        db.close()
    assert _seen(key) == ("auto-1", 8000, "personal", True)


def test_a_row_without_a_signature_is_this_members(org):
    key = org.reservation(org.ann)
    db = settings_ops._open(ORG)
    try:
        db.conn.execute(
            "INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state) VALUES('old',?,2,?,?,'raw')",
            (sp.SERVICE_TARGET_SET_ID, key, json.dumps(_target())))
        db.conn.commit()
    finally:
        db.close()
    org.target(org.bob, key, access="public")
    assert _seen(key) == ("auto-1", 8000, "personal", True)


def test_who_wrote_a_row_goes_to_no_reader_outside(org):
    key = org.reservation(org.ann)
    found = settings_ops.read_owned_set(sp.NAMESPACE_RESERVATION_SET_ID, org=ORG).members[0]
    assert found.key == key and found.terminal_persona == org.ann
    assert "terminal_persona" not in found.to_dict()
    assert "terminal_persona" not in settings_ops._serialize_member(found)


def test_a_computer_that_does_not_know_its_member_publishes_no_signed_target(org):
    key = org.reservation(org.ann)
    org.target(org.ann, key)
    org.me = None
    assert _seen(key) is None
