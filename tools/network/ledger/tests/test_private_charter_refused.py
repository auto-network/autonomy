"""The organization ledger refuses a private group charter at append.

Design of record graph://912cc9da-fb3 §2a: a private group's log never
enters the replicated ledger, so a misrouted write cannot leak the group to
the organization. Refused before the row is written, so nothing replicates.
A public charter -- residue of the retired public placement (§2g) --
still appends, so every replica keeps its hash-linked history, and the fold
treats it as inert."""

from __future__ import annotations

import dataclasses

import pytest

from tools.network.idkit import KeyPair
from tools.network.ledger import HLC, LedgerStore, make_event
from tools.network.ledger.errors import SchemaError
from tools.network.ledger.fold import R_GROUP_PUBLIC_RETIRED
from tools.network.ledger.testkit import OrgSim
from tools.network.storagekit import groups

HLC0 = (1_800_000_000_000, 0)


def _event_rows(store) -> int:
    return store.db.execute(
        "SELECT COUNT(*) FROM settings WHERE set_id='autonomy.org.ledger-event'"
    ).fetchone()[0]


def _charter_event(sim, store, author, charter):
    return make_event(author, groups.ledger_payload(charter), list(store.heads()),
                      HLC(sim.next_ts()))


def test_a_private_charter_is_refused_and_a_public_one_appends_inert(tmp_path):
    sim = OrgSim("acme")
    store = LedgerStore(tmp_path / "acme.db")
    store.append(sim.genesis)
    author = KeyPair.generate()
    private = groups.create_charter(author, "release", [author.public_hex],
                                    [author.public_hex], HLC0)
    assert private.visibility == "private"
    rows = _event_rows(store)
    event = _charter_event(sim, store, author, private)
    with pytest.raises(SchemaError):
        store.append(event)
    assert event.event_id not in store
    assert _event_rows(store) == rows

    unsigned = dataclasses.replace(private, visibility="public", signature="")
    public = dataclasses.replace(
        unsigned, signature=author.sign(unsigned.signing_input()).hex())
    public_id = store.append(_charter_event(sim, store, author, public))
    assert public_id in store
    assert _event_rows(store) == rows + 1
    fold = store.fold()
    assert fold.valid[public_id] is False
    assert fold.reasons[public_id] == R_GROUP_PUBLIC_RETIRED
    assert public.group_id not in fold.groups


def test_a_private_groups_content_entry_is_refused(tmp_path):
    """A content entry (auto-9wy3r.1) belongs to the group's private chain:
    the organization ledger refuses it before anything is written."""
    from tools.network.storagekit.private_log import content_entry_payload

    sim = OrgSim("acme")
    store = LedgerStore(tmp_path / "acme.db")
    store.append(sim.genesis)
    author = KeyPair.generate()
    rows = _event_rows(store)
    event = make_event(author, content_entry_payload("ab" * 32, "cd" * 32, author.public_hex, "ef" * 32),
                       list(store.heads()), HLC(sim.next_ts()))
    with pytest.raises(SchemaError):
        store.append(event)
    assert event.event_id not in store
    assert _event_rows(store) == rows
