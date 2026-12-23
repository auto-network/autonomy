"""A note's versions keep their order on other machines, however fast they
were saved: sync orders them by the second and breaks ties by content hash."""
from tools.graph import ops
from tools.graph.db import GraphDB
from tools.graph.tests.test_ops_writes import orgs_root  # noqa: F401 — the fixture
from tools.network.fleet_sync.codec import decode_stream
from tools.network.fleet_sync.materialize import materialize
from tools.network.fleet_sync.snapshot import encode_snapshot


def test_versions_saved_quickly_arrive_in_order(orgs_root, tmp_path):  # noqa: F811
    GraphDB.create_org_db("personal", type_="personal").close()
    note = ops.create_note("draft 0")["id"]
    for n in range(1, 7):
        ops.update_note(note, f"draft {n}")
    # The same text again: only its time tells it from the first.
    ops.update_note(note, "draft 0")

    here = GraphDB(orgs_root.parent / "personal.db")
    there = GraphDB(tmp_path / "there" / "personal.db")
    try:
        materialize(there.conn, decode_stream(encode_snapshot(here.conn)))
        query = "SELECT content, created_at FROM note_versions WHERE source_id = ? ORDER BY version"
        mine, theirs = ([tuple(r) for r in db.conn.execute(query, (note,))] for db in (here, there))
    finally:
        here.close()
        there.close()
    assert [text for text, _ in mine] == [f"draft {n}" for n in (*range(7), 0)]
    assert theirs == mine
    times = [at for _, at in mine]
    assert times == sorted(set(times))
