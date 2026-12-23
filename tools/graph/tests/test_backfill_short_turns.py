"""The backfill adds only the short messages a transcript lost (auto-3bw0t)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.graph import ingest
from tools.graph.db import GraphDB
from tools.graph.models import Source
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


def _count(got):
    return got["outcome"], got["added"], got["unplaced"]


def _all(db):
    return {t: [tuple(r) for r in db.conn.execute(f"SELECT * FROM {t} ORDER BY id")]
            for t in ("sources", "thoughts", "derivations", "edges")}


def _talk(db, source_id):
    return [(e["turn_number"], e["content"]) for e in db.get_source_content(source_id)]


def test_counting_changes_nothing(db, tmp_path, monkeypatch):
    path, _ = _old_read(db, tmp_path, monkeypatch)
    before = _all(db)
    assert _count(backfill.backfill_file(db, path, apply=False)) == ("read", 3, 0)
    assert _all(db) == before


def test_it_adds_the_short_messages_and_changes_no_stored_row(db, tmp_path, monkeypatch):
    path, source_id = _old_read(db, tmp_path, monkeypatch)
    before = _all(db)
    assert _count(backfill.backfill_file(db, path, apply=True)) == ("read", 3, 0)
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
    assert _count(backfill.backfill_file(db, path, apply=True)) == ("read", 0, 0)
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
    assert _count(backfill.backfill_file(db, path, apply=True)) == ("read", 2, 1)
    assert "Go" not in [c for _, c in _talk(db, source_id)]


def test_a_message_after_a_turn_without_an_id_is_left_out(db, tmp_path, monkeypatch):
    no_id = {k: v for k, v in _entry("user", "a turn without an id", 2).items() if k != "uuid"}
    talk = [_entry("user", "first message", 1), no_id, _entry("user", "Ok", 3),
            _entry("assistant", "Started the build.", 4), _entry("user", "Go", 5)]
    path, source_id = _old_read(db, tmp_path, monkeypatch, talk)
    assert _count(backfill.backfill_file(db, path, apply=True)) == ("read", 1, 1)
    assert _talk(db, source_id) == [
        (1, "first message"), (2, "a turn without an id"), (3, "Started the build."), (3, "Go")]


def test_a_transcript_without_a_source_is_skipped(db, tmp_path):
    path = tmp_path / "unknown.jsonl"
    path.write_text(json.dumps(TALK[0]) + "\n")
    assert _count(backfill.backfill_file(db, path, apply=True)) == ("no source", 0, 0)
    assert _all(db)["sources"] == []


def test_a_subagents_transcript_and_an_agent_action_are_not_missing_sessions(db, tmp_path):
    sub = tmp_path / "agent-a1.jsonl"
    sub.write_text("".join(json.dumps({**e, "isSidechain": True}) + "\n" for e in TALK))
    assert _count(backfill.backfill_file(db, sub, apply=True)) == ("nothing in it", 0, 0)
    action = Source(type="agentic", platform="dashboard", title="An action", file_path="agentic:one", metadata={})
    db.insert_source(action)
    db.commit()
    (tmp_path / "run").mkdir()
    done = tmp_path / "run" / "done.jsonl"
    done.write_text(json.dumps(TALK[1]) + "\n")
    meta = tmp_path / "run" / ".session_meta.json"
    meta.write_text(json.dumps({"type": "agentic", "agentic_source_id": action.id}))
    assert _count(backfill.backfill_file(db, done, apply=True)) == ("agent action", 0, 0)
    meta.write_text(json.dumps({"type": "agentic", "agentic_source_id": "gone"}))
    assert _count(backfill.backfill_file(db, done, apply=True)) == ("no source", 0, 0)


def _codex(*said) -> str:
    return "".join(json.dumps({"timestamp": f"2026-09-02T03:{n:02d}:00.000Z", "type": "response_item", "payload": {
        "type": "message", "role": role, "content": [{"type": "text", "text": text}]}}) + "\n"
        for n, (role, text) in enumerate(said))


def test_a_codex_source_with_ids_from_before_october_is_read_too(db, tmp_path, monkeypatch):
    """Then an id left out the time, so a text said twice was one stored row."""
    from tools.dashboard import session_harness
    path = tmp_path / "rollout-1.jsonl"
    path.write_text(json.dumps({"timestamp": "2026-09-02T03:00:00.000Z", "type": "session_meta", "payload": {}}) + "\n" + _codex(
        ("user", "Label the first shelf"), ("assistant", "Shall I label the second?"), ("user", "Yes"),
        ("assistant", "Both are labelled now."), ("user", "Please go on with it"), ("user", "No"),
        ("assistant", "I stopped there."), ("user", "Please go on with it"), ("user", "Go")))
    assert ingest.detect_session_format(path) == "codex"
    parse, new_id = ingest.parse_codex_session, session_harness.codex_message_id
    with monkeypatch.context() as m:
        def old_id(payload, role, text, timestamp=None):
            return "codex-" + role + ":" + __import__("hashlib").sha1(f"{role}\n{text}".encode()).hexdigest()[:16]
        m.setattr(session_harness, "codex_message_id", old_id)

        def without_short(p):
            meta, turns = parse(p)
            return meta, [t for t in turns if not t.get("shares_number")]
        m.setattr(ingest, "parse_codex_session", without_short)
        source_id = ingest.ingest_codex_session(db, path)["source_id"]
    assert session_harness.codex_message_id is new_id
    before = _talk(db, source_id)
    # "No" and "Go" follow the text said twice: nothing says which one, so they are left out.
    assert _count(backfill.backfill_file(db, path, apply=True)) == ("read", 1, 2)
    assert sorted(set(_talk(db, source_id)) - set(before)) == [(2, "Yes")]
    assert _count(backfill.backfill_file(db, path, apply=True)) == ("read", 0, 2)


def test_a_source_that_was_never_read_gets_nothing(db, tmp_path, monkeypatch):
    path, _ = _old_read(db, tmp_path, monkeypatch)
    for table in ("edges", "derivations", "thoughts"):
        db.conn.execute(f"DELETE FROM {table}")
    db.commit()
    assert _count(backfill.backfill_file(db, path, apply=True)) == ("nothing stored", 0, 0)
    assert _all(db)["thoughts"] == []


def test_a_transcript_that_moved_is_found_by_its_session_id(db, tmp_path, monkeypatch):
    path, source_id = _old_read(db, tmp_path, monkeypatch)
    (tmp_path / "elsewhere").mkdir()
    moved = path.rename(tmp_path / "elsewhere" / path.name)
    before = _all(db)
    assert _count(backfill.backfill_file(db, moved, apply=True)) == ("id only", 0, 0)
    assert _all(db) == before
    got = backfill.backfill_file(db, moved, apply=True, by_id=True)
    assert (got["outcome"], got["by"], got["added"]) == ("read", "id", 3)
    assert (3, "Go") in _talk(db, source_id)
    assert len(_all(db)["sources"]) == 1


def test_two_sources_with_one_session_id_are_left_alone(db, tmp_path, monkeypatch):
    path, source_id = _old_read(db, tmp_path, monkeypatch)
    db.insert_source(Source(type="session", platform="claude-code", title="copy", session_id=path.stem,
                            file_path="/somewhere/else.jsonl", metadata={}))
    db.commit()
    (tmp_path / "elsewhere").mkdir()
    moved = path.rename(tmp_path / "elsewhere" / path.name)
    before = _all(db)
    assert _count(backfill.backfill_file(db, moved, apply=True)) == ("ambiguous", 0, 0)
    assert _all(db) == before


def test_a_source_with_no_message_in_common_is_left_alone(db, tmp_path, monkeypatch):
    path, _ = _old_read(db, tmp_path, monkeypatch)
    path.write_text("".join(json.dumps({**e, "uuid": "x" + e["uuid"]}) + "\n" for e in TALK))
    assert _count(backfill.backfill_file(db, path, apply=True)) == ("not its transcript", 0, 0)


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


def test_undoing_keeps_what_something_else_refers_to(db, tmp_path, monkeypatch, capsys):
    path, _ = _old_read(db, tmp_path, monkeypatch)
    with open(tmp_path / "log", "w+") as log:
        backfill.backfill_file(db, path, apply=True, log=log)
        log.seek(0)
        rows = [json.loads(x) for x in log]
    linked = next(r for r in rows if r["table"] == "thoughts")
    db.insert_edge(ingest.Edge(source_id="auto-abcde", source_type="bead", target_id=linked["id"], target_type="thought", relation="conceived_at"))
    other = {**rows[-1], "message_id": "another"}
    n = backfill.undo_rows(db, [*rows[:-1], other], apply=True)
    assert n == {"kept": 2, "removed": len(rows) - 2} and "something else refers to it" in capsys.readouterr().err
    assert db.conn.execute("SELECT COUNT(*) FROM thoughts WHERE id = ?", (linked["id"],)).fetchone()[0] == 1
    with pytest.raises(ValueError):
        backfill.undo_rows(db, [{**linked, "table": "sources"}], apply=True)


#: A short message with a short answer, both added by one run.
SHORT_TALK = [_entry("user", "Is the first build finished?", 1), _entry("assistant", "It is, since this morning.", 2), _entry("user", "Yes", 3),
              _entry("assistant", "Ok.", 4), _entry("user", "Now start the second build", 5), _entry("assistant", "Started the second build.", 6)]


def _added(db, tmp_path, monkeypatch, talk):
    path, source_id = _old_read(db, tmp_path, monkeypatch, talk)
    before = _all(db)
    with open(tmp_path / "log", "w+") as log:
        backfill.backfill_file(db, path, apply=True, log=log)
        log.seek(0)
        return before, [json.loads(x) for x in log]


@pytest.mark.parametrize("order", [1, -1])
def test_a_short_answer_goes_with_its_short_message(db, tmp_path, monkeypatch, capsys, order):
    before, rows = _added(db, tmp_path, monkeypatch, SHORT_TALK)
    assert len(rows) == 2 and db.conn.execute("SELECT COUNT(*) FROM derivations WHERE thought_id = ?", (rows[0]["id"],)).fetchone()[0] == 1
    count = backfill.undo_rows(db, rows[::order], apply=False)
    assert count == backfill.undo_rows(db, rows[::order], apply=True) == {"removed": 2, "kept": 0}
    assert _all(db) == before and capsys.readouterr().err == ""


def test_a_foreign_link_on_the_answer_keeps_both_and_names_them(db, tmp_path, monkeypatch, capsys):
    _before, rows = _added(db, tmp_path, monkeypatch, SHORT_TALK)
    answer = next(r for r in rows if r["table"] == "derivations")
    db.insert_edge(ingest.Edge(source_id="auto-abcde", source_type="bead", target_id=answer["id"], target_type="derivation", relation="conceived_at"))
    now = _all(db)
    for apply in (False, True):
        assert backfill.undo_rows(db, rows, apply=apply) == {"removed": 0, "kept": 2}
        err = capsys.readouterr().err
        assert all(r["id"] in err for r in rows)
    assert _all(db) == now


def test_nothing_is_committed_that_is_not_in_the_log(db, tmp_path, monkeypatch):
    path, _ = _old_read(db, tmp_path, monkeypatch)
    before = _all(db)

    class Full:
        def write(self, text):
            raise OSError("disk full")
    with pytest.raises(OSError):
        backfill.backfill_file(db, path, apply=True, log=Full())
    assert _all(db) == before


def test_it_finds_a_source_as_the_dashboard_stored_it(db, tmp_path, monkeypatch):
    """The dashboard stores the host's path and reads the container's."""
    monkeypatch.setenv("AUTONOMY_CONTAINER_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_HOST_ROOT", "/srv/node/code")
    path, source_id = _old_read(db, tmp_path, monkeypatch)
    assert db.get_source(source_id)["file_path"] == "/srv/node/code/ended.jsonl"
    assert _count(backfill.backfill_file(db, path, apply=False)) == ("read", 3, 0)


def test_it_refuses_where_stored_paths_cannot_be_matched(monkeypatch, capsys):
    monkeypatch.setattr(ingest, "_scan_session_files", lambda: pytest.fail("it looked anyway"))
    monkeypatch.setenv("AUTONOMY_HOST_DATA_ROOT", "/srv/node")
    monkeypatch.delenv("AUTONOMY_HOST_ROOT", raising=False)
    assert backfill.main([]) == 2
    assert "can't be matched here" in capsys.readouterr().err
    assert backfill.path_problem({}) == ""
    assert backfill.path_problem({"AUTONOMY_HOST_DATA_ROOT": "/srv/node", "AUTONOMY_HOST_ROOT": "/srv/node/code",
                                  "AUTONOMY_CONTAINER_ROOT": "/app"}) == ""


def test_the_command_counts_by_default_writes_with_apply_and_accounts_for_every_file(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("AUTONOMY_HOST_DATA_ROOT", raising=False)
    monkeypatch.delenv("GRAPH_DB", raising=False)
    GraphDB.create_org_db("autonomy").close()
    db = GraphDB(ingest.resolve_caller_db_path("autonomy"))
    path, source_id = _old_read(db, tmp_path, monkeypatch)
    unknown, stray = tmp_path / "unknown.jsonl", tmp_path / "stray.jsonl"
    unknown.write_text(json.dumps(TALK[0]) + "\n")
    stray.write_text("")
    monkeypatch.setattr(ingest, "_scan_session_files", lambda: [unknown, path, stray])
    monkeypatch.setattr(ingest, "session_target_org", lambda p, default=None: "" if p == stray else "autonomy")
    assert backfill.main([]) == 0
    out = capsys.readouterr().out
    assert "autonomy: 2 transcripts = 1 read + 1 no source" in out
    assert "in the 1 read: 3 short messages missing from 1 sources" in out
    assert "1 transcripts have no organization" in out
    assert len(_talk(db, source_id)) == 4
    before, found = _all(db), lambda: db.conn.execute("SELECT COUNT(*) FROM thoughts_fts WHERE thoughts_fts MATCH 'Go'").fetchone()[0]  # noqa: E731
    searchable = found()
    assert backfill.main(["--apply", "--pause", "0", "--log-dir", str(tmp_path / "logs")]) == 0
    assert "3 short messages added to 1 sources" in capsys.readouterr().out
    assert len(_talk(db, source_id)) == 7 and found() == searchable + 1
    [log] = (tmp_path / "logs").iterdir()
    assert len(log.read_text().splitlines()) == 4                       # what it is of, and one line for each row
    assert backfill.main(["--undo", str(log)]) == 0 and "3 to remove" in capsys.readouterr().out and len(_talk(db, source_id)) == 7
    assert backfill.main(["--undo", str(log), "--apply"]) == 0 and "3 removed" in capsys.readouterr().out
    assert _all(db) == before and found() == searchable                 # to the row, edges included, and out of search
    assert backfill.main(["--undo", str(log), "--apply"]) == 0 and "0 removed, 3 gone already" in capsys.readouterr().out
    assert backfill.main(["--apply", "--pause", "0", "--log-dir", str(tmp_path / "again")]) == 0      # and it can be run again
    assert len(_talk(db, source_id)) == 7 and capsys.readouterr()
    monkeypatch.setattr(backfill, "OUTCOMES", ("read",))
    assert backfill.main([]) == 1 and "DO NOT ADD UP" in capsys.readouterr().err
    db.close()
    GraphDB.close_all_pooled()
