"""A private secret's live value is chosen over chain entries, and a
superseded row is deleted at once (auto-owoib; graph://bcb3e06d-a57 Q3, Q6;
graph://cf0d6b23-7ee §8 "Concurrent updates and sync", R10-R12).

Members' dashboards on two machines, each machine its own organization store,
synced by the REAL fleet ingest (``materialize`` of the source store's
snapshot, optionally holding pool rows back):

- an update deletes the row it superseded, whose entry still folds;
- two concurrent updates converge on the same value on both machines, in
  either sync order, with only the winner's row left; a chain of two writes
  outranks one concurrent write (causal height);
- a machine holding the winning entry without its row shows the secret as
  pending, never the older value, and deletes nothing;
- an entry naming an object other than its row's does not count;
- two machines first-writing one name concurrently are merged into one slot;
  until a row of the other's object arrives, each shows its own value and
  deletes nothing (pending holds within one object);
- a timestamp decides nothing.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager

import pytest

from tools.graph.db import GraphDB
from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_SET_ID as POOL
from tools.vault.key_holder import VaultKeyCache
from tools.vault.tests.org_vault_harness import ORG, TEST_SET
from tools.vault.tests.test_private_storage_domain import _Org

KEY = "ghcr-token"


class _Machines:
    """Two machines of one organization: each its own org store."""

    def __init__(self, tmp_path, monkeypatch):
        self.monkeypatch = monkeypatch
        self.dirs = {}
        monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
        for name in ("m1", "m2"):
            path = tmp_path / name / "orgs"
            path.mkdir(parents=True)
            self.dirs[name] = path
            self.use(name)
            GraphDB.create_org_db(ORG, root=path).close()
        self.use("m1")

    def use(self, name):
        GraphDB.close_all_pooled()
        self.monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(self.dirs[name]))

    @contextmanager
    def on(self, name):
        self.use(name)
        yield

    def _path(self, name):
        return self.dirs[name] / f"{ORG}.db"

    def pool(self, name):
        with closing_conn(self._path(name)) as conn:
            return {k for (k,) in conn.execute("SELECT key FROM settings WHERE set_id=?", (POOL,))}

    def sync(self, src, dst, *, hold=()):
        """Deliver *src*'s replicated rows (the pool, its deletion records,
        the members' published credentials) to *dst* through the real
        ingest, except the pool rows keyed in *hold*."""
        from tools.network.fleet_sync.codec import decode_stream
        from tools.network.fleet_sync.materialize import materialize
        from tools.network.fleet_sync.snapshot import encode_snapshot

        GraphDB.close_all_pooled()
        with closing_conn(self._path(src)) as conn:
            payload = encode_snapshot(conn)
        wanted = []
        for mutation in decode_stream(payload):
            values = dict(mutation.values)
            if mutation.table == "settings" and values.get("set_id") == POOL \
                    and values.get("key") in hold:
                continue
            wanted.append(mutation)
        # A snapshot carries live rows only. A deletion travels as its record
        # and the row's tombstone in one transaction (private_pool.delete_row),
        # so send the tombstone of every pool row src deleted that dst holds.
        from tools.graph.schemas.org_private_deletion import PRIVATE_DELETION_SET_ID
        from tools.graph.schemas.org_private_envelope import PRIVATE_ENVELOPE_REVISION
        from tools.network.fleet_sync.codec import Mutation

        deleted_at_src = {json.loads(dict(m.values)["payload"])["row"] if isinstance(
            dict(m.values)["payload"], str) else dict(m.values)["payload"]["row"]
            for m in wanted if m.table == "settings"
            and dict(m.values).get("set_id") == PRIVATE_DELETION_SET_ID}
        for key in sorted(deleted_at_src & self.pool(dst)):
            wanted.append(Mutation("settings", (POOL, PRIVATE_ENVELOPE_REVISION, key, "raw", "base"),
                                   2**62, True))
        with closing_conn(self._path(dst)) as conn:
            materialize(conn, wanted)
            conn.commit()


@contextmanager
def closing_conn(path):
    conn = sqlite3.connect(path)
    try:
        yield conn
    finally:
        conn.close()


@pytest.fixture
def two(tmp_path, monkeypatch):
    machines = _Machines(tmp_path, monkeypatch)
    org = _Org(monkeypatch, members=("alice", "bob"))       # charters on m1
    org.seal("alice", "g-1", "v1")
    machines.sync("m1", "m2")
    return machines, org


def _on(machines, org, machine, name):
    """*name*'s dashboard on *machine*: a fresh view of that machine's pool,
    its key cache recovered."""
    machines.use(machine)
    view = org.fresh_view(name)
    org.views[name] = view
    org.caches[name] = VaultKeyCache()
    view.recover(org.caches[name])
    return view


def _write(machines, org, machine, name, value, *, key=KEY):
    view = _on(machines, org, machine, name)
    before = machines.pool(machine)
    org.seal(name, f"s-{value}", value, key=key)
    view.refresh()
    return {k for k in machines.pool(machine) - before if k in view._content_rows}


def _read(machines, org, machine, name, *, key=KEY):
    view = _on(machines, org, machine, name)
    view.refresh(org.caches[name])
    row = view.judge(org.caches[name]).get((org.group, TEST_SET, key))
    return None if row is None else row.value()["value"]


def _slot_rows(machines, org, machine, name, *, key=KEY):
    view = _on(machines, org, machine, name)
    cache = org.caches[name]
    return [r for r in view.rows(cache) if r.key == key]


def test_an_update_deletes_the_row_it_superseded_and_its_entry_stays(two):
    machines, org = two
    view = _on(machines, org, "m1", "alice")
    [old] = [r.row_key for r in view.rows(org.caches["alice"]) if r.key == KEY]
    entries_before = set(view.seams()[0].group_contents)

    _write(machines, org, "m1", "alice", "v2")

    assert old not in machines.pool("m1")
    assert [r.value()["value"] for r in _slot_rows(machines, org, "m1", "alice")] == ["v2"]
    view = _on(machines, org, "m1", "alice")
    assert entries_before < set(view.seams()[0].group_contents)   # the marker still folds
    assert _read(machines, org, "m1", "alice") == "v2"


@pytest.mark.parametrize("order", ["m1 first", "m2 first"])
def test_a_chain_of_writes_outranks_a_concurrent_write_in_either_sync_order(two, order):
    """Alice writes twice on m1 while Bob writes once on m2, concurrently:
    Alice's second entry is causally higher, so it wins everywhere."""
    machines, org = two
    _write(machines, org, "m1", "alice", "a-2")
    _write(machines, org, "m1", "alice", "a-3")
    _write(machines, org, "m2", "bob", "b-2")

    pairs = [("m1", "m2"), ("m2", "m1")] if order == "m1 first" else [("m2", "m1"), ("m1", "m2")]
    for src, dst in pairs:
        machines.sync(src, dst)

    assert _read(machines, org, "m1", "alice") == "a-3"
    assert _read(machines, org, "m2", "bob") == "a-3"
    for machine, name in (("m1", "alice"), ("m2", "bob")):
        assert [r.value()["value"] for r in _slot_rows(machines, org, machine, name)] == ["a-3"]


def test_concurrent_updates_of_equal_height_converge_on_one_value(two):
    machines, org = two
    _write(machines, org, "m1", "alice", "a-2")
    _write(machines, org, "m2", "bob", "b-2")
    machines.sync("m1", "m2")
    machines.sync("m2", "m1")

    on_m1 = _read(machines, org, "m1", "alice")
    on_m2 = _read(machines, org, "m2", "bob")
    assert on_m1 == on_m2 and on_m1 in {"a-2", "b-2"}
    for machine, name in (("m1", "alice"), ("m2", "bob")):
        assert [r.value()["value"] for r in _slot_rows(machines, org, machine, name)] == [on_m1]


def test_the_winners_entry_without_its_row_is_pending_and_deletes_nothing(two):
    machines, org = two
    held_back = _write(machines, org, "m1", "alice", "v2")
    machines.sync("m1", "m2", hold=held_back)

    assert _read(machines, org, "m2", "bob") is None                 # never the older v1
    assert [r.value()["value"] for r in _slot_rows(machines, org, "m2", "bob")] == ["v1"]

    machines.sync("m1", "m2")
    assert _read(machines, org, "m2", "bob") == "v2"
    assert [r.value()["value"] for r in _slot_rows(machines, org, "m2", "bob")] == ["v2"]


def test_an_entry_naming_another_object_does_not_count(two, monkeypatch):
    from tools.vault.private_domain import PrivateView

    machines, org = two
    real = PrivateView.content_entry

    def elsewhere(self, group_id, digest, signer, author, object_id):
        return real(self, group_id, digest, signer, author, "ee" * 32)

    monkeypatch.setattr(PrivateView, "content_entry", elsewhere)
    _write(machines, org, "m1", "alice", "v2")
    monkeypatch.setattr(PrivateView, "content_entry", real)

    assert _read(machines, org, "m1", "alice") == "v1"


def test_two_first_writes_of_one_name_are_merged_into_one_slot(two):
    machines, org = two
    _write(machines, org, "m1", "alice", "a-new", key="new-token")
    _write(machines, org, "m2", "bob", "b-new", key="new-token")
    machines.sync("m1", "m2")
    machines.sync("m2", "m1")

    on_m1 = _read(machines, org, "m1", "alice", key="new-token")
    on_m2 = _read(machines, org, "m2", "bob", key="new-token")
    assert on_m1 == on_m2 and on_m1 in {"a-new", "b-new"}
    for machine, name in (("m1", "alice"), ("m2", "bob")):
        rows = _slot_rows(machines, org, machine, name, key="new-token")
        assert [r.value()["value"] for r in rows] == [on_m1]
    # The next write reuses the merged slot's object.
    [winner] = _slot_rows(machines, org, "m1", "alice", key="new-token")
    _write(machines, org, "m1", "alice", "a-next", key="new-token")
    [row] = _slot_rows(machines, org, "m1", "alice", key="new-token")
    assert row.header.object_id == winner.header.object_id


def test_a_timestamp_decides_nothing(two, monkeypatch):
    """A first write stamped far in the future still loses to the write that
    follows it in the chain."""
    from tools.network import clock

    machines, org = two
    monkeypatch.setattr(clock, "now_ms", lambda: 9_999_999_999_999)
    _write(machines, org, "m1", "alice", "future")
    monkeypatch.undo()
    machines.use("m1")
    _write(machines, org, "m1", "alice", "later")
    assert _read(machines, org, "m1", "alice") == "later"


def test_a_nameless_winning_object_shows_the_local_value_until_its_row_arrives(two):
    """Alice and Bob first-write one name concurrently, so two objects. Bob
    writes it twice, so his object's winner is causally higher. Alice gets
    Bob's entries but not his rows: she cannot name his object, shows her
    own value, and deletes nothing; once his rows arrive, both converge on
    Bob's value and Alice's row is deleted."""
    machines, org = two
    _write(machines, org, "m1", "alice", "a-new", key="new-token")
    bobs = _write(machines, org, "m2", "bob", "b-new", key="new-token")
    bobs |= _write(machines, org, "m2", "bob", "b-new-2", key="new-token")

    machines.sync("m2", "m1", hold=bobs)
    assert _read(machines, org, "m1", "alice", key="new-token") == "a-new"
    assert [r.value()["value"] for r in _slot_rows(machines, org, "m1", "alice",
                                                   key="new-token")] == ["a-new"]

    machines.sync("m2", "m1")
    machines.sync("m1", "m2")
    assert _read(machines, org, "m1", "alice", key="new-token") == "b-new-2"
    assert _read(machines, org, "m2", "bob", key="new-token") == "b-new-2"
    for machine, name in (("m1", "alice"), ("m2", "bob")):
        assert [r.value()["value"] for r in _slot_rows(machines, org, machine, name,
                                                       key="new-token")] == ["b-new-2"]
