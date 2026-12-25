"""A person is somebody else in each organization, and nobody is to see by what
they write that two are one person. So every row that says who wrote it says
who they are in the organization it is stored in, wherever they stood when they
wrote it. Two organizations here, founded the real way; the second is the one
that got the first one's persona."""
import json
import sqlite3
import time

import pytest

from tools.graph import ingest, org_ops, ops
from tools.graph.db import GraphDB, _org_db_path
from tools.graph.models import Attachment, Source, Thought
from tools.graph.tests.test_persona_record_scope import _found, orgs_env  # noqa: F401

MEMBER = "ab" * 32


@pytest.fixture
def two(orgs_env):  # noqa: F811
    """``{slug: the person's persona there}``"""
    mine = {slug: _found(orgs_env, slug).founder_persona_pub for slug in ("boatlore", "ember")}
    GraphDB.close_all_pooled()
    assert len(set(mine.values())) == 2 and set(org_ops.own_personas().values()) == set(mine.values())
    yield mine
    GraphDB.close_all_pooled()


def _personas(slug):
    with sqlite3.connect(_org_db_path(slug)) as conn:
        return {table: {r[0] for r in conn.execute(f"SELECT persona_id FROM {table}")}
                for table in ("sources", "thoughts", "note_comments", "note_versions", "attachments")}


def _write(db, note, persona):
    db.insert_source(Source(id=note, type="note", title="Ladders", persona_id=persona))
    db.insert_thought(Thought(source_id=note, content="Nine", role="user", turn_number=1, persona_id=persona))
    db.insert_comment(note, "Ten", persona_id=persona)
    db.insert_note_version(note, 1, "Nine", persona_id=persona)
    db.insert_attachment(Attachment(hash="0" * 64, filename="a", mime_type="text/plain", size_bytes=1,
                                    file_path=f"/{note}", source_id=note, persona_id=persona))
    db.commit()


@pytest.mark.parametrize("given", ["boatlore", "ember"])
@pytest.mark.parametrize("into", ["boatlore", "ember"])
def test_every_row_says_who_they_are_where_it_is_stored(two, given, into):
    db = GraphDB(org=into)
    _write(db, "n", two[given])
    db.close()
    assert set.union(*_personas(into).values()) == {two[into]}


def test_another_members_stays_and_nobodys_too(two):
    db = GraphDB(org="ember")
    _write(db, "a", MEMBER)
    _write(db, "b", None)
    db.close()
    assert set.union(*_personas("ember").values()) == {MEMBER, None}


def test_where_they_are_not_known_it_says_nobody_until_they_are(two, orgs_env):  # noqa: F811
    GraphDB.create_org_db("shed").close()
    db = GraphDB(org="shed")
    assert db.persona_here(two["ember"]) is None and org_ops.own_row_in("shed") is None
    db.close()
    founded = _found(orgs_env, "pottery")
    assert org_ops.own_row_in("pottery") == (founded.genesis_id, founded.founder_persona_pub)
    with sqlite3.connect(_org_db_path("personal")) as conn:
        row = conn.execute("SELECT payload, id FROM settings WHERE key = ?", (founded.genesis_id,)).fetchone()
        conn.execute("UPDATE settings SET key = ? WHERE id = ?", ("0" * 64, row[1]))
    conn.close()
    db = GraphDB(org="pottery")
    assert db.persona_here(two["ember"]) is None
    with sqlite3.connect(_org_db_path("personal")) as conn:
        conn.execute("UPDATE settings SET key = ? WHERE id = ?", (founded.genesis_id, row[1]))
    conn.close()
    assert db.persona_here(two["ember"]) == founded.founder_persona_pub        # the same open store
    db.close()


def test_the_own_space_keeps_what_it_is_given(two):
    db = GraphDB(org="personal")
    _write(db, "n", two["boatlore"])
    db.close()
    assert set.union(*_personas("personal").values()) == {two["boatlore"]}


def test_a_note_and_a_comment_made_from_another_organizations_page(two):
    """The request said who they are in the one; the note lies in the other."""
    note = ops.create_note("The ladders", org="ember", persona_id=two["boatlore"])
    note_id = note["source_id"] if "source_id" in note else note["id"]
    ops.add_comment(note_id, "Ten", org="ember", persona_id=two["boatlore"])
    assert {p for t in ("sources", "thoughts", "note_comments", "note_versions") for p in _personas("ember")[t]} == {two["ember"]}


def test_what_is_said_in_a_session(two, tmp_path):
    file = tmp_path / "abc.jsonl"
    file.write_text(json.dumps({"type": "user", "uuid": "u1", "timestamp": "2026-12-20T10:00:00Z",
                                "message": {"role": "user", "content": "Count the ladders"}}) + "\n")
    db = GraphDB(org="ember")
    ingest.ingest_session_file(db, file)
    db.close()
    assert _personas("ember")["sources"] == _personas("ember")["thoughts"] == {two["ember"]}


def test_a_moved_note_leaves_who_wrote_it_behind(two):
    db = GraphDB(org="boatlore")
    _write(db, "mine", two["boatlore"])
    db.insert_comment("mine", "Eleven", persona_id=MEMBER)
    db.close()
    ops.move_source("mine", from_org="boatlore", to_org="ember")
    assert set.union(*_personas("ember").values()) - {None} == {two["ember"]}
    assert _personas("ember")["note_comments"] == {two["ember"], None}


def test_filling_in_old_rows_by_hand_takes_who_they_are_there(two):
    db = GraphDB(org="ember")
    _write(db, "n", None)
    db.backfill_content_persona()
    db.close()
    assert set.union(*_personas("ember").values()) == {two["ember"]}


def test_nobody_is_not_remembered(orgs_env):  # noqa: F811
    """On a new computer it is asked by every request, long before anything is founded."""
    assert org_ops.local_persona_pub() is None
    founded = _found(orgs_env, "boatlore")
    assert org_ops.local_persona_pub() == founded.founder_persona_pub


def test_not_knowing_never_stops_a_write(two, monkeypatch, caplog):
    def breaks(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(org_ops, "own_personas", breaks)
    monkeypatch.setattr(GraphDB, "_persona_untold", False)
    db = GraphDB(org="ember")
    _write(db, "n", two["boatlore"])
    db.close()
    assert set.union(*_personas("ember").values()) == {None}
    assert len([r for r in caplog.records if "who wrote a row" in r.getMessage()]) == 1


def test_a_thousand_messages_ask_once(two, monkeypatch):
    asked, whole = [], org_ops.own_personas
    monkeypatch.setattr(org_ops, "own_personas", lambda: asked.append(1) or whole())
    db = GraphDB(org="ember")
    db.insert_source(Source(id="s", type="session", title="t"))
    began = time.perf_counter()
    for n in range(1000):
        db.insert_thought(Thought(source_id="s", content=f"{n}", role="user", turn_number=n, persona_id=two["boatlore"]))
    db.commit()
    print("1000 messages: %.1f ms" % ((time.perf_counter() - began) * 1000))
    db.close()
    assert len(asked) == 1 and _personas("ember")["thoughts"] == {two["ember"]}
