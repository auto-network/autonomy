"""A fleet roster row — machine or org — is never removed through the generic Settings path
(auto-fiavo).

A roster row deleted on one machine replicates as a tombstone and every fleet
machine applies it, so one generic request removed a machine from the
operator's fleet everywhere — and deleting a KICK row resurrected the machine
it revoked. The designed removal is itself a row (the signed KICK), so the
roster schema declares ``@append_only_log(strict=True, permanent=True)`` and
the shared mutation boundary refuses deletion, deprecation, exclusion and
override from that declaration. These tests run against a personal store whose
fleet-sync writers are active, so "nothing recorded for sync" is read from the
real mutation catalog the triggers feed.

Delete-by-prefix is covered against a permanent probe log in
tools/graph/tests/test_access_pattern_enforced.py: it matches ``<prefix>:%``
and roster keys (64 hex) hold no ``:``, so against the roster it matches no row.
"""

from __future__ import annotations

import pytest

from tools.graph import schemas, settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.fleet_roster import (
    FLEET_ROSTER_REVISION,
    FLEET_ROSTER_SET_ID,
    FleetRosterEntryV2,
)
from tools.graph.schemas.fleet_org_roster import (
    FLEET_ORG_ROSTER_REVISION,
    FLEET_ORG_ROSTER_SET_ID,
    FleetOrgRosterEntryV1,
)
from tools.network import fleet_org_roster, fleet_roster
from tools.network.idkit import KeyPair

ORIGIN = "c" * 64


@pytest.fixture
def personal_store(tmp_path, monkeypatch):
    root = tmp_path / "orgs"
    root.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("personal", type_="personal").close()
    with GraphDB.open_org_db("personal") as db:
        assert db.activate_fleet_sync_writers(ORIGIN)
    GraphDB.close_all_pooled()
    yield root
    GraphDB.close_all_pooled()


def _catalog() -> list[tuple]:
    with GraphDB.open_org_db("personal") as db:
        return [
            tuple(row) for row in db.conn.execute(
                "SELECT address, timestamp_ns, tombstone FROM fleet_sync_catalog "
                "ORDER BY address"
            )
        ]


def _roster_rows() -> list[tuple]:
    with GraphDB.open_org_db("personal") as db:
        return [
            tuple(row) for row in db.conn.execute(
                "SELECT id, key, payload, deprecated, updated_at FROM settings "
                "WHERE set_id = ? ORDER BY id", (FLEET_ROSTER_SET_ID,),
            )
        ]


def _enrol_and_kick():
    root = KeyPair.generate()
    m1, m2 = KeyPair.generate().public_hex, KeyPair.generate().public_hex
    enrol1 = fleet_roster.enroll(root, machine_pub=m1, seq=0)
    enrol2 = fleet_roster.enroll(root, machine_pub=m2, seq=0)
    kick2 = fleet_roster.kick(root, machine_pub=m2, seq=1)
    ids = {
        e.entry_id: fleet_roster.store_entry(e, org=None)
        for e in (enrol1, enrol2, kick2)
    }
    return root, m1, m2, enrol1, kick2, ids


def test_the_roster_schema_declares_a_permanent_strict_log():
    assert FleetRosterEntryV2._access_pattern == "append_only_log"
    assert schemas.declared_permanent(FLEET_ROSTER_SET_ID, FLEET_ROSTER_REVISION)
    assert schemas.declared_strict_append_only(
        FLEET_ROSTER_SET_ID, FLEET_ROSTER_REVISION)
    assert "autonomy.fleet.roster" not in settings_ops.PROTECTED_IDENTITY_SET_IDS


@pytest.mark.parametrize("operation", [
    "delete", "delete_batch", "deprecate", "erase",
])
def test_generic_removal_of_a_roster_row_is_refused_and_not_synced(
    personal_store, operation,
):
    root, m1, _m2, _enrol1, kick2, ids = _enrol_and_kick()
    target = ids[kick2.entry_id]      # deleting a KICK would resurrect m2
    rows, catalog = _roster_rows(), _catalog()
    assert catalog, "the fleet-sync catalog records local roster writes"

    with pytest.raises(settings_ops.PermanentSettingError):
        if operation == "delete":
            settings_ops.remove_setting(target, org=None)
        elif operation == "delete_batch":
            settings_ops.remove_raw_settings([target], org=None)
        elif operation == "deprecate":
            settings_ops.deprecate_setting(target, org=None)
        else:
            settings_ops.erase_payload_fields(target, ["signature"], org=None)

    assert _roster_rows() == rows
    assert _catalog() == catalog
    assert set(fleet_roster.current_roster(root.public_hex, org=None)) == {m1}


@pytest.mark.parametrize("operation", ["override", "exclude"])
def test_generic_layers_over_a_roster_row_are_refused_and_not_synced(
    personal_store, operation,
):
    root, m1, _m2, enrol1, _kick2, ids = _enrol_and_kick()
    target = ids[enrol1.entry_id]     # excluding an enrol drops m1 everywhere
    rows, catalog = _roster_rows(), _catalog()

    with pytest.raises(ValueError, match="strict append-only"):
        if operation == "override":
            settings_ops.override_setting(
                target, {"seq": 9}, org=None, state="raw")
        else:
            settings_ops.exclude_setting(target, org=None)

    assert _roster_rows() == rows
    assert _catalog() == catalog
    assert set(fleet_roster.current_roster(root.public_hex, org=None)) == {m1}


def test_enrol_kick_and_reenrol_store_and_resolve(personal_store):
    root = KeyPair.generate()
    m = KeyPair.generate().public_hex
    enrol = fleet_roster.enroll(root, machine_pub=m, seq=0)
    kick = fleet_roster.kick(root, machine_pub=m, seq=1)

    fleet_roster.store_entry(enrol, org=None)
    assert m in fleet_roster.current_roster(root.public_hex, org=None)
    fleet_roster.store_entry(kick, org=None)
    assert m not in fleet_roster.current_roster(root.public_hex, org=None)
    back = fleet_roster.reenroll(root, machine_pub=m, supersedes=kick.entry_id, seq=2)
    fleet_roster.store_entry(back, org=None)

    roster = fleet_roster.current_roster(root.public_hex, org=None)
    assert roster[m].entry_id == back.entry_id
    assert len(fleet_roster.load_entries(org=None)) == 3


def test_storing_an_entry_again_is_idempotent(personal_store):
    root = KeyPair.generate()
    entry = fleet_roster.enroll(root, machine_pub=KeyPair.generate().public_hex)
    first = fleet_roster.store_entry(entry, org=None)
    rows = _roster_rows()

    assert fleet_roster.store_entry(entry, org=None) == first
    assert _roster_rows() == rows


# ── the fleet ORG roster: same exposure, same declaration ─────


def _org_roster_rows() -> list[tuple]:
    with GraphDB.open_org_db("personal") as db:
        return [
            tuple(row) for row in db.conn.execute(
                "SELECT id, key, payload, deprecated, updated_at FROM settings "
                "WHERE set_id = ? ORDER BY id", (FLEET_ORG_ROSTER_SET_ID,),
            )
        ]


def _org_enrol_and_kick():
    stay = fleet_org_roster.enroll(org_slug="autonomy", org_id="id-a", seq=0)
    gone = fleet_org_roster.enroll(org_slug="anchore", org_id="id-b", seq=0)
    kick = fleet_org_roster.kick(org_slug="anchore", org_id="id-b", seq=1)
    ids = {e.entry_id: fleet_org_roster.store_entry(e, org=None)
           for e in (stay, gone, kick)}
    return stay, kick, ids


def test_the_org_roster_schema_declares_a_permanent_strict_log():
    assert FleetOrgRosterEntryV1._access_pattern == "append_only_log"
    assert schemas.declared_permanent(
        FLEET_ORG_ROSTER_SET_ID, FLEET_ORG_ROSTER_REVISION)
    assert schemas.declared_strict_append_only(
        FLEET_ORG_ROSTER_SET_ID, FLEET_ORG_ROSTER_REVISION)
    assert FLEET_ORG_ROSTER_SET_ID not in settings_ops.PROTECTED_IDENTITY_SET_IDS


@pytest.mark.parametrize("operation", [
    "delete", "delete_batch", "deprecate", "erase", "override", "exclude",
])
def test_generic_mutation_of_an_org_roster_row_is_refused_and_not_synced(
    personal_store, operation,
):
    stay, kick, ids = _org_enrol_and_kick()
    # Deleting the kick would bring 'anchore' back; hiding the enrol would
    # drop 'autonomy' on every fleet machine.
    target = ids[kick.entry_id] if operation in (
        "delete", "delete_batch", "deprecate", "erase") else ids[stay.entry_id]
    rows, catalog = _org_roster_rows(), _catalog()
    assert catalog

    refused = (ValueError if operation in ("override", "exclude")
               else settings_ops.PermanentSettingError)
    with pytest.raises(refused):
        if operation == "delete":
            settings_ops.remove_setting(target, org=None)
        elif operation == "delete_batch":
            settings_ops.remove_raw_settings([target], org=None)
        elif operation == "deprecate":
            settings_ops.deprecate_setting(target, org=None)
        elif operation == "erase":
            settings_ops.erase_payload_fields(target, ["org_id"], org=None)
        elif operation == "override":
            settings_ops.override_setting(target, {"seq": 9}, org=None, state="raw")
        else:
            settings_ops.exclude_setting(target, org=None)

    assert _org_roster_rows() == rows
    assert _catalog() == catalog
    assert set(fleet_org_roster.current_orgs(org=None)) == {"autonomy"}


def test_org_enrol_kick_and_reenrol_store_and_resolve(personal_store):
    enrol = fleet_org_roster.enroll(org_slug="autonomy", org_id="id-a", seq=0)
    kick = fleet_org_roster.kick(org_slug="autonomy", org_id="id-a", seq=1)

    fleet_org_roster.store_entry(enrol, org=None)
    assert "autonomy" in fleet_org_roster.current_orgs(org=None)
    fleet_org_roster.store_entry(kick, org=None)
    assert "autonomy" not in fleet_org_roster.current_orgs(org=None)
    back = fleet_org_roster.reenroll(
        org_slug="autonomy", org_id="id-a", supersedes=kick.entry_id, seq=2)
    fleet_org_roster.store_entry(back, org=None)

    assert fleet_org_roster.current_orgs(org=None)["autonomy"].entry_id == back.entry_id
    assert len(fleet_org_roster.load_entries(org=None)) == 3


def test_publish_org_stays_idempotent(personal_store):
    assert fleet_org_roster.publish_org("autonomy", "id-a", org=None, now_ms=1)
    rows = _org_roster_rows()
    assert not fleet_org_roster.publish_org("autonomy", "id-a", org=None, now_ms=2)
    entry = fleet_org_roster.enroll(org_slug="autonomy", org_id="id-a", issued_at=1)
    assert fleet_org_roster.store_entry(entry, org=None) == rows[0][0]
    assert _org_roster_rows() == rows
