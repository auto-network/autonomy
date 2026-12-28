"""A log that still holds a redacted text is read into the search again and
again while its session runs. What was redacted there must not come back."""
from __future__ import annotations

import json

import pytest

from tools.graph import ops
from tools.graph.db import GraphDB
from tools.graph.ingest import ingest_claude_code_session

VALUE = "lantern" + "violet1987"


def _entry(n: int, role: str, text: str) -> str:
    content = text if role == "user" else [{"type": "text", "text": text}]
    return json.dumps({"type": role, "uuid": f"u{n}", "sessionId": "s", "timestamp": f"2027-01-02T03:04:0{n}Z",
                       "message": {"id": f"m{n}", "role": role, "content": content}}) + "\n"


@pytest.fixture
def store(tmp_path, monkeypatch):
    db = GraphDB(tmp_path / "graph.db")
    log = tmp_path / "0a1b2c3d-0000-4000-8000-00000000000a.jsonl"
    log.write_text(_entry(1, "user", f"please try {VALUE} on the router page") + _entry(2, "assistant", f"I tried {VALUE} and it works on that page"))
    ingest_claude_code_session(db, log)
    monkeypatch.setattr(ops, "_open", lambda org: db)
    close = db.close
    monkeypatch.setattr(db, "close", lambda: None)
    yield db, log
    monkeypatch.undo()
    close()


def _redact() -> int:
    return ops.replace_session_rows([(t, i, old, old.replace(VALUE, "[redacted]")) for t, i, old in ops.session_rows_with(VALUE)])


def test_reading_the_growing_log_again_does_not_bring_it_back(store):
    db, log = store
    assert _redact() == 2
    for n in (3, 4):
        with open(log, "a") as fh:
            fh.write(_entry(n, "user" if n % 2 else "assistant", f"something else, number {n}"))
        ingest_claude_code_session(db, log)
    assert VALUE in log.read_text() and ops.session_rows_with(VALUE) == []
    assert len(ops.session_rows_with("something else")) == 2


def test_a_forced_complete_reading_does_and_the_next_run_takes_it_out_again(store):
    """Nobody forces one in the usual course. A result whose log still waits
    is acted on at every run of the librarian, so it doesn't stay."""
    db, log = store
    _redact()
    ingest_claude_code_session(db, log, force=True)
    assert len(ops.session_rows_with(VALUE)) == 2
    assert _redact() == 2 and ops.session_rows_with(VALUE) == []
