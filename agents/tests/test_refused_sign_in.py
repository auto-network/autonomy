"""A failed run stops the queue only when its own program was refused its
sign-in, by what that program wrote down about its last turn.

The refusals are lines of the real programs, started with a key that isn't one
(Claude Code 2.1.355, Codex 0.179.0, Grok 1.0.117), without their ids."""
import json

import pytest

from agents import refused_sign_in
from agents.dispatcher import classify_failure

CLAUDE = "p/s.jsonl"
CODEX = "2026/12/24/rollout-1.jsonl"
GROK = "%2Fw/1/updates.jsonl"


def _claude(text, **more):
    return {"isSidechain": False, "type": "assistant", "message": {"model": "<synthetic>", "role": "assistant", "usage": {"input_tokens": 401},
            "content": [{"type": "text", "text": text}]}, **more}


def _grok(**update):
    return {"timestamp": 1798140427, "method": "_x.ai/session/update", "params": {"sessionId": "1", "update": update}}


def _codex(kind, **payload):
    return {"timestamp": "2026-12-24T19:26:25.401Z", "ordinal": 14, "type": kind, "payload": payload}


CLAUDE_RETRY = {"isSidechain": False, "type": "system", "subtype": "api_error", "level": "error", "retryAttempt": 2, "maxRetries": 10,
                "error": {"message": "401 {\"type\":\"error\",\"error\":{\"type\":\"authentication_error\"}}", "status": 401,
                          "formatted": "401 OAuth access token is invalid."}}
CLAUDE_REFUSED = _claude("Failed to authenticate. API Error: 401 OAuth access token is invalid.", error="authentication_failed",
                         isApiErrorMessage=True, apiErrorStatus=401, apiErrorType="authentication_error")
CODEX_SAID = "unexpected status 401 Unauthorized: Incorrect API key provided, url: https://api.openai.com/v1/responses, auth error: 401"
CODEX_REFUSED = _codex("event_msg", type="task_complete", last_agent_message=None, error={
    "message": CODEX_SAID, "codex_error_info": {"http_connection_failed": {"http_status_code": 401}}})
GROK_SAID = "Unauthorized (401) from https://gateway.example/v1/chat/completions: No auth credentials found\n\n  Model:     x"
GROK_REFUSED = _grok(sessionUpdate="turn_completed", stop_reason="error", agent_result=GROK_SAID)

REFUSED = {
    "claude, a key": (CLAUDE, [_claude("Invalid API key", error="authentication_failed", isApiErrorMessage=True, apiErrorStatus=401)]),
    "claude, its sign-in": (CLAUDE, [CLAUDE_RETRY, CLAUDE_REFUSED, {"type": "last-prompt"}, {"type": "cost-state"}]),
    "claude, none": (CLAUDE, [_claude("Not logged in \u00b7 Please run /login", error="authentication_failed", isApiErrorMessage=True)]),
    "claude, ended while it tried again": (CLAUDE, [CLAUDE_RETRY]),
    "codex, a key": (CODEX, [CODEX_REFUSED]),
    "codex, its sign-in": (CODEX, [_codex("event_msg", type="error", codex_error_info="unauthorized", message="Please sign in again.")]),
    "codex, expired": (CODEX, [_codex("event_msg", type="task_complete", error={"message": "Your access token could not be refreshed because "
                                      "your refresh token has expired. Please log out and sign in again.", "codex_error_info": "other"})]),
    "codex, an end that doesn't say how": (CODEX, [
        _codex("event_msg", type="error", codex_error_info="unauthorized", message="Please sign in again."),
        _codex("event_msg", type="task_complete", last_agent_message=None)]),
    "grok": (GROK, [_grok(sessionUpdate="retry_state", type="failed", error_type="auth_transient", message=GROK_SAID), GROK_REFUSED]),
}
#: A run that worked on such errors, and failed for a reason of its own.
OTHERWISE = {
    "claude says it": (CLAUDE, [_claude("The server answers HTTP 401 Unauthorized, authentication_error. API Error: 401 Please run /login")]),
    "claude read it": (CLAUDE, [_claude("I look."), {"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "content": json.dumps(CLAUDE_REFUSED)}]}, "toolUseResult": {"stdout": "HTTP/1.1 401 Unauthorized"}}]),
    "claude, another error": (CLAUDE, [_claude("API Error: 529", error="overloaded", isApiErrorMessage=True, apiErrorStatus=529)]),
    "claude, let in after all": (CLAUDE, [CLAUDE_RETRY, _claude("I'm in.")]),
    "claude, a helper's": (CLAUDE, [_claude("I look."), {**CLAUDE_REFUSED, "isSidechain": True}]),
    "ids and times": (CLAUDE, [{**_claude("Done."), "uuid": "7c401e2a-1401-4401-a401-9b2f0c401d11", "timestamp": "2026-12-24T19:14:01.401Z"}]),
    "codex says it": (CODEX, [_codex("event_msg", type="task_complete", last_agent_message=CODEX_SAID, error=None)]),
    "codex read it": (CODEX, [_codex("response_item", type="function_call", name="exec"),
                              _codex("response_item", type="function_call_output", output=json.dumps(CODEX_REFUSED))]),
    "codex, another error": (CODEX, [_codex("event_msg", type="task_complete", error={
        "message": "stream disconnected", "codex_error_info": {"http_connection_failed": {"http_status_code": 502}}})]),
    "grok says it": (GROK, [_grok(sessionUpdate="agent_message_chunk", content={"type": "text", "text": GROK_SAID}),
                            _grok(sessionUpdate="turn_completed", stop_reason="end_turn", agent_result=GROK_SAID)]),
    "grok, another error": (GROK, [_grok(sessionUpdate="turn_completed", stop_reason="error", agent_result="Too many requests (429) from x")]),
}


def _run(tmp_path, where, records, stderr=""):
    file = tmp_path / "sessions" / where
    file.parent.mkdir(parents=True)
    file.write_text("".join(json.dumps(r) + "\n" for r in records))
    if stderr:
        (tmp_path / ".docker-stderr").write_text(stderr)
    return classify_failure(str(tmp_path), 60)


@pytest.mark.parametrize("name", REFUSED)
def test_a_refused_sign_in_is_seen(tmp_path, name):
    assert _run(tmp_path, *REFUSED[name]) == "auth"


@pytest.mark.parametrize("name", OTHERWISE)
def test_a_run_that_only_had_to_do_with_one_is_none(tmp_path, name):
    # Codex writes the whole talk to its error output as well.
    assert _run(tmp_path, *OTHERWISE[name], stderr="ERROR: unexpected status 401 Unauthorized") != "auth"


@pytest.mark.parametrize("said,refused", [
    ("Error: Not signed in. To authenticate without a browser, run:\n  grok login --device-code", True),
    ("Reconnecting... 5/5\nERROR: " + CODEX_SAID, True), ("Failed to authenticate. API Error: 401 OAuth access token is invalid.", True),
    ("Not logged in \u00b7 Please run /login", True),
    ("npm error 401 Unauthorized - GET https://registry.example/x", False), ("agents/x.py:401: AssertionError", False),
    ("bash: line 401: claude: not found", False), ("Error: listen EADDRINUSE: 8401", False)])
def test_a_program_that_never_began_says_it_on_its_error_output(tmp_path, said, refused):
    (tmp_path / ".docker-stderr").write_text(said)
    assert (classify_failure(str(tmp_path), 60) == "auth") is refused


def test_a_long_transcript_is_read_from_its_end_and_a_cut_line_is_none(tmp_path):
    talk = [_claude("x" * 3000) for _ in range(200)]
    blob = {"type": "api-request-blob", "message": {"content": "y" * (refused_sign_in.FIRST * 2)}}      # longer than what is read at first
    assert _run(tmp_path / "a", CLAUDE, [*talk, CLAUDE_REFUSED, blob]) == "auth"
    assert _run(tmp_path / "b", CLAUDE, [CLAUDE_REFUSED, *talk, blob]) != "auth"
    (tmp_path / "c" / "sessions").mkdir(parents=True)
    (tmp_path / "c" / "sessions" / "s.jsonl").write_text(json.dumps(CLAUDE_REFUSED)[:-20])              # it died while it wrote
    assert classify_failure(str(tmp_path / "c"), 60) != "auth"


def test_the_runs_own_transcript_is_asked_not_what_lies_beside_it(tmp_path):
    session = tmp_path / "sessions" / "%2Fw" / "1"
    assert _run(tmp_path, GROK, OTHERWISE["grok says it"][1]) != "auth"
    for beside in (session / "events.jsonl", session / "chat_history.jsonl", tmp_path / "sessions/p/s/subagents/agent-a1.jsonl"):
        beside.parent.mkdir(parents=True, exist_ok=True)
        beside.write_text(json.dumps(CLAUDE_REFUSED) + "\n")
    assert classify_failure(str(tmp_path), 60) != "auth"


@pytest.mark.parametrize("line", ["[" * 100_000, '{"a":' * 100_000, "null", "[]", '"401"', '{"type":"assistant","isApiErrorMessage":true,"apiErrorStatus":[401]}',
                                  '{"payload":{"type":"task_complete","error":{"codex_error_info":{"a":[401]},"message":[1]}},"type":"event_msg"}',
                                  '{"params":[{"update":1}]}'])
def test_whatever_a_run_writes_there_ends_in_a_failed_run_and_no_more(tmp_path, line):
    file = tmp_path / "sessions" / "s.jsonl"
    file.parent.mkdir()
    file.write_text(line + "\n")
    assert classify_failure(str(tmp_path), 60) == "agent_failure"
    file.write_text(json.dumps(CLAUDE_REFUSED) + "\n" + line + "\n")
    assert classify_failure(str(tmp_path), 60) in ("auth", "agent_failure")


@pytest.mark.parametrize("name", ["folder", "link", "link away"])
def test_what_is_no_file_of_the_run_hides_nothing(tmp_path, name):
    odd = tmp_path / "sessions" / "z.jsonl"
    assert _run(tmp_path, *REFUSED["claude, a key"]) == "auth"
    if name == "folder":
        odd.mkdir()
    else:
        odd.symlink_to(tmp_path / ("nowhere" if name == "link" else "elsewhere.jsonl"))
        (tmp_path / "elsewhere.jsonl").write_text(json.dumps(_claude("Done.")) + "\n")
    assert classify_failure(str(tmp_path), 60) == "auth"


def test_a_transcript_that_cannot_be_read_leaves_the_question_open(tmp_path, monkeypatch):
    """Codex's error output holds the talk: it is no answer in its place."""
    def closed(*_a, **_k):
        raise PermissionError("closed")
    monkeypatch.setattr(refused_sign_in, "open_session_file", closed)
    assert _run(tmp_path, *OTHERWISE["codex says it"], stderr="ERROR: " + CODEX_SAID) != "auth"
