"""The token ledger: one row per billed call, read from the transcripts (auto-pbrhs).

It replaces per-session counters that added a message's usage once per
transcript LINE (Claude Code writes one line per content block, each repeating
the usage) and again on every replay from byte zero (a restart), which counted
auto-1005-151028 on SJC-2 nine times over on 2026-11-05. The properties pinned
here are the ones those counters lacked: a call is counted once however often
it is read, every transcript a session owns is read, and each call is charged
to the account the session was running on when it was made.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from tools.dashboard import token_ledger
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_harness import (
    CLAUDE_HARNESS,
    CODEX_HARNESS,
    _usage_int,
)


@pytest.fixture
def db(tmp_path):
    dashboard_db.init_db(tmp_path / "dashboard.db")
    yield dashboard_db.get_conn()
    dashboard_db.reset_conn()


def _claude_line(msg_id, *, out=10, cr=100, cw=5, inp=1, at="2026-11-04T12:00:00Z",
                 model="claude-opus-5-5", block="text"):
    return json.dumps({"type": "assistant", "timestamp": at, "uuid": f"u-{msg_id}-{block}",
                       "message": {"id": msg_id, "model": model,
                                   "content": [{"type": block}],
                                   "usage": {"input_tokens": inp,
                                             "cache_creation_input_tokens": cw,
                                             "cache_read_input_tokens": cr,
                                             "output_tokens": out}}})


def _limit_line(at="2026-11-04T23:01:47Z"):
    return json.dumps({"type": "assistant", "timestamp": at, "uuid": "u-limit",
                       "error": "rate_limit", "apiErrorStatus": 429,
                       "message": {"model": "<synthetic>", "content": [
                           {"type": "text", "text": "You're out of usage credits."}]}})


def _codex_line(total, *, inp=100, cached=90, out=7, at="2026-11-04T12:00:00Z"):
    return json.dumps({"type": "event_msg", "timestamp": at, "payload": {
        "type": "token_count", "info": {
            "last_token_usage": {"input_tokens": inp, "cached_input_tokens": cached,
                                 "cache_write_input_tokens": 0, "output_tokens": out,
                                 "total_tokens": inp + out},
            "total_token_usage": {"total_tokens": total}}}})


def _run_dir(tmp_path, name="auto-1", *, harness="claude", account="acct-A",
             selected_at="2026-11-01T00:00:00+00:00"):
    sessions = tmp_path / "agent-runs" / f"{name}-20261101" / "sessions"
    project = sessions / "-workspace-repo"
    project.mkdir(parents=True)
    (sessions / ".session_meta.json").write_text(json.dumps({
        "harness": harness, "harness_token": account,
        "launched_at": "2026-10-01T00:00:00+00:00",
        "account_selection": {"account_id": account, "at": selected_at},
    }))
    return sessions, project


def _register(db, name, project_dir, *, jsonl, harness="claude", type_="container"):
    db.execute(
        "INSERT INTO tmux_sessions (tmux_name, type, project, harness, created_at, "
        "last_activity, jsonl_path, resolution_dir, session_uuids) VALUES (?,?,?,?,?,?,?,?,?)",
        (name, type_, "autonomy", harness, 0.0, 9e12, str(jsonl), str(project_dir),
         json.dumps([Path(jsonl).stem])),
    )
    db.commit()


def _totals(db, name="auto-1"):
    row = db.execute(
        "SELECT COUNT(*), SUM(input_tokens), SUM(cache_creation_tokens), "
        "SUM(cache_read_tokens), SUM(output_tokens) FROM token_usage "
        "WHERE tmux_name=? AND kind='usage'", (name,)).fetchone()
    return tuple(row)


# ── the calls a transcript records ────────────────────────────

def test_a_message_written_as_several_blocks_is_one_call(db, tmp_path):
    _, project = _run_dir(tmp_path)
    jsonl = project / "s.jsonl"
    jsonl.write_text("\n".join([
        _claude_line("msg_1", block="thinking"), _claude_line("msg_1", block="text"),
        _claude_line("msg_1", block="tool_use"), _claude_line("msg_2", out=20),
    ]) + "\n")
    _register(db, "auto-1", project, jsonl=jsonl)

    token_ledger.sweep(conn=db)

    assert _totals(db) == (2, 2, 10, 200, 30)


def test_reading_a_transcript_again_from_byte_zero_counts_nothing_twice(db, tmp_path):
    """A restart replays the transcript from the start; so does a first sweep
    of a file the ledger has already partly read."""
    _, project = _run_dir(tmp_path)
    jsonl = project / "s.jsonl"
    jsonl.write_text(_claude_line("msg_1") + "\n" + _claude_line("msg_2") + "\n")
    _register(db, "auto-1", project, jsonl=jsonl)
    token_ledger.sweep(conn=db)
    db.execute("UPDATE token_usage_files SET offset = 0")
    db.commit()

    token_ledger.sweep(conn=db)

    assert _totals(db) == (2, 2, 10, 200, 20)


def test_only_new_bytes_are_read_on_the_next_sweep(db, tmp_path):
    _, project = _run_dir(tmp_path)
    jsonl = project / "s.jsonl"
    jsonl.write_text(_claude_line("msg_1") + "\n")
    _register(db, "auto-1", project, jsonl=jsonl)
    token_ledger.sweep(conn=db)
    with open(jsonl, "a") as fh:
        fh.write(_claude_line("msg_2", out=5) + "\n" + '{"partial": ')

    assert token_ledger.sweep(conn=db)["calls"] == 1
    assert _totals(db)[4] == 15


def test_subagent_transcripts_bill_the_session(db, tmp_path):
    """Claude Code's subagents write their own files; the viewer does not
    tail them, but they spend the same account."""
    _, project = _run_dir(tmp_path)
    jsonl = project / "s.jsonl"
    jsonl.write_text(_claude_line("msg_1") + "\n")
    sub = project / "s" / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-a.jsonl").write_text(_claude_line("msg_sub", out=3) + "\n")
    _register(db, "auto-1", project, jsonl=jsonl)

    token_ledger.sweep(conn=db)

    assert _totals(db)[0] == 2


def test_a_shared_transcript_directory_yields_only_the_sessions_own_files(tmp_path):
    shared = tmp_path / "projects" / "-workspace-repo"
    (shared / "mine" / "subagents").mkdir(parents=True)
    for name in ("mine.jsonl", "theirs.jsonl", "mine/subagents/a.jsonl"):
        (shared / name).write_text("")
    row = {"jsonl_path": str(shared / "mine.jsonl"), "resolution_dir": str(shared),
           "session_uuids": json.dumps(["mine"])}

    files = token_ledger.transcript_files(row)

    assert sorted(p.relative_to(shared).as_posix() for p in files) == [
        "mine.jsonl", "mine/subagents/a.jsonl"]


def test_codex_counts_a_repeated_token_count_once(db, tmp_path):
    """Proven on a real rollout (2026-11-05): summing last_token_usage over
    distinct cumulative totals equals Codex's own final total."""
    _, project = _run_dir(tmp_path, harness="codex")
    jsonl = project / "rollout-1.jsonl"
    jsonl.write_text("\n".join([
        _codex_line(107), _codex_line(107), _codex_line(214),
    ]) + "\n")
    _register(db, "auto-1", project, jsonl=jsonl, harness="codex")

    token_ledger.sweep(conn=db)

    # input excludes the cached part, which is the cache-read component
    assert _totals(db) == (2, 20, 0, 180, 14)


def test_a_refusal_for_usage_is_recorded_on_the_account(db, tmp_path):
    _, project = _run_dir(tmp_path)
    jsonl = project / "s.jsonl"
    jsonl.write_text(_claude_line("msg_1") + "\n" + _limit_line() + "\n")
    _register(db, "auto-1", project, jsonl=jsonl)

    token_ledger.sweep(conn=db)

    limit = db.execute(
        "SELECT account, model, detail, output_tokens FROM token_usage WHERE kind='limit'"
    ).fetchone()
    assert tuple(limit) == ("acct-A", "claude-opus-5-5", "You're out of usage credits.", 0)


# ── which account a call is charged to ────────────────────────

def test_each_call_is_charged_to_the_launch_before_it(db, tmp_path):
    """A restart chooses its account again; earlier calls keep the old one,
    and calls from before the earliest launch on record are not guessed."""
    _, project = _run_dir(tmp_path, selected_at="2026-11-01T00:00:00+00:00")
    jsonl = project / "s.jsonl"
    jsonl.write_text("\n".join([
        _claude_line("msg_old", at="2026-10-15T00:00:00Z"),
        _claude_line("msg_a", at="2026-11-02T00:00:00Z"),
    ]) + "\n")
    _register(db, "auto-1", project, jsonl=jsonl)
    token_ledger.sweep(conn=db)
    restart = datetime(2026, 11, 5, 2, 34, tzinfo=timezone.utc).timestamp()
    dashboard_db.note_session_account("auto-1", "acct-B", since=restart)
    with open(jsonl, "a") as fh:
        fh.write(_claude_line("msg_b", at="2026-11-05T03:00:00Z") + "\n")

    token_ledger.sweep(conn=db)

    charged = dict(db.execute("SELECT event_key, account FROM token_usage"))
    assert charged == {"msg_old": None, "msg_a": "acct-A", "msg_b": "acct-B"}


def test_a_session_without_launch_records_is_seeded_from_its_meta_file(db, tmp_path):
    _, project = _run_dir(tmp_path, account="acct-A", selected_at="2026-11-01T00:00:00+00:00")
    jsonl = project / "s.jsonl"
    jsonl.write_text(_claude_line("msg_1", at="2026-11-02T00:00:00Z") + "\n")
    _register(db, "auto-1", project, jsonl=jsonl)

    token_ledger.sweep(conn=db)

    assert db.execute("SELECT account FROM session_accounts").fetchall()[0][0] == "acct-A"


# ── the harness extractors ────────────────────────────────────

def test_claude_ignores_the_per_message_iterations_breakdown():
    entry = json.loads(_claude_line("msg_1", out=10))
    entry["message"]["usage"]["iterations"] = [{"output_tokens": 10}]
    assert CLAUDE_HARNESS.extract_usage_event(entry)["output_tokens"] == 10


@pytest.mark.parametrize("entry", [
    {"type": "user"},
    {"type": "assistant", "message": {}},
    {"type": "assistant", "message": {"usage": {"input_tokens": 0}}},
])
def test_an_entry_that_billed_nothing_yields_nothing(entry):
    assert CLAUDE_HARNESS.extract_usage_event(entry) is None


def test_codex_needs_the_cumulative_total_for_an_identity():
    entry = json.loads(_codex_line(107))
    del entry["payload"]["info"]["total_token_usage"]
    assert CODEX_HARNESS.extract_usage_event(entry) is None


@pytest.mark.parametrize("value,expected", [(-5, 0), ("x", 0), (None, 0), (7, 7)])
def test_a_malformed_count_never_poisons_the_sum(value, expected):
    assert _usage_int(value) == expected


# ── the schema ────────────────────────────────────────────────



def test_a_line_longer_than_a_chunk_does_not_stop_the_file(db, tmp_path, monkeypatch):
    """Home has Codex rollouts with 8.6 MB and 11.5 MB lines; a file must not
    stop at one (review of b249d21f5)."""
    monkeypatch.setattr(token_ledger, "_READ_CHUNK", 1024)
    _, project = _run_dir(tmp_path)
    jsonl = project / "s.jsonl"
    jsonl.write_text("\n".join([
        _claude_line("msg_1"),
        json.dumps({"type": "user", "message": {"content": "x" * 5000}}),
        _claude_line("msg_2"), _claude_line("msg_3"),
    ]) + "\n")
    _register(db, "auto-1", project, jsonl=jsonl)

    token_ledger.sweep(conn=db)

    assert _totals(db)[0] == 3


def test_a_sweep_leaves_no_write_transaction_open(db, tmp_path):
    """A session whose account is seeded but which has no new bytes must
    not leave the seed's write uncommitted, locking the database."""
    _, project = _run_dir(tmp_path)
    jsonl = project / "s.jsonl"
    jsonl.write_text("")
    _register(db, "auto-1", project, jsonl=jsonl)

    token_ledger.sweep(conn=db)

    assert not db.in_transaction
    assert db.execute("SELECT COUNT(*) FROM session_accounts").fetchone()[0] == 1


def test_grok_calls_from_different_sessions_stay_apart(db, tmp_path):
    """Every Grok transcript is named updates.jsonl; each call is keyed by
    the event's own id and stamped with the event's own time."""
    fixture = (Path(__file__).parent / "fixtures" / "grok" / "updates.jsonl").read_text()
    turn = next(l for l in fixture.splitlines() if "turn_completed" in l)
    for name, event_id in (("grok-1", "ev-1"), ("grok-2", "ev-2")):
        sessions, project = _run_dir(tmp_path, name, harness="grok")
        line = json.loads(turn)
        line["params"]["_meta"]["eventId"] = event_id
        transcript = project / "sid" / "updates.jsonl"
        transcript.parent.mkdir()
        transcript.write_text(json.dumps(line) + "\n")
        _register(db, name, project, jsonl=transcript, harness="grok")

    token_ledger.sweep(conn=db)

    rows = db.execute("SELECT event_key, tmux_name, at FROM token_usage ORDER BY 1").fetchall()
    assert [tuple(r) for r in rows] == [("ev-1", "grok-1", 1790055722.041),
                                        ("ev-2", "grok-2", 1790055722.041)]


def test_the_retired_counter_columns_stay_in_an_existing_database(tmp_path):
    """During a hot reload the previous worker still writes them, so init
    must not drop them (review of 7c888f1e2)."""
    import sqlite3
    path = tmp_path / "dashboard.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE tmux_sessions ("
        "  tmux_name TEXT PRIMARY KEY, session_uuid TEXT, graph_source_id TEXT,"
        "  type TEXT NOT NULL, project TEXT NOT NULL, jsonl_path TEXT,"
        "  bead_id TEXT, created_at REAL NOT NULL, is_live INTEGER DEFAULT 1,"
        "  file_offset INTEGER DEFAULT 0, last_activity REAL,"
        "  entry_count INTEGER DEFAULT 0, context_tokens INTEGER DEFAULT 0,"
        "  usage_input_tokens INTEGER DEFAULT 0, usage_turns INTEGER DEFAULT 0,"
        "  usage_flushed TEXT)"
    )
    conn.commit()
    conn.close()

    dashboard_db.init_db(path)
    try:
        columns = {r[1] for r in dashboard_db.get_conn().execute(
            "PRAGMA table_info(tmux_sessions)")}
    finally:
        dashboard_db.reset_conn()

    assert {"usage_input_tokens", "usage_turns", "usage_flushed"} <= columns


# ── what a call was for, and who pays (auto-d531a) ─────────────


def _meta(sessions, **fields):
    path = sessions / ".session_meta.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **fields}))


def _work(db, name="auto-1"):
    return set(map(tuple, db.execute("SELECT use, paid_by FROM token_usage WHERE tmux_name=?", (name,))))


@pytest.mark.parametrize("fields, launched_by, expected", [
    ({"use": "summary.project-status", "type": "agentic", "member_key": "x.y"}, None, ("summary.project-status", "plan")),
    ({"type": "agentic", "member_key": "bead.review"}, None, ("bead.review", "plan")),
    ({"type": "librarian", "job_type": "review_report"}, None, ("librarian.review_report", "plan")),
    ({"type": "dispatch"}, None, ("bead.build", "plan")),
    ({"type": "terminal"}, None, ("session.work", "plan")),
    ({"type": "terminal"}, "session:auto-0", ("session.child", "plan")),
    ({"type": "agentic", "member_key": ["not", "text"]}, None, (None, "plan")),
    ({"type": "librarian", "job_type": 7}, None, (None, "plan")),
    ({"type": "something-new"}, None, (None, "plan")),
])
def test_a_session_call_carries_its_use_and_payer(db, tmp_path, fields, launched_by, expected):
    sessions, project = _run_dir(tmp_path)
    _meta(sessions, **fields)
    jsonl = project / "s.jsonl"
    jsonl.write_text(_claude_line("msg_1") + "\n")
    _register(db, "auto-1", project, jsonl=jsonl)
    db.execute("UPDATE tmux_sessions SET launched_by=?", (launched_by,))
    db.commit()
    token_ledger.sweep(conn=db)
    assert _work(db) == {expected}


def test_calls_recorded_before_uses_existed_are_named_once(db, tmp_path):
    sessions, project = _run_dir(tmp_path)
    _meta(sessions, type="agentic", member_key="bead.review")
    jsonl = project / "s.jsonl"
    jsonl.write_text(_claude_line("msg_1") + "\n")
    _register(db, "auto-1", project, jsonl=jsonl)
    token_ledger.sweep(conn=db)
    before = _totals(db)
    db.execute("UPDATE token_usage SET use=NULL")
    db.execute("UPDATE tmux_sessions SET last_activity=0")      # no longer swept for new bytes
    db.execute("DELETE FROM token_usage_files WHERE path='uses:v1'")
    db.commit()
    token_ledger.sweep(conn=db)
    assert _work(db) == {("bead.review", "plan")} and _totals(db) == before
    db.execute("UPDATE token_usage SET use=NULL")
    db.commit()
    token_ledger.sweep(conn=db)
    assert _work(db) == {(None, "plan")}                        # and not looked for again


CALL = {"call_id": "gen-1", "at": 1_800_000_000.0, "duration_ms": 900, "model": "anthropic/claude-haiku-5.5",
        "provider": "openrouter", "paid_by": "api", "account": "autonomy:openrouter.api-key", "input_tokens": 700,
        "cache_creation_tokens": 0, "cache_read_tokens": 40, "output_tokens": 60, "cost_usd": 0.0006}


def test_a_direct_call_is_recorded_once_by_the_providers_own_id(db):
    for run in ("run-1", "run-1-again"):
        assert token_ledger.record_call(CALL, use="summary.question-review", org="autonomy", run_id=run)
    row, = map(dict, db.execute("SELECT * FROM token_usage"))
    assert (row["use"], row["paid_by"], row["cost_usd"], row["org"], row["tmux_name"]) == (
        "summary.question-review", "api", 0.0006, "autonomy", "")
    assert row["event_key"] == "call:openrouter:gen-1" and row["duration_ms"] == 900


def test_an_unreported_cost_stays_unknown(db):
    token_ledger.record_call({**CALL, "cost_usd": None}, use="summary.page")
    assert db.execute("SELECT cost_usd FROM token_usage").fetchone()[0] is None
    token_ledger.record_call(CALL, use="summary.page")          # reported later: kept
    assert db.execute("SELECT cost_usd FROM token_usage").fetchone()[0] == 0.0006


def test_calls_without_an_id_of_their_own_are_told_apart_by_their_run(db):
    for index in (0, 1, 1):
        token_ledger.record_call({**CALL, "call_id": ""}, use="summary.page", run_id="r", index=index)
    assert db.execute("SELECT COUNT(*) FROM token_usage").fetchone()[0] == 2


def test_a_call_that_cannot_be_recorded_does_not_stop_the_work(db, monkeypatch):
    monkeypatch.setattr(dashboard_db, "record_usage_events", lambda events: 1 / 0)
    assert token_ledger.record_call(CALL, use="summary.page") is False


def test_an_existing_ledger_gains_the_columns_and_reads_as_plan(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    dashboard_db.init_db(path)
    dashboard_db.reset_conn()
    conn = sqlite3.connect(path)
    for name in ("add", "take", "change"):
        conn.execute(f"DROP TRIGGER token_usage_sums_{name}")
    conn.execute("DROP TABLE token_usage_sums")
    for column in ("use", "paid_by", "provider", "run_id", "duration_ms", "cost_usd"):
        conn.execute(f"ALTER TABLE token_usage DROP COLUMN {column}")
    conn.execute("INSERT INTO token_usage (event_key, tmux_name, at, output_tokens) VALUES ('k', 's', 1.0, 7)")
    conn.commit()
    conn.close()
    dashboard_db.init_db(path)
    try:
        row = dashboard_db.get_conn().execute("SELECT use, paid_by, cost_usd, output_tokens FROM token_usage").fetchone()
        assert tuple(row) == (None, "plan", None, 7)
    finally:
        dashboard_db.reset_conn()


def _grok(db, tmp_path):
    sessions, project = _run_dir(tmp_path, "grok-1", harness="grok")
    fixture = (Path(__file__).parent / "fixtures" / "grok" / "updates.jsonl").read_text()
    transcript = project / "sid" / "updates.jsonl"
    transcript.parent.mkdir()
    transcript.write_text(next(l for l in fixture.splitlines() if "turn_completed" in l) + "\n")
    _register(db, "grok-1", project, jsonl=transcript, harness="grok")
    return sessions


@pytest.mark.parametrize("with_meta", [True, False])
def test_a_grok_call_is_paid_by_the_call(db, tmp_path, with_meta):
    sessions = _grok(db, tmp_path)
    if not with_meta:
        (sessions / ".session_meta.json").unlink()
    token_ledger.sweep(conn=db)
    assert {paid for _use, paid in _work(db, "grok-1")} == {"api"}


def test_grok_calls_recorded_before_payers_were_named_keep_their_figures(db, tmp_path):
    _grok(db, tmp_path)
    token_ledger.sweep(conn=db)
    db.execute("UPDATE token_usage SET use=NULL, paid_by='plan'")        # as the older code recorded them
    db.execute("DELETE FROM token_usage_files WHERE path='uses:v1'")
    db.execute("UPDATE token_usage_files SET offset=0")                  # and the file is read again
    db.commit()
    token_ledger.sweep(conn=db)
    (use, paid), = _work(db, "grok-1")
    assert use and paid == "plan"


def test_a_message_repeated_in_another_sessions_transcript_stays_the_first_ones(db, tmp_path):
    for name, kind in (("auto-1", {"type": "dispatch"}), ("auto-2", {"type": "terminal"})):
        sessions, project = _run_dir(tmp_path, name)
        _meta(sessions, **kind)
        jsonl = project / "s.jsonl"
        jsonl.write_text(_claude_line("msg_1") + "\n")
        _register(db, name, project, jsonl=jsonl)
        token_ledger.sweep(conn=db)
    assert _work(db, "auto-1") == {("bead.build", "plan")} and _work(db, "auto-2") == set()


def test_a_busy_database_costs_one_call_not_the_ones_after_it(db):
    import sqlite3
    path = db.execute("PRAGMA database_list").fetchone()[2]
    db.execute("PRAGMA busy_timeout=50")
    other = sqlite3.connect(path)
    other.execute("BEGIN IMMEDIATE")
    assert token_ledger.record_call(CALL, use="summary.page") is False
    assert not db.in_transaction
    other.rollback()
    other.close()
    assert token_ledger.record_call(CALL, use="summary.page") is True


def test_one_session_that_cannot_be_named_stops_neither_the_rest_nor_the_sweep(db, tmp_path, monkeypatch):
    for name in ("auto-1", "auto-2"):
        sessions, project = _run_dir(tmp_path, name)
        jsonl = project / "s.jsonl"
        jsonl.write_text(_claude_line(f"msg_{name}") + "\n")
        _register(db, name, project, jsonl=jsonl)
    token_ledger.sweep(conn=db)
    db.execute("UPDATE token_usage SET use=NULL")
    db.execute("DELETE FROM token_usage_files WHERE path='uses:v1'")
    db.commit()
    real = token_ledger.use_of
    monkeypatch.setattr(token_ledger, "use_of",
                        lambda meta, row: 1 / 0 if row["tmux_name"] == "auto-1" else real(meta, row))
    token_ledger.sweep(conn=db)
    assert _work(db, "auto-1") == {(None, "plan")} and _work(db, "auto-2") != {(None, "plan")}
    assert db.execute("SELECT 1 FROM token_usage_files WHERE path='uses:v1'").fetchone()
