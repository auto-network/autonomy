"""Tests for the Phase-A ops.* write surface (auto-iv6c5).

Covers:

* ``ops.create_note`` — source + turn-1 thought land in caller org's DB,
  attachments get dedup'd, auto-provenance edge is inserted when wired.
* ``ops.update_note`` — version bump, comment integration, cross-org
  refusal via :class:`CrossOrgWriteError`.
* ``ops.attach_file`` — attachment row lands in caller org's DB, dedup
  by hash, cross-org refusal when target source is peer-origin.
* ``ops.create_edge`` — edge lands in caller org's DB regardless of
  target source's home (beads/edges are caller-owned).
* ``ops.read_source_full`` — cross-org read with own-org full surface.
* ``ops.stats`` / ``ops.get_context`` — smoke coverage.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

import pytest

from tools.graph import cli as graph_cli
from tools.graph import db as graph_db_mod
from tools.graph import ops
from tools.graph.db import GraphDB


@pytest.fixture
def orgs_root(tmp_path, monkeypatch):
    root = tmp_path / "orgs"
    legacy = tmp_path / "legacy.db"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(root))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    # Cross-org peer-DB reads flow through the process-lifetime pool
    # (``GraphDB.for_org``); clear it so a prior test's cached handle
    # to a now-deleted tmp path can't shadow this test's new org DBs.
    GraphDB.close_all_pooled()
    try:
        yield root
    finally:
        GraphDB.close_all_pooled()


def _make_peer_note(db_path: Path, *, title: str, state: str = "raw") -> str:
    """Seed a note in ``db_path`` and return its id. Used to set up
    peer-origin rows for cross-org refusal tests."""
    from tools.graph.models import Source, Thought
    db = GraphDB(db_path)
    try:
        src = Source(
            type="note", platform="local", title=title, file_path=f"note:{title.replace(' ', '_')}",
            metadata={"tags": [], "author": "test"},
            publication_state=state,
        )
        db.insert_source(src)
        db.insert_thought(Thought(
            source_id=src.id, content=title, role="user", turn_number=1,
        ))
        db.insert_note_version(src.id, 1, title)
        db.commit()
        return src.id
    finally:
        db.close()


def _text_anchor(*, exact="A😀B", start=10):
    return {
        "v": 1,
        "kind": "text_quote",
        "note_version": 1,
        "projection": "visible_text_v1",
        "quote": {"exact": exact, "prefix": "before ", "suffix": " after"},
        "position": {
            "start": start,
            "end": start + len(exact.encode("utf-16-le")) // 2,
        },
    }


class TestAnchoredGraphComments:
    def test_plain_and_anchored_comments_round_trip(self, orgs_root):
        GraphDB.create_org_db("personal", type_="personal").close()
        note = ops.create_note("before A😀B after")
        plain = ops.add_comment(note["id"], "plain")
        anchor = _text_anchor()
        anchored = ops.add_comment(note["id"], "anchored", anchor=anchor)

        assert plain["anchor"] is None
        assert anchored["anchor"] == anchor
        assert "anchor_json" not in anchored

        conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
        try:
            stored = conn.execute(
                "SELECT anchor_json FROM note_comments WHERE id = ?",
                (anchored["id"],),
            ).fetchone()[0]
        finally:
            conn.close()
        assert stored == json.dumps(
            anchor, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )

        full = ops.read_source_full(note["id"])
        by_id = {comment["id"]: comment for comment in full["comments"]}
        assert by_id[plain["id"]]["anchor"] is None
        assert by_id[anchored["id"]]["anchor"] == anchor
        assert all("anchor_json" not in comment for comment in by_id.values())

    @pytest.mark.parametrize(
        "mutate, message",
        [
            (lambda a: a.update(extra=True), "unknown or missing"),
            (lambda a: a["quote"].update(exact=""), "non-empty"),
            (lambda a: a["quote"].update(prefix="x" * 65), "64 UTF-16"),
            (lambda a: a["quote"].update(exact="😀" * 2049), "4096 UTF-16"),
            (lambda a: a["position"].update(end=999), "must match exact"),
            (lambda a: a.update(note_version=True), "integer >= 1"),
        ],
    )
    def test_invalid_anchor_is_rejected(self, orgs_root, mutate, message):
        GraphDB.create_org_db("personal", type_="personal").close()
        note = ops.create_note("comment target")
        anchor = _text_anchor()
        mutate(anchor)

        with pytest.raises(ValueError, match=message):
            ops.add_comment(note["id"], "not written", anchor=anchor)

        db = sqlite3.connect(str(orgs_root.parent / "personal.db"))
        try:
            count = db.execute(
                "SELECT COUNT(*) FROM note_comments WHERE source_id = ?",
                (note["id"],),
            ).fetchone()[0]
        finally:
            db.close()
        assert count == 0

    def test_migrates_v9_comment_table_idempotently(self, tmp_path):
        path = tmp_path / "v9.db"
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE note_comments (
                id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL,
                content TEXT NOT NULL,
                actor TEXT DEFAULT 'user',
                integrated INTEGER DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );
            PRAGMA user_version = 9;
            """
        )
        conn.close()

        GraphDB(path).close()
        GraphDB(path).close()

        conn = sqlite3.connect(path)
        try:
            columns = {
                row[1]
                for row in conn.execute("PRAGMA table_info(note_comments)")
            }
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        finally:
            conn.close()
        assert "anchor_json" in columns
        # Compare against the constant, not a literal: this test is about the
        # migration running to completion, not about which version is current.
        from tools.graph.db import _SCHEMA_USER_VERSION

        assert version == _SCHEMA_USER_VERSION

    def test_malformed_stored_anchor_degrades_to_null(self, orgs_root):
        GraphDB.create_org_db("personal", type_="personal").close()
        note = ops.create_note("comment target")
        comment = ops.add_comment(note["id"], "legacy")
        conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
        try:
            conn.execute(
                "UPDATE note_comments SET anchor_json = ? WHERE id = ?",
                ("{not-json", comment["id"]),
            )
            conn.commit()
        finally:
            conn.close()
        assert ops.get_comment(comment["id"])["anchor"] is None


# ── create_note ──────────────────────────────────────────────


def test_create_note_lands_in_caller_org(orgs_root):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    result = ops.create_note(
        "hello anchore\nline two", tags=["pitfall"], author="pytest",
        org="anchore",
    )

    assert result["org"] == "anchore"
    assert result["lines"] == 2
    assert result["chars"] == len("hello anchore\nline two")
    assert result["source_id"] == result["id"]

    ac = sqlite3.connect(str(orgs_root / "anchore.db"))
    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        assert ac.execute(
            "SELECT COUNT(*) FROM sources WHERE id = ?", (result["id"],),
        ).fetchone()[0] == 1
        assert pc.execute(
            "SELECT COUNT(*) FROM sources WHERE id = ?", (result["id"],),
        ).fetchone()[0] == 0
        row = ac.execute(
            "SELECT content FROM thoughts WHERE source_id = ? AND turn_number = 1",
            (result["id"],),
        ).fetchone()
        assert row[0] == "hello anchore\nline two"
    finally:
        ac.close()
        pc.close()


def test_create_note_with_attachment_dedup(orgs_root, tmp_path):
    GraphDB.create_org_db("personal", type_="personal").close()

    f = tmp_path / "shot.png"
    f.write_bytes(b"PNG-DATA")

    r = ops.create_note("attach test {1}", attachments=[str(f)])
    atts = r["attachments"]
    assert len(atts) == 1
    # Placeholder substitution worked (content now references graph://<id>)
    assert "graph://" in r["content"]
    assert f"graph://{atts[0]['id'][:12]}" in r["content"]

    # Second note, same file → same attachment id (hash-dedup)
    r2 = ops.create_note("another {1}", attachments=[str(f)])
    assert r2["attachments"][0]["id"] == atts[0]["id"]


def test_create_note_leaves_attachment_tokens_in_markdown_code(
    orgs_root, tmp_path,
):
    GraphDB.create_org_db("personal", type_="personal").close()

    image = tmp_path / "shot.png"
    image.write_bytes(b"PNG-DATA")
    result = ops.create_note(
        "![diagram]({1})\n\n"
        "Inline: `{1}/NULLIF({90},0)`\n\n"
        "```text\n"
        "{1} and {77} are documented tokens\n"
        "```\n",
        attachments=[str(image)],
    )

    attachment_id = result["attachments"][0]["id"]
    assert f"![diagram](graph://{attachment_id[:12]})" in result["content"]
    assert "`{1}/NULLIF({90},0)`" in result["content"]
    assert "{1} and {77} are documented tokens" in result["content"]


def test_create_note_with_provenance_edge(orgs_root):
    GraphDB.create_org_db("personal", type_="personal").close()

    peer_src = _make_peer_note(orgs_root.parent / "personal.db", title="session-src")

    r = ops.create_note(
        "provenanced",
        auto_provenance_source_id=peer_src,
        auto_provenance_turn=5,
    )
    assert r["auto_provenance"] == {"source_id": peer_src, "turn": 5}

    # Verify the edge exists in personal.db (caller's own DB)
    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        edge_row = conn.execute(
            "SELECT relation, target_id FROM edges WHERE source_id = ?",
            (r["id"],),
        ).fetchone()
        assert edge_row is not None
        assert edge_row[0] == "conceived_at"
        assert edge_row[1] == peer_src
    finally:
        conn.close()


# ── update_note ──────────────────────────────────────────────


def test_a_note_says_who_gets_it_at_every_write(orgs_root):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    for org, before, after in (
        ("anchore", "every member of anchore.", "every member of anchore. Your sessions in other "
         "organizations can read it, and it is marked for followers."),
        ("personal", "only you.", "only you. Your sessions in all your organizations can read it."),
    ):
        note = ops.create_note(f"a draft of {org}", org=org)
        assert note["visible_to"] == before
        assert ops.update_note(note["id"], "second", org=org)["visible_to"] == before
        # In no state is a note kept from the organization's members.
        ops.promote_source(note["id"], "raw", org=org)
        assert ops.update_note(note["id"], "third", org=org)["visible_to"] == before
        for state in ("published", "canonical"):
            ops.promote_source(note["id"], state, org=org)
            assert ops.update_note(note["id"], state, org=org)["visible_to"] == after
        assert ops.update_note(note["id"], title="A title", org=org)["visible_to"] == after


def test_update_note_bumps_version(orgs_root):
    GraphDB.create_org_db("personal", type_="personal").close()

    r = ops.create_note("v1 content")
    upd = ops.update_note(r["id"], "v2 content")
    assert upd["new_version"] == 2
    assert upd["source_id"] == r["id"]
    assert upd["content"] == "v2 content"

    # Re-fetch to confirm thought updated to v2. Title is PRESERVED on
    # body-only updates — the auto-rederive that used to happen here
    # was the regression that bricked the agentic Update Title flow.
    # Title-changes require an explicit ``title=`` argument.
    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        row = conn.execute(
            "SELECT title FROM sources WHERE id = ?", (r["id"],),
        ).fetchone()
        assert row[0] == "v1 content", (
            "title must be preserved on body-only updates"
        )
        row = conn.execute(
            "SELECT content FROM thoughts WHERE source_id = ? AND turn_number = 1",
            (r["id"],),
        ).fetchone()
        assert row[0] == "v2 content"
    finally:
        conn.close()


def test_update_note_body_only_reuses_attachment_slots(orgs_root, tmp_path):
    """A text-only edit keeps positional image placeholders bound."""
    GraphDB.create_org_db("personal", type_="personal").close()

    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    first.write_bytes(b"FIRST-PNG")
    second.write_bytes(b"SECOND-PNG")

    created = ops.create_note(
        "![first]({1})\n\n![second]({2})",
        attachments=[str(first), str(second)],
    )
    first_id, second_id = [att["id"] for att in created["attachments"]]

    updated = ops.update_note(
        created["id"],
        "# Revised\n\n![second]({2})\n\n![first]({1})",
    )

    assert f"graph://{second_id[:12]}" in updated["content"]
    assert f"graph://{first_id[:12]}" in updated["content"]
    assert "{1}" not in updated["content"]
    assert "{2}" not in updated["content"]

    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        row = conn.execute(
            "SELECT metadata FROM sources WHERE id = ?",
            (created["id"],),
        ).fetchone()
        assert json.loads(row[0])["attachment_slots"] == [first_id, second_id]
        assert conn.execute(
            "SELECT COUNT(*) FROM attachments WHERE source_id = ?",
            (created["id"],),
        ).fetchone()[0] == 2
    finally:
        conn.close()


def test_update_note_legacy_slots_require_one_explicit_rebind(
    orgs_root, tmp_path,
):
    """Pre-slot notes fail safe, then persist one explicit ordered rebind."""
    GraphDB.create_org_db("personal", type_="personal").close()

    first = tmp_path / "legacy-first.png"
    second = tmp_path / "legacy-second.png"
    first.write_bytes(b"LEGACY-FIRST")
    second.write_bytes(b"LEGACY-SECOND")
    created = ops.create_note(
        "![first]({1})\n\n![second]({2})",
        attachments=[str(first), str(second)],
    )
    first_id, second_id = [att["id"] for att in created["attachments"]]

    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        metadata = json.loads(conn.execute(
            "SELECT metadata FROM sources WHERE id = ?",
            (created["id"],),
        ).fetchone()[0])
        metadata.pop("attachment_slots")
        conn.execute(
            "UPDATE sources SET metadata = ? WHERE id = ?",
            (json.dumps(metadata), created["id"]),
        )
        conn.commit()
    finally:
        conn.close()

    revised = (
        "Legacy edit keeps ![second]({2}) before ![first]({1}).\n\n"
        "Expression guide: `Q1 / Q90` becomes `{1}/NULLIF({90},0)`.\n\n"
        "```text\n"
        "Other documented tokens stay literal: {1}, {77}\n"
        "```"
    )
    with pytest.raises(ValueError, match="no stable slot order"):
        ops.update_note(created["id"], revised)

    rebound = ops.update_note(
        created["id"],
        revised,
        attachments=[str(first), str(second)],
    )
    assert [att["id"] for att in rebound["attachments"]] == [
        first_id,
        second_id,
    ]
    assert "`{1}/NULLIF({90},0)`" in rebound["content"]
    assert "{1}, {77}" in rebound["content"]

    updated = ops.update_note(
        created["id"],
        "Next text-only edit keeps ![first]({1}) and ![second]({2}). "
        "The guide still says `{1}/NULLIF({90},0)`.",
    )
    assert f"graph://{first_id[:12]}" in updated["content"]
    assert f"graph://{second_id[:12]}" in updated["content"]
    assert "`{1}/NULLIF({90},0)`" in updated["content"]

    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        metadata = json.loads(conn.execute(
            "SELECT metadata FROM sources WHERE id = ?",
            (created["id"],),
        ).fetchone()[0])
        assert metadata["attachment_slots"] == [first_id, second_id]
        assert conn.execute(
            "SELECT COUNT(*) FROM attachments WHERE source_id = ?",
            (created["id"],),
        ).fetchone()[0] == 2
    finally:
        conn.close()


def test_update_note_explicit_title_overrides(orgs_root):
    """Passing ``title=`` rewrites the title column. Body unchanged."""
    GraphDB.create_org_db("personal", type_="personal").close()

    r = ops.create_note("first body")
    upd = ops.update_note(r["id"], title="My Real Title")
    assert upd["title"] == "My Real Title"
    assert upd["new_version"] is None, "metadata-only update doesn't bump version"

    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        row = conn.execute(
            "SELECT title FROM sources WHERE id = ?", (r["id"],),
        ).fetchone()
        assert row[0] == "My Real Title"
        # Body untouched.
        row = conn.execute(
            "SELECT content FROM thoughts WHERE source_id = ? AND turn_number = 1",
            (r["id"],),
        ).fetchone()
        assert row[0] == "first body"
        # No new version row.
        row = conn.execute(
            "SELECT MAX(version) FROM note_versions WHERE source_id = ?", (r["id"],),
        ).fetchone()
        assert (row[0] or 0) <= 1, "no version bump on metadata-only update"
    finally:
        conn.close()


def test_update_note_title_preserved_when_body_changes(orgs_root):
    """Body update without ``title=`` keeps the existing title intact —
    even if the new body has a leading ``# heading`` that would have
    auto-derived to a different value pre-fix."""
    GraphDB.create_org_db("personal", type_="personal").close()

    r = ops.create_note("first body", title="Pinned Title")
    ops.update_note(r["id"], "# Different Heading\n\nNew body content here")

    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        row = conn.execute(
            "SELECT title FROM sources WHERE id = ?", (r["id"],),
        ).fetchone()
        assert row[0] == "Pinned Title", (
            "explicit title must survive body edits"
        )
    finally:
        conn.close()


def test_update_note_lazy_derive_when_title_empty(orgs_root):
    """Legacy lazy-fallback: body update on a note with empty title and
    a leading ``# heading`` *does* derive the title. Only fires when
    title is empty AND content is provided AND no explicit ``title=``."""
    GraphDB.create_org_db("personal", type_="personal").close()

    r = ops.create_note("first body")
    # Force-clear the title to simulate a legacy note without one.
    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        conn.execute(
            "UPDATE sources SET title = '' WHERE id = ?", (r["id"],),
        )
        conn.commit()
    finally:
        conn.close()

    ops.update_note(r["id"], "# Derived From Body\n\ncontent")

    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        row = conn.execute(
            "SELECT title FROM sources WHERE id = ?", (r["id"],),
        ).fetchone()
        assert row[0] == "Derived From Body"
    finally:
        conn.close()


def test_update_note_metadata_only_no_version_bump(orgs_root):
    """Metadata-only update: no version row, no thought touch."""
    GraphDB.create_org_db("personal", type_="personal").close()

    r = ops.create_note("body")
    ops.update_note(
        r["id"],
        title="T",
        short_description="SD",
        keywords="k1,k2",
    )

    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        row = conn.execute(
            "SELECT title, short_description, keywords "
            "FROM sources WHERE id = ?", (r["id"],),
        ).fetchone()
        assert row[0] == "T"
        assert row[1] == "SD"
        assert row[2] == "k1,k2"
        # Body untouched.
        thought = conn.execute(
            "SELECT content FROM thoughts WHERE source_id = ? AND turn_number = 1",
            (r["id"],),
        ).fetchone()
        assert thought[0] == "body"
        # No new version row.
        max_v = conn.execute(
            "SELECT MAX(version) FROM note_versions WHERE source_id = ?", (r["id"],),
        ).fetchone()[0] or 0
        assert max_v <= 1, "metadata-only update must not bump version"
    finally:
        conn.close()


def test_update_note_rejects_no_op(orgs_root):
    """Calling update_note with no content and no metadata fields must
    error — there's nothing to do, and silently succeeding masks bugs."""
    GraphDB.create_org_db("personal", type_="personal").close()

    r = ops.create_note("body", title="T")
    with pytest.raises(ValueError, match="at least one"):
        ops.update_note(r["id"])


def test_update_note_rejects_empty_title(orgs_root):
    """Explicit empty title is a caller bug. Reject."""
    GraphDB.create_org_db("personal", type_="personal").close()

    r = ops.create_note("body", title="T")
    with pytest.raises(ValueError, match="title cannot be empty"):
        ops.update_note(r["id"], title="")
    with pytest.raises(ValueError, match="title cannot be empty"):
        ops.update_note(r["id"], title="   ")


def test_update_note_integrates_comments(orgs_root):
    GraphDB.create_org_db("personal", type_="personal").close()

    r = ops.create_note("comment target")
    comment = ops.add_comment(r["id"], "fix step 3")

    upd = ops.update_note(
        r["id"], "updated content", integrate_comments=[comment["id"]],
    )
    assert upd["integrated"] == [comment["id"]]

    conn = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        row = conn.execute(
            "SELECT integrated FROM note_comments WHERE id = ?",
            (comment["id"],),
        ).fetchone()
        assert row[0] == 1
    finally:
        conn.close()


def test_update_note_refuses_peer_origin(orgs_root):
    """The motivating regression for auto-iv6c5: caller-scoped session
    attempts to update a peer-origin note. Must raise
    :class:`CrossOrgWriteError` instead of silently creating a new
    version in caller's DB."""
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("autonomy").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    # Peer (anchore) has a published note; autonomy session tries to update it.
    peer_id = _make_peer_note(
        orgs_root / "anchore.db", title="anchore published",
        state="published",
    )

    with pytest.raises(ops.CrossOrgWriteError) as exc:
        ops.update_note(peer_id, "autonomy hijack", org="autonomy")
    assert exc.value.origin_org == "anchore"
    assert exc.value.target_id == peer_id


def test_update_note_not_found_raises_lookup(orgs_root):
    GraphDB.create_org_db("personal", type_="personal").close()
    with pytest.raises(LookupError):
        ops.update_note("nonexistent-id", "anything")


def test_update_note_scopeless_caller_against_moved_source(orgs_root):
    """Reported in auto-tcj8q: a scopeless caller (no ``X-Graph-Org``,
    no ``GRAPH_ORG``) updating a source that has been moved out of
    personal.db must follow the ``moved_to_org`` forwarding pointer
    instead of treating the deprecated stub as the live row.

    Pre-fix: own-db (personal) returned the stub; the resolver locked
    in ``origin_org=""``, ``write_org=None`` (personal); the subsequent
    ``get_thoughts_by_source`` came back empty and the call 404'd.
    """
    GraphDB.create_org_db("autonomy").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    moved = ops.create_note("body before move", title="Moved Title", org="personal")
    ops.move_source(
        moved["source_id"], "personal", "autonomy", reason="bead repro",
    )

    upd = ops.update_note(moved["source_id"], "body after move")
    assert upd["new_version"] == 2
    assert upd["org"] == "autonomy"

    # Body landed in the new home org, NOT in the personal stub.
    ac = sqlite3.connect(str(orgs_root / "autonomy.db"))
    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        autonomy_thought = ac.execute(
            "SELECT content FROM thoughts WHERE source_id = ?",
            (moved["source_id"],),
        ).fetchone()
        assert autonomy_thought is not None
        assert autonomy_thought[0] == "body after move"

        autonomy_versions = ac.execute(
            "SELECT MAX(version) FROM note_versions WHERE source_id = ?",
            (moved["source_id"],),
        ).fetchone()[0]
        assert autonomy_versions == 2

        # Stub in personal.db must remain a stub — not resurrected with
        # body content. moved_to_org pointer preserved for audit.
        stub_thoughts = pc.execute(
            "SELECT COUNT(*) FROM thoughts WHERE source_id = ?",
            (moved["source_id"],),
        ).fetchone()[0]
        assert stub_thoughts == 0
        stub_meta = pc.execute(
            "SELECT moved_to_org, deprecated FROM sources WHERE id = ?",
            (moved["source_id"],),
        ).fetchone()
        assert stub_meta == ("autonomy", 1)
    finally:
        ac.close()
        pc.close()


def test_update_note_scopeless_metadata_only_against_moved_source(orgs_root):
    """Same forwarding behaviour for metadata-only updates — title and
    keywords must land in the home org, not the stub."""
    GraphDB.create_org_db("autonomy").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    moved = ops.create_note("body", title="Original", org="personal")
    ops.move_source(moved["source_id"], "personal", "autonomy")

    ops.update_note(
        moved["source_id"], title="Renamed", keywords="alpha,beta",
    )

    ac = sqlite3.connect(str(orgs_root / "autonomy.db"))
    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        autonomy_row = ac.execute(
            "SELECT title, keywords FROM sources WHERE id = ?",
            (moved["source_id"],),
        ).fetchone()
        assert autonomy_row == ("Renamed", "alpha,beta")
        # Stub title untouched.
        stub_title = pc.execute(
            "SELECT title FROM sources WHERE id = ?",
            (moved["source_id"],),
        ).fetchone()[0]
        assert stub_title == "Original"
    finally:
        ac.close()
        pc.close()


def test_update_note_explicit_org_against_moved_source_still_refuses(orgs_root):
    """An explicit caller pinned to the origin org of a moved source
    must still raise CrossOrgWriteError — the moved-stub fix only
    relaxes the scopeless auto-derive path; the explicit-mismatch gate
    remains. Caller wanting to update a moved source must move with it."""
    GraphDB.create_org_db("autonomy").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    moved = ops.create_note("body", org="personal")
    ops.move_source(moved["source_id"], "personal", "autonomy")

    with pytest.raises(ops.CrossOrgWriteError) as exc:
        ops.update_note(moved["source_id"], "hijack", org="personal")
    assert exc.value.origin_org == "autonomy"


# ── attach_file ──────────────────────────────────────────────


def test_attach_file_lands_in_caller_org(orgs_root, tmp_path):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    f = tmp_path / "diag.txt"
    f.write_text("diagnostic payload")

    att = ops.attach_file(str(f), org="anchore")
    assert att["filename"] == "diag.txt"
    assert att["size_bytes"] == len("diagnostic payload")

    ac = sqlite3.connect(str(orgs_root / "anchore.db"))
    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        assert ac.execute(
            "SELECT COUNT(*) FROM attachments WHERE id = ?", (att["id"],),
        ).fetchone()[0] == 1
        assert pc.execute(
            "SELECT COUNT(*) FROM attachments WHERE id = ?", (att["id"],),
        ).fetchone()[0] == 0
        row = ac.execute(
            "SELECT file_path FROM attachments WHERE id = ?", (att["id"],),
        ).fetchone()
        assert row is not None
        assert "/orgs/attachments/" not in row[0]
    finally:
        ac.close()
        pc.close()


def test_attach_file_normalizes_source_prefix_to_canonical_id(orgs_root, tmp_path):
    """All write surfaces persist one source-key shape, even for CLI prefixes."""
    GraphDB.create_org_db("anchore").close()
    source_id = _make_peer_note(
        orgs_root / "anchore.db", title="attachment owner",
    )
    payload = tmp_path / "normalized.txt"
    payload.write_text("canonical attachment key")

    att = ops.attach_file(
        str(payload), source_id=source_id[:12], org="anchore",
    )

    assert att["source_id"] == source_id
    db = sqlite3.connect(str(orgs_root / "anchore.db"))
    try:
        stored = db.execute(
            "SELECT source_id FROM attachments WHERE id = ?", (att["id"],),
        ).fetchone()
        assert stored == (source_id,)
    finally:
        db.close()


def test_list_attachments_finds_legacy_prefix_key_from_canonical_id(
    orgs_root, tmp_path,
):
    """Canonical reads remain compatible with pre-normalization short keys."""
    GraphDB.create_org_db("anchore").close()
    source_id = _make_peer_note(
        orgs_root / "anchore.db", title="legacy attachment owner",
    )
    payload = tmp_path / "legacy.txt"
    payload.write_text("legacy short-key attachment")
    att = ops.attach_file(str(payload), source_id=source_id, org="anchore")

    db = sqlite3.connect(str(orgs_root / "anchore.db"))
    try:
        db.execute(
            "UPDATE attachments SET source_id = ? WHERE id = ?",
            (source_id[:12], att["id"]),
        )
        db.commit()
    finally:
        db.close()

    listed = ops.list_attachments(source_id=source_id, org="anchore")
    assert [row["id"] for row in listed] == [att["id"]]

    # Re-attaching the same deduplicated bytes also upgrades the legacy key.
    rebound = ops.attach_file(
        str(payload), source_id=source_id[:12], org="anchore",
    )
    assert rebound["id"] == att["id"]
    db = sqlite3.connect(str(orgs_root / "anchore.db"))
    try:
        repaired = db.execute(
            "SELECT source_id FROM attachments WHERE id = ?", (att["id"],),
        ).fetchone()
        assert repaired == (source_id,)
    finally:
        db.close()


def test_attach_file_refuses_peer_source(orgs_root, tmp_path):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("autonomy").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    peer_id = _make_peer_note(
        orgs_root / "anchore.db", title="peer note",
    )
    f = tmp_path / "peer.jpg"
    f.write_bytes(b"JPG")

    with pytest.raises(ops.CrossOrgWriteError):
        ops.attach_file(str(f), source_id=peer_id, org="autonomy")


def test_attach_file_missing_raises(orgs_root):
    GraphDB.create_org_db("personal", type_="personal").close()
    with pytest.raises(FileNotFoundError):
        ops.attach_file("/nonexistent/path.png")


def test_attach_file_refuses_unknown_source_without_storing(orgs_root, tmp_path):
    GraphDB.create_org_db("anchore").close()
    payload = tmp_path / "orphan.txt"
    payload.write_text("must not become an orphan attachment")

    with pytest.raises(ValueError, match="no source found"):
        ops.attach_file(
            str(payload),
            source_id="deadbeef-dead-beef-dead-beefdeadbeef",
            org="anchore",
        )

    db = sqlite3.connect(str(orgs_root / "anchore.db"))
    try:
        assert db.execute("SELECT COUNT(*) FROM attachments").fetchone()[0] == 0
    finally:
        db.close()


def test_move_source_copies_live_row_and_leaves_origin_stub(orgs_root, tmp_path):
    GraphDB.create_org_db("autonomy").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    f = tmp_path / "move.txt"
    f.write_text("move attachment payload")
    moved = ops.create_note("move me {1}", attachments=[str(f)], org="personal")

    target_id = _make_peer_note(
        orgs_root.parent / "personal.db", title="move target",
    )
    ops.create_edge(
        moved["source_id"], target_id,
        from_type="source", to_type="source", relation="conceived_at",
        org="personal",
    )
    ops.create_edge(
        "auto-move-bead", moved["source_id"],
        from_type="bead", to_type="source", relation="informed_by",
        org="personal",
    )

    result = ops.move_source(
        moved["source_id"], "personal", "autonomy", reason="org transfer",
    )

    assert result["source_id"] == moved["source_id"]
    assert result["from_org"] == "personal"
    assert result["to_org"] == "autonomy"

    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    ac = sqlite3.connect(str(orgs_root / "autonomy.db"))
    pc.row_factory = sqlite3.Row
    ac.row_factory = sqlite3.Row
    try:
        prow = pc.execute(
            "SELECT deprecated, moved_to_org, metadata FROM sources WHERE id = ?",
            (moved["source_id"],),
        ).fetchone()
        assert prow is not None
        assert prow["deprecated"] == 1
        assert prow["moved_to_org"] == "autonomy"
        pmeta = json.loads(prow["metadata"] or "{}")
        assert pmeta["moved"]["at"]
        assert pmeta["moved"]["reason"] == "org transfer"

        arow = ac.execute(
            "SELECT deprecated, moved_to_org FROM sources WHERE id = ?",
            (moved["source_id"],),
        ).fetchone()
        assert arow is not None
        assert arow["deprecated"] == 0
        assert arow["moved_to_org"] is None

        assert pc.execute(
            "SELECT COUNT(*) FROM thoughts WHERE source_id = ?",
            (moved["source_id"],),
        ).fetchone()[0] == 0
        assert ac.execute(
            "SELECT COUNT(*) FROM thoughts WHERE source_id = ?",
            (moved["source_id"],),
        ).fetchone()[0] == 1

        assert pc.execute(
            "SELECT COUNT(*) FROM note_versions WHERE source_id = ?",
            (moved["source_id"],),
        ).fetchone()[0] == 0
        assert ac.execute(
            "SELECT COUNT(*) FROM note_versions WHERE source_id = ?",
            (moved["source_id"],),
        ).fetchone()[0] == 1

        assert pc.execute(
            "SELECT COUNT(*) FROM attachments WHERE source_id = ? OR source_id LIKE ?",
            (moved["source_id"], f"{moved['source_id']}@%"),
        ).fetchone()[0] == 0
        assert ac.execute(
            "SELECT COUNT(*) FROM attachments WHERE source_id = ? OR source_id LIKE ?",
            (moved["source_id"], f"{moved['source_id']}@%"),
        ).fetchone()[0] == 1

        assert pc.execute(
            "SELECT COUNT(*) FROM edges WHERE source_id = ?",
            (moved["source_id"],),
        ).fetchone()[0] == 0
        assert ac.execute(
            "SELECT COUNT(*) FROM edges WHERE source_id = ?",
            (moved["source_id"],),
        ).fetchone()[0] == 1
        assert pc.execute(
            "SELECT COUNT(*) FROM edges WHERE target_id = ? AND source_id = 'auto-move-bead'",
            (moved["source_id"],),
        ).fetchone()[0] == 1
    finally:
        pc.close()
        ac.close()


def test_cmd_move_uses_explicit_from_org_even_when_graph_org_differs(orgs_root):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("autonomy").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    created = ops.create_note("cli move explicit from", org="personal")

    args = argparse.Namespace(
        db=graph_db_mod.resolve_caller_db_path(None),
        source_id=created["source_id"][:12],
        from_org="personal",
        to_org="autonomy",
        reason="explicit from test",
    )

    from pytest import MonkeyPatch
    monkeypatch = MonkeyPatch()
    monkeypatch.setenv("GRAPH_ORG", "anchore")
    try:
        graph_cli.cmd_move(args)
    finally:
        monkeypatch.undo()

    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    ac = sqlite3.connect(str(orgs_root / "autonomy.db"))
    try:
        prow = pc.execute(
            "SELECT moved_to_org, deprecated FROM sources WHERE id = ?",
            (created["source_id"],),
        ).fetchone()
        arow = ac.execute(
            "SELECT moved_to_org, deprecated FROM sources WHERE id = ?",
            (created["source_id"],),
        ).fetchone()
        assert prow == ("autonomy", 1)
        assert arow == (None, 0)
    finally:
        pc.close()
        ac.close()


# ── create_edge ──────────────────────────────────────────────


def test_create_edge_lands_in_caller_own_db(orgs_root):
    """Edges are caller-owned. Even when the target source lives in a
    peer DB, the edge row lands in caller's DB."""
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("autonomy").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    peer_id = _make_peer_note(
        orgs_root / "autonomy.db", title="autonomy target",
        state="published",
    )

    edge = ops.create_edge(
        "auto-xyz9", peer_id,
        from_type="bead", to_type="source",
        relation="conceived_at",
        turns=(10, 10),
        org="anchore",
    )
    assert edge["source_id"] == "auto-xyz9"
    assert edge["target_id"] == peer_id

    ac = sqlite3.connect(str(orgs_root / "anchore.db"))
    au = sqlite3.connect(str(orgs_root / "autonomy.db"))
    try:
        assert ac.execute(
            "SELECT COUNT(*) FROM edges WHERE id = ?", (edge["id"],),
        ).fetchone()[0] == 1
        # Autonomy must NOT see the edge — it's a caller-owned artifact.
        assert au.execute(
            "SELECT COUNT(*) FROM edges WHERE id = ?", (edge["id"],),
        ).fetchone()[0] == 0
    finally:
        ac.close()
        au.close()


# ── read_source_full ─────────────────────────────────────────


def test_read_source_full_own_org(orgs_root):
    GraphDB.create_org_db("personal", type_="personal").close()

    r = ops.create_note("full read test content")
    payload = ops.read_source_full(r["id"], max_chars=100)
    assert payload is not None
    assert payload["source"]["id"] == r["id"]
    assert payload["total_chars"] > 0
    assert len(payload["entries"]) >= 1


def test_read_source_full_peer_public_surface(orgs_root):
    """A caller session can read a peer-origin source marked
    ``published``/``canonical`` via ``read_source_full`` — the helper
    follows the same cross-org read semantics as ``get_source``."""
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("autonomy").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    peer_id = _make_peer_note(
        orgs_root / "autonomy.db", title="public autonomy note",
        state="published",
    )

    payload = ops.read_source_full(peer_id, org="anchore")
    assert payload is not None
    assert payload["source"]["id"] == peer_id
    assert payload["source"]["org"] == "autonomy"


def test_read_source_full_missing_returns_none(orgs_root):
    GraphDB.create_org_db("personal", type_="personal").close()
    assert ops.read_source_full("nonexistent") is None


# ── stats / get_context smoke ─────────────────────────────────


def test_stats_returns_dict(orgs_root):
    GraphDB.create_org_db("personal", type_="personal").close()
    data = ops.stats()
    assert isinstance(data, dict)
    # Known tables — safe even on a fresh DB
    assert "sources" in data or "thoughts" in data or data == {}


def test_get_context_own_org(orgs_root):
    GraphDB.create_org_db("personal", type_="personal").close()
    r = ops.create_note("turn content")
    ctx = ops.get_context(r["id"], 1, window=1)
    assert ctx is not None
    assert ctx["source"]["id"] == r["id"]
    assert ctx["center_turn"] == 1
    assert any(t["turn_number"] == 1 for t in ctx["turns"])


def test_create_note_with_no_scope_lands_in_personal(orgs_root):
    GraphDB.create_org_db("anchore").close()
    GraphDB.create_org_db("personal", type_="personal").close()

    r = ops.create_note("unscoped note")
    assert r["org"] in (None, "", "personal")

    ac = sqlite3.connect(str(orgs_root / "anchore.db"))
    pc = sqlite3.connect(str(orgs_root.parent / "personal.db"))
    try:
        assert ac.execute(
            "SELECT COUNT(*) FROM sources WHERE id = ?", (r["id"],),
        ).fetchone()[0] == 0
        assert pc.execute(
            "SELECT COUNT(*) FROM sources WHERE id = ?", (r["id"],),
        ).fetchone()[0] == 1
    finally:
        ac.close()
        pc.close()


def test_the_writer_hears_of_a_picture_or_design_that_will_not_show(orgs_root):  # noqa: F811
    GraphDB.create_org_db("autonomy").close()
    shot = orgs_root / "a.png"
    shot.write_bytes(b"\x89PNG\r\n\x1a\n0000")
    good = ops.create_note("Look:\n\n![One]({1}) ![Again]({1})", attachments=[str(shot)], org="autonomy")
    assert good["warnings"] == [] and "![One](graph://" in good["content"]
    bad = ops.create_note("Words ![in a line](graph://ab12cd34-567) here.\n\n![Gone](graph://ffffffff-000)\n\n![Two]({2})",
                          org="autonomy", force=True)["warnings"]
    said = " ".join(bad)
    assert "on a line with nothing but pictures" in said and "no picture graph://ffffffff-000" in said and "{2} has no file" in said


def test_a_note_is_saved_whatever_the_check_of_its_pictures_does(orgs_root, monkeypatch):  # noqa: F811
    GraphDB.create_org_db("autonomy").close()
    monkeypatch.setattr(ops.note_passages, "check", lambda content: 1 / 0)
    saved = ops.create_note("Saved all the same.", org="autonomy")
    assert saved["warnings"] == [] and ops.note_document(saved["id"], org="autonomy")["source"] == "Saved all the same."
