"""What the server says of a file another computer has named and that hasn't
come here yet: the row waits, with its name and size, in the organization's
own store."""
import pytest

from tools.dashboard.tests.test_api_writes_ops_migration import (  # noqa: F401
    _make_peer_note, dashboard_client, orgs_root,
)
from tools.graph.db import GraphDB
from tools.network.fleet_sync.catalog import encode_value, quarantine_unrealized
from tools.network.fleet_sync.codec import Mutation, encode_mutation_frame
from tools.network.fleet_sync_scheduler import RELAY_FILE_MAX_BYTES

PHOTO, FILM = "aaaa1111-222-photo", "bbbb1111-222-film"
IN = {"X-Graph-Org": "anchore"}


def _waits(path, att_id, filename, size, source_id):
    values = {"id": att_id, "hash": "ab" * 32, "filename": filename, "mime_type": "image/png", "size_bytes": size,
              "source_id": source_id, "turn_number": None, "metadata": {}, "alt_text": None,
              "created_at": "2026-12-23T00:00:00Z"}
    frame = encode_mutation_frame(Mutation("attachments", (att_id,), 5, False, tuple(sorted(values.items()))))
    db = GraphDB(path)
    try:
        quarantine_unrealized(db.conn, [("attachments", (att_id,), "attachment_bytes_unavailable")], watermark=5,
                              replay={encode_value(["attachments", [att_id]]): (frame, "cd" * 32, "t1", 0)})
    finally:
        db.close()


@pytest.fixture
def note(dashboard_client, orgs_root):  # noqa: F811
    source = _make_peer_note(orgs_root / "anchore.db", title="Borrowing the drill")
    _waits(orgs_root / "anchore.db", PHOTO, "drill.png", 300_000, source)
    _waits(orgs_root / "anchore.db", FILM, "drill.mp4", RELAY_FILE_MAX_BYTES + 1, source)
    return source


def test_the_note_lists_what_is_on_its_way(dashboard_client, note):  # noqa: F811
    body = dashboard_client.get(f"/api/source/{note}/attachments", headers=IN).json()
    assert body["attachments"] == []
    assert sorted((w["filename"], w["size_bytes"], w["needs_direct"]) for w in body["waiting"]) == [
        ("drill.mp4", RELAY_FILE_MAX_BYTES + 1, True), ("drill.png", 300_000, False)]
    assert dashboard_client.get("/api/source/00000000-000/attachments", headers=IN).json()["waiting"] == []


@pytest.mark.parametrize("path", ["/api/attachment/", "/api/resolve/"])
def test_the_missing_file_itself_says_what_it_is(dashboard_client, note, path):  # noqa: F811
    reply = dashboard_client.get(path + PHOTO[:12], headers=IN)
    assert reply.status_code == 404 and reply.json()["waiting"]["filename"] == "drill.png"
    unknown = dashboard_client.get(path + "cccc1111-222", headers=IN)
    assert unknown.status_code == 404 and "waiting" not in unknown.json()


def test_a_store_that_never_synchronized_waits_for_nothing(dashboard_client):  # noqa: F811
    from tools.graph import ops
    assert ops.waiting_attachments(org="autonomy") == []


def test_another_organization_is_told_nothing_of_it(dashboard_client, note):  # noqa: F811
    from tools.graph import ops
    assert ops.waiting_attachments(note, org="autonomy") == []
    assert len(ops.waiting_attachments(note, org="anchore")) == 2
