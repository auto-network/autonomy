"""The start limit (agents/use_gate.py)."""
from __future__ import annotations

import multiprocessing
from pathlib import Path

import pytest

import agents.dispatch_db as dispatch_db
from agents import use_gate

T0 = 1_800_000_000.0
USE = "note.test-work"
ORG = "alpha"


@pytest.fixture(autouse=True)
def _tasks_run_by_themselves(monkeypatch):
    """What they do when they don't rest (agents/tasks_rest.py)."""
    from agents import tasks_rest
    monkeypatch.setattr(tasks_rest, "resting", lambda: False)


@pytest.fixture(autouse=True)
def gate(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatch_db, "DB_PATH", Path(tmp_path / "dispatch.db"))
    rows: dict = {}
    monkeypatch.setattr(use_gate, "_setting", lambda set_id, org, use: rows.get((set_id, org, use)))
    rows["limit"] = lambda per_hour, per_day=1000, use=USE, org=ORG: rows.__setitem__(
        ("autonomy.use.limit", org, use), {"per_hour": per_hour, "per_day": per_day})
    rows["stop"] = lambda **kw: rows.__setitem__(("autonomy.use.stop", ORG, USE), kw)
    return rows


def _starts(n, at=T0, step=1.0, use=USE):
    return [use_gate.admit(use, org=ORG, now=at + i * step) for i in range(n)]


def test_the_start_at_the_limit_is_allowed_and_the_next_stops_the_use(gate):
    gate["limit"](3)
    results = _starts(5, step=60)
    assert [r.allowed for r in results] == [True, True, True, False, False]
    assert [r.newly_stopped for r in results] == [False, False, False, True, False]
    assert results[3].reason == "It started 3 times in 3 minutes. Its limit is 3 an hour."
    assert use_gate.is_stopped(USE, org=ORG)


def test_a_stop_holds_after_the_hour_has_passed(gate):
    gate["limit"](2)
    _starts(3)
    assert not use_gate.admit(USE, org=ORG, now=T0 + 10 * use_gate.HOUR_S).allowed


def test_a_steady_pace_under_the_limit_never_stops(gate):
    gate["limit"](3)
    assert all(r.allowed for r in _starts(200, step=1201))


def test_the_daily_limit_stops_a_slow_loop(gate):
    gate["limit"](10, 20)
    results = _starts(21, step=600)
    assert [r.allowed for r in results] == [True] * 20 + [False]
    assert results[-1].reason.endswith("Its limit is 20 a day.")


def test_another_use_is_unaffected(gate):
    gate["limit"](1)
    _starts(3)
    assert use_gate.admit("note.other", org=ORG, now=T0 + 5).allowed


def test_defaults_apply_without_a_setting():
    assert [r.allowed for r in _starts(31)].count(True) == 30
    calls = [use_gate.admit("x.call", org=ORG, kind="call", now=T0 + i).allowed for i in range(61)]
    assert calls == [True] * 60 + [False]


def test_a_resume_starts_the_count_again_and_the_limit_still_applies(gate):
    gate["limit"](2)
    _starts(3)
    use_gate.resume(USE, org=ORG, by="operator", now=T0 + 10)
    assert [r.allowed for r in _starts(3, at=T0 + 11)] == [True, True, False]


def test_refused_starts_are_not_recorded(gate):
    gate["limit"](2)
    _starts(500)
    conn = use_gate._connect()
    assert conn.execute("SELECT COUNT(*) FROM use_starts").fetchone()[0] == 2
    conn.close()


def _race(db, barrier, out):
    dispatch_db.DB_PATH = Path(db)
    use_gate._setting = lambda set_id, org, use: {"per_hour": 5, "per_day": 99} if set_id.endswith("limit") else None
    barrier.wait()
    out.put(sum(use_gate.admit(USE, org=ORG, now=T0).allowed for _ in range(5)))


def test_two_processes_cannot_share_the_last_start(tmp_path):
    use_gate._connect().close()
    ctx = multiprocessing.get_context("fork")
    barrier, out = ctx.Barrier(4), ctx.Queue()
    workers = [ctx.Process(target=_race, args=(str(dispatch_db.DB_PATH), barrier, out)) for _ in range(4)]
    for w in workers:
        w.start()
    allowed = sum(out.get(timeout=30) for _ in workers)
    for w in workers:
        w.join(30)
    assert allowed == 5


def test_uncountable_starts_are_refused(monkeypatch, tmp_path):
    (tmp_path / "broken.db").write_text("this is not a database, and it is long enough to be read as one" * 20)
    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "broken.db")
    assert not use_gate.admit(USE, org=ORG, now=T0).allowed
    assert use_gate.is_stopped(USE, org=ORG)


def test_unreadable_settings_leave_this_machines_limit_in_force(monkeypatch):
    from tools.graph import settings_ops
    monkeypatch.undo()          # the real _setting
    def broken(*a, **k):
        raise RuntimeError("locked")
    monkeypatch.setattr(settings_ops, "read_set_key", broken)
    assert use_gate._setting("autonomy.use.limit", ORG, USE) is None


def test_the_newest_of_two_machines_states_holds(gate):
    gate["stop"](stopped=True, at=T0, by="limit", reason="It ran too fast elsewhere.", counted_from=0.0)
    refused = use_gate.admit(USE, org=ORG, now=T0 + 1)
    assert not refused.allowed and refused.reason == "It ran too fast elsewhere."
    use_gate.resume(USE, org=ORG, by="operator", now=T0 + 2)
    assert use_gate.admit(USE, org=ORG, now=T0 + 3).allowed
    gate["stop"](stopped=True, at=T0 + 9, by="limit", reason="again", counted_from=0.0)
    assert not use_gate.admit(USE, org=ORG, now=T0 + 10).allowed
    # A resume wins although the other machine's clock is ahead of this one.
    use_gate.resume(USE, org=ORG, by="operator", now=T0 + 4)
    assert use_gate.admit(USE, org=ORG, now=T0 + 11).allowed


def test_a_growing_queue_of_slow_runs_stops_the_use(gate):
    gate["limit"](3)
    use_gate.too_many_waiting(USE, 3, org=ORG)
    assert not use_gate.is_stopped(USE, org=ORG)
    use_gate.too_many_waiting(USE, 4, org=ORG)
    assert use_gate.is_stopped(USE, org=ORG)
    assert use_gate.pending()[0]["reason"] == "4 are waiting to start. Its limit is 3 an hour."


def test_an_unattended_launch_must_name_its_use():
    for kind in ("agentic", "librarian", "dispatch"):
        with pytest.raises(use_gate.UseNotNamed):
            use_gate.require_use(kind, {"org": "autonomy"})
        use_gate.require_use(kind, {"use": USE})
    use_gate.require_use("terminal", None)


def test_only_a_limit_stop_waits_for_a_card(gate):
    use_gate.stop(USE, org=ORG, by="operator", now=T0)
    row, = use_gate.pending()
    use_gate.mark(row, "published")
    assert use_gate.pending() == []
    use_gate.resume(USE, org=ORG, by="operator", now=T0 + 1)
    use_gate.stop(USE, org=ORG, by="limit", now=T0 + 2)
    row, = use_gate.pending()
    use_gate.mark(row, "published")
    assert len(use_gate.pending()) == 1
    use_gate.mark(row, "carded")
    assert use_gate.pending() == []


# ── the dispatcher's own cycle ─────────────────────────────────────────────


@pytest.fixture
def cycle(gate, monkeypatch):
    """dispatch_cycle with containers, beads and Settings faked; the queue,
    the gate and the cycle itself are real."""
    from types import SimpleNamespace

    from agents import dispatcher, librarian_db
    dispatch_db.init_db()
    seen = SimpleNamespace(beads=[], jobs=[], ready=[], librarians=[], db=librarian_db)

    def start_agent(bead_id, **kw):
        seen.beads.append(bead_id)
        return dispatcher.RunningAgent(bead_id=bead_id, container_name=bead_id, container_id="c", output_dir="",
                                       worktree_path="", branch="", branch_base="", image="", started_at=T0)

    def start_librarian(job):
        seen.jobs.append(job["job_type"])
        librarian_db.complete_job(job["id"])            # done at once: nothing but the limit holds a loop
        return dispatcher.RunningLibrarian(job_id=job["id"], job_type=job["job_type"], container_name="x",
                                           container_id="c", output_dir="", started_at=T0)
    for name, fake in {
        "poll_and_collect": lambda *a, **k: None, "poll_and_collect_agentic": lambda: None,
        "poll_and_collect_librarians": lambda *a, **k: None, "db_is_paused": lambda: False,
        "get_ready_beads": lambda *_: seen.ready, "get_claimed_beads": lambda: set(),
        "get_paused_labels": lambda: set(), "is_label_paused": lambda *_: False,
        "launch_backoff_active": lambda *_: False, "project_for_bead": lambda b: None,
        "dispatch_org_for_bead": lambda b: "autonomy", "_workspace_for_graph_project": lambda o: None,
        "get_consecutive_failures": lambda b: (0, 0), "_effective_bead_max_concurrent": lambda n: 10,
        "start_agent": start_agent, "start_librarian": start_librarian, "_record_launch": lambda a: None,
        "_record_librarian_launch": lambda lib: None, "_is_dashboard_dispatch_paused": lambda: False,
    }.items():
        if hasattr(dispatcher, name):
            monkeypatch.setattr(dispatcher, name, fake)
    seen.run = lambda: dispatcher.dispatch_cycle(dispatcher.DispatcherConfig(), [], [])
    return seen


def test_a_librarian_that_keeps_queueing_itself_is_stopped(gate, cycle):
    gate["limit"](3, use="librarian.review_report", org="alpha")
    for _ in range(12):                                  # every run queues the next one
        cycle.db.enqueue("review_report", payload='{"org": "alpha"}')
        cycle.run()
    assert cycle.jobs == ["review_report"] * 3
    waiting = cycle.db.list_jobs(status="pending")
    assert len(waiting) == 9 and all(j["attempts"] == 0 for j in waiting)
    cycle.db.enqueue("mission_curate", payload="{}")     # another kind still runs
    cycle.run()
    assert cycle.jobs[-1] == "mission_curate"
    cycle.db.enqueue("review_report", payload='{"org": "beta"}')  # and another organization's
    cycle.run()
    assert cycle.jobs[-1] == "review_report" and len(cycle.jobs) == 5
    use_gate.resume("librarian.review_report", org="alpha", by="operator")
    cycle.run()
    assert cycle.jobs[-1] == "review_report"


def test_building_tasks_stops_and_the_beads_wait(gate, cycle):
    gate["limit"](2, use="bead.build", org="autonomy")
    cycle.ready = [{"id": f"auto-{n}", "title": n, "priority": 1} for n in "abcd"]
    cycle.run()
    assert cycle.beads == ["auto-a", "auto-b"]
    cycle.run()
    assert len(cycle.beads) == 2


def test_a_stopped_organizations_beads_do_not_hold_up_anothers(gate, cycle, monkeypatch):
    from agents import dispatcher
    monkeypatch.setattr(dispatcher, "dispatch_org_for_bead", lambda b: b["title"])
    use_gate.stop("bead.build", org="alpha", by="operator")
    cycle.ready = [{"id": "auto-a", "title": "alpha", "priority": 1}, {"id": "auto-b", "title": "beta", "priority": 2}]
    cycle.run()
    assert cycle.beads == ["auto-b"]


# ── organizations ──────────────────────────────────────────────────────────


def test_two_organizations_with_the_same_action_count_apart(gate):
    gate["limit"](2)
    gate["limit"](2, org="beta")
    _starts(3)
    assert use_gate.is_stopped(USE, org=ORG)
    assert not use_gate.is_stopped(USE, org="beta")
    assert [use_gate.admit(USE, org="beta", now=T0 + i).allowed for i in range(3)] == [True, True, False]
    assert use_gate.organizations(USE) == ["alpha", "beta"]


def test_a_start_without_an_organization_is_refused():
    with pytest.raises(use_gate.UseNotNamed):
        use_gate.admit(USE, org="")


def test_a_cards_ref_keeps_naming_its_use(gate):
    first = use_gate.card_ref(use_gate.stop(USE, org=ORG, by="limit", now=T0))
    assert USE not in first and ORG not in first
    use_gate.resume(USE, org=ORG, by="operator", now=T0 + 1)
    assert use_gate.by_ref(first)["use"] == USE
    # Another machine named the same use before it heard of this one.
    gate["stop"](stopped=True, at=T0 + 5, by="limit", reason="x", counted_from=0.0, refs="other-ref")
    use_gate.resume(USE, org=ORG, by="operator", now=T0 + 6)
    assert use_gate.by_ref(first)["org"] == use_gate.by_ref("other-ref")["org"] == ORG


def test_work_that_waits_is_refused_at_the_limit_and_goes_on_when_there_is_room(gate):
    gate["limit"](2)
    got = [use_gate.admit(USE, org=ORG, wait=True, now=T0 + i) for i in range(4)]
    assert [(g.allowed, g.waits) for g in got] == [(True, False), (True, False), (False, True), (False, True)]
    assert not use_gate.is_stopped(USE, org=ORG)
    assert use_gate.admit(USE, org=ORG, wait=True, now=T0 + 3601).allowed
    use_gate.stop(USE, org=ORG, by="operator", now=T0 + 3700)
    refused = use_gate.admit(USE, org=ORG, wait=True, now=T0 + 9999)
    assert not refused.allowed and not refused.waits


@pytest.mark.parametrize("lengths,stops", [((5, 9, 12, 20), True), ((5, 9, 12), False), ((90, 70, 40, 10), False), ((5, 9, 9, 12, 14), False), ((5, 9, 0, 12, 14), False)])
def test_a_line_that_grows_for_three_hours_stops_the_use_and_a_long_one_that_shrinks_does_not(gate, lengths, stops):
    gate["limit"](60, 200)
    for hour, n in enumerate(lengths):
        for minute in (0, 20, 40):                      # looked at often, counted once an hour
            use_gate.line(USE, n, org=ORG, now=T0 + hour * 3600 + minute * 60)
    assert use_gate.is_stopped(USE, org=ORG) is stops
    if stops:
        row = use_gate.pending()[0]
        assert row["by"] == "limit" and row["reason"] == "20 wait, more each hour for 3 hours. It may start 60 an hour, 200 a day."
