import json
import threading
import time

import pytest

from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import (
    LifecycleJob,
    LifecycleQueueFull,
    SessionLifecycleStateWriter,
    SessionLifecycleWorker,
)


@pytest.fixture(autouse=True)
def _close_dashboard_db_after_test():
    yield
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None


def _init_db(tmp_path):
    db_path = tmp_path / "dashboard.db"
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None
    dashboard_db.init_db(db_path)
    return db_path


def _insert_session(tmux_name="auto-life", state="LAUNCHING"):
    # Worker-step tests seed rows the way production does: launch
    # entrypoints birth rows LAUNCHING (register_pending) before any
    # worker step runs.
    dashboard_db.insert_session(
        tmux_name=tmux_name,
        session_type="container",
        project="autonomy",
        state=state,
    )


def _row(tmux_name="auto-life"):
    row = dashboard_db.get_session(tmux_name)
    assert row is not None
    return row


def test_state_writer_maps_lifecycle_to_existing_columns(tmp_path):
    _init_db(tmp_path)
    _insert_session()

    seen = []
    writer = SessionLifecycleStateWriter(on_transition=seen.append)

    writer.set_state("auto-life", "requested")
    assert _row()["startup_state"] == "requesting"
    assert _row()["state"] == "LAUNCHING"
    assert _row()["lifecycle_detail"] is None

    writer.set_state("auto-life", "running")
    assert _row()["startup_state"] is None
    assert _row()["state"] == "ACTIVE"
    assert _row()["lifecycle_detail"] is None

    writer.fail(
        "auto-life",
        phase="injecting",
        reason="composer timeout",
        retryable=False,
        attempt=3,
    )
    assert _row()["startup_state"] == "setup_failed"
    assert _row()["state"] == "FAILED"
    detail = json.loads(_row()["lifecycle_detail"])
    assert detail["failed_phase"] == "injecting"
    assert detail["reason"] == "composer timeout"
    assert detail["retryable"] is False
    assert detail["attempt"] == 3
    assert isinstance(detail["last_progress_at"], float)
    assert seen[-1].state == "FAILED"
    assert seen[-1].reason == "composer timeout"
    assert _row()["state"] == "FAILED"
    assert _row()["ended_at"] is not None

    # FAILED is its own terminal: it never becomes ENDED (kept operator-
    # visible until retried) — the authority refuses the move.
    writer.set_state("auto-life", "dead")
    assert _row()["state"] == "FAILED"


def test_worker_runs_jobs_serially_on_background_thread(tmp_path):
    _init_db(tmp_path)
    _insert_session("auto-one")
    _insert_session("auto-two")

    done = threading.Event()
    calls = []

    def handle_start(job, writer):
        calls.append((job.tmux_name, threading.current_thread().name))
        writer.set_state(job.tmux_name, "running")
        if len(calls) == 2:
            done.set()

    worker = SessionLifecycleWorker(
        handlers={"start": handle_start},
        lanes=1,
        name="test-lifecycle",
    )
    worker.start()
    try:
        worker.enqueue(LifecycleJob("start", "auto-one"))
        worker.enqueue(LifecycleJob("start", "auto-two"))
        assert done.wait(2)
    finally:
        worker.shutdown()

    assert [name for name, _thread_name in calls] == ["auto-one", "auto-two"]
    assert all(thread_name == "test-lifecycle" for _name, thread_name in calls)
    assert _row("auto-one")["state"] == "ACTIVE"
    assert _row("auto-two")["state"] == "ACTIVE"


def test_worker_marks_job_failed_when_handler_raises(tmp_path):
    _init_db(tmp_path)
    _insert_session()

    done = threading.Event()

    def on_transition(transition):
        if transition.state == "FAILED":
            done.set()

    def bad_handler(_job, _writer):
        raise RuntimeError("boom")

    worker = SessionLifecycleWorker(
        state_writer=SessionLifecycleStateWriter(on_transition=on_transition),
        handlers={"start": bad_handler},
    )
    worker.start()
    try:
        worker.enqueue(LifecycleJob("start", "auto-life"))
        assert done.wait(2)
    finally:
        worker.shutdown()

    assert _row()["startup_state"] == "setup_failed"
    assert _row()["state"] == "FAILED"
    detail = json.loads(_row()["lifecycle_detail"])
    assert detail["failed_phase"] == "start"
    assert "RuntimeError: boom" in detail["reason"]


def test_worker_backpressure_is_nonblocking():
    worker = SessionLifecycleWorker(max_queue_size=1, lanes=1)
    worker.enqueue(LifecycleJob("start", "auto-one"))

    started = time.monotonic()
    try:
        worker.enqueue(LifecycleJob("start", "auto-two"))
    except LifecycleQueueFull:
        pass
    else:
        raise AssertionError("expected queue full")

    assert (time.monotonic() - started) < 0.1
    assert worker.try_enqueue(LifecycleJob("start", "auto-three")) is False


def test_worker_runs_sessions_side_by_side_and_one_session_in_order(tmp_path):
    """Two sessions' starts overlap; one session's jobs stay in order."""
    _init_db(tmp_path)
    both_running = threading.Barrier(2, timeout=5)
    calls = []

    def handle_start(job, _writer):
        both_running.wait()   # times out on a single thread
        calls.append((job.action, job.tmux_name))

    def handle_stop(job, _writer):
        calls.append((job.action, job.tmux_name))

    worker = SessionLifecycleWorker(lanes=8, handlers={"start": handle_start, "stop": handle_stop})
    names = [f"auto-{i}" for i in range(40)]
    a = names[0]
    b = next(n for n in names if worker._lane(n) is not worker._lane(a))
    worker.start()
    try:
        worker.enqueue(LifecycleJob("start", a))
        worker.enqueue(LifecycleJob("stop", a))
        worker.enqueue(LifecycleJob("start", b))
        deadline = time.monotonic() + 5
        while len(calls) < 3 and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        worker.shutdown()

    assert sorted(calls) == sorted([("start", a), ("stop", a), ("start", b)])
    assert calls.index(("start", a)) < calls.index(("stop", a))


def test_derive_lifecycle_state_coarse_mapping():
    from tools.dashboard.session_lifecycle_worker import derive_lifecycle_state

    # The stored state column is the truth when present.
    assert derive_lifecycle_state({"state": "LAUNCHING", "is_live": 0}) == "LAUNCHING"
    # Legacy fallback (pre-backfill rows / mock fixtures):
    # FAILED wins over ENDED: fail writes set is_live=0 AND activity failed.
    assert derive_lifecycle_state(
        {"activity_state": "failed", "is_live": 0, "startup_state": "setup_failed"}
    ) == "FAILED"
    assert derive_lifecycle_state(
        {"activity_state": "idle", "is_live": 1, "startup_state": "setup_failed"}
    ) == "FAILED"
    assert derive_lifecycle_state(
        {"activity_state": "stopping", "is_live": 1, "startup_state": None}
    ) == "STOPPING"
    assert derive_lifecycle_state(
        {"activity_state": "cleaning", "is_live": 1, "startup_state": None}
    ) == "STOPPING"
    assert derive_lifecycle_state(
        {"activity_state": "dead", "is_live": 0, "startup_state": None}
    ) == "ENDED"
    assert derive_lifecycle_state(
        {"activity_state": "idle", "is_live": 0, "startup_state": None}
    ) == "ENDED"
    assert derive_lifecycle_state(
        {"activity_state": "running", "is_live": 1, "startup_state": "setup_running"}
    ) == "LAUNCHING"
    assert derive_lifecycle_state(
        {"activity_state": "idle", "is_live": 1, "startup_state": None}
    ) == "ACTIVE"


def _set_last_activity(value, tmux_name="auto-life"):
    dashboard_db._conn.execute(
        "UPDATE tmux_sessions SET last_activity=? WHERE tmux_name=?", (value, tmux_name))
    dashboard_db._conn.commit()


def test_stop_and_death_keep_the_sessions_real_last_activity(tmp_path):
    """auto-l2xwf: a dead row's last_activity must stay the time it was last
    active, not the time it was stopped (ended_at carries the death)."""
    _init_db(tmp_path)
    _insert_session()
    writer = SessionLifecycleStateWriter()
    writer.set_state("auto-life", "running")
    _set_last_activity(1000.0)  # the tailer's last seen activity, long ago

    writer.set_state("auto-life", "stopping")
    writer.set_state("auto-life", "cleaning")
    writer.set_state("auto-life", "dead")

    row = _row()
    assert row["state"] == "ENDED"
    assert row["last_activity"] == 1000.0
    assert row["ended_at"] > 1000.0


def test_an_ended_session_keeps_only_the_reason_meant_to_be_shown(tmp_path):
    """The general reason can be a guest's text: logged, never kept."""
    _init_db(tmp_path)
    _insert_session()
    writer = SessionLifecycleStateWriter()
    writer.transition("auto-life", "ENDED", cause="host", reason="guest text")
    assert _row()["lifecycle_detail"] is None
    writer.transition("auto-life", "ENDED", cause="t", end_reason="its memory limit")
    assert json.loads(_row()["lifecycle_detail"]) == {"reason": "its memory limit"}


@pytest.mark.parametrize("store", ["failed", "setup", "ended"])
def test_every_stored_reason_is_cleaned_and_cut_where_it_is_stored(tmp_path, store):
    from tools.dashboard.session_lifecycle_worker import STORED_TEXT_LIMIT

    _init_db(tmp_path)
    _insert_session(state="ACTIVE")
    writer = SessionLifecycleStateWriter()
    text = ("setup exited 1: \x1b[31mred\x1b[0m \x1b]0;title\x07\u202eflip\x00\n\tnext"
            + "x" * 9000 + "last line")
    if store == "failed":
        writer.fail("auto-life", phase="setup_running", reason=text)
    elif store == "setup":
        assert writer.record_setup_failure("auto-life", reason=text)
    else:
        writer.transition("auto-life", "ENDED", cause="t", end_reason=text)
    kept = json.loads(_row()["lifecycle_detail"])["reason"]
    assert kept.startswith("setup exited 1: red flip\n\tnext") and kept.endswith("last line")
    assert len(kept) == STORED_TEXT_LIMIT


def test_failure_keeps_last_activity_and_fills_it_only_when_missing(tmp_path):
    _init_db(tmp_path)
    _insert_session()
    writer = SessionLifecycleStateWriter()
    writer.set_state("auto-life", "running")
    _set_last_activity(1000.0)
    writer.fail("auto-life", phase="injecting", reason="x", retryable=True, attempt=1)
    assert _row()["last_activity"] == 1000.0

    _insert_session("auto-born-dead")
    _set_last_activity(None, "auto-born-dead")
    writer.fail("auto-born-dead", phase="launching", reason="y", retryable=True, attempt=1)
    assert _row("auto-born-dead")["last_activity"] is not None


def test_revive_is_activity(tmp_path):
    _init_db(tmp_path)
    _insert_session()
    writer = SessionLifecycleStateWriter()
    writer.set_state("auto-life", "running")
    _set_last_activity(1000.0)
    writer.set_state("auto-life", "running")
    assert _row()["last_activity"] > 1000.0


def test_setup_failure_marks_a_live_session_without_ending_it(tmp_path):
    _init_db(tmp_path)
    _insert_session()
    writer = SessionLifecycleStateWriter()
    writer.set_state("auto-life", "running")

    assert writer.record_setup_failure("auto-life", reason="setup exited 1") is True

    row = _row()
    assert row["state"] == "ACTIVE"
    assert row["startup_state"] == "setup_failed"
    assert row["ended_at"] is None
    assert json.loads(row["lifecycle_detail"])["reason"] == "setup exited 1"


def test_stop_during_setup_still_ends_ended(tmp_path):
    """Stop kills the container mid-setup; the setup watcher then reports
    'container died' and must not turn the stopping session into FAILED."""
    _init_db(tmp_path)
    _insert_session()
    writer = SessionLifecycleStateWriter()
    writer.set_state("auto-life", "running")
    writer.transition("auto-life", "STOPPING", phase="stopping", cause="test")

    assert writer.record_setup_failure("auto-life", reason="container died during setup") is False
    assert writer.transition("auto-life", "ENDED", cause="test") is True

    row = _row()
    assert row["state"] == "ENDED"
    assert row["startup_state"] != "setup_failed"
    assert writer.record_setup_failure("auto-life", reason="late") is False
    assert _row()["state"] == "ENDED"


def test_a_slow_start_holds_up_nobody_and_hears_that_it_is_to_be_ended(tmp_path):
    """Fetching the code may take long: no other session's start queues
    behind it while a lane is free, and its own stop can end it."""
    _init_db(tmp_path)
    let_go, done = threading.Event(), []

    def handle(job, _writer):
        if job.tmux_name == "auto-slow":
            let_go.wait(10)
        done.append((job.action, job.tmux_name))

    worker = SessionLifecycleWorker(lanes=2, handlers={"start": handle, "stop": handle, "restart": handle})
    worker.start()
    try:
        worker.enqueue(LifecycleJob("start", "auto-slow"))
        for n in range(6):
            worker.enqueue(LifecycleJob("start", f"auto-{n}"))
            deadline = time.monotonic() + 5
            while ("start", f"auto-{n}") not in done and time.monotonic() < deadline:
                time.sleep(0.01)
        assert len(done) == 6
        assert not worker.to_be_ended("auto-slow")
        worker.enqueue(LifecycleJob("stop", "auto-slow"))
        assert worker.to_be_ended("auto-slow")
        let_go.set()
        deadline = time.monotonic() + 5
        while len(done) < 8 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert done[6:] == [("start", "auto-slow"), ("stop", "auto-slow")]
        # a restart is not taken back by itself
        let_go.clear()
        worker.enqueue(LifecycleJob("restart", "auto-slow"))
        time.sleep(0.05)
        assert not worker.to_be_ended("auto-slow")
        let_go.set()
    finally:
        let_go.set()
        worker.shutdown()


def test_a_step_that_gets_on_begins_its_clock_anew_only_while_launching(tmp_path):
    from tools.dashboard.dao import dashboard_db

    _init_db(tmp_path)
    writer = SessionLifecycleStateWriter()
    conn = dashboard_db.get_conn()
    for name, state in (("auto-a", "LAUNCHING"), ("auto-b", "ENDED")):
        conn.execute("INSERT INTO tmux_sessions (tmux_name, type, project, created_at, last_activity, state)"
                     " VALUES (?, 'container', 'p', 1, 1, ?)", (name, state))
    conn.commit()
    writer.still_moving("auto-a")
    writer.still_moving("auto-b")
    at = dict(conn.execute("SELECT tmux_name, last_activity FROM tmux_sessions").fetchall())
    assert at["auto-a"] > 1 and at["auto-b"] == 1
