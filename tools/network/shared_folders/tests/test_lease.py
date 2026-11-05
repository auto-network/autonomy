"""The lease Setting's two states and the host's writes to it
(graph://0fba493b-78d v8, component 2)."""
from __future__ import annotations

import pytest

import tools.graph.schemas  # noqa: F401 — registers every set
from tools.graph.schemas.registry import SchemaValidationError, declared_home, validate_payload
from tools.graph.schemas.shared_folder_lease import LEASE_SET_ID
from tools.network.shared_folders.arrival import arrival_from
from tools.network.shared_folders.lease import LEASE_TTL_S, LeaseHeld, LeaseStore

A_MACHINE, B_MACHINE = "a" * 64, "b" * 64
PERSONA = "c" * 64
FID = "librarian-db"


class Rows:
    """An in-memory stand-in for one org's settings rows."""

    def __init__(self):
        self.rows: dict[str, dict] = {}
        self.writes = 0

    def read_key(self, set_id, key, *, org, peers):
        assert set_id == LEASE_SET_ID and peers == []
        row = self.rows.get(key)
        return dict(row) if row else None

    def upsert(self, set_id, revision, key, payload, *, org):
        validate_payload(set_id, revision, payload)
        self.writes += 1
        self.rows[key] = {"id": f"id-{key}", "payload": dict(payload)}

    def remove(self, setting_id, *, org):
        self.rows = {k: v for k, v in self.rows.items() if v["id"] != setting_id}


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def env():
    rows, clock = Rows(), Clock()
    store = LeaseStore("autonomy", read_key=rows.read_key, upsert=rows.upsert,
                       remove=rows.remove, clock=clock)
    return rows, clock, store


def test_the_lease_set_lives_in_the_organization():
    assert declared_home(LEASE_SET_ID) == "organization"


@pytest.mark.parametrize("change", [
    {"machine": "short"}, {"persona": ""}, {"expires": -1}, {"expires": True},
    {"session": ""}, {"owner": "x"},
])
def test_a_lease_value_refuses(change):
    value = {"session": "auto-1", "machine": A_MACHINE, "persona": PERSONA, "expires": 10}
    with pytest.raises(SchemaValidationError):
        validate_payload(LEASE_SET_ID, 1, {**value, **change})


def test_free_then_held_then_free(env):
    rows, clock, store = env
    assert store.holder(FID) is None                                  # Free: no value
    lease = store.claim(FID, session="auto-1", machine=A_MACHINE, persona=PERSONA)
    assert lease.expires == int(clock.now) + LEASE_TTL_S
    assert store.holder(FID).session == "auto-1"                      # Held
    assert store.release(FID, session="auto-1", machine=A_MACHINE)
    assert store.holder(FID) is None and FID not in rows.rows         # Free again


def test_a_claim_while_held_by_another_session_is_refused(env):
    _rows, _clock, store = env
    store.claim(FID, session="auto-1", machine=A_MACHINE, persona=PERSONA)
    with pytest.raises(LeaseHeld) as refused:
        store.claim(FID, session="auto-2", machine=A_MACHINE, persona=PERSONA)
    assert refused.value.holder.session == "auto-1"
    # Same session name on another machine is another holder.
    with pytest.raises(LeaseHeld):
        store.claim(FID, session="auto-1", machine=B_MACHINE, persona=PERSONA)


def test_an_expired_value_is_free_and_another_session_may_take_it(env):
    _rows, clock, store = env
    store.claim(FID, session="auto-1", machine=A_MACHINE, persona=PERSONA)
    clock.now += LEASE_TTL_S + 1
    assert store.holder(FID) is None
    store.claim(FID, session="auto-2", machine=B_MACHINE, persona=PERSONA)
    assert store.holder(FID).machine == B_MACHINE


def test_renewal_rewrites_expires_for_the_holder_only(env):
    rows, clock, store = env
    store.claim(FID, session="auto-1", machine=A_MACHINE, persona=PERSONA)
    clock.now += 60
    renewed = store.renew(FID, session="auto-1", machine=A_MACHINE)
    assert renewed.expires == int(clock.now) + LEASE_TTL_S
    writes = rows.writes
    # The value now names someone else (their claim won): nothing is written.
    rows.rows[FID]["payload"].update(session="auto-9", machine=B_MACHINE)
    assert store.renew(FID, session="auto-1", machine=A_MACHINE) is None
    assert rows.writes == writes


def test_release_removes_only_the_holders_own_value(env):
    rows, _clock, store = env
    store.claim(FID, session="auto-1", machine=A_MACHINE, persona=PERSONA)
    assert not store.release(FID, session="auto-2", machine=A_MACHINE)
    assert not store.release(FID, session="auto-1", machine=B_MACHINE)
    assert FID in rows.rows


def test_a_lease_row_arrival_names_its_folder():
    class Address:
        set_id, key = LEASE_SET_ID, FID

    arrival = arrival_from([Address()])
    assert arrival is not None and arrival.leases == {FID}
    assert arrival.folder_ids == frozenset()   # the folder service has nothing to do
