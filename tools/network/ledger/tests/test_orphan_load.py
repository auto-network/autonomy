"""A stored ledger event whose parent is not held (an orphan) never makes the
ledger unloadable (operator decision 4, 2026-11-23): every load uses the
events whose ancestry is complete, keeps the orphans as a read-only
property, and includes an orphan once its parent is stored. A row that fails
its content address or its signature still refuses the load.

T2's load half; T2's pulling half is in
tools/network/fleet_sync/tests/test_org_channel_routing.py.
"""

from __future__ import annotations

import json
import logging
import sqlite3

import pytest

from tools.network.ledger import membership_commitment as mc
from tools.network.ledger import settings_bridge
from tools.network.ledger.errors import LedgerError
from tools.network.ledger.store import LedgerStore, TamperError
from tools.network.ledger.tests.test_membership_commitment import add_member, org_with_owner


def _store_with(path, events) -> None:
    store = LedgerStore(path)
    try:
        for event in sorted(events, key=lambda e: (e.type != "genesis", e.hlc.ts, e.hlc.count)):
            store.append(event)
    finally:
        store.close()


def _write(path, event) -> None:
    settings_bridge.write_event(path, event.event_id, event.to_json().decode("utf-8"))


def _org_and_an_admission_authored_elsewhere():
    """(sim, founder, held events, the new member, the events of its
    admission in causal order). Only the held events are stored at first."""
    sim, founder = org_with_owner()
    held = list(sim.ledger.events())
    before = set(sim.ledger.all_ids())
    member = add_member(sim)
    new = sorted((sim.ledger.get(i) for i in sim.ledger.all_ids() - before),
                 key=lambda e: (e.hlc.ts, e.hlc.count))
    return sim, founder, held, member, new


def test_a_store_holding_an_orphan_loads_and_includes_it_once_its_parent_arrives(tmp_path, caplog):
    sim, founder, held, member, new = _org_and_an_admission_authored_elsewhere()
    path = tmp_path / "acme.db"
    _store_with(path, held)
    claim = next(e for e in new if e.type == "member.claim")
    assert not all(p in {e.event_id for e in held} for p in claim.parents)
    _write(path, claim)                      # the claim's row arrives before its parents

    with caplog.at_level(logging.WARNING, logger="tools.network.ledger.store"):
        store = LedgerStore(path)            # loads; it does not raise
    try:
        assert claim.event_id not in store
        missing = {p for p in claim.parents if p not in store}
        assert dict(store.ledger.orphans) == {claim.event_id: tuple(sorted(missing))}
        with pytest.raises(TypeError):
            store.ledger.orphans[claim.event_id] = ()       # read-only
        assert mc.member_pubs(store.fold()) == (founder.public_hex,)
    finally:
        store.close()
    lines = [r for r in caplog.records if "set aside" in r.getMessage()]
    assert len(lines) == 1 and claim.event_id[:12] in lines[0].getMessage()

    for event in new:                        # the parents arrive (and the claim again)
        _write(path, event)
    store = LedgerStore(path)
    try:
        assert claim.event_id in store
        assert dict(store.ledger.orphans) == {}
        assert set(mc.member_pubs(store.fold())) == {founder.public_hex, member.public_hex}
    finally:
        store.close()


def test_an_orphan_with_a_bad_signature_still_refuses_the_load(tmp_path):
    sim, _founder, held, _member, new = _org_and_an_admission_authored_elsewhere()
    path = tmp_path / "acme.db"
    _store_with(path, held)
    claim = next(e for e in new if e.type == "member.claim")
    body = json.loads(claim.to_json())
    body["sig"] = ("0" if body["sig"][0] != "0" else "1") + body["sig"][1:]
    wire = json.dumps(body, sort_keys=True, separators=(",", ":"))
    import hashlib

    forged_id = hashlib.sha256(wire.encode("utf-8")).hexdigest()
    settings_bridge.write_event(path, forged_id, wire)
    with pytest.raises(LedgerError):
        LedgerStore(path)


def test_a_row_that_fails_its_content_address_still_refuses_the_load(tmp_path):
    sim, _founder, held, _member, new = _org_and_an_admission_authored_elsewhere()
    path = tmp_path / "acme.db"
    _store_with(path, held)
    claim = next(e for e in new if e.type == "member.claim")
    settings_bridge.write_event(path, "f" * 64, claim.to_json().decode("utf-8"))
    with pytest.raises(TamperError):
        LedgerStore(path)


def test_ingest_outside_the_load_path_still_refuses_unresolvable_events():
    sim, _founder, held, _member, new = _org_and_an_admission_authored_elsewhere()
    from tools.network.ledger import Ledger

    ledger = Ledger()
    ledger.ingest(held)
    with pytest.raises(LedgerError, match="cannot resolve"):
        ledger.ingest([e for e in new if e.type == "member.claim"])


def test_the_signer_fold_judges_against_the_complete_ledger_when_an_orphan_is_held(tmp_path):
    """Task 2: settingskit.authority.store_fold folds the complete part
    instead of folding None (which parks every signed row)."""
    from tools.network.settingskit import authority

    sim, founder, held, _member, new = _org_and_an_admission_authored_elsewhere()
    path = tmp_path / "acme.db"
    _store_with(path, held)
    _write(path, next(e for e in new if e.type == "member.claim"))
    authority.forget()
    conn = sqlite3.connect(path)
    try:
        state = authority.store_fold(conn)
        assert state is not None
        assert mc.member_pubs(state) == (founder.public_hex,)
        verdict = authority.check_signer(
            state, signing_key=founder.public_hex, set_id="autonomy.network.persona",
            key_strategy="persona", row_key=founder.public_hex)
        assert verdict.ok, verdict
    finally:
        conn.close()
        authority.forget()
