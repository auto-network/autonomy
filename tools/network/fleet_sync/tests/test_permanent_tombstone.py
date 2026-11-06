"""Fleet-sync ingest does not delete a permanent row (auto-fiavo).

The writer refuses deletion of a row whose schema declares
``@append_only_log(permanent=True)`` — the machine and org fleet rosters and
the private-group pool's deletion records. A
tombstone for such a row can still arrive from a peer running older code; the
receiver sets it aside under ``settings_permanent_row`` (visible in the
report, and from there in quarantine) instead of applying it. A tombstone for
an ordinary setting still deletes, and one for a row not stored here is
unaffected.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.graph.db import GraphDB
from tools.graph.schemas.fleet_org_roster import (
    FLEET_ORG_ROSTER_REVISION,
    FLEET_ORG_ROSTER_SET_ID,
)
from tools.graph.schemas.fleet_roster import FLEET_ROSTER_REVISION, FLEET_ROSTER_SET_ID
from tools.graph.schemas.org_private_deletion import (
    PRIVATE_DELETION_REVISION,
    PRIVATE_DELETION_SET_ID,
)
from tools.network.fleet_sync.codec import Mutation
from tools.network.fleet_sync.materialize import PERMANENT_ROW_REASON, materialize

PERMANENT_SETS = [
    (FLEET_ROSTER_SET_ID, FLEET_ROSTER_REVISION),
    (FLEET_ORG_ROSTER_SET_ID, FLEET_ORG_ROSTER_REVISION),
    # The private-group pool's deletion records (auto-2yzly); the pool itself
    # is deleted by them (test_private_pool_deletion.py).
    (PRIVATE_DELETION_SET_ID, PRIVATE_DELETION_REVISION),
]


@pytest.fixture
def db(tmp_path: Path):
    graph = GraphDB(tmp_path / "personal.db")
    yield graph
    graph.close()


def _store(db: GraphDB, set_id: str, revision: int, key: str, row_id: str) -> None:
    db.conn.execute(
        "INSERT INTO settings(id, set_id, schema_revision, key, payload, "
        "publication_state, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (row_id, set_id, revision, key, json.dumps({"k": key}), "raw",
         "2026-10-03T10:00:00Z", "2026-10-03T10:00:00Z"),
    )
    db.conn.commit()


def _ids(db: GraphDB) -> set[str]:
    return {str(r[0]) for r in db.conn.execute("SELECT id FROM settings")}


@pytest.mark.parametrize("set_id,revision", PERMANENT_SETS)
def test_a_base_tombstone_for_a_permanent_row_is_rejected(db, set_id, revision):
    _store(db, set_id, revision, "e" * 64, "row-1")
    address = (set_id, revision, "e" * 64, "raw", "base")

    report = materialize(db.conn, [Mutation("settings", address, 5, True)])

    assert _ids(db) == {"row-1"}
    assert report.deleted == 0
    assert report.rejected_signatures == (("settings", address, PERMANENT_ROW_REASON),)


@pytest.mark.parametrize("set_id,revision", PERMANENT_SETS)
def test_an_id_tombstone_for_a_permanent_row_is_rejected(db, set_id, revision):
    """The id form names the row by id; its set comes from the stored row."""
    _store(db, set_id, revision, "e" * 64, "row-1")
    address = (set_id, revision, "e" * 64, "raw", "excludes:other:row-1")

    report = materialize(db.conn, [Mutation("settings", address, 5, True)])

    assert _ids(db) == {"row-1"}
    assert report.rejected_signatures == (("settings", address, PERMANENT_ROW_REASON),)


def test_a_tombstone_for_an_ordinary_setting_still_deletes(db):
    _store(db, "example.sync", 1, "one", "row-1")
    address = ("example.sync", 1, "one", "raw", "base")

    report = materialize(db.conn, [Mutation("settings", address, 5, True)])

    assert _ids(db) == set()
    assert report.deleted == 1
    assert report.rejected_signatures == ()


@pytest.mark.parametrize("set_id,revision", PERMANENT_SETS)
def test_a_tombstone_for_a_row_not_stored_is_unaffected(db, set_id, revision):
    _store(db, set_id, revision, "e" * 64, "row-1")
    address = (set_id, revision, "f" * 64, "raw", "base")

    report = materialize(db.conn, [Mutation("settings", address, 5, True)])

    assert _ids(db) == {"row-1"}
    assert report.deleted == 1
    assert report.rejected_signatures == ()


def test_a_rejected_tombstone_does_not_stop_the_rest_of_the_batch(db):
    _store(db, FLEET_ROSTER_SET_ID, FLEET_ROSTER_REVISION, "e" * 64, "roster")
    _store(db, "example.sync", 1, "one", "ordinary")

    report = materialize(db.conn, [
        Mutation("settings", (FLEET_ROSTER_SET_ID, FLEET_ROSTER_REVISION,
                              "e" * 64, "raw", "base"), 5, True),
        Mutation("settings", ("example.sync", 1, "one", "raw", "base"), 5, True),
    ])

    assert _ids(db) == {"roster"}
    assert report.deleted == 1
    assert len(report.rejected_signatures) == 1
