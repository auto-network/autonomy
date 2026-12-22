"""graph attention lists the operator's words: all of them, and nothing else.

auto-3bw0t: messages under 5 characters ("Ok") and every host session were
missing. auto-mzsah: CrossTalk and notifications were listed, because they
arrive inside a ``<pasted_content>`` wrapper.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools.graph import ops
from tools.graph.db import GraphDB
from tools.graph.ingest import (
    ClaudeTurnExtractor, CodexTurnExtractor, GrokTurnExtractor, ingest_claude_code_session,
)
from tools.graph.models import Source, Thought


@pytest.fixture
def db(tmp_path):
    d = GraphDB(tmp_path / "graph.db")
    yield d
    d.close()


def _entry(kind: str, text: str, n: int) -> dict:
    content = text if kind == "user" else [{"type": "text", "text": text}]
    return {"type": kind, "uuid": f"id-{n}", "timestamp": f"2026-10-02T03:{n:02d}:00.000Z",
            "message": {"role": kind, "content": content}}


def _queued(text: str, n: int) -> dict:
    return {"type": "queue-operation", "operation": "enqueue", "content": text,
            "timestamp": f"2026-10-02T03:{n:02d}:00.000Z"}


TALK = [
    _entry("user", "Please update the second machine", 1),
    _entry("assistant", "Ready. Shall I go ahead?", 2),
    _entry("user", "Ok", 3),
    _entry("assistant", "Updated and checked.", 4),
    _entry("user", "Is it on the new version?", 5),
    _entry("assistant", "Yes.", 6),
    _entry("user", "Then update the third one", 7),
]


def _write(path: Path, entries: list[dict]) -> Path:
    path.write_text("".join(json.dumps(e) + "\n" for e in entries))
    return path


def _rows(db, source_id):
    return [(e["turn_number"], e["content"]) for e in db.get_source_content(source_id)]


def test_a_short_answer_is_kept_and_moves_no_other_turn(db, tmp_path):
    got = ingest_claude_code_session(db, _write(tmp_path / "s.jsonl", TALK))
    assert _rows(db, got["source_id"]) == [
        (1, "Please update the second machine"), (2, "Ready. Shall I go ahead?"), (2, "Ok"),
        (3, "Updated and checked."), (4, "Is it on the new version?"), (4, "Yes."),
        (5, "Then update the third one"),
    ]
    assert "Ok" in [r["content"] for r in ops._query_attention(db)]


def test_a_reply_after_ok_answers_the_ok(db, tmp_path):
    got = ingest_claude_code_session(db, _write(tmp_path / "s.jsonl", TALK))
    row = db.conn.execute(
        "SELECT t.content FROM derivations d JOIN thoughts t ON t.id = d.thought_id "
        "WHERE d.source_id = ? AND d.content = 'Updated and checked.'", (got["source_id"],)).fetchone()
    assert row["content"] == "Ok"


def test_a_transcript_read_before_the_fix_gets_its_short_answers_once(db, tmp_path):
    path = _write(tmp_path / "s.jsonl", TALK[:5])
    source_id = ingest_claude_code_session(db, path)["source_id"]
    db.conn.execute("DELETE FROM edges WHERE target_id IN (SELECT id FROM thoughts WHERE content = 'Ok')")
    db.conn.execute("UPDATE derivations SET thought_id = NULL")
    db.conn.execute("DELETE FROM thoughts WHERE content = 'Ok'")      # as the old reader left it
    db.commit()
    before = _rows(db, source_id)

    _write(path, TALK + [_entry("assistant", "Third one updated.", 8)])
    ingest_claude_code_session(db, path)
    after = _rows(db, source_id)
    assert [r for r in after if r in before] == before
    assert after.count((2, "Ok")) == 1

    _write(path, TALK + [_entry("assistant", "Third one updated.", 8), _entry("user", "Thank you both", 9)])
    ingest_claude_code_session(db, path)
    assert _rows(db, source_id).count((2, "Ok")) == 1


def test_an_old_short_answer_found_late_takes_no_new_reply(db, tmp_path):
    path = _write(tmp_path / "s.jsonl", TALK[:5])
    source_id = ingest_claude_code_session(db, path)["source_id"]
    db.conn.execute("DELETE FROM edges")
    db.conn.execute("UPDATE derivations SET thought_id = NULL")
    db.conn.execute("DELETE FROM thoughts WHERE content = 'Ok'")
    db.commit()
    _write(path, TALK[:5] + [_entry("assistant", "Yes, it is.", 6)])
    ingest_claude_code_session(db, path)
    row = db.conn.execute(
        "SELECT t.content FROM derivations d JOIN thoughts t ON t.id = d.thought_id "
        "WHERE d.source_id = ? AND d.content = 'Yes, it is.'", (source_id,)).fetchone()
    assert row["content"] == "Is it on the new version?"


TWO_BUILDS = [
    _entry("user", "Is the first build finished?", 1),
    _entry("assistant", "Yes.", 2),
    _entry("user", "Now start the second build", 3),
    _entry("assistant", "Second build started.", 4),
    _entry("user", "Ok", 5),
    _entry("assistant", "Done.", 6),
    _entry("user", "Thank you, that is all", 7),
]


def _links(db, source_id):
    """What each reply answers, by the stored link and by its edge."""
    rows = db.conn.execute(
        "SELECT d.content, t.content, e.target_id = d.thought_id FROM derivations d "
        "LEFT JOIN thoughts t ON t.id = d.thought_id "
        "LEFT JOIN edges e ON e.source_id = d.id AND e.relation = 'responds_to' "
        "WHERE d.source_id = ? ORDER BY d.created_at", (source_id,)).fetchall()
    return [tuple(r) for r in rows]


def test_replies_found_late_link_as_a_first_read_links_them(db, tmp_path):
    fresh = ingest_claude_code_session(db, _write(tmp_path / "fresh.jsonl", TWO_BUILDS))
    path = _write(tmp_path / "old.jsonl", TWO_BUILDS[:4])
    source_id = ingest_claude_code_session(db, path)["source_id"]
    late = "(SELECT id FROM derivations WHERE content = 'Yes.' AND source_id = ?)"
    db.conn.execute(f"DELETE FROM edges WHERE source_id IN {late}", (source_id,))
    db.conn.execute("DELETE FROM derivations WHERE content = 'Yes.' AND source_id = ?", (source_id,))
    db.commit()
    _write(path, TWO_BUILDS)
    ingest_claude_code_session(db, path)
    assert _links(db, source_id) == _links(db, fresh["source_id"]) == [
        ("Yes.", "Is the first build finished?", 1),
        ("Second build started.", "Now start the second build", 1),
        ("Done.", "Ok", 1),
    ]


def test_a_late_reply_that_followed_nothing_links_to_nothing(db, tmp_path):
    path = _write(tmp_path / "s.jsonl", [_entry("user", "Start the build", 3)])
    source_id = ingest_claude_code_session(db, path)["source_id"]
    _write(path, [_entry("assistant", "Hi", 1), _entry("user", "Start the build", 3)])
    ingest_claude_code_session(db, path)
    assert _links(db, source_id) == [("Hi", None, None)]


def test_reading_in_two_parts_equals_reading_once():
    whole = ClaudeTurnExtractor()
    entries = TALK + [_queued("Go", 8), _queued("Go on!", 9)]
    expected = [t for e in entries if (t := whole.feed(e))]
    for cut in range(len(entries) + 1):
        a = ClaudeTurnExtractor()
        got = [t for e in entries[:cut] if (t := a.feed(e))]
        b = ClaudeTurnExtractor.from_state(json.loads(json.dumps(a.state)))
        got += [t for e in entries[cut:] if (t := b.feed(e))]
        assert got == expected


def test_codex_and_grok_keep_the_operators_short_answer():
    codex = CodexTurnExtractor()
    turn = codex.feed({"timestamp": "2026-10-02T03:00:00Z", "type": "response_item", "payload": {
        "type": "message", "role": "user", "content": [{"type": "input_text", "text": "Ok"}]}})
    assert (turn["content"], turn["turn_number"], codex.state["turn_number"]) == ("Ok", 0, 0)
    grok = GrokTurnExtractor()
    turn = grok.feed({"timestamp": 1, "method": "session/update", "params": {
        "_meta": {}, "update": {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "Ok"}}}})
    assert (turn["content"], grok.state["turn_number"]) == ("Ok", 0)


def test_a_short_first_message_is_not_the_title(db, tmp_path):
    got = ingest_claude_code_session(db, _write(tmp_path / "s.jsonl", [
        _entry("user", "Hi", 1), _entry("assistant", "Hello. What next?", 2), _entry("user", "Fix the header", 3)]))
    assert got["title"] == "Fix the header"


def _wrapped(text: str) -> str:
    return f'<pasted_content id="1ba1">\n{text}\n</pasted_content id="1ba1">'


CROSSTALK = '<crosstalk from="auto-1"\n           label="Peer" timestamp="2026-10-02T03:00:00Z">\nReady for review.\n</crosstalk>'
NOTICE = "<task-notification>\n<summary>Tests passed</summary>\n</task-notification>"
RETURNED = "[Summary librarian] Your question to the operator was sent back for another try (1/2)."
STARTED = "Session auto-1 started in workspace Developer at 2026-10-02T03:00:00+00:00."
CONTINUED = "This session is being continued from a previous conversation that ran out of context. They said: Approved."
CODEX = ["# AGENTS.md instructions for /workspace/repo\n\nRead this first.",
         "<environment_context>\n  <cwd>/workspace/repo</cwd>\n</environment_context>",
         "<codex_internal_context source=\"goal\">\nFinish it.\n</codex_internal_context>"]
MACHINE = [*CODEX, CONTINUED, _wrapped(CONTINUED), CROSSTALK, NOTICE, RETURNED, STARTED, _wrapped(CROSSTALK), _wrapped(NOTICE), _wrapped(RETURNED)]
OPERATOR = [
    ("I have two ideas.\n\nThe first is a review.", None),
    (_wrapped("I have two more ideas.\n\nThe first is a report."), "I have two more ideas.\n\nThe first is a report."),
    ("Answer from the operator to your question “Ship it?”: Yes", None),
    ("Why did it say <crosstalk from= in my chat?", None),
    ("Session limits are too low, raise them", None),
    ("Update the AGENTS.md instructions, they are stale", None),
    ("This session is being too slow", None),
]


def _seed(db, texts, session_type="terminal", ids=None):
    src = Source(type="session", platform="claude", title="s",
                 metadata={"session_id": f"s-{session_type}", "session_type": session_type})
    db.insert_source(src)
    for i, text in enumerate(texts, 1):
        db.insert_thought(Thought(source_id=src.id, content=text, role="user", turn_number=i,
                                  message_id=ids[i - 1] if ids else None,
                                  created_at=f"2026-10-02T03:{i:02d}:00Z"))
    db.commit()


def test_machine_messages_are_left_out_wrapped_or_not(db):
    _seed(db, MACHINE + [t for t, _ in OPERATOR])
    got = {r["content"] for r in ops._query_attention(db)}
    assert got == {shown or stored for stored, shown in OPERATOR}


def test_the_limit_counts_only_the_operators_messages(db):
    _seed(db, ["The first thing I said"] + [_wrapped(CROSSTALK)] * 20)
    assert [r["content"] for r in ops._query_attention(db, last=1)] == ["The first thing I said"]


def test_host_sessions_are_listed_and_unattended_ones_are_not(db):
    _seed(db, ["Approved, update it"], session_type="host")
    _seed(db, ["Do this task"], session_type="dispatch")
    assert [r["content"] for r in ops._query_attention(db)] == ["Approved, update it"]


def test_a_queued_message_is_listed_once_and_a_repeated_one_twice(db):
    _seed(db, ["Proceed", "Proceed", "Proceed", "Still waiting"],
          ids=["claude-queued-user:a", "uuid-1", "uuid-2", "claude-queued-user:b"])
    got = [(r["content"], r["is_queued"]) for r in ops._query_attention(db, last=9)]
    assert got == [("Proceed", False), ("Proceed", False), ("Still waiting", True)]
