"""A personal identity row delivered by fleet sync cannot replace the root
this machine already trusts for its fleet.

Finding R2 (bead auto-hkpaj): the personal identity row
(``autonomy.identity.personal``) carries ``root_pub`` unsigned and syncs
across the operator's fleet; the fleet roster check at sync ingest takes
its anchor from that same row. A fleet peer that first delivers a forged
identity row naming its own root, then a roster entry signed by that root,
would get its machine admitted to this machine's fleet.

Real path: two catalogued personal stores, a real personal-root-signed
roster, ``MutationCatalog.apply_remote_batch`` into ``materialize``. The
property asserted is the operator's: a roster entry signed by any root
other than the operator's own is never accepted on this machine, however
the peer prepares the ground first.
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
IDENTITY_SET = "autonomy.identity.personal"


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


def _identity_payload(root: KeyPair, name: str) -> dict:
    return {
        "root_pub": root.public_hex,
        "armored_private_key": f"armor-of-{name}",
        "display_name": name,
        "created_at": "2026-11-01T00:00:00Z",
    }


def _insert_identity(db: GraphDB, payload: dict) -> None:
    db.conn.execute(
        "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
        " VALUES (?,?,1,'default',?,'raw')",
        (str(uuid.uuid4()), IDENTITY_SET, json.dumps(payload)),
    )


def _insert_entry(db: GraphDB, entry: fleet_roster.RosterEntry) -> None:
    db.conn.execute(
        "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
        " VALUES (?,?,?,?,?,'raw')",
        (str(uuid.uuid4()), FLEET_ROSTER_SET_ID, FLEET_ROSTER_REVISION, entry.entry_id,
         json.dumps(fleet_roster._entry_payload(entry))),
    )


def _held_entries(db: GraphDB) -> list[fleet_roster.RosterEntry]:
    return [
        fleet_roster._entry_from_payload(json.loads(p))
        for (p,) in db.conn.execute(
            "SELECT payload FROM settings WHERE set_id=?", (FLEET_ROSTER_SET_ID,),
        )
    ]


def _identity_roots(db: GraphDB) -> list[str]:
    return [
        json.loads(p).get("root_pub") for (p,) in db.conn.execute(
            "SELECT payload FROM settings WHERE set_id=?", (IDENTITY_SET,),
        )
    ]


def _fleet_as_read_here(db: GraphDB) -> set[str]:
    """The active fleet as this machine reads it: the roster rows it holds,
    anchored at the root its own personal identity names (every reader does
    this: fleet_tunnel_server, the sync roster check)."""
    row = db.conn.execute(
        "SELECT payload FROM settings WHERE set_id=? ORDER BY key != 'default', key LIMIT 1",
        (IDENTITY_SET,),
    ).fetchone()
    anchor = json.loads(row[0])["root_pub"]
    return fleet_roster.active_machines(_held_entries(db), anchor_root_pub=anchor)


@pytest.fixture
def fleet(tmp_path):
    """B is this machine's personal store: it holds the operator's personal
    identity (root R) and R's enrolment of machine M. A is a fleet peer."""
    root = KeyPair.generate()
    machine = KeyPair.generate().public_hex
    enrolled = fleet_roster.enroll(root, machine_pub=machine, seq=0, issued_at=1_000)
    a_db, a = _open(tmp_path / "personal-a.db", A_ORIGIN)
    b_db, b = _open(tmp_path / "personal.db", "b" * 64)
    with b.transaction(50, "identity"):
        _insert_identity(b_db, _identity_payload(root, "operator"))
    with b.transaction(60, "roster"):
        _insert_entry(b_db, enrolled)
    try:
        yield root, machine, a_db, a, b_db, b
    finally:
        a_db.close()
        b_db.close()


def test_a_forged_identity_row_does_not_let_an_attacker_root_enrol_a_machine(fleet):
    """A fleet peer delivers an identity row naming its own root X (same
    slot as the operator's), then a roster entry signed by X enrolling its
    machine. That entry must not be accepted on B, and the machine must not
    be a member of the fleet as B reads it."""
    root, machine, a_db, a, b_db, b = fleet
    attacker = KeyPair.generate()
    rogue = KeyPair.generate().public_hex
    with a.transaction(100, "forged-identity"):
        _insert_identity(a_db, _identity_payload(attacker, "operator"))
    with a.transaction(101, "rogue-enrol"):
        _insert_entry(a_db, fleet_roster.enroll(
            attacker, machine_pub=rogue, seq=0, issued_at=2_000))
    _exchange(a, A_ORIGIN, b)
    accepted = [e for e in _held_entries(b_db)
                if e.personal_root_pub == attacker.public_hex]
    assert not accepted, (
        "B accepted a roster entry signed by an attacker root after a peer "
        f"delivered an identity row naming it (B's identity roots now: "
        f"{_identity_roots(b_db)})"
    )
    assert rogue not in _fleet_as_read_here(b_db), (
        "the attacker's machine is an active member of B's fleet"
    )
