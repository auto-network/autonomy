"""What is running, was running and is lined up (auto-ykve3)."""
from __future__ import annotations

import asyncio
import json

import pytest

from agents import dispatch_db, use_gate
from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugins.tokens import running
from tools.dashboard.plugins.tokens.entrypoints import api
from tools.dashboard.plugins.tokens.tests.test_api import _call, _request

HOUR, DAY, WEEK = 3600, 86400, 7 * 86400
H = 1_793_750_400 + 15 * HOUR           # 2026-11-04T15:00:00Z
NOW = H + 1800


@pytest.fixture
def world(tmp_path, monkeypatch):
    dashboard_db.init_db(tmp_path / "dashboard.db")
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "dispatch.db")
    monkeypatch.setattr(dispatch_db, "_broadcast_launch_event", lambda **kw: None)
    monkeypatch.setattr(running, "_DELAYS", {})
    dispatch_db.init_db()
    yield
    dashboard_db.reset_conn()


def _run(name, start, end=None, *, status=None, container="agent-x", kind="bead", source=None):
    dispatch_db.insert_launch_run(run_id=name, bead_id="", started_at=start, branch="", branch_base="", image="",
                                  container_name=container, output_dir="", kind=kind, agentic_source_id=source,
                                  status=status or ("RUNNING" if end is None else "DONE"), org="autonomy")
    if end is not None:
        conn = dispatch_db._get_conn()
        conn.execute("UPDATE dispatch_runs SET completed_at = datetime(?, 'unixepoch') WHERE id = ?", (end, name))
        conn.commit()
        conn.close()


def _answer(*, now=NOW, sessions=(), approved=(), label="Home"):
    return {"label": label, "machine_pub": label, "local": label == "Home",
            "data": json.loads(json.dumps({**running.local(now, sessions=list(sessions)), "approved": list(approved)}))}


def _hour(out, t):
    return next(h for h in out["hours"] if h["t"] == t)


def _hours(**kw):
    return running.merge([_answer(**kw)], now=kw.get("now", NOW))


def test_two_runs_at_once_and_one_later_make_two(world):
    t = H - 3 * HOUR
    _run("a", t + 60, t + 1200)
    _run("b", t + 600, t + 1800)
    _run("c", t + 1800, t + 2400)            # begins as b ends
    out = _hours()
    assert _hour(out, t)["n"] == 2 and _hour(out, t - HOUR)["n"] == 0
    assert len(out["hours"]) == 25 and out["hours"][12]["t"] == H


def test_a_run_across_an_hour_counts_in_both(world):
    _run("a", H - 2 * HOUR - 600, H - 2 * HOUR + 600)
    out = _hours()
    assert [_hour(out, H - k * HOUR)["n"] for k in (4, 3, 2, 1)] == [0, 1, 1, 0]


def test_a_run_in_both_tables_counts_once(world):
    t = H - 2 * HOUR
    _run("bead-1", t, t + 1800)
    _call("k1", at=t + 300, session="bead-1")
    assert _hour(_hours(), t)["n"] == 1
    _call("k2", at=t + 300, session="auto-1")
    assert _hour(_hours(), t)["n"] == 2


def test_a_session_that_pauses_is_not_working_meanwhile(world):
    t = H - 2 * HOUR
    for key, session, at in (("a", "auto-1", 100), ("b", "auto-1", 500), ("c", "auto-1", 3000), ("d", "auto-2", 1800)):
        _call(key, at=t + at, session=session)
    assert _hour(_hours(), t)["n"] == 1
    _call("e", at=t + 400, session="auto-3")
    assert _hour(_hours(), t)["n"] == 2


def test_a_run_still_going_reaches_now(world):
    _run("a", H - HOUR + 600)
    out = _hours(sessions=[{"tmux_name": "a", "attention": "thinking"}, {"tmux_name": "s", "attention": "tool_running"},
                           {"tmux_name": "i", "attention": "idle"}, {"tmux_name": "n", "attention": None}])
    assert out["running"] == 2 and out["machines"][0]["running"] == 2
    assert _hour(out, H - HOUR)["n"] == 1 and _hour(out, H)["n"] == 2
    assert not _hour(out, H).get("estimated")


def test_what_is_no_agent_work_is_left_out(world):
    t = H - 2 * HOUR
    _run("ask-review-1", t, t + 5, container="", kind="librarian")
    _run("waiting", t, status="QUEUED", kind="agentic")
    out = _hours()
    assert _hour(out, t)["n"] == 0 and out["running"] == 0


def test_an_action_runs_from_when_it_was_let_through(world):
    t = H - 3 * HOUR
    conn = use_gate._connect()
    conn.execute("INSERT INTO use_starts (org, use, kind, started_at, run_id) VALUES ('autonomy', 'u', 'run', ?, 'a')",
                 (t + HOUR + 60,))
    conn.close()
    _run("a", t, t + HOUR + 600, kind="agentic")
    out = _hours()
    assert (_hour(out, t)["n"], _hour(out, t + HOUR)["n"]) == (0, 1)


def test_the_coming_hours_are_the_median_of_the_same_hour(world):
    t = H + 3 * HOUR
    for week, runs in ((1, 1), (2, 3), (3, 2), (4, 2)):
        for i in range(runs):
            _run(f"w{week}-{i}", t - week * WEEK + 60, t - week * WEEK + 600)
    _run("first", NOW - 40 * DAY, NOW - 40 * DAY + 60)
    out = _hours()
    assert _hour(out, t) == {"t": t, "n": 2, "estimated": True} and _hour(out, t + HOUR)["n"] == 0


@pytest.mark.parametrize("days, n", [(13, None), (14, 0)])
def test_an_hour_needs_two_weeks_of_history(world, days, n):
    _run("first", NOW - days * DAY, NOW - days * DAY + 60)
    assert {h["n"] for h in _hours()["hours"][13:]} == {n}


def test_with_no_history_at_all_there_is_no_guess(world):
    out = _hours()
    assert {h["n"] for h in out["hours"][:13]} == {0} and {h["n"] for h in out["hours"][13:]} == {None}


def test_the_fleet_adds_moments_not_each_machines_most(world):
    t = H - 2 * HOUR
    _run("a", t, t + 600)
    home = _answer()
    conn = dispatch_db._get_conn()
    conn.execute("DELETE FROM dispatch_runs")
    conn.commit()
    conn.close()
    _run("b", t + 1200, t + 1800)
    _run("c", NOW - 60)
    out = running.merge([home, _answer(label="SJC")], now=NOW)
    assert _hour(out, t)["n"] == 1 and [m["running"] for m in out["machines"]] == [0, 1] and out["complete"] is True
    away = {"label": "Old", "machine_pub": "o", "local": False, "data": None, "error": "timed out"}
    out = running.merge([home, away], now=NOW)
    assert out["complete"] is False and out["machines"][1]["error"] == "timed out"


def test_what_is_lined_up_says_what_and_when(world, monkeypatch):
    from tools.graph import ops as graph_ops
    monkeypatch.setattr(graph_ops, "get_source",
                        lambda i: {"title": "Code review", "metadata": json.dumps({"member_key": i})})
    for name, use in (("q1", "bead.review"), ("q2", "bead.review"), ("q3", "note.summary")):
        _run(name, NOW - 60, status="QUEUED", kind="agentic", source=use)
    use_gate.stop("note.summary", org="autonomy", by="operator")
    from agents import librarian_db
    monkeypatch.setattr(librarian_db, "DB_PATH", dispatch_db.DB_PATH)
    librarian_db.enqueue("review_report")
    running.report_delays("status", lambda: [{"use": "summary.project-status", "at": NOW + 700},
                                             {"use": "summary.project-status", "at": NOW + 100},
                                             {"use": "summary.project-status", "at": NOW - 1}])
    running.report_delays("broken", lambda: 1 / 0)
    out = running.merge([_answer(approved=["auto-1", "auto-2"]), {**_answer(approved=["auto-2"]), "label": "x", "data": {
        **_answer(approved=["auto-2"])["data"], "queued": [], "delayed": []}}], now=NOW)
    lined = {(r["state"], r["use"]): (r["n"], r["at"]) for r in out["lined"]}
    assert lined == {("queued", "bead.review"): (2, None),
                     ("stopped", "note.summary"): (1, None),
                     ("queued", "librarian.review_report"): (1, None),
                     ("delayed", "summary.project-status"): (2, NOW + 100),
                     ("approved", "bead.build"): (2, None)}
    assert out["lined"][0]["label"] == "Code review"


def test_the_most_started_today_comes_first(world):
    conn = use_gate._connect()
    for i, (use, at) in enumerate([("a", NOW), ("b", NOW), ("b", NOW - 60), ("a", H - DAY)]):
        conn.execute("INSERT INTO use_starts (org, use, kind, started_at, run_id) VALUES ('o', ?, 'run', ?, ?)", (use, at, str(i)))
    conn.close()
    assert [(r["use"], r["n"]) for r in _hours()["top"]] == [("b", 2), ("a", 1)]


def test_a_tracker_that_cannot_be_read_is_not_an_empty_one(world, monkeypatch, tmp_path):
    from tools.dashboard import server
    monkeypatch.setattr("tools.data_paths.DATA_ROOT", tmp_path)
    monkeypatch.setattr(running, "_APPROVED", (float("-inf"), None))
    asked = []

    async def bd(cmd, **kw):
        asked.append(cmd)
        return {"error": "down"}
    monkeypatch.setattr(server, "run_cli_json", bd)
    assert asyncio.run(running.approved()) is None and asyncio.run(running.approved()) is None and len(asked) == 1
    answer = _answer()
    answer["data"]["approved"] = None
    assert running.merge([answer], now=NOW)["complete"] is False


@pytest.mark.parametrize("handler", [api.get_running, api.get_running_local])
def test_only_the_operator_may_ask(world, monkeypatch, handler):
    from types import SimpleNamespace
    monkeypatch.setattr(api, "principal_from_request", lambda r: SimpleNamespace(global_authority=False))
    assert asyncio.run(handler(_request(b"at=1"))).status_code == 403


def test_every_machine_is_asked_about_the_same_moment(world, monkeypatch):
    from types import SimpleNamespace
    asked = []

    async def machines():
        return [{"machine_pub": "h", "local": True, "label": "Home"}, {"machine_pub": "s", "local": False, "label": "SJC"}]

    async def call_json(target, method, path, *, query, timeout):
        asked.append((path, float(query.split("=")[1])))
        return 200, {**running.local(asked[-1][1], sessions=[]), "running": 3, "approved": []}, {}

    async def approved():
        return []
    monkeypatch.setattr(api, "principal_from_request", lambda r: SimpleNamespace(global_authority=True))
    monkeypatch.setattr(api, "_machines", machines)
    monkeypatch.setattr(api.remote_api, "call_json", call_json)
    monkeypatch.setattr(running, "approved", approved)
    body = json.loads(asyncio.run(api.get_running(_request())).body)
    assert asked == [("/api/tokens/running/local", body["at"])]
    assert body["running"] == 3 and [m["running"] for m in body["machines"]] == [0, 3] and body["complete"] is True


def test_this_machines_own_fault_leaves_the_others(world, monkeypatch):
    from types import SimpleNamespace

    async def machines():
        return [{"machine_pub": "h", "local": True, "label": "Home"}, {"machine_pub": "s", "local": False, "label": "SJC"}]

    async def call_json(*a, **kw):
        return 200, {**local(NOW, sessions=[]), "running": 3, "approved": []}, {}

    async def approved():
        return []
    local = running.local
    monkeypatch.setattr(api, "principal_from_request", lambda r: SimpleNamespace(global_authority=True))
    monkeypatch.setattr(api, "_machines", machines)
    monkeypatch.setattr(api.remote_api, "call_json", call_json)
    monkeypatch.setattr(running, "approved", approved)
    monkeypatch.setattr(running, "local", lambda now: 1 / 0)
    body = json.loads(asyncio.run(api.get_running(_request())).body)
    assert (body["running"], body["complete"], body["machines"][0]["error"]) == (3, False, "ZeroDivisionError")


def test_a_machine_without_a_shared_tracker_reads_its_organizations(world, monkeypatch, tmp_path):
    from tools.dashboard import server
    own = tmp_path / ".beads" / "orgs" / "autonomy"
    own.mkdir(parents=True)
    (own / "metadata.json").write_text("{}")
    monkeypatch.setattr("tools.data_paths.DATA_ROOT", tmp_path)

    async def bd(cmd, *, beads_dir=None, **kw):
        return [{"id": "auto-1"}] if beads_dir else {"error": "Error: no beads database found\nHint: run 'bd where'"}
    monkeypatch.setattr(server, "run_cli_json", bd)
    monkeypatch.setattr(running, "_APPROVED", (float("-inf"), None))
    assert asyncio.run(running.approved()) == ["auto-1"]
    (own / "metadata.json").unlink()
    monkeypatch.setattr(running, "_APPROVED", (float("-inf"), None))
    assert asyncio.run(running.approved()) == []                # SJC: the tasks are on Home, which answers for them

    async def broken(cmd, **kw):
        return {"error": "connection refused"}
    monkeypatch.setattr(server, "run_cli_json", broken)
    monkeypatch.setattr(running, "_APPROVED", (float("-inf"), None))
    assert asyncio.run(running.approved()) is None              # one that is there and does not answer


def test_sessions_and_background_work_apart(world):
    t = H - 2 * HOUR
    _run("bead-1", t, t + 1800), _run("bead-2", t + 60, t + 900)
    _call("k1", at=t + 300, session="bead-1")                       # its own calls don't make it a session
    _call("k2", at=t + 2400, session="auto-1")
    _run("now", NOW - 60)
    here = _answer(sessions=[{"tmux_name": "auto-1", "attention": "thinking"}, {"tmux_name": "auto-2", "attention": "thinking"}, {"tmux_name": "now", "attention": "thinking"}])
    there = {**here, "label": "SJC", "data": {**here["data"], "background": 0, "running": 1, "spans": [[t + 2400, t + 2460]], "session_spans": [[t + 2400, t + 2460]], "background_spans": []}}
    out = running.merge([here, there], now=NOW)
    kinds = out["by_kind"]
    assert (kinds["sessions"], kinds["background"], out["running"]) == (3, 1, 4)
    hour = next(h for h in kinds["hours"] if h["t"] == t)
    assert hour == {"t": t, "sessions": 1, "background": 2, "guess": False} and _hour(out, t)["n"] == 2       # never three at one moment
    assert next(h for h in kinds["hours"] if h["t"] == H) == {"t": H, "sessions": 3, "background": 1, "guess": False}
    assert [h["guess"] for h in kinds["hours"]] == [False] * 13 + [True] * 12
