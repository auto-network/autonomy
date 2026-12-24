"""Whether an assistant's program ended because its sign-in was refused.

Only what the program itself writes down about its last turn counts. What the
assistant said, read or printed on the way is never searched: a task that works
on errors like these would stop every other one.

Each program's record of a refusal, as Claude Code 2.1.355, Codex 0.179.0 and
Grok 1.0.117 wrote it for a key that isn't one, is in the tests.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from tools.data_paths import is_session_file, open_session_file, read_session_file

#: How much of a transcript's end is read at first, and at most. One record can
#: hold a whole prompt.
FIRST, MOST = 1 << 18, 1 << 23

#: A program that never got as far as a transcript says it on its error output.
_AT_THE_START = re.compile(
    r"^\s*(?:ERROR: |Error: )?(?:Failed to authenticate|Invalid API key|Not (?:logged|signed) in|"
    r"Please run /login|API Error: 401\b|unexpected status 401\b|Unauthorized \(401\)|OAuth token has expired|"
    r"Your (?:access token|authentication session) could not be refreshed)", re.MULTILINE | re.IGNORECASE)
_CODEX_SAYS = ("unexpected status 401", "Your access token could not be refreshed",
               "Your authentication session could not be refreshed")


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _claude(record: dict) -> bool | None:
    if record.get("isSidechain"):
        return None
    if record.get("type") == "assistant":
        return bool(record.get("isApiErrorMessage")) and (
            record.get("apiErrorStatus") == 401 or record.get("error") == "authentication_failed")
    if record.get("type") == "system" and record.get("subtype") == "api_error":
        return _dict(record.get("error")).get("status") == 401
    return None


def _codex(record: dict) -> bool | None:
    payload = _dict(record.get("payload"))
    kind = payload.get("type")
    if record.get("type") == "response_item":
        said = kind == "message" and payload.get("role") == "assistant"
        return False if said or str(kind).endswith("_call") else None
    if record.get("type") != "event_msg" or kind not in ("task_complete", "error"):
        return None
    failed = _dict(payload.get("error")) if kind == "task_complete" else payload
    if not failed and payload.get("last_agent_message") is None:
        return None                                         # it ended, and doesn't say how
    info = failed.get("codex_error_info")
    status = [_dict(v).get("http_status_code") for v in info.values()] if isinstance(info, dict) else []
    return info == "unauthorized" or 401 in status or str(failed.get("message") or "").startswith(_CODEX_SAYS)


def _grok(record: dict) -> bool | None:
    update = _dict(_dict(record.get("params")).get("update"))
    kind = update.get("sessionUpdate")
    if kind == "turn_completed":
        return update.get("stop_reason") == "error" and str(update.get("agent_result") or "").startswith("Unauthorized (401)")
    if kind == "retry_state":
        return str(update.get("error_type") or "").startswith("auth")
    return False if kind in ("agent_message_chunk", "agent_thought_chunk", "tool_call") else None


def _last_word(records: list[object]) -> bool | None:
    """What the newest record says that says anything: refused, or not."""
    for record in reversed(records):
        if not isinstance(record, dict):
            continue
        reads = _grok if "params" in record else _codex if "payload" in record else _claude
        if (refused := reads(record)) is not None:
            return refused
    return None


def _records(tail: bytes, *, whole: bool) -> list[object]:
    lines, found = tail.split(b"\n"), []
    for line in lines if whole else lines[1:]:              # the first one is cut
        try:
            found.append(json.loads(line))
        except (ValueError, RecursionError):                # the run writes its transcript itself
            pass
    return found


def transcript_of(run: Path) -> Path | None:
    """The transcript of the run's own session: not a helper's of its, and not
    what Grok keeps beside it."""
    found = [p for p in (run / "sessions").glob("**/*.jsonl")
             if "subagents" not in p.parts and not p.name.startswith("agent-")
             and not p.is_symlink() and is_session_file(p)]
    found = [p for p in found if p.name == "updates.jsonl"] or found
    return max(found, key=lambda p: p.stat().st_mtime, default=None)


def was_refused(run: str | Path) -> bool:
    """Whether the last thing that happened in *run*, a run's directory, was
    that the program's sign-in was refused."""
    run = Path(run)
    try:
        if transcript := transcript_of(run):
            with open_session_file(transcript, "rb") as stream:
                size, window = stream.seek(0, 2), FIRST
                while True:
                    stream.seek(max(0, size - window))
                    word = _last_word(_records(stream.read(window), whole=size <= window))
                    if word is not None:
                        return word
                    if window >= min(size, MOST):
                        break
                    window *= 4
    except OSError:
        return False                                        # there is one, and nobody knows what it says
    try:                                                    # it said nothing there: it didn't even begin
        return bool(_AT_THE_START.search(read_session_file(run / ".docker-stderr", errors="replace")))
    except OSError:
        return False
