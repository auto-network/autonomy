"""A private group's charter never enters a replicated organization store.

Design of record graph://912cc9da-fb3 §2a: public ledger ingest refuses a
private charter, so a write misrouted into one replica's ledger-event set is
neither stored nor forwarded by the next. The organization's other events
in the same transfer land as usual."""

from __future__ import annotations

import dataclasses

from tools.network.fleet_sync.materialize import (
    LEDGER_EVENT_SET_ID,
    PRIVATE_GROUP_CHARTER_REASON,
)
from tools.network.fleet_sync.tests.test_signed_settings_boundary import (
    _exchange, _member, _open, _quarantine, _write_ledger,
)
from tools.network.ledger.tests.conftest import Sim
from tools.network.storagekit import groups

HLC0 = (1_800_000_000_000, 0)


def _keys(db) -> set:
    return {r[0] for r in db.conn.execute(
        'SELECT "key" FROM settings WHERE set_id=?', (LEDGER_EVENT_SET_ID,))}


def _public(charter):
    return dataclasses.replace(charter, visibility="public", signature="")


def test_a_private_charter_row_is_refused_and_the_rest_lands(tmp_path):
    a_db, a = _open(tmp_path / "a.db", "a" * 64)
    b_db, b = _open(tmp_path / "b.db", "b" * 64)
    try:
        sim = Sim()
        alice = _member(sim, "member")
        private = groups.create_charter(alice, "release", [alice.public_hex],
                                        [alice.public_hex], HLC0)
        misrouted = sim.emit(alice, groups.ledger_payload(private))
        unsigned = _public(groups.create_charter(alice, "infra", [alice.public_hex],
                                                 [alice.public_hex], HLC0))
        public = dataclasses.replace(
            unsigned, signature=alice.sign(unsigned.signing_input()).hex())
        public_id = sim.emit(alice, groups.ledger_payload(public))
        # Written straight into a's set, past its LedgerStore refusal.
        _write_ledger(a_db, a, 10, sim)

        _exchange(a, "a" * 64, b)

        held = _keys(b_db)
        assert misrouted not in held
        assert public_id in held, "a public charter is residue every replica keeps"
        assert held == {e.event_id for e in sim.ledger.events()} - {misrouted}
        assert PRIVATE_GROUP_CHARTER_REASON in {reason for reason, _ in _quarantine(b_db)}
    finally:
        a_db.close()
        b_db.close()
