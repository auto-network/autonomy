"""Claude's thinking level is read from its own `/effort` answer.

Entries below are verbatim shapes from Claude Code 2.1.284 (2026-10-04):
`/effort high` writes the command and its stdout as user entries at once,
before any model turn.
"""
from __future__ import annotations

from tools.dashboard.session_harness import CLAUDE_HARNESS


def _user(content, ts="2026-10-04T22:00:00Z"):
    return {"type": "user", "timestamp": ts, "message": {"role": "user", "content": content}}


SAVED = _user("<local-command-stdout>Set effort level to high (saved as your default for new "
              "sessions): Comprehensive implementation with extensive testing and documentation"
              "</local-command-stdout>")
SESSION_ONLY = _user("<local-command-stdout>Set effort level to max (this session only): Maximum "
                     "capability with deepest reasoning.</local-command-stdout>", ts="2026-10-04T22:01:00Z")


def test_effort_answer_sets_the_level():
    assert CLAUDE_HARNESS.extract_harness_state(SAVED, {})["effort"] == "high"


def test_a_later_answer_replaces_it():
    state = CLAUDE_HARNESS.extract_harness_state(SAVED, {})
    assert CLAUDE_HARNESS.extract_harness_state(SESSION_ONLY, state)["effort"] == "max"


def test_the_command_echo_and_ordinary_text_do_not():
    echo = _user("<command-name>/effort</command-name>\n<command-message>effort</command-message>\n"
                 "<command-args>high</command-args>")
    quoted = _user("why did it say Set effort level to high?")
    assistant = {"type": "assistant", "timestamp": "t", "message": {
        "content": [{"type": "text", "text": "<local-command-stdout>Set effort level to low"}]}}
    for entry in (echo, quoted, assistant):
        assert "effort" not in (CLAUDE_HARNESS.extract_harness_state(entry, {}) or {})


def test_block_list_content_is_read_too():
    entry = _user([{"type": "text", "text": SAVED["message"]["content"]}])
    assert CLAUDE_HARNESS.extract_harness_state(entry, {})["effort"] == "high"
