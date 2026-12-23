"""A session that is full answers nothing, and says so ("Prompt is too long"
stood under "idle" for 25 minutes on 2026-12-22). The lines are as Claude Code
wrote them then."""
import json

import pytest

from tools.dashboard import remote_sessions
from tools.dashboard.session_harness import parse_claude_log_line
from tools.dashboard.session_monitor import blocked_after

FULL = {"type": "assistant", "isApiErrorMessage": True, "error": "invalid_request", "apiError": "prompt_too_long", "timestamp": "2026-12-23T00:05:39.059Z",
        "message": {"model": "<synthetic>", "role": "assistant", "content": [{"type": "text", "text": "Prompt is too long"}]}}


def line(**kw):
    out = parse_claude_log_line(json.dumps({"timestamp": "2026-12-23T00:06:00Z", **kw}))
    return out if isinstance(out, list) else [out]


def said(text, **kw):
    return line(type="assistant", message={"model": "claude-opus-5-6", "role": "assistant", "content": [{"type": "text", "text": text}]}, **kw)


def test_full_until_it_really_answers_or_compacts():
    full, asked = line(**FULL), line(type="user", message={"role": "user", "content": "Are you there?"})
    assert full[0]["api_error"] == "prompt_too_long"
    assert blocked_after("", full) == blocked_after("", full + asked) == blocked_after("full", asked) == "full"
    assert blocked_after("full", said("Yes.")) == ""
    assert blocked_after("full", line(type="user", isCompactSummary=True, message={"role": "user", "content": "What happened so far."})) == ""
    assert blocked_after("full", line(type="assistant", message={"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "Read", "input": {}}]})) == ""
    assert blocked_after("", said("Done.") + full) == "full" and blocked_after("", full + said("Back.")) == ""


def test_a_session_that_quotes_the_words_or_fails_otherwise_is_not_full():
    assert blocked_after("", said('It answers every message with "Prompt is too long".')) == ""
    assert "api_error" not in said("Prompt is too long")[0]
    other = line(**{**FULL, "apiError": None, "error": "overloaded_error"})
    assert blocked_after("", other) == "" and blocked_after("full", other) == "full"        # it is no sign of recovery either


@pytest.fixture
def db(tmp_path, monkeypatch):
    from tools.dashboard.dao import dashboard_db
    monkeypatch.setattr(dashboard_db, "_conn", None, raising=False)
    dashboard_db.init_db(tmp_path / "dashboard.db")
    yield dashboard_db
    monkeypatch.setattr(dashboard_db, "_conn", None, raising=False)


def test_it_is_kept_on_the_row_of_a_running_session_only(db):
    for name, state in (("s1", "ACTIVE"), ("s2", "ENDED")):
        db.get_conn().execute("INSERT INTO tmux_sessions (tmux_name, type, project, created_at, state) VALUES (?, 'container', 'p', 1, ?)", (name, state))
        db.update_blocked(name, "full")
    assert db.get_session("s1")["blocked"] == "full" and not db.get_session("s2")["blocked"]
    db.update_blocked("s1", "")
    assert db.get_session("s1")["blocked"] == ""


def test_other_machines_hear_of_it():
    latest = {}
    remote_sessions.fold_latest(latest, "pub", remote_sessions.REMOTE_ROWS_TOPIC, {"rows": [{"session_id": "s1@pub", "blocked": "full"}, {"session_id": "s2@pub"}]}, now=1)
    assert latest["s1@pub"]["blocked"] == "full" and "blocked" not in latest["s2@pub"]
    remote_sessions.fold_latest(latest, "pub", "session:messages", {"session_id": "s1@pub", "blocked": "", "entries": [{}]}, now=2)
    remote_sessions.fold_latest(latest, "pub", "session:messages", {"session_id": "s2@pub", "entries": [{}]}, now=2)      # an older machine doesn't say
    assert not latest["s1@pub"]["blocked"] and not latest["s2@pub"].get("blocked")
