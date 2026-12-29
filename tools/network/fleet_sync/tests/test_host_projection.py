"""The host projection (beads auto-yhsbs.4, auto-xaegu; decision note
graph://d8214670-eb6 Q7, T4, T8; graph://f7dc2e42-622 part A): a sync request
from a persona holding the host role is served the sets whose schema declares
``@host_readable`` -- the organization's ledger events, adopted membership
checkpoints, shared folders and folder heads -- and zero rows of any other
table or Settings set; an ordinary member is served FULL as before; the
choice is the server's, read from the fold at the request."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from tools.graph.db import GraphDB
from tools.network.fleet_sync.authored_sweep import read_live_authored_page
from tools.network.fleet_sync.projection import Projection
from tools.network.fleet_sync.streaming import iter_indexed_snapshot_mutations
from tools.network.fleet_sync.tests.test_projection import (
    ORIGIN, _catalog, _insert_setting, _seed_mixed,
)
from tools.network import fleet_sync_scheduler as fss

CHECKPOINT_SET = "autonomy.network.membership-checkpoint"
LEDGER_SET = "autonomy.org.ledger-event"
FOLDER_SET = "autonomy.org.shared-folder"
HEAD_SET = "autonomy.org.shared-folder-head"
LEASE_SET = "autonomy.org.shared-folder-lease"
#: A workspace's recipe: a Firecracker host builds its golden from it
#: (design graph://11b8d0f1-4b0 §6.7, auto-ioidh).
PROVISION_SET = "autonomy.workspace.provision"
#: A host refuses a computer its member has removed.
ENDED_SET = "autonomy.org.ended-computer"
HOST_SETS = {LEDGER_SET, CHECKPOINT_SET, FOLDER_SET, HEAD_SET, PROVISION_SET, ENDED_SET}


def test_the_host_surface_is_what_the_schemas_declare_and_no_list_in_code():
    """Who may read a set is declared by its schema (graph://d72e25ec-a41):
    exactly these six declare ``@host_readable``; the lease set, which a
    host has no use for, does not."""
    from tools.graph.schemas import get_schema, host_readable_set_ids
    from tools.network.fleet_sync import projection

    assert host_readable_set_ids() == HOST_SETS
    assert projection.host_set_ids() == HOST_SETS
    assert not hasattr(projection, "HOST_SET_IDS")
    assert LEASE_SET not in projection.host_set_ids()
    assert get_schema(LEASE_SET, 1) is not None        # registered, just not declared
    for set_id in HOST_SETS:
        assert projection.host_address_admitted("settings", (set_id, 1, "k", "raw", "base"))
    assert not projection.host_address_admitted("settings", (LEASE_SET, 1, "k", "raw", "base"))
    assert not projection.host_address_admitted("sources", (FOLDER_SET,))


def _seed(catalog):
    _seed_mixed(catalog)   # sources, satellites, comments, captures, settings
    with catalog.transaction(1100, "checkpoint"):
        _insert_setting(catalog.conn, identity="set_cp", set_id=CHECKPOINT_SET,
                        key="default", state="raw")
        _insert_setting(catalog.conn, identity="set_folder", set_id=FOLDER_SET,
                        key="developer-storage", state="raw")
        _insert_setting(catalog.conn, identity="set_head", set_id=HEAD_SET,
                        key="developer-storage", state="raw")
        _insert_setting(catalog.conn, identity="set_lease", set_id=LEASE_SET,
                        key="developer-storage", state="raw")
        _insert_setting(catalog.conn, identity="set_provision", set_id=PROVISION_SET,
                        key="autonomy-developer", state="raw")
        _insert_setting(catalog.conn, identity="set_ended", set_id=ENDED_SET,
                        key="ab" * 32, state="raw")


def test_every_serve_path_under_host_emits_only_the_host_readable_sets(tmp_path: Path):
    db = GraphDB(tmp_path / "org.db")
    try:
        catalog = _catalog(db)
        _seed(catalog)
        walk = list(iter_indexed_snapshot_mutations(db.conn, projection=Projection.HOST))
        delta = list(catalog.iter_mutations(projection=Projection.HOST))
        page = read_live_authored_page(db.conn, frontier={ORIGIN: 1 << 62},
                                       max_records=1000, max_bytes=1 << 20,
                                       projection=Projection.HOST)
        for name, items in (("walk", walk), ("delta", [m.mutation for m in delta])):
            assert {m.table for m in items} == {"settings"}, name
            assert {m.address[0] for m in items} == HOST_SETS, name
        assert page.records and {r.mutation.table for r in page.records} == {"settings"}
        assert {r.mutation.address[0] for r in page.records} == HOST_SETS
        # The same store under FULL still serves everything (an ordinary member).
        full = list(catalog.iter_mutations(projection=Projection.FULL))
        assert {m.mutation.table for m in full} >= {"sources", "thoughts", "settings"}
    finally:
        db.close()


def test_no_tombstone_of_another_set_reaches_a_host(tmp_path: Path):
    db = GraphDB(tmp_path / "org.db")
    try:
        catalog = _catalog(db)
        _seed(catalog)
        with catalog.transaction(2000, "deletes"):
            db.conn.execute("DELETE FROM settings WHERE id IN ('set_reach','set_ledger','set_lease','set_head')")
            db.conn.execute("DELETE FROM sources WHERE id='s_raw'")
        delta = [m.mutation for m in catalog.iter_mutations(projection=Projection.HOST)
                 if m.mutation.tombstone]
        assert sorted((m.table, m.address[0]) for m in delta) == [
            ("settings", LEDGER_SET), ("settings", HEAD_SET)]
    finally:
        db.close()


class _Channel:
    def __init__(self, personas):
        self.personas = personas

    def admitted(self, machine_pub):
        persona = self.personas.get(machine_pub)
        return SimpleNamespace(persona_pub=persona) if persona else None


def _scheduler(is_host):
    scheduler = object.__new__(fss.FleetSyncScheduler)
    scheduler.config = SimpleNamespace(is_host=is_host)
    scheduler._host_check_failing = {}
    channel = _Channel({"host-machine": "host-persona", "home-machine": "home-persona", "my-other": "own-persona"})
    channel.persona_pub = "own-persona"
    scheduler._org_channel_for_genesis = lambda genesis: channel if genesis == "G" else None
    return scheduler


def test_the_server_chooses_host_from_the_fold_never_from_the_request():
    hosts = {("G", "host-persona")}
    s = _scheduler(lambda genesis, persona: (genesis, persona) in hosts)
    assert s._projection_for(False, "G", "host-machine") is Projection.HOST
    assert s._projection_for(False, "G", "home-machine") is Projection.MEMBER  # another person
    assert s._projection_for(False, "G", "my-other") is Projection.FULL        # one's own computer
    assert s._projection_for(False, "G", "never-seen") is Projection.MEMBER    # unknown is another
    assert s._projection_for(False, None, "host-machine") is Projection.FULL   # personal
    assert s._projection_for(True, "G", "host-machine") is Projection.PUBLIC   # a follow
    hosts.clear()                                     # the role revoked at the head
    assert s._projection_for(False, "G", "host-machine") is Projection.MEMBER


def test_a_host_pull_walks_only_the_transactions_it_is_sent_rows_of(tmp_path: Path):
    """SJC-3, 2026-11-25: a host's pull of an organization store was sent
    107,094 notices of transactions it had no right to read, for 15 rows.
    The serve's pager now lists, for a host, only transactions a winner in a
    host-readable set still cites: the hidden ones are not walked, built or
    named. (The host's position passes them by the write floor that ends
    the reply.)"""
    from tools.network.fleet_sync.projection import host_address_ranges
    from tools.network.fleet_sync.codec import encode_value

    db = GraphDB(tmp_path / "org.db")
    try:
        catalog = _catalog(db)
        _seed(catalog)
        for i in range(300):                     # what a host never sees
            with catalog.transaction(5_000 + i, f"hidden-{i:04d}"):
                _insert_setting(catalog.conn, identity=f"lease-{i}", set_id=LEASE_SET,
                                key=f"k{i}", state="raw")
        with catalog.transaction(9_000, "head-2"):
            db.conn.execute("UPDATE settings SET payload='{\"g\":2}' WHERE id='set_head'")
        full = catalog.next_transaction_heads_for_origin(ORIGIN, 0, None, limit=5_000)
        host = catalog.next_transaction_heads_for_origin(
            ORIGIN, 0, None, limit=5_000, projection=Projection.HOST)
        assert len(full) >= 300
        sent = []
        for ref, _ts, txid in full:
            items, _more = catalog.transaction_group(
                ref, ORIGIN, txid, offset=0, limit=10_000, projection=Projection.HOST)
            if items:
                sent.append(txid)
        assert [txid for _ref, _ts, txid in host] == sent
        assert "head-2" in sent and not any(t.startswith("hidden-") for t in sent)
        assert len(sent) < 10
        # The ranges are the admission rule, on the bytes: signed (six-item)
        # and unsigned addresses of each host-readable set, nothing else.
        ranges = host_address_ranges()

        def in_ranges(address):
            blob = encode_value(["settings", list(address)])
            return any(low <= blob < high for low, high in ranges)

        for set_id in HOST_SETS:
            assert in_ranges((set_id, 1, "k", "raw", "base"))
            assert in_ranges((set_id, 1, "k", "raw", "base", "ab" * 32))
            assert not in_ranges((set_id + "x", 1, "k", "raw", "base"))
            assert not in_ranges((set_id[:-1], 1, "k", "raw", "base"))
        assert not in_ranges((LEASE_SET, 1, "k", "raw", "base"))
    finally:
        db.close()


def test_a_transaction_nothing_survives_of_is_not_walked(tmp_path: Path):
    """Every row of ``first`` is overwritten by ``second``: no reader, member
    or follower, is served ``first`` or told of it."""
    db = GraphDB(tmp_path / "org.db")
    try:
        catalog = _catalog(db)
        with catalog.transaction(1_000, "first"):
            _insert_setting(catalog.conn, identity="row", set_id=LEASE_SET, key="k", state="raw")
        with catalog.transaction(2_000, "second"):
            db.conn.execute("UPDATE settings SET payload='{\"g\":2}' WHERE id='row'")
        heads = catalog.next_transaction_heads_for_origin(ORIGIN, 0, None, limit=10)
        assert [txid for _ref, _ts, txid in heads] == ["second"]
        follow = catalog.next_follow_transaction_heads(0, None, through_ns=5_000, limit=10)
        assert [txid for _ref, _ts, txid, _origin in follow] == ["second"]
    finally:
        db.close()
