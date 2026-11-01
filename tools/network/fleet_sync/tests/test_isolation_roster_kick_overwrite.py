"""A kicked machine stays kicked: fleet sync cannot overwrite the kick row.

Finding N7 (bead auto-le1os): the fleet roster is a permanent append-only
log keyed by each entry's content id, and the KICK is the absorbing entry
that removes a machine. A peer that delivers a different, validly
root-signed entry (the kicked machine's own old ENROLL) at the kick's key
would, through the per-address last-writer-wins upsert at sync ingest,
replace the kick and re-admit the machine.

These tests drive the real path: two catalogued personal stores, a real
personal-root-signed roster, ``MutationCatalog.apply_remote_batch`` into
``materialize``. The property asserted is the operator's: once this machine
holds a kick for machine M, nothing a sync peer delivers (short of a
re-enrolment that cites that kick) makes M a member again.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from tools.graph.db import GraphDB
from tools.graph.schemas.fleet_roster import FLEET_ROSTER_REVISION, FLEET_ROSTER_SET_ID
from tools.network import fleet_roster
from tools.network.fleet_sync.catalog import MutationCatalog
from tools.network.idkit import KeyPair

A_ORIGIN = "a" * 64


def _open(path: Path, origin: str) -> tuple[GraphDB, MutationCatalog]:
    db = GraphDB(path)
    catalog = MutationCatalog(db.conn, origin)
    catalog.install()
    return db, catalog


def _exchange(src: MutationCatalog, src_origin: str, dst: MutationCatalog) -> None:
    held = dst.origin_watermarks().get(src_origin, 0)
    position: tuple[int, str | None] = (held, None)
    while True:
        page = src.next_transactions_for_origin(src_origin, position[0], position[1], limit=50)
        if not page:
            return
        for _ref, timestamp, transaction_id, items in page:
            dst.apply_remote_batch(items)
            position = (timestamp, transaction_id)


def _insert_entry(db: GraphDB, key: str, entry: fleet_roster.RosterEntry) -> None:
    db.conn.execute(
        "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
        " VALUES (?,?,?,?,?,'raw')",
        (str(uuid.uuid4()), FLEET_ROSTER_SET_ID, FLEET_ROSTER_REVISION, key,
         json.dumps(fleet_roster._entry_payload(entry))),
    )


def _roster(db: GraphDB, root: KeyPair) -> set[str]:
    entries = [
        fleet_roster._entry_from_payload(json.loads(p))
        for (p,) in db.conn.execute(
            "SELECT payload FROM settings WHERE set_id=?", (FLEET_ROSTER_SET_ID,),
        )
    ]
    return fleet_roster.active_machines(entries, anchor_root_pub=root.public_hex)


def _kinds_at(db: GraphDB, key: str) -> list[str]:
    return [
        json.loads(p)["kind"] for (p,) in db.conn.execute(
            "SELECT payload FROM settings WHERE set_id=? AND key=?",
            (FLEET_ROSTER_SET_ID, key),
        )
    ]


@pytest.fixture
def fleet(tmp_path):
    """B is this machine's personal store: it holds the personal identity,
    the enrolment of machine M, and the kick that removed M. A is a fleet
    peer that will deliver rows to B."""
    root = KeyPair.generate()
    machine = KeyPair.generate().public_hex
    enrolled = fleet_roster.enroll(root, machine_pub=machine, seq=0, issued_at=1_000)
    kicked = fleet_roster.kick(root, machine_pub=machine, seq=1, issued_at=2_000)
    a_db, a = _open(tmp_path / "personal-a.db", A_ORIGIN)
    b_db, b = _open(tmp_path / "personal.db", "b" * 64)
    with b.transaction(50, "identity"):
        b_db.conn.execute(
            "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
            " VALUES (?,'autonomy.identity.personal',1,'default',?,'raw')",
            (str(uuid.uuid4()), json.dumps({"root_pub": root.public_hex})),
        )
    with b.transaction(60, "roster"):
        _insert_entry(b_db, enrolled.entry_id, enrolled)
        _insert_entry(b_db, kicked.entry_id, kicked)
    try:
        yield root, machine, enrolled, kicked, a_db, a, b_db, b
    finally:
        a_db.close()
        b_db.close()


def test_a_peer_cannot_overwrite_a_kick_with_an_old_enrolment_at_the_kicks_key(fleet):
    """A fleet peer delivers the kicked machine's own old, validly signed
    ENROLL entry stored under the KICK's key. The kicked machine must stay
    out of the roster, and the kick must still be held."""
    root, machine, enrolled, kicked, a_db, a, b_db, b = fleet
    with a.transaction(100, "overwrite"):
        _insert_entry(a_db, kicked.entry_id, enrolled)
    _exchange(a, A_ORIGIN, b)
    assert machine not in _roster(b_db, root), (
        "the kicked machine is back in the roster after a peer delivered an "
        "old enrol at the kick's key"
    )
    assert _kinds_at(b_db, kicked.entry_id) == ["kick"]
