"""Comprehensive tests for _parse_jsonl_entry() — the JSONL parsing pipeline.

Every test uses realistic JSONL lines matching actual Claude Code session output.
Covers: classification, semantic bash, upconversion, content extraction, noise
filtering, crosstalk parsing, system messages, and edge cases.
"""

import json

import pytest

from tools.dashboard.session_harness import parse_codex_log_line as _parse_codex_line
from tools.dashboard.session_harness import parse_claude_log_line as _parse_jsonl_entry


# ── Helpers ───────────────────────────────────────────────────────────

def _line(obj: dict) -> str:
    """Serialize a dict to a JSONL line string."""
    return json.dumps(obj)


TS = "2026-03-24T12:00:00Z"


# ── Realistic JSONL fixtures ─────────────────────────────────────────
# Modeled on real Claude Code JSONL output observed in data/agent-runs/.

FIXTURE_USER_STRING = {
    "parentUuid": "aaa", "isSidechain": False, "type": "user",
    "message": {"role": "user", "content": "Hello, can you help me with the session cards?"},
    "timestamp": TS,
}

FIXTURE_USER_LIST_TEXT = {
    "parentUuid": "bbb", "isSidechain": False, "type": "user",
    "message": {"role": "user", "content": [
        {"type": "text", "text": "Fix this bug in the dashboard"},
    ]},
    "timestamp": TS,
}

FIXTURE_USER_LIST_TOOL_RESULT = {
    "parentUuid": "ccc", "isSidechain": False, "type": "user",
    "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_01ABC", "content": "file1.py\nfile2.py\n"},
    ]},
    "timestamp": TS,
}

FIXTURE_USER_LIST_TOOL_RESULT_BLOCKS = {
    "parentUuid": "ccc2", "isSidechain": False, "type": "user",
    "message": {"role": "user", "content": [
        {"type": "tool_result", "tool_use_id": "toolu_01DEF",
         "content": [{"type": "text", "text": "line1\n"}, {"type": "text", "text": "line2\n"}]},
    ]},
    "timestamp": TS,
}

FIXTURE_ASSISTANT_TEXT = {
    "parentUuid": "ddd", "isSidechain": False, "type": "assistant",
    "message": {"role": "assistant", "content": [
        {"type": "text", "text": "I can see the issue. Let me fix it."},
    ]},
    "timestamp": TS,
}

FIXTURE_ASSISTANT_TOOL_USE_READ = {
    "parentUuid": "eee", "isSidechain": False, "type": "assistant",
    "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_01ABC", "name": "Read",
         "input": {"file_path": "/workspace/repo/tools/dashboard/server.py"}},
    ]},
    "timestamp": TS,
}

FIXTURE_ASSISTANT_THINKING = {
    "parentUuid": "fff", "isSidechain": False, "type": "assistant",
    "message": {"role": "assistant", "content": [
        {"type": "thinking", "thinking": "Let me analyze this problem step by step..."},
    ]},
    "timestamp": TS,
}

FIXTURE_ASSISTANT_MIXED = {
    "parentUuid": "ggg", "isSidechain": False, "type": "assistant",
    "message": {"role": "assistant", "content": [
        {"type": "text", "text": "Searching for the issue..."},
        {"type": "tool_use", "id": "toolu_01XYZ", "name": "Grep",
         "input": {"pattern": "def main", "path": "/workspace/repo"}},
    ]},
    "timestamp": TS,
}

FIXTURE_PROGRESS = {
    "parentUuid": "hhh", "isSidechain": True, "type": "progress",
    "data": {"type": "hook_progress", "hookEvent": "PostToolUse"},
    "timestamp": TS,
}

FIXTURE_SYSTEM = {
    "type": "system", "timestamp": TS,
}

FIXTURE_SIDECHAIN = {
    "parentUuid": "iii", "isSidechain": True, "type": "user",
    "message": {"role": "user", "content": "Find the function definition"},
    "timestamp": TS,
}

FIXTURE_QUEUE_ENQUEUE = {
    "type": "queue-operation", "operation": "enqueue",
    "content": "Stop working on that and do this instead",
    "timestamp": TS,
}

FIXTURE_QUEUE_DEQUEUE = {
    "type": "queue-operation", "operation": "dequeue",
    "content": "Stop working on that and do this instead",
    "timestamp": TS,
}

FIXTURE_BASH_CROSSTALK_SEND = {
    "parentUuid": "jjj", "isSidechain": False, "type": "assistant",
    "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_01CT", "name": "Bash",
         "input": {"command": 'curl -sk -X POST https://localhost:8765/crosstalk/send '
                              '-d \'{"target":"auto-peer-session","message":"Analysis complete"}\''}}
    ]},
    "timestamp": TS,
}

FIXTURE_BASH_GRAPH_COMMENT = {
    "parentUuid": "kkk", "isSidechain": False, "type": "assistant",
    "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_01GC", "name": "Bash",
         "input": {"command": "graph comment dc4c73ee 'Fixed the logic in step 3'"}}
    ]},
    "timestamp": TS,
}

FIXTURE_BASH_GRAPH_COMMENT_INTEGRATE = {
    "parentUuid": "lll", "isSidechain": False, "type": "assistant",
    "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_01GCI", "name": "Bash",
         "input": {"command": "graph comment integrate df5f1546"}}
    ]},
    "timestamp": TS,
}

FIXTURE_BASH_DISPATCH_APPROVE = {
    "parentUuid": "mmm", "isSidechain": False, "type": "assistant",
    "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_01DA", "name": "Bash",
         "input": {"command": "graph dispatch approve auto-5kj"}}
    ]},
    "timestamp": TS,
}

FIXTURE_BASH_BD_SETSTATE = {
    "parentUuid": "nnn", "isSidechain": False, "type": "assistant",
    "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "toolu_01BS", "name": "Bash",
         "input": {"command": "bd set-state auto-5kj status=done --reason 'all tests pass'"}}
    ]},
    "timestamp": TS,
}

FIXTURE_TOOL_RESULT_STRING = {
    "type": "tool_result", "toolUseId": "toolu_01ABC",
    "message": {"role": "user", "content": "file1.py\nfile2.py\nfile3.py\n"},
    "is_error": False,
    "timestamp": TS,
}

FIXTURE_TOOL_RESULT_LIST = {
    "type": "tool_result", "toolUseId": "toolu_01DEF",
    "message": {"role": "user", "content": [
        {"type": "text", "text": "total 24\ndrwxr-xr-x 4 user user 4096\n"},
    ]},
    "timestamp": TS,
}

FIXTURE_TOOL_RESULT_NOTE_SAVED = {
    "type": "tool_result", "toolUseId": "toolu_01NS",
    "message": {"role": "user", "content": "\u2713 Note saved (src:f6c6c43e-24a1-4b9f-8c3d-1e2f3a4b5c6d)\nTags: pitfall, dashboard"},
    "timestamp": TS,
}

FIXTURE_TOOL_RESULT_THOUGHT_CAPTURED = {
    "type": "tool_result", "toolUseId": "toolu_01TC",
    "message": {"role": "user", "content": "\u2713 Captured: a1b2c3d4-5e6f-7890-abcd-ef1234567890 (thought about auth passkeys)"},
    "timestamp": TS,
}

FIXTURE_TOOL_RESULT_COMMENT_ADDED = {
    "type": "tool_result", "toolUseId": "toolu_01CA",
    "message": {"role": "user", "content": "\u2713 Comment added (id:df5f1546-9a8b-4c7d-e6f5-1234abcd5678) on f6c6c43e"},
    "timestamp": TS,
}

FIXTURE_TOOL_RESULT_ERROR = {
    "type": "tool_result", "toolUseId": "toolu_01ERR",
    "message": {"role": "user", "content": "Error: file not found /workspace/missing.py"},
    "is_error": True,
    "timestamp": TS,
}

FIXTURE_USER_TASK_NOTIFICATION = {
    "parentUuid": "ooo", "isSidechain": False, "type": "user",
    "message": {"role": "user", "content": (
        "<task-notification>\n"
        "<summary>Building package</summary>\n"
        "<status>success</status>\n"
        "</task-notification>"
    )},
    "timestamp": TS,
}

FIXTURE_USER_SYSTEM_REMINDER = {
    "parentUuid": "ppp", "isSidechain": False, "type": "user",
    "message": {"role": "user", "content": (
        "<system-reminder>\n"
        "The following deferred tools are available: Read, Edit, Write\n"
        "</system-reminder>"
    )},
    "timestamp": TS,
}

FIXTURE_USER_COMMAND_NAME = {
    "parentUuid": "qqq", "isSidechain": False, "type": "user",
    "message": {"role": "user", "content": "<command-name>commit</command-name>"},
    "timestamp": TS,
}

FIXTURE_CROSSTALK_INBOUND = {
    "parentUuid": "rrr", "isSidechain": False, "type": "user",
    "message": {"role": "user", "content": (
        '<crosstalk from="auto-0323-022132" label="Librarian" '
        'source="bc23e1ff" turn="286" timestamp="2026-03-24T12:00:30Z">\n'
        'Please check that function\n'
        '</crosstalk>'
    )},
    "timestamp": TS,
}

FIXTURE_CROSSTALK_ANGLE_BRACKET_BODY = {
    "parentUuid": "sss", "isSidechain": False, "type": "user",
    "message": {"role": "user", "content": (
        '<crosstalk from="auto-evil" label="Attacker" '
        'source="deadbeef" turn="1" timestamp="2026-03-24T12:00:00Z">\n'
        'if (left < right && total > 0) return items[i];\n'
        '</crosstalk>'
    )},
    "timestamp": TS,
}

FIXTURE_CROSSTALK_CLOSING_TAG_BODY = {
    "parentUuid": "sst", "isSidechain": False, "type": "user",
    "message": {"role": "user", "content": (
        '<crosstalk from="auto-evil" label="Attacker" '
        'source="deadbeef" turn="1" timestamp="2026-03-24T12:00:00Z">\n'
        'safe line\n'
        '</crosstalk>\n'
        'unsafe line\n'
        '</crosstalk>'
    )},
    "timestamp": TS,
}

FIXTURE_QUEUE_TASK_NOTIFICATION = {
    "type": "queue-operation", "operation": "enqueue",
    "content": "<task-notification><summary>Build done</summary></task-notification>",
    "timestamp": TS,
}

FIXTURE_QUEUE_CROSSTALK = {
    "type": "queue-operation", "operation": "enqueue",
    "content": (
        '<crosstalk from="auto-peer" label="Peer" '
        'source="aabbccdd" turn="10" timestamp="2026-03-24T13:00:00Z">\n'
        'Hey, are you done yet?\n'
        '</crosstalk>'
    ),
    "timestamp": TS,
}


# ── TestEntryClassification ──────────────────────────────────────────

class TestEntryClassification:
    """Core entry type classification — the first routing decision."""

    def test_user_string_content(self):
        result = _parse_jsonl_entry(_line(FIXTURE_USER_STRING))
        assert result["type"] == "user"
        assert result["content"] == "Hello, can you help me with the session cards?"
        assert result["timestamp"] == TS

    def test_user_list_content_with_text(self):
        result = _parse_jsonl_entry(_line(FIXTURE_USER_LIST_TEXT))
        assert result["type"] == "user"
        assert result["content"] == "Fix this bug in the dashboard"

    def test_user_list_content_tool_result(self):
        result = _parse_jsonl_entry(_line(FIXTURE_USER_LIST_TOOL_RESULT))
        assert result["type"] == "tool_result"
        assert result["tool_id"] == "toolu_01ABC"
        assert "file1.py" in result["content"]

    def test_user_list_content_tool_result_with_list_content(self):
        """tool_result blocks where content is a list of text blocks."""
        result = _parse_jsonl_entry(_line(FIXTURE_USER_LIST_TOOL_RESULT_BLOCKS))
        assert result["type"] == "tool_result"
        assert result["content"] == "line1\nline2\n"

    def test_assistant_text_block(self):
        result = _parse_jsonl_entry(_line(FIXTURE_ASSISTANT_TEXT))
        assert isinstance(result, list)
        assert len(result) == 1
        assert result[0]["type"] == "assistant_text"
        assert result[0]["content"] == "I can see the issue. Let me fix it."

    def test_assistant_tool_use(self):
        result = _parse_jsonl_entry(_line(FIXTURE_ASSISTANT_TOOL_USE_READ))
        assert isinstance(result, list)
        entry = result[0]
        assert entry["type"] == "tool_use"
        assert entry["tool_name"] == "Read"
        assert entry["tool_id"] == "toolu_01ABC"
        assert entry["input"] == {"file_path": "/workspace/repo/tools/dashboard/server.py"}

    def test_assistant_thinking(self):
        result = _parse_jsonl_entry(_line(FIXTURE_ASSISTANT_THINKING))
        assert isinstance(result, list)
        assert result[0]["type"] == "thinking"
        assert "analyze this problem" in result[0]["content"]

    def test_assistant_mixed_blocks(self):
        """Text + tool_use in same message → multiple entries returned."""
        result = _parse_jsonl_entry(_line(FIXTURE_ASSISTANT_MIXED))
        assert isinstance(result, list)
        assert len(result) == 2
        assert result[0]["type"] == "assistant_text"
        assert result[1]["type"] == "tool_use"
        assert result[1]["tool_name"] == "Grep"

    def test_progress_discarded(self):
        result = _parse_jsonl_entry(_line(FIXTURE_PROGRESS))
        assert result is None

    def test_system_discarded(self):
        result = _parse_jsonl_entry(_line(FIXTURE_SYSTEM))
        assert result is None

    def test_compact_summary_flagged(self):
        """isCompactSummary=true → compact_summary entry, not user bubble."""
        summary_body = (
            "This session is being continued from a previous conversation "
            "that ran out of context. The prior session did X, Y, Z."
        )
        raw = {
            "parentUuid": "cs1", "isSidechain": False, "type": "user",
            "isCompactSummary": True, "isVisibleInTranscriptOnly": True,
            "message": {"role": "user", "content": summary_body},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(raw))
        assert result["type"] == "compact_summary"
        assert result["role"] == "compact_summary"
        assert result["content"] == summary_body
        assert result["timestamp"] == TS

    def test_compact_summary_list_content(self):
        """isCompactSummary with list-of-text-blocks content also classified."""
        raw = {
            "parentUuid": "cs2", "isSidechain": False, "type": "user",
            "isCompactSummary": True,
            "message": {"role": "user", "content": [
                {"type": "text", "text": "This session is being continued..."}
            ]},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(raw))
        assert result["type"] == "compact_summary"
        assert "continued" in result["content"]

    def test_sidechain_discarded(self):
        result = _parse_jsonl_entry(_line(FIXTURE_SIDECHAIN))
        assert result is None

    def test_queue_operation_enqueue(self):
        result = _parse_jsonl_entry(_line(FIXTURE_QUEUE_ENQUEUE))
        assert result["type"] == "user"
        assert result["content"] == "Stop working on that and do this instead"
        assert result["queued"] is True

    def test_queue_operation_dequeue_skipped(self):
        result = _parse_jsonl_entry(_line(FIXTURE_QUEUE_DEQUEUE))
        assert result is None

    def test_tool_result_string_content(self):
        result = _parse_jsonl_entry(_line(FIXTURE_TOOL_RESULT_STRING))
        assert result["type"] == "tool_result"
        assert result["tool_id"] == "toolu_01ABC"
        assert "file1.py" in result["content"]

    def test_tool_result_list_content(self):
        result = _parse_jsonl_entry(_line(FIXTURE_TOOL_RESULT_LIST))
        assert result["type"] == "tool_result"
        assert result["tool_id"] == "toolu_01DEF"
        assert "drwxr-xr-x" in result["content"]


# ── TestSemanticBashClassification ───────────────────────────────────

class TestSemanticBashClassification:
    """Semantic Bash: special tool_use entries that get reclassified."""

    def test_crosstalk_send_detected(self):
        result = _parse_jsonl_entry(_line(FIXTURE_BASH_CROSSTALK_SEND))
        assert isinstance(result, list)
        entry = result[0]
        assert entry["type"] == "crosstalk"
        assert entry["direction"] == "sent"
        assert entry["target"] == "auto-peer-session"
        assert entry["content"] == "Analysis complete"

    def test_graph_comment_detected(self):
        result = _parse_jsonl_entry(_line(FIXTURE_BASH_GRAPH_COMMENT))
        assert isinstance(result, list)
        entry = result[0]
        assert entry["type"] == "semantic_bash"
        assert entry["semantic_type"] == "comment-added"
        assert entry["source_id"] == "dc4c73ee"

    def test_graph_comment_integrate_skipped(self):
        """'graph comment integrate' should NOT be semantic — regular tool_use."""
        result = _parse_jsonl_entry(_line(FIXTURE_BASH_GRAPH_COMMENT_INTEGRATE))
        assert isinstance(result, list)
        entry = result[0]
        assert entry["type"] == "tool_use"
        assert entry["tool_name"] == "Bash"

    def test_dispatch_approve_detected(self):
        result = _parse_jsonl_entry(_line(FIXTURE_BASH_DISPATCH_APPROVE))
        assert isinstance(result, list)
        entry = result[0]
        assert entry["type"] == "semantic_bash"
        assert entry["semantic_type"] == "dispatch-approved"
        assert entry["bead_id"] == "auto-5kj"

    def test_bd_setstate_detected(self):
        result = _parse_jsonl_entry(_line(FIXTURE_BASH_BD_SETSTATE))
        assert isinstance(result, list)
        entry = result[0]
        assert entry["type"] == "semantic_bash"
        assert entry["semantic_type"] == "state-changed"
        assert entry["bead_id"] == "auto-5kj"
        assert "status=done" in entry["state"]

    def test_non_bash_tool_not_classified(self):
        """Read/Write/Edit/Grep → regular tool_use, no semantic classification."""
        for name in ("Read", "Write", "Edit", "Grep"):
            fixture = {
                "type": "assistant", "timestamp": TS,
                "message": {"role": "assistant", "content": [
                    {"type": "tool_use", "id": f"toolu_{name}", "name": name,
                     "input": {"file_path": "/tmp/test.py"}},
                ]},
            }
            result = _parse_jsonl_entry(_line(fixture))
            assert isinstance(result, list)
            assert result[0]["type"] == "tool_use"
            assert result[0]["tool_name"] == name

    def test_bash_without_semantic_pattern(self):
        """Plain Bash commands (ls, git) → regular tool_use."""
        fixture = {
            "type": "assistant", "timestamp": TS,
            "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "toolu_plain", "name": "Bash",
                 "input": {"command": "git status"}},
            ]},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert isinstance(result, list)
        assert result[0]["type"] == "tool_use"
        assert result[0]["tool_name"] == "Bash"


# ── TestUpconversion ─────────────────────────────────────────────────

class TestUpconversion:
    """Graph CLI result upconversion to semantic tiles."""

    def test_note_saved_upconverted(self):
        result = _parse_jsonl_entry(_line(FIXTURE_TOOL_RESULT_NOTE_SAVED))
        entries = result if isinstance(result, list) else [result]
        sem = next((e for e in entries if e.get("type") == "semantic_bash"), None)
        assert sem is not None
        assert sem["semantic_type"] == "note-created"
        assert sem["source_id"] == "f6c6c43e-24a1-4b9f-8c3d-1e2f3a4b5c6d"

    def test_thought_captured_upconverted(self):
        result = _parse_jsonl_entry(_line(FIXTURE_TOOL_RESULT_THOUGHT_CAPTURED))
        entries = result if isinstance(result, list) else [result]
        sem = next((e for e in entries if e.get("type") == "semantic_bash"), None)
        assert sem is not None
        assert sem["semantic_type"] == "thought-captured"
        assert sem["source_id"] == "a1b2c3d4-5e6f-7890-abcd-ef1234567890"

    def test_comment_added_upconverted(self):
        result = _parse_jsonl_entry(_line(FIXTURE_TOOL_RESULT_COMMENT_ADDED))
        entries = result if isinstance(result, list) else [result]
        sem = next((e for e in entries if e.get("type") == "semantic_bash"), None)
        assert sem is not None
        assert sem["semantic_type"] == "comment-added"
        assert sem["comment_id"] == "df5f1546-9a8b-4c7d-e6f5-1234abcd5678"

    def test_normal_tool_result_not_upconverted(self):
        result = _parse_jsonl_entry(_line(FIXTURE_TOOL_RESULT_STRING))
        assert result["type"] == "tool_result"
        assert "semantic_type" not in result

    def test_note_saved_in_user_tool_result_block(self):
        """Upconversion also works for tool_result blocks inside user messages."""
        fixture = {
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "toolu_01NS",
                 "content": "\u2713 Note saved (src:abcdef12-3456)"},
            ]},
        }
        result = _parse_jsonl_entry(_line(fixture))
        entries = result if isinstance(result, list) else [result]
        sem = next((e for e in entries if e.get("type") == "semantic_bash"), None)
        assert sem is not None
        assert sem["semantic_type"] == "note-created"
        assert sem["source_id"] == "abcdef12-3456"


# ── TestContentExtraction ────────────────────────────────────────────

class TestContentExtraction:
    """Content extraction, field preservation, and truncation."""

    def test_tool_use_input_passed_through(self):
        """input dict preserved in full (not serialized to string)."""
        result = _parse_jsonl_entry(_line(FIXTURE_ASSISTANT_TOOL_USE_READ))
        entry = result[0]
        assert isinstance(entry["input"], dict)
        assert entry["input"]["file_path"] == "/workspace/repo/tools/dashboard/server.py"

    def test_tool_use_tool_id_preserved(self):
        result = _parse_jsonl_entry(_line(FIXTURE_ASSISTANT_TOOL_USE_READ))
        assert result[0]["tool_id"] == "toolu_01ABC"

    def test_is_error_preserved(self):
        result = _parse_jsonl_entry(_line(FIXTURE_TOOL_RESULT_ERROR))
        assert result["type"] == "tool_result"
        assert result["is_error"] is True

    def test_content_preserved_in_full(self):
        """Tool result content > 2000 chars → preserved without truncation."""
        long_content = "x" * 3000
        fixture = {
            "type": "tool_result", "toolUseId": "toolu_long",
            "message": {"role": "user", "content": long_content},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["content"] == long_content

    def test_user_content_preserved_in_full(self):
        """User text content > 2000 chars → preserved without truncation."""
        long_text = "y" * 3000
        fixture = {
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": long_text},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["content"] == long_text

    def test_thinking_preserved_in_full(self):
        """Thinking > 1000 chars → preserved without truncation."""
        long_thinking = "z" * 2000
        fixture = {
            "type": "assistant", "timestamp": TS,
            "message": {"role": "assistant", "content": [
                {"type": "thinking", "thinking": long_thinking},
            ]},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result[0]["content"] == long_thinking

    def test_tool_result_content_preserved_in_user_block(self):
        """tool_result inside user message → preserved without truncation."""
        long_result = "r" * 3000
        fixture = {
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "toolu_trunc",
                 "content": long_result},
            ]},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["type"] == "tool_result"
        assert result["content"] == long_result

    def test_timestamp_preserved(self):
        result = _parse_jsonl_entry(_line(FIXTURE_ASSISTANT_TEXT))
        assert result[0]["timestamp"] == TS

    def test_role_set_correctly(self):
        # User
        r = _parse_jsonl_entry(_line(FIXTURE_USER_STRING))
        assert r["role"] == "user"
        # Assistant
        r = _parse_jsonl_entry(_line(FIXTURE_ASSISTANT_TEXT))
        assert r[0]["role"] == "assistant"
        # Tool result
        r = _parse_jsonl_entry(_line(FIXTURE_TOOL_RESULT_STRING))
        assert r["role"] == "tool"


# ── TestNoiseFiltering ───────────────────────────────────────────────

class TestNoiseFiltering:
    """Noise filtering: system-reminder, task-notification, command-name tags."""

    def test_system_reminder_classified_as_system(self):
        """<system-reminder> tags → system entry (not shown as user text)."""
        result = _parse_jsonl_entry(_line(FIXTURE_USER_SYSTEM_REMINDER))
        assert result["type"] == "system"
        assert result["tag"] == "system-reminder"
        assert result["content"] == "System reminder"

    def test_task_notification_classified_as_system(self):
        result = _parse_jsonl_entry(_line(FIXTURE_USER_TASK_NOTIFICATION))
        assert result["type"] == "system"
        assert result["tag"] == "task-notification"
        assert "Building package" in result["content"]

    def test_command_name_classified_as_system(self):
        result = _parse_jsonl_entry(_line(FIXTURE_USER_COMMAND_NAME))
        assert result["type"] == "system"
        assert result["tag"] == "command-name"
        assert "commit" in result["content"]

    def test_task_notification_in_queue_skipped(self):
        """queue-operation starting with <task-notification → skipped."""
        result = _parse_jsonl_entry(_line(FIXTURE_QUEUE_TASK_NOTIFICATION))
        assert result is None

    def test_empty_assistant_content_skipped(self):
        """Assistant with empty text blocks → None."""
        fixture = {
            "type": "assistant", "timestamp": TS,
            "message": {"role": "assistant", "content": [
                {"type": "text", "text": "   "},
            ]},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result is None

    def test_empty_tool_result_preserved(self):
        """tool_result with empty content → preserved (not dropped).

        Empty results must populate resultMap so the viewer shows tool as completed.
        """
        fixture = {
            "type": "tool_result", "toolUseId": "toolu_empty",
            "message": {"role": "user", "content": ""},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result is not None
        assert result["type"] == "tool_result"
        assert result["tool_id"] == "toolu_empty"
        assert result["content"] == ""

    def test_user_empty_content_skipped(self):
        """User with no text and no tool_results → None."""
        fixture = {
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": []},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result is None

    def test_local_command_stdout_classified(self):
        fixture = {
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": (
                "<local-command-stdout>\nBuild succeeded\n</local-command-stdout>"
            )},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["type"] == "system"
        assert result["tag"] == "local-command-stdout"


# ── TestCrosstalkParsing ─────────────────────────────────────────────

class TestPastedContent:
    @pytest.mark.parametrize("closing", ['</pasted_content>', '</pasted_content id="ac23">'])
    @pytest.mark.parametrize("shape", ["string", "blocks", "queue", "codex"])
    def test_long_user_message_renders_without_wrapper(self, closing, shape):
        from tools.dashboard.session_harness import claude_queue_message_id
        body = "  Keep indentation\n\n" + "A long ordinary message. " * 200
        text = f'<pasted_content id="ac23">\n{body}\n{closing}'
        if shape == "queue":
            raw = {"type": "queue-operation", "operation": "enqueue", "content": text, "timestamp": TS}
            entry = _parse_jsonl_entry(_line(raw))
            assert entry["message_id"] == claude_queue_message_id(raw, text, TS)
        elif shape == "codex":
            entry = _parse_codex_line(_line({
                "type": "response_item", "timestamp": TS,
                "payload": {"type": "message", "role": "user", "content": [
                    {"type": "input_text", "text": text},
                ]},
            }))
        else:
            content = text if shape == "string" else [{"type": "text", "text": text}]
            entry = _parse_jsonl_entry(_line({
                "type": "user", "timestamp": TS, "uuid": "original-id",
                "message": {"role": "user", "content": content},
            }))
            assert entry["message_id"] == "original-id"
        assert entry["type"] == "user"
        assert entry["content"] == body

    def test_wrapped_notification_classifies_and_queue_does_not_leak_xml(self):
        text = ('<pasted_content id="ac23">\n<task-notification>\n'
                '<id>agent-test:at-0926-211254-23bc</id>\n<kind>agent-test</kind>\n'
                '<summary>22 passed in 7.6s.</summary>\n<status>passed</status>\n'
                '</task-notification>\n</pasted_content id="ac23">')
        entry = _parse_jsonl_entry(_line({
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": text},
        }))
        assert entry["type"] == "system"
        assert entry["content"] == "22 passed in 7.6s."
        assert _parse_jsonl_entry(_line({
            "type": "queue-operation", "operation": "enqueue", "content": text,
        })) is None

    @pytest.mark.parametrize("text", [
        'Explain <pasted_content id="x">quoted</pasted_content id="x"> please',
        '<pasted_content id="x">unclosed',
        '  ordinary message\n',
    ])
    def test_quoted_incomplete_and_unwrapped_text_is_unchanged(self, text):
        from tools.dashboard.session_harness import _unwrap_pasted_content
        assert _unwrap_pasted_content(text) == text


class TestCrosstalkParsing:
    """CrossTalk message detection — inbound and outbound."""

    @pytest.mark.parametrize("as_blocks", [False, True])
    @pytest.mark.parametrize("closing", ['</pasted_content>', '</pasted_content id="81db">'])
    def test_pasted_crosstalk_detected(self, as_blocks, closing):
        envelope = FIXTURE_CROSSTALK_INBOUND["message"]["content"]
        wrapped = f'<pasted_content id="81db">\n{envelope}\n{closing}'
        content = [{"type": "text", "text": wrapped}] if as_blocks else wrapped
        result = _parse_jsonl_entry(_line({
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": content},
        }))
        assert result["type"] == "crosstalk"
        assert result["sender"] == "auto-0323-022132"
        assert result["content"] == "Please check that function"

    @pytest.mark.parametrize("prefix,suffix", [
        ("Please explain this: ", ""), ("", " Extra prose"),
    ])
    def test_quoted_pasted_crosstalk_remains_user(self, prefix, suffix):
        envelope = FIXTURE_CROSSTALK_INBOUND["message"]["content"]
        text = prefix + f'<pasted_content id="81db">\n{envelope}\n</pasted_content>' + suffix
        result = _parse_jsonl_entry(_line({
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": text},
        }))
        assert result["type"] == "user"

    def test_archived_sender_uses_session_resolver(self, monkeypatch):
        import time
        from tools.dashboard import session_harness
        monkeypatch.setattr(session_harness, "_SENDER_HREF_CACHE", {
            "at": time.monotonic(), "map": {},
        })
        assert session_harness._sender_href({"from": "host-old"}) == "/session/host-old"
        assert session_harness._sender_href({"from": "host/a b"}) == "/session/host%2Fa%20b"

    def test_a_sender_that_is_not_a_session_gets_no_link(self, monkeypatch):
        """A co-member's session (from="name@<member>") and the dashboard's
        own components have no viewer to open (2026-11-27)."""
        import time
        from tools.dashboard import session_harness
        monkeypatch.setattr(session_harness, "_SENDER_HREF_CACHE", {
            "at": time.monotonic(), "map": {},
        })
        member = {"from": "auto-x@Alice", "member": "Alice"}
        assert session_harness._sender_href(member) == ""
        assert session_harness._sender_linkable(member) is False
        for component in ("dashboard", "dashboard-ui", "dispatcher"):
            assert session_harness._sender_linkable({"from": component}) is False
        assert session_harness._sender_linkable({"from": "host-old"}) is True
        assert session_harness._sender_linkable(
            {"from": "dashboard", "href": "/mission/m#item=p:q"}) is True

    def test_a_member_envelope_parses_as_not_linkable(self):
        from tools.dashboard import session_harness
        ct = session_harness._classify_crosstalk(
            '<crosstalk from="auto-x@Alice"\n label="L"\n org="o" member="Alice" machine="abc"\n'
            ' timestamp="2026-11-27T00:00:00Z">\nhi\n</crosstalk>')
        assert ct is not None and ct["member"] == "Alice"
        assert session_harness._sender_linkable(ct) is False

    def test_every_harness_says_which_member_wrote(self):
        import json
        from tools.dashboard import session_harness as sh
        block = ('<crosstalk from="auto-x@Carol"\n label="The pelican desk"\n org="o" member="Carol" machine="abc"\n'
                 ' timestamp="2026-11-27T00:00:00Z">\nhi\n</crosstalk>')
        at = "2026-11-27T00:00:00Z"
        entry = sh._crosstalk_entry(sh._classify_crosstalk(block), at)
        assert (entry["member"], entry["sender_label"], entry["content"]) == ("Carol", "The pelican desk", "hi")
        assert entry["sender_linkable"] is False
        claude = _parse_jsonl_entry(json.dumps(
            {"type": "user", "timestamp": at, "message": {"role": "user", "content": block}}))
        queued = _parse_jsonl_entry(json.dumps(
            {"type": "queue-operation", "operation": "enqueue", "timestamp": at, "content": block}))
        assert claude == entry
        assert queued == {**entry, "queued": True}
        codex = sh.parse_codex_log_line(json.dumps(
            {"type": "response_item", "timestamp": at, "payload": {
                "type": "message", "role": "user", "content": [{"type": "input_text", "text": block}]}}))
        grok = sh.parse_grok_log_line(json.dumps({"method": "session/update", "params": {
            "update": {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": block}}}}))
        assert codex["member"] == grok["member"] == "Carol"

    def test_ones_own_session_has_no_member(self):
        from tools.dashboard import session_harness as sh
        ct = sh._classify_crosstalk('<crosstalk from="auto-x"\n label="L">\nhi\n</crosstalk>')
        assert "member" not in sh._crosstalk_entry(ct, "")

    def test_inbound_crosstalk_detected(self):
        result = _parse_jsonl_entry(_line(FIXTURE_CROSSTALK_INBOUND))
        assert result["type"] == "crosstalk"
        assert result["sender"] == "auto-0323-022132"
        assert result["sender_label"] == "Librarian"
        assert result["source_id"] == "bc23e1ff"
        assert result["turn"] == "286"
        assert result["content"] == "Please check that function"

    def test_outbound_crosstalk_via_curl(self):
        result = _parse_jsonl_entry(_line(FIXTURE_BASH_CROSSTALK_SEND))
        assert isinstance(result, list)
        entry = result[0]
        assert entry["type"] == "crosstalk"
        assert entry["direction"] == "sent"
        assert entry["target"] == "auto-peer-session"

    def test_crosstalk_body_angle_brackets_allowed(self):
        """Body may contain code snippets with ordinary angle brackets."""
        result = _parse_jsonl_entry(_line(FIXTURE_CROSSTALK_ANGLE_BRACKET_BODY))
        assert result["type"] == "crosstalk"
        assert result["content"] == "if (left < right && total > 0) return items[i];"

    def test_crosstalk_body_literal_closing_tag_rejected(self):
        """Literal closing envelope tag inside the body is still rejected."""
        result = _parse_jsonl_entry(_line(FIXTURE_CROSSTALK_CLOSING_TAG_BODY))
        assert result["type"] == "user"

    def test_queued_crosstalk_detected(self):
        """CrossTalk envelope in queue-operation → crosstalk entry."""
        result = _parse_jsonl_entry(_line(FIXTURE_QUEUE_CROSSTALK))
        assert result["type"] == "crosstalk"
        assert result["sender"] == "auto-peer"
        assert result["queued"] is True
        assert result["content"] == "Hey, are you done yet?"


# ── TestSystemMessage ────────────────────────────────────────────────

class TestSystemMessage:
    """System message classification — harness-injected entries."""

    def test_task_notification_classified(self):
        result = _parse_jsonl_entry(_line(FIXTURE_USER_TASK_NOTIFICATION))
        assert result["type"] == "system"
        assert result["tag"] == "task-notification"
        assert result["content"] == "Building package"

    def test_system_reminder_classified(self):
        result = _parse_jsonl_entry(_line(FIXTURE_USER_SYSTEM_REMINDER))
        assert result["type"] == "system"
        assert result["tag"] == "system-reminder"

    def test_task_notification_extracts_summary(self):
        """Summary field is preferred over status for the label."""
        fixture = {
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": (
                "<task-notification>\n"
                "<status>running</status>\n"
                "</task-notification>"
            )},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["content"] == "Task running"

    def test_task_notification_no_summary_no_status(self):
        fixture = {
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": "<task-notification>\n</task-notification>"},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["content"] == "Task notification"


# ── TestEdgeCases ────────────────────────────────────────────────────

class TestEdgeCases:
    """Edge cases: malformed input, empty lines, unexpected structures."""

    def test_malformed_json_skipped(self):
        result = _parse_jsonl_entry("{bad json")
        assert result is None

    def test_empty_line_skipped(self):
        result = _parse_jsonl_entry("")
        assert result is None

    def test_empty_content_skipped(self):
        """Valid JSON but no meaningful content → None."""
        fixture = {
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": ""},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result is None

    def test_unknown_type_returns_none(self):
        fixture = {"type": "unknown_type", "timestamp": TS}
        result = _parse_jsonl_entry(_line(fixture))
        assert result is None

    def test_assistant_empty_content_list(self):
        fixture = {
            "type": "assistant", "timestamp": TS,
            "message": {"role": "assistant", "content": []},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result is None

    def test_assistant_non_list_content(self):
        """Assistant with string content (not list) → None (falls through)."""
        fixture = {
            "type": "assistant", "timestamp": TS,
            "message": {"role": "assistant", "content": "plain string"},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result is None

    def test_user_mixed_text_and_tool_results(self):
        """User message with both text and tool_result → list of entries."""
        fixture = {
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": [
                {"type": "text", "text": "Here is the result:"},
                {"type": "tool_result", "tool_use_id": "toolu_mix",
                 "content": "output data"},
            ]},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert isinstance(result, list)
        assert len(result) == 2
        assert result[0]["type"] == "user"
        assert result[0]["content"] == "Here is the result:"
        assert result[1]["type"] == "tool_result"

    def test_tool_result_with_empty_list_content(self):
        """tool_result where content is empty list → preserved with empty content."""
        fixture = {
            "type": "tool_result", "toolUseId": "toolu_empty2",
            "message": {"role": "user", "content": []},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result is not None
        assert result["type"] == "tool_result"
        assert result["tool_id"] == "toolu_empty2"
        assert result["content"] == ""

    def test_tool_result_with_empty_string_content(self):
        """tool_result with empty string content → preserved (not dropped).

        Real case: Read tool on empty file, ToolSearch with no matches.
        resultMap must be populated so the viewer doesn't show phantom running tools.
        """
        fixture = {
            "type": "tool_result", "toolUseId": "toolu_empty_str",
            "message": {"role": "user", "content": ""},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result is not None
        assert result["type"] == "tool_result"
        assert result["tool_id"] == "toolu_empty_str"
        assert result["content"] == ""
        assert result["is_error"] is False

    def test_tool_result_empty_content_preserves_is_error(self):
        """Empty error result still has is_error=True."""
        fixture = {
            "type": "tool_result", "toolUseId": "toolu_empty_err",
            "message": {"role": "user", "content": ""},
            "is_error": True,
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result is not None
        assert result["type"] == "tool_result"
        assert result["is_error"] is True

    def test_no_timestamp_defaults_to_empty(self):
        fixture = {"type": "user", "message": {"role": "user", "content": "hello"}}
        result = _parse_jsonl_entry(_line(fixture))
        assert result["timestamp"] == ""

    def test_queue_enqueue_empty_content_skipped(self):
        fixture = {
            "type": "queue-operation", "operation": "enqueue",
            "content": "", "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result is None

    def test_user_content_non_dict_blocks_ignored(self):
        """Non-dict items in user content list are silently skipped."""
        fixture = {
            "type": "user", "timestamp": TS,
            "message": {"role": "user", "content": [
                "just a string",
                42,
                {"type": "text", "text": "real content"},
            ]},
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["type"] == "user"
        assert result["content"] == "real content"

    def test_tool_result_content_field_precedence(self):
        """Top-level tool_result reads from message.content, not top-level content."""
        fixture = {
            "type": "tool_result", "toolUseId": "toolu_prec",
            "message": {"role": "user", "content": "from message content"},
            "content": "from top level",
            "timestamp": TS,
        }
        # _parse_jsonl_entry reads message.content for tool_result entries
        result = _parse_jsonl_entry(_line(fixture))
        assert result["type"] == "tool_result"
        assert result["content"] == "from message content"


# ── TestMessageIdentity ──────────────────────────────────────────────

class TestMessageIdentity:
    """Pass-through of raw JSONL `uuid` as `message_id` and `parentUuid` as
    `parent_uuid` so the correction overlay can target tiles by stable identity
    rather than position.
    """

    def test_queued_user_without_uuid_gets_stable_synthetic_message_id(self):
        fixture = {
            "type": "queue-operation",
            "operation": "enqueue",
            "content": "All of the images are already on Dr. hub.",
            "timestamp": TS,
        }
        first = _parse_jsonl_entry(_line(fixture))
        second = _parse_jsonl_entry(_line(fixture))
        assert first["type"] == "user"
        assert first["queued"] is True
        assert first["message_id"].startswith("claude-queued-user:")
        assert second["message_id"] == first["message_id"]

    def test_identical_queued_users_at_different_times_get_distinct_ids(self):
        fixture = {
            "type": "queue-operation",
            "operation": "enqueue",
            "content": "Same message",
            "timestamp": TS,
        }
        first = _parse_jsonl_entry(_line(fixture))
        fixture["timestamp"] = "2026-04-18T12:35:57.123Z"
        second = _parse_jsonl_entry(_line(fixture))
        assert first["message_id"] != second["message_id"]

    def test_user_string_emits_message_id(self):
        """User string content → message_id is preserved from raw uuid."""
        fixture = {
            "parentUuid": "parent-aaa", "isSidechain": False, "type": "user",
            "uuid": "msg-uuid-001",
            "message": {"role": "user", "content": "Help me with a thing"},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["type"] == "user"
        assert result["message_id"] == "msg-uuid-001"
        assert result["parent_uuid"] == "parent-aaa"

    def test_user_list_text_emits_message_id(self):
        """User list-of-content with text block → message_id preserved."""
        fixture = {
            "parentUuid": "parent-bbb", "isSidechain": False, "type": "user",
            "uuid": "msg-uuid-002",
            "message": {"role": "user", "content": [
                {"type": "text", "text": "Fix the dashboard bug"},
            ]},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["type"] == "user"
        assert result["content"] == "Fix the dashboard bug"
        assert result["message_id"] == "msg-uuid-002"
        assert result["parent_uuid"] == "parent-bbb"

    def test_assistant_text_emits_message_id(self):
        """Assistant text block → message_id and parent_uuid preserved."""
        fixture = {
            "parentUuid": "parent-ccc", "isSidechain": False, "type": "assistant",
            "uuid": "msg-uuid-003",
            "message": {"role": "assistant", "content": [
                {"type": "text", "text": "On it."},
            ]},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert isinstance(result, list)
        assert result[0]["type"] == "assistant_text"
        assert result[0]["message_id"] == "msg-uuid-003"
        assert result[0]["parent_uuid"] == "parent-ccc"

    def test_user_first_message_null_parent_uuid_omitted(self):
        """First message in a session has parentUuid=null → parent_uuid omitted."""
        fixture = {
            "parentUuid": None, "isSidechain": False, "type": "user",
            "uuid": "msg-uuid-004",
            "message": {"role": "user", "content": "First message"},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["type"] == "user"
        assert result["message_id"] == "msg-uuid-004"
        assert "parent_uuid" not in result

    def test_user_without_uuid_omits_message_id(self):
        """Raw entry with no uuid (legacy/synthetic) → message_id omitted, no crash."""
        fixture = {
            "isSidechain": False, "type": "user",
            "message": {"role": "user", "content": "synthetic"},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["type"] == "user"
        assert "message_id" not in result
        assert "parent_uuid" not in result

    def test_system_classified_user_does_not_carry_message_id(self):
        """<system-reminder> in user content → system entry, not user — no message_id."""
        fixture = {
            "parentUuid": "parent-sys", "isSidechain": False, "type": "user",
            "uuid": "msg-uuid-005",
            "message": {"role": "user", "content": (
                "<system-reminder>\nDeferred tools available\n</system-reminder>"
            )},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["type"] == "system"
        assert "message_id" not in result
        assert "parent_uuid" not in result

    def test_assistant_tool_use_does_not_carry_message_id(self):
        """tool_use blocks are not user-facing text tiles → no message_id passthrough."""
        fixture = {
            "parentUuid": "parent-tu", "isSidechain": False, "type": "assistant",
            "uuid": "msg-uuid-006",
            "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "toolu_x", "name": "Read",
                 "input": {"file_path": "/tmp/x"}},
            ]},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert isinstance(result, list)
        assert result[0]["type"] == "tool_use"
        assert "message_id" not in result[0]
        assert "parent_uuid" not in result[0]

    def test_user_tool_result_block_does_not_carry_message_id(self):
        """tool_result blocks inside user messages are tool tiles, not user tiles."""
        fixture = {
            "parentUuid": "parent-tr", "isSidechain": False, "type": "user",
            "uuid": "msg-uuid-007",
            "message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "toolu_y", "content": "ok"},
            ]},
            "timestamp": TS,
        }
        result = _parse_jsonl_entry(_line(fixture))
        assert result["type"] == "tool_result"
        assert "message_id" not in result
        assert "parent_uuid" not in result


# ── #34: image-bearing Read tool_result → inline image tile ──────────────
# When the assistant Reads an image file, the tool_result content is a list
# whose only block is {type:image, source:{type:base64,...}}. The parser used
# to join ONLY text blocks, so the image was silently discarded and the Read
# rendered as an empty chip. These records carry the bytes already; we surface
# them as a `read_image` entry the viewer renders as a tile.

class TestReadImageUpconversion:
    def _entries(self, fixture):
        out = _parse_jsonl_entry(_line(fixture))
        if out is None:
            return []
        return out if isinstance(out, list) else [out]

    def test_image_only_read_surfaces_read_image_entry(self):
        fixture = {
            "parentUuid": "img1", "isSidechain": False, "type": "user",
            "message": {"role": "user", "content": [
                {"tool_use_id": "toolu_img", "type": "tool_result", "content": [
                    {"type": "image", "source": {
                        "type": "base64", "media_type": "image/png",
                        "data": "iVBORw0KGgoAAAANS",
                    }},
                ]},
            ]},
            "timestamp": TS,
        }
        entries = self._entries(fixture)
        imgs = [e for e in entries if e.get("type") == "read_image"]
        assert len(imgs) == 1, f"expected one read_image, got {[e.get('type') for e in entries]}"
        assert imgs[0]["mime"] == "image/png"
        assert imgs[0]["data"] == "iVBORw0KGgoAAAANS"
        assert imgs[0]["tool_id"] == "toolu_img"

    def test_read_with_text_and_image_keeps_both(self):
        fixture = {
            "parentUuid": "img2", "isSidechain": False, "type": "user",
            "message": {"role": "user", "content": [
                {"tool_use_id": "toolu_mix", "type": "tool_result", "content": [
                    {"type": "text", "text": "Here is the screenshot"},
                    {"type": "image", "source": {
                        "type": "base64", "media_type": "image/jpeg", "data": "/9j/4AAQ",
                    }},
                ]},
            ]},
            "timestamp": TS,
        }
        entries = self._entries(fixture)
        types = [e.get("type") for e in entries]
        assert "tool_result" in types
        assert "read_image" in types
        tr = next(e for e in entries if e["type"] == "tool_result")
        assert tr["content"] == "Here is the screenshot"
        img = next(e for e in entries if e["type"] == "read_image")
        assert img["mime"] == "image/jpeg"
        assert img["data"] == "/9j/4AAQ"

    def test_top_level_tool_result_image_surfaces_too(self):
        # The other shape: a top-level type:"tool_result" record (not wrapped
        # in a user message) carrying an image.
        fixture = {
            "parentUuid": "img3", "isSidechain": False, "type": "tool_result",
            "toolUseId": "toolu_top",
            "message": {"role": "tool", "content": [
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/png", "data": "ABC123",
                }},
            ]},
            "timestamp": TS,
        }
        entries = self._entries(fixture)
        imgs = [e for e in entries if e.get("type") == "read_image"]
        assert len(imgs) == 1, f"expected one read_image, got {[e.get('type') for e in entries]}"
        assert imgs[0]["data"] == "ABC123"


# ── #34: queued_command attachment (mid-turn send) must not be dropped ────
# When the operator sends a message/screenshot WHILE the assistant is working,
# it lands as a top-level {type:"attachment", attachment:{type:"queued_command",
# prompt:[...]}} record with the real payload (incl. base64 images) in prompt[].
# The parser had no case for type:"attachment" → returned None → the whole record
# (and the only copy of the image bytes) was dropped from the viewer.

class TestQueuedCommandAttachment:
    def _entries(self, fixture):
        out = _parse_jsonl_entry(_line(fixture))
        if out is None:
            return []
        return out if isinstance(out, list) else [out]

    def test_queued_command_image_is_surfaced_not_dropped(self):
        fixture = {
            "parentUuid": "qc1", "isSidechain": False, "type": "attachment",
            "attachment": {"type": "queued_command", "prompt": [
                {"type": "text", "text": "[Image #53]"},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/jpeg", "data": "/9j/QUEUED",
                }},
            ]},
            "timestamp": TS,
        }
        entries = self._entries(fixture)
        assert entries, "queued_command must not be dropped to None"
        imgs = [e for e in entries if e.get("type") == "read_image"]
        assert len(imgs) == 1, f"expected the image, got {[e.get('type') for e in entries]}"
        assert imgs[0]["data"] == "/9j/QUEUED"
        assert imgs[0]["mime"] == "image/jpeg"

    def test_queued_command_real_text_becomes_a_user_entry(self):
        fixture = {
            "parentUuid": "qc2", "isSidechain": False, "type": "attachment",
            "attachment": {"type": "queued_command", "prompt": [
                {"type": "text", "text": "look at this bug"},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/png", "data": "PNGDATA",
                }},
            ]},
            "timestamp": TS,
        }
        entries = self._entries(fixture)
        types = [e.get("type") for e in entries]
        assert "read_image" in types
        users = [e for e in entries if e.get("type") == "user"]
        assert any("look at this bug" in (u.get("content") or "") for u in users), \
            f"real typed text should survive as a user entry, got {entries}"

    def test_queued_command_placeholder_only_text_is_not_a_user_tile(self):
        # "[Image #N]" is a pure placeholder — it should not render as a user
        # message (the image tile carries the meaning).
        fixture = {
            "parentUuid": "qc3", "isSidechain": False, "type": "attachment",
            "attachment": {"type": "queued_command", "prompt": [
                {"type": "text", "text": "[Image #53]"},
                {"type": "image", "source": {
                    "type": "base64", "media_type": "image/png", "data": "X",
                }},
            ]},
            "timestamp": TS,
        }
        entries = self._entries(fixture)
        users = [e for e in entries if e.get("type") == "user"]
        assert users == [], f"placeholder-only text must not become a user tile, got {users}"


def test_sender_links_expire_on_registry_change_not_on_a_short_timer(monkeypatch):
    """2026-10-01: the map was rebuilt every 5 s on every sender line; it now
    lives until the session monitor reports a registry change (60 s safety net)."""
    import time
    from tools.dashboard import session_harness
    builds = []
    monkeypatch.setattr(session_harness, "_SENDER_HREF_CACHE", {"at": None, "map": {}})
    monkeypatch.setattr(session_harness, "_sender_href_rows",
                        lambda: builds.append(1) or [{"tmux_session": "host-a", "project": "host"}],
                        )
    real_monotonic = time.monotonic
    clock = [real_monotonic()]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    assert session_harness._sender_href({"from": "host-a"}).startswith("/session/host/host-a")
    clock[0] += 30                      # well past the old 5 s window
    session_harness._sender_href({"from": "host-a"})
    assert len(builds) == 1
    session_harness.invalidate_sender_hrefs()
    session_harness._sender_href({"from": "host-a"})
    assert len(builds) == 2
    clock[0] += 61                      # the safety net still expires it
    session_harness._sender_href({"from": "host-a"})
    assert len(builds) == 3


def test_sender_link_rows_come_from_live_rows_without_credentials(monkeypatch):
    """2026-10-01: the link map read get_active_sessions, whose credential
    alias join cost ~1.4 s CPU per call inside the worker. Links need only
    name and project, from the live rows the Active list filters."""
    from tools.dashboard import session_harness
    from tools.dashboard.dao import dashboard_db, sessions
    monkeypatch.setattr(dashboard_db, "get_live_sessions", lambda: [
        {"tmux_name": "host-a", "project": "host", "type": "host"},
        {"tmux_name": "auto-b", "project": "repo", "type": "container"},
        {"tmux_name": "dispatch-c", "project": "repo", "type": "dispatch"},
        {"tmux_name": "", "project": "repo", "type": "host"},
    ])
    monkeypatch.setattr(sessions, "_claude_credentials_alias_map",
                        lambda: (_ for _ in ()).throw(AssertionError("credentials read")))
    assert session_harness._sender_href_rows() == [
        {"tmux_session": "host-a", "project": "host"},
        {"tmux_session": "auto-b", "project": "repo"},
    ]


def test_replayed_prefix_never_builds_sender_links(monkeypatch):
    """2026-10-01: the tail catch-up's prefix replay discards its entries, so
    it must not resolve sender links (13 concurrent replays rebuilt the map
    together)."""
    from tools.dashboard import session_harness
    monkeypatch.setattr(session_harness, "_SENDER_HREF_CACHE", {"at": None, "map": {}})
    monkeypatch.setattr(session_harness, "_sender_href_rows",
                        lambda: (_ for _ in ()).throw(AssertionError("map built during replay")))
    with session_harness.semantic_enrichment_disabled():
        assert session_harness._sender_href({"from": "host-a"}) == ""
    assert session_harness._sender_href({"from": "x", "href": "/mission/q"}) == "/mission/q"


def test_sender_link_map_rebuilds_once_however_many_threads_ask(monkeypatch):
    """2026-10-01: 13 concurrent parses rebuilt the map 13 times at once.
    Now one thread rebuilds; a cold start's other callers wait and share it,
    and a warm map keeps serving while a stale one is rebuilt."""
    import threading
    from tools.dashboard import session_harness
    monkeypatch.setattr(session_harness, "_SENDER_HREF_CACHE",
                        {"at": None, "map": {}, "built": False})
    release, started, builds = threading.Event(), threading.Event(), []

    def slow_rows():
        builds.append(1)
        started.set()
        release.wait(2)
        return [{"tmux_session": "host-a", "project": "host"}]
    monkeypatch.setattr(session_harness, "_sender_href_rows", slow_rows)
    results = []
    threads = [threading.Thread(target=lambda: results.append(
        session_harness._sender_href({"from": "host-a"}))) for _ in range(8)]
    for t in threads:
        t.start()
    started.wait(2)
    release.set()
    for t in threads:
        t.join(3)
    assert len(builds) == 1
    assert results == ["/session/host/host-a?tmux=host-a"] * 8

    # warm: a stale map keeps serving while one thread rebuilds
    release.clear(); started.clear()
    session_harness.invalidate_sender_hrefs()
    rebuilder = threading.Thread(target=lambda: session_harness._sender_href({"from": "host-a"}))
    rebuilder.start()
    started.wait(2)
    assert session_harness._sender_href({"from": "host-a"}) == "/session/host/host-a?tmux=host-a"
    release.set()
    rebuilder.join(3)
    assert len(builds) == 2


# ── Skill load companion (graph://57193757-a3b) ──────────────────────
# Claude Code 2.1.284 shape, captured from auto-1004-224603: Skill tool_use,
# "Launching skill" tool_result, then the body as an isMeta user event.

SKILL_TOOL_ID = "toolu_01D2as9p9hZna29PuMnyp8N4"


def _skill_companion(content, **overrides):
    raw = {
        "parentUuid": "e0259add", "isSidechain": False, "type": "user",
        "isMeta": True, "turnCompanion": True, "uuid": "60f502a5",
        "timestamp": TS, "sourceToolUseID": SKILL_TOOL_ID,
        "message": {"role": "user", "content": content},
    }
    raw.update(overrides)
    return raw


class TestSkillContext:
    def test_companion_becomes_the_skill_result_not_a_user_turn(self):
        body = "# Workflow authoring reference\n\nA workflow structures work…\n"
        entry = _parse_jsonl_entry(_line(_skill_companion([{"type": "text", "text": body}])))
        assert entry == {
            "type": "tool_result",
            "role": "tool",
            "tool_id": SKILL_TOOL_ID,
            "content": body,
            "is_error": False,
            "result_kind": "skill_context",
            "estimated_tokens": -(-len(body.encode("utf-8")) // 4),
            "timestamp": TS,
        }

    def test_text_blocks_concatenate_byte_for_byte(self):
        entry = _parse_jsonl_entry(_line(_skill_companion([
            {"type": "text", "text": "  a\r\n"}, {"type": "text", "text": "b  "},
        ])))
        assert entry["content"] == "  a\r\nb  "

    @pytest.mark.parametrize("nbytes,tokens", [(1, 1), (4, 1), (5, 2), (108397, 27100)])
    def test_estimate_is_ceil_bytes_over_four(self, nbytes, tokens):
        entry = _parse_jsonl_entry(_line(_skill_companion([{"type": "text", "text": "x" * nbytes}])))
        assert entry["estimated_tokens"] == tokens

    @pytest.mark.parametrize("overrides", [
        {"isMeta": False},
        {"turnCompanion": False},
        {"turnCompanion": "true"},
        {"sourceToolUseID": ""},
        {"sourceToolUseID": None},
    ])
    def test_unqualified_events_are_not_skill_context(self, overrides):
        entry = _parse_jsonl_entry(_line(_skill_companion([{"type": "text", "text": "hi"}], **overrides)))
        assert not (isinstance(entry, dict) and entry.get("result_kind") == "skill_context")

    def test_mixed_text_and_image_companion_is_not_skill_context(self):
        entry = _parse_jsonl_entry(_line(_skill_companion([
            {"type": "text", "text": "see"},
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AA=="}},
        ])))
        entries = entry if isinstance(entry, list) else [entry]
        assert all(e is None or e.get("result_kind") != "skill_context" for e in entries)
