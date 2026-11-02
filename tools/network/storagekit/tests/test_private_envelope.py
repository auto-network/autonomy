"""Private-group envelopes (auto-lx8bh, graph://912cc9da-fb3 §2a): every kind
round-trips; a row that does not open is one indistinguishable outcome; every
row has the same outward shape; roster epochs are signed, committed and walk
back through their bridges; and each row is HPKE-tried once per reader.
"""

from __future__ import annotations

import base64
import os

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey

from tools.network.idkit import KeyPair, canonical_json
from tools.network.storagekit import private_envelope as pe
from tools.network.storagekit.tests.conftest import World

GROUP = "ab" * 32


@pytest.fixture
def world():
    return World(member_count=3)


def _credential(world, index):
    return world.principals[world.member(index).public_hex]["credential"]


def _kem_private(world, index):
    return world.principals[world.member(index).public_hex]["kem_private"]


def _epoch(world, members=(0, 1), prev=None, signer=None):
    return pe.mint_epoch(
        signer or KeyPair.generate(), group_id=GROUP,
        recipients=[_credential(world, i) for i in members],
        cited_heads=world.frontier(), prev=prev,
    )


def _rows(sealed):
    return [(os.urandom(32).hex(), row) for row in sealed]


def _own_grant(epoch, kem_private):
    """The one row of *epoch* that is the grant to *kem_private*."""
    [row] = [r for r in epoch.rows if pe._open_grant(r, kem_private) is not None]
    return row


def _kind_bodies(world):
    """A real wire for each payload kind."""
    creator = world.member(0)
    descriptor, _secret = world.mint_initial_state(creator)
    header, body = world.create_object(creator, b"the group's secret value")
    event = next(iter(world.sim.ledger.events()))
    generation = canonical_json({
        "frontier": world.frontier(), "sealing_public_key": "cd" * 32, "wraps": [],
    })
    return {
        pe.LOG_EVENT: event.to_json(),
        pe.KEY_CONTROL: descriptor.to_json(),
        pe.CLASS_GENERATION: generation,
        pe.CONTENT_OBJECT: canonical_json({"header": header.to_json().decode(), "body": body.hex()}),
    }


# -- round trip -----------------------------------------------------------------

@pytest.mark.parametrize("kind", sorted(pe.PAYLOAD_KINDS))
def test_each_payload_kind_round_trips_under_the_epoch(world, kind):
    epoch = _epoch(world)
    body = _kind_bodies(world)[kind]
    sealed = pe.seal_under_epoch(kind, epoch.epoch_id, epoch.roster_key, body)
    reader = pe.PoolReader(_kem_private(world, 1))
    opened = reader.ingest(_rows(epoch.rows) + [("row", sealed)])
    [item] = [o for o in opened if o.row_key == "row"]
    assert (item.kind, item.epoch_id, item.body) == (kind, epoch.epoch_id, body)


def test_a_roster_grant_round_trips_with_its_verified_statement(world):
    epoch = _epoch(world, members=(0, 1, 2))
    for index in (0, 1, 2):
        reader = pe.PoolReader(_kem_private(world, index))
        opened = reader.ingest(_rows(epoch.rows))
        grants = [o for o in opened if o.kind == pe.ROSTER_GRANT]
        assert len(grants) == 1 and grants[0].epoch_id == epoch.epoch_id
        assert reader.epoch_keys == {epoch.epoch_id: epoch.roster_key}
        statement = reader.statements[epoch.epoch_id]
        assert statement == epoch.statement
        assert statement.cited_heads == tuple(world.frontier())   # the newcomer's chain head
        assert set(statement.recipients) == {_credential(world, i).persona for i in (0, 1, 2)}


def test_an_epoch_bridge_round_trips_to_the_previous_key(world):
    first = _epoch(world)
    second = _epoch(world, prev=(first.epoch_id, first.roster_key))
    reader = pe.PoolReader(_kem_private(world, 0))
    opened = reader.ingest(_rows(second.rows))
    [bridge] = [o for o in opened if o.kind == pe.EPOCH_BRIDGE]
    assert bridge.epoch_id == second.epoch_id
    assert reader.epoch_keys[first.epoch_id] == first.roster_key
    assert reader.bridges() == {second.epoch_id: first.epoch_id}


# -- failure is one outcome ------------------------------------------------------

def test_every_way_a_row_fails_to_open_is_the_same_silent_outcome(world, caplog):
    epoch = _epoch(world)                       # members 0 and 1, not 2
    other = _epoch(world, members=(2,))         # an epoch member 2 does hold
    event = pe.seal_under_epoch(pe.LOG_EVENT, epoch.epoch_id, epoch.roster_key, b"{}")
    flipped = bytearray(event)
    flipped[100] ^= 1
    failures = {
        "grant sealed to someone else": _own_grant(epoch, _kem_private(world, 0)),
        "decoy grant": pe.decoy_grant(),
        "row under an epoch key not held": event,
        "bit flip": bytes(flipped),
        "truncated": event[:-1],
        "foreign bytes": os.urandom(len(event)),
        "grant of a key the epoch's statement does not commit to": pe.seal_grant(
            epoch.epoch_id, os.urandom(32), _credential(world, 2).kem_public_key),
    }
    for name, row in failures.items():
        reader = pe.PoolReader(_kem_private(world, 2))
        reader.ingest(_rows(other.rows))        # holds a real key of its own
        assert reader.ingest([(name, row)]) == [], name
        assert all(o.row_key != name for o in reader.opened.values()), name
    assert not caplog.records


# -- one outward shape -----------------------------------------------------------

def test_every_row_is_a_bucket_and_begins_with_a_real_curve_point(world):
    epoch = _epoch(world, members=(0, 1, 2))
    rows = list(epoch.rows)
    for kind, body in _kind_bodies(world).items():
        rows.append(pe.seal_under_epoch(kind, epoch.epoch_id, epoch.roster_key, body))
    rows += [pe.seal_under_epoch(pe.LOG_EVENT, epoch.epoch_id, epoch.roster_key, b"x" * n)
             for n in (0, 500, 3000, 20000)]
    for row in rows:
        assert len(row) in pe.BUCKETS
        X25519PublicKey.from_public_bytes(row[:pe.ENC_LEN])
    assert {len(r) for r in rows[-4:]} == set(pe.BUCKETS)


def test_no_constant_byte_marks_a_grant(world):
    credential = _credential(world, 0)
    epoch = _epoch(world)
    grants = [pe.seal_grant(epoch.epoch_id, epoch.roster_key, credential.kem_public_key)
              for _ in range(200)]
    events = [pe.seal_under_epoch(pe.LOG_EVENT, epoch.epoch_id, epoch.roster_key, b"{}")
              for _ in range(200)]
    for population in (grants, events):
        assert len({row[0] for row in population}) > 100
        # The X25519 u-coordinate's top bit is clear for both, by construction.
        assert {row[31] >> 7 for row in population} == {0}
    assert {len(r) for r in grants} == {len(r) for r in events} == {512}


def _stand_in(i):
    """A recipient with a real KEM key (the grant path needs only these two fields)."""
    from types import SimpleNamespace

    from tools.network.idkit import derive_encapsulation_keypair

    priv, pub = derive_encapsulation_keypair(i.to_bytes(32, "big"), "stand-in")
    return SimpleNamespace(persona=KeyPair.generate().public_hex, kem_public_key=pub,
                           kem_private=priv)


def test_a_grant_is_the_same_size_whatever_the_roster():
    sizes = {}
    for roster in (1, 2, 30, 120):
        epoch = pe.mint_epoch(KeyPair.generate(), group_id=GROUP,
                              recipients=[_stand_in(i) for i in range(roster)],
                              cited_heads=["cd" * 32])
        grants, bridge = epoch.rows[:-1], epoch.rows[-1]
        assert len(grants) == pe.grant_slots(roster)
        sizes[roster] = {len(g) for g in grants}
    assert set().union(*sizes.values()) == {512}


# -- padding a key change (auto-2vpoe) -------------------------------------------

def _mint(roster, heads=("cd" * 32,)):
    recipients = [_stand_in(i) for i in range(roster)]
    return recipients, pe.mint_epoch(KeyPair.generate(), group_id=GROUP,
                                     recipients=recipients, cited_heads=list(heads))


def test_a_key_change_appends_the_same_rows_and_bytes_whatever_the_roster():
    shapes = {}
    for roster in (1, 2, 10, 50, 100):
        _recipients, epoch = _mint(roster)
        assert len(epoch.rows) == 101, roster
        shapes[roster] = (len(epoch.rows), sum(map(len, epoch.rows)),
                          sorted(len(r) for r in epoch.rows))
    assert len(set(map(str, shapes.values()))) == 1, shapes


def test_a_roster_over_the_pad_rounds_up_to_the_next_hundred():
    assert [pe.grant_slots(n) for n in (1, 100, 101, 200, 201)] == [100, 100, 200, 200, 300]
    _recipients, epoch = _mint(101)
    assert len(epoch.rows) == 201
    assert len(epoch.rows[-1]) == len(_mint(200)[1].rows[-1]) == 32768


def test_the_grant_rows_reveal_nothing_by_position():
    # Append order would otherwise reveal n: the real grants are not a prefix.
    def real_positions():
        recipients, epoch = _mint(1)
        return epoch.rows.index(_own_grant(epoch, recipients[0].kem_private))
    assert len({real_positions() for _ in range(8)}) > 1


def test_every_real_recipient_still_opens_its_grant_and_no_decoy(world):
    epoch = _epoch(world, members=(0, 1, 2))
    for index in (0, 1, 2):
        reader = pe.PoolReader(_kem_private(world, index))
        opened = reader.ingest(_rows(epoch.rows))
        assert [o.kind for o in opened].count(pe.ROSTER_GRANT) == 1
        assert reader.statements[epoch.epoch_id] == epoch.statement
        # 97 decoys and 2 grants to the others: all simply not opened, alike.
        assert len(reader._waiting) == len(epoch.rows) - 2


def test_a_decoy_has_a_grant_s_outward_shape(world):
    credential = _credential(world, 0)
    epoch = _epoch(world)
    grants = [pe.seal_grant(epoch.epoch_id, epoch.roster_key, credential.kem_public_key)
              for _ in range(200)]
    decoys = [pe.decoy_grant() for _ in range(200)]
    for population in (grants, decoys):
        assert {len(r) for r in population} == {pe.GRANT_ROW_BYTES}
        for row in population:
            X25519PublicKey.from_public_bytes(row[:pe.ENC_LEN])
        assert {row[31] >> 7 for row in population} == {0}
        assert len({row[0] for row in population}) > 100
        assert len({row[-1] for row in population}) > 100


def test_the_bridge_bucket_is_fixed_up_to_the_pad():
    assert {len(_mint(n)[1].rows[-1]) for n in (1, 10, 100)} == {8192}


def test_a_body_over_the_cap_is_refused(world):
    epoch = _epoch(world)
    room = pe.MAX_ROW_BYTES - pe.ENC_LEN - pe.TAG_LEN - 5
    assert len(pe.seal_under_epoch(pe.LOG_EVENT, epoch.epoch_id, epoch.roster_key, b"x" * room)) \
        == pe.MAX_ROW_BYTES
    with pytest.raises(pe.EnvelopeError):
        pe.seal_under_epoch(pe.LOG_EVENT, epoch.epoch_id, epoch.roster_key, b"x" * (room + 1))


# -- roster epochs ---------------------------------------------------------------

def test_a_newcomer_holding_only_the_current_key_reads_the_whole_log(world):
    e1 = _epoch(world, members=(0,))
    e2 = _epoch(world, members=(0, 1), prev=(e1.epoch_id, e1.roster_key))
    e3 = _epoch(world, members=(0, 1, 2), prev=(e2.epoch_id, e2.roster_key))
    log = [pe.seal_under_epoch(pe.LOG_EVENT, e.epoch_id, e.roster_key, f"event {i}".encode())
           for i, e in enumerate((e1, e2, e3))]
    # Arrival order puts the old rows first, before any key that opens them.
    pool = _rows(log) + _rows(e1.rows) + _rows(e2.rows) + _rows(e3.rows)
    newcomer = pe.PoolReader(_kem_private(world, 2))
    newcomer.ingest(pool)
    events = sorted(o.body for o in newcomer.opened.values() if o.kind == pe.LOG_EVENT)
    assert events == [b"event 0", b"event 1", b"event 2"]
    grants = {o.epoch_id for o in newcomer.opened.values() if o.kind == pe.ROSTER_GRANT}
    assert grants == {e3.epoch_id}                     # reached e1, e2 by bridge only
    assert newcomer.statements == {e.epoch_id: e.statement for e in (e1, e2, e3)}
    assert newcomer.bridges() == {e3.epoch_id: e2.epoch_id, e2.epoch_id: e1.epoch_id}


def test_a_forged_statement_is_refused(world):
    epoch = _epoch(world)
    key = epoch.roster_key
    assert pe.verify_statement(epoch.statement, key)
    assert not pe.verify_statement(epoch.statement, os.urandom(32))   # swapped R_e
    tampered = pe.EpochStatement(**{
        **{f: getattr(epoch.statement, f) for f in pe._STATEMENT_FIELDS},
        "recipients": tuple(sorted(epoch.statement.recipients + ("ef" * 32,))),
    })
    assert not pe.verify_statement(tampered, key)
    resigned = pe.EpochStatement(**{
        **{f: getattr(tampered, f) for f in pe._STATEMENT_FIELDS},
        "signature": KeyPair.generate().sign_hex(tampered.signing_input()),
    })
    assert not pe.verify_statement(resigned, key)   # signed by a key not its signer


def test_an_epoch_whose_bridge_statement_does_not_verify_shows_nothing(world):
    """A real grant and a real key, but the statement in the bridge row is
    not this epoch's signed commitment to that key: nothing sealed under the
    epoch is reported, and its claimed previous key is never followed."""
    honest = _epoch(world, members=(2,))
    epoch = _epoch(world, members=(2,), prev=(honest.epoch_id, honest.roster_key))
    grant = pe.seal_grant(epoch.epoch_id, epoch.roster_key, _credential(world, 2).kem_public_key)
    event = pe.seal_under_epoch(pe.LOG_EVENT, epoch.epoch_id, epoch.roster_key, b"event")
    other = _epoch(world, members=(2,))
    forged = {
        "another epoch's statement": other.statement,
        "re-signed by a stranger": pe.EpochStatement(**{
            **{f: getattr(epoch.statement, f) for f in pe._STATEMENT_FIELDS},
            "signature": KeyPair.generate().sign_hex(epoch.statement.signing_input()),
        }),
    }
    for name, statement in forged.items():
        body = canonical_json({
            "statement": statement.to_json().decode(),
            "prev_roster_key": base64.b64encode(honest.roster_key).decode(),
        })
        bridge = pe.seal_under_epoch(pe.EPOCH_BRIDGE, epoch.epoch_id, epoch.roster_key, body)
        reader = pe.PoolReader(_kem_private(world, 2))
        assert reader.ingest(_rows([grant, bridge, event])) == [], name
        assert reader.statements == {} and honest.epoch_id not in reader.epoch_keys, name


def test_the_epoch_rule_requires_exactly_the_roster(world):
    epoch = _epoch(world, members=(0, 1))
    roster = {_credential(world, i).persona for i in (0, 1)}
    assert pe.epoch_matches(epoch.statement, roster)
    assert not pe.epoch_matches(epoch.statement, roster | {_credential(world, 2).persona})
    assert not pe.epoch_matches(epoch.statement, roster - {_credential(world, 1).persona})


# -- trial cost ------------------------------------------------------------------

def test_each_row_is_hpke_tried_once_per_reader(world, monkeypatch):
    epoch = _epoch(world)
    others = _epoch(world, members=(2,))
    log = [pe.seal_under_epoch(pe.LOG_EVENT, epoch.epoch_id, epoch.roster_key, b"e")
           for _ in range(5)]
    pool = _rows(log + list(others.rows)) + _rows(epoch.rows)
    calls = []
    real = pe.hpke_open
    monkeypatch.setattr(pe, "hpke_open", lambda *a: calls.append(1) or real(*a))
    reader = pe.PoolReader(_kem_private(world, 0))
    reader.ingest(pool[:3])
    reader.ingest(pool)          # the same rows again, plus the rest
    reader.ingest(pool)
    # Log rows waited for the key and opened by AEAD; the epoch's bridge row
    # arrived after its grant and opened by AEAD at once; none was tried twice.
    assert len(calls) == len(pool) - 1
    assert sum(o.kind == pe.LOG_EVENT for o in reader.opened.values()) == 5
