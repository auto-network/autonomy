"""The backfill adds only the short messages a transcript lost (auto-3bw0t)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.graph import ingest
from tools.graph.db import GraphDB
from tools.graph.migrations import backfill_short_turns as backfill


def _entry(kind: str, text: str, n: int) -> dict:
    content = text if kind == "user" else [{"type": "text", "text": text}]
    return {"type": kind, "uuid": f"id-{n}", "timestamp": f"2026-10-02T03:{n:02d}:00.000Z",
            "message": {"role": kind, "content": content}}


TALK = [
    _entry("user", "Ok", 1),
    _entry("user", "Is the first build finished?", 2),
    _entry("assistant", "Yes.", 3),
    _entry("user", "Now start the second build", 4),
    _entry("assistant", "Shall I publish it too?", 5),
    _entry("user", "Go", 6),
    _entry("assistant", "Published the second build.", 7),
]


@pytest.fixture
def db(tmp_path):
    d = GraphDB(tmp_path / "graph.db")
    yield d
    d.close()


def _old_read(db, tmp_path, monkeypatch, talk=TALK) -> tuple[Path, str]:
    """A source as the reader before the fix stored it, and its transcript."""
    path = tmp_path / "ended.jsonl"
    path.write_text("".join(json.dumps(e) + "\n" for e in talk))
    parse = ingest.parse_claude_code_session

    def without_short(p):
        meta, turns = parse(p)
        return meta, [t for t in turns if not t.get("shares_number")]
    with monkeypatch.context() as m:
        m.setattr(ingest, "parse_claude_code_session", without_short)
        source_id = ingest.ingest_claude_code_session(db, path)["source_id"]
    return path, source_id


def _all(db):
    return {t: [tuple(r) for r in db.conn.execute(f"SELECT * FROM {t} ORDER BY id")]
            for t in ("sources", "thoughts", "derivations", "edges")}


def _talk(db, source_id):
    return [(e["turn_number"], e["content"]) for e in db.get_source_content(source_id)]


def test_counting_changes_nothing(db, tmp_path, monkeypatch):
    path, _ = _old_read(db, tmp_path, monkeypatch)
    before = _all(db)
    assert backfill.backfill_file(db, path, apply=False) == (3, 0)
    assert _all(db) == before


def test_it_adds_the_short_messages_and_changes_no_stored_row(db, tmp_path, monkeypatch):
    path, source_id = _old_read(db, tmp_path, monkeypatch)
    before = _all(db)
    assert backfill.backfill_file(db, path, apply=True) == (3, 0)
    after = _all(db)
    for table, rows in before.items():
        assert set(rows) <= set(after[table]), table
    assert after["sources"] == before["sources"]
    assert _talk(db, source_id) == [
        (0, "Ok"), (1, "Is the first build finished?"), (1, "Yes."), (2, "Now start the second build"),
        (3, "Shall I publish it too?"), (3, "Go"), (4, "Published the second build."),
    ]
    link = db.conn.execute(
        "SELECT t.content FROM derivations d JOIN thoughts t ON t.id = d.thought_id "
        "JOIN edges e ON e.source_id = d.id AND e.target_id = t.id WHERE d.content = 'Yes.'").fetchall()
    assert [r[0] for r in link] == ["Is the first build finished?"]


def test_running_it_again_adds_nothing(db, tmp_path, monkeypatch):
    path, _ = _old_read(db, tmp_path, monkeypatch)
    backfill.backfill_file(db, path, apply=True)
    once = _all(db)
    assert backfill.backfill_file(db, path, apply=True) == (0, 0)
    assert _all(db) == once


def test_a_source_numbered_under_older_rules_keeps_its_numbers(db, tmp_path, monkeypatch):
    path, source_id = _old_read(db, tmp_path, monkeypatch)
    for table in ("thoughts", "derivations"):
        db.conn.execute(f"UPDATE {table} SET turn_number = turn_number + 40")
    db.commit()
    backfill.backfill_file(db, path, apply=True)
    assert (43, "Go") in _talk(db, source_id)
    assert (41, "Yes.") in _talk(db, source_id)


def test_a_message_whose_neighbour_is_not_stored_is_left_out(db, tmp_path, monkeypatch):
    path, source_id = _old_read(db, tmp_path, monkeypatch)
    db.conn.execute("DELETE FROM edges WHERE source_id IN (SELECT id FROM derivations WHERE turn_number = 3)")
    db.conn.execute("DELETE FROM derivations WHERE turn_number = 3")
    db.commit()
    assert backfill.backfill_file(db, path, apply=True) == (2, 1)
    assert "Go" not in [c for _, c in _talk(db, source_id)]


def test_a_message_after_a_turn_without_an_id_is_left_out(db, tmp_path, monkeypatch):
    no_id = {k: v for k, v in _entry("user", "a turn without an id", 2).items() if k != "uuid"}
    talk = [_entry("user", "first message", 1), no_id, _entry("user", "Ok", 3),
            _entry("assistant", "Started the build.", 4), _entry("user", "Go", 5)]
    path, source_id = _old_read(db, tmp_path, monkeypatch, talk)
    assert backfill.backfill_file(db, path, apply=True) == (1, 1)
    assert _talk(db, source_id) == [
        (1, "first message"), (2, "a turn without an id"), (3, "Started the build."), (3, "Go")]


def test_a_transcript_without_a_source_is_skipped(db, tmp_path):
    path = tmp_path / "unknown.jsonl"
    path.write_text(json.dumps(TALK[0]) + "\n")
    assert backfill.backfill_file(db, path, apply=True) == (0, 0)
    assert _all(db)["sources"] == []


def test_a_source_that_was_never_read_gets_nothing(db, tmp_path, monkeypatch):
    path, _ = _old_read(db, tmp_path, monkeypatch)
    for table in ("edges", "derivations", "thoughts"):
        db.conn.execute(f"DELETE FROM {table}")
    db.commit()
    assert backfill.backfill_file(db, path, apply=True) == (0, 0)
    assert _all(db)["thoughts"] == []


def test_a_failed_write_leaves_the_source_as_it_was(db, tmp_path, monkeypatch):
    path, _ = _old_read(db, tmp_path, monkeypatch)
    before = _all(db)
    real, calls = db.insert_derivation, []

    def fail(d):
        calls.append(d)
        raise RuntimeError("disk full")
    monkeypatch.setattr(db, "insert_derivation", fail)
    with pytest.raises(RuntimeError):
        backfill.backfill_file(db, path, apply=True)
    monkeypatch.setattr(db, "insert_derivation", real)
    assert calls and _all(db) == before


def test_the_command_counts_by_default_and_writes_with_apply(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    GraphDB.create_org_db("autonomy").close()
    db = GraphDB(ingest.resolve_caller_db_path("autonomy"))
    path, source_id = _old_read(db, tmp_path, monkeypatch)
    broken = tmp_path / "broken.jsonl"
    monkeypatch.setattr(ingest, "_scan_session_files", lambda: [broken, path])
    monkeypatch.setattr(ingest, "session_target_org", lambda p, default=None: "autonomy")
    assert backfill.main([]) == 0
    assert "3 short messages missing from 1 sources" in capsys.readouterr().out
    assert len(_talk(db, source_id)) == 4
    assert backfill.main(["--apply", "--pause", "0"]) == 0
    assert "3 short messages added to 1 sources" in capsys.readouterr().out
    assert len(_talk(db, source_id)) == 7
    db.close()
    GraphDB.close_all_pooled()
