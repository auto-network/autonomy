"""A start whose image isn't there yet waits for it and goes on by itself:
once, also over a new start of the dashboard, never after it was ended, and
only as long as somebody makes the image (auto-glk3l)."""

from __future__ import annotations

import sqlite3
import threading
from types import SimpleNamespace

import pytest
from starlette.testclient import TestClient

from tools.dashboard import image_build_worker, launch_failures, server, waiting_starts
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import LifecycleJob, SessionLifecycleStateWriter

WORDS = "Please look at the lending desk."


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The dashboard's own start over a real session table. ``image`` is what a
    look answers; ``started`` are the starts that went on past it."""
    dashboard_db.init_db(tmp_path / "dashboard.db")
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    (orgs / "library.db").touch()  # its organization is here
    w = SimpleNamespace(image=False, started=[], jobs=[], looks=0)

    def look(image, org, *, begins=False):
        w.looks += 1
        if isinstance(w.image, Exception):
            raise w.image
        return w.image

    def went_on(proj, name, **kw):
        w.started.append((name, w.now.config))
        raise RuntimeError("far enough")
    proj = SimpleNamespace(
        id="books", name="Books", harness="claude", graph_project="library", image="library/books", repos=[],
    )
    monkeypatch.setattr(image_build_worker, "look", look)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda name, org=None: proj)
    monkeypatch.setattr(server.workspace_settings, "_workspaces_in_org", lambda org, **_: {"books": proj})
    monkeypatch.setattr(server, "prepare_session_mounts", went_on)
    monkeypatch.setattr(server, "_cleanup_after_lifecycle_failure", lambda **_: [])
    monkeypatch.setattr(server, "_capture_startup_failure_screen", lambda *a, **k: None)
    monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue", lambda job: w.jobs.append(job) or True)
    writer = SessionLifecycleStateWriter()

    def dashboard():
        """A process of it: what waits is only in its row."""
        w.waiting = waiting_starts.WaitingStarts(
            writer=writer, rows=dashboard_db.waiting_for_image, rebuild=server._waiting_start_again,
            look=lambda c: image_build_worker.look("library/books", "library"),
            enqueue=server._SESSION_LIFECYCLE_WORKER.try_enqueue)
        monkeypatch.setattr(server, "_WAITING_STARTS", w.waiting)

    def run():
        """The worker does what was handed to it."""
        while w.jobs:
            w.now = w.jobs.pop(0)
            server._run_session_start(w.now, writer)

    def create(**more):
        import asyncio
        answer = asyncio.run(server._create_session_from_body({"project": "books"}, **more))
        assert answer.status_code == 202, answer.body
        run()
        return next(iter(dashboard_db.waiting_for_image() or [{}])).get("tmux_name")
    w.dashboard, w.run, w.create, w.writer = dashboard, run, create, writer
    dashboard()
    return w


def _row(name):
    return dashboard_db.get_session(name)


def test_it_waits_goes_on_when_the_image_is_there_and_starts_once(world):
    name = world.create()
    assert (_row(name)["state"], _row(name)["startup_state"]) == ("LAUNCHING", "waiting_image")
    world.waiting.look()
    assert world.started == [] and world.jobs == []
    world.image = True
    world.waiting.look()
    world.waiting.look()
    assert len(world.jobs) == 1
    world.run()
    assert [n for n, _ in world.started] == [name]


def test_the_words_it_was_to_begin_with_wait_with_it_also_over_a_new_dashboard(world):
    name = world.create(primer_text=WORDS, workspace_org="library")
    world.dashboard()
    world.waiting.look()
    assert _row(name)["startup_state"] == "waiting_image"
    world.image = True
    world.waiting.look()
    world.run()
    [(started, config)] = world.started
    assert (started, config["primer_text"], config["workspace_org"], config["project_id"]) == (name, WORDS, "library", "books")
    # and "Start it again" after a failure has them too
    assert _row(name)["state"] == "FAILED"
    config, error = server._build_session_relaunch_config(_row(name), attempt=2, event_loop=None)
    assert error is None and config["primer_text"] == WORDS


@pytest.mark.parametrize("fails", [sqlite3.OperationalError("database is locked"), server.workspace_settings.TrustUnknown("library")])
def test_a_store_that_cant_be_read_at_one_look_doesnt_end_the_wait(world, monkeypatch, fails):
    """Neither for the dashboard that made the start nor for a new one."""
    name = world.create(primer_text=WORDS, workspace_org="library")
    readable = server.workspace_settings._workspaces_in_org

    def locked(*a, **k):
        raise fails
    real_look = lambda c: server._image_is_there(c)  # noqa: E731
    for anew in (False, True):
        if anew:
            world.dashboard()
        world.waiting._look = real_look
        monkeypatch.setattr(server.workspace_settings, "_workspaces_in_org", locked)
        monkeypatch.setattr(server.workspace_settings, "get_workspace", locked)
        world.image = True
        world.waiting.look()
        assert _row(name)["startup_state"] == "waiting_image" and world.jobs == []
    monkeypatch.setattr(server.workspace_settings, "_workspaces_in_org", readable)
    monkeypatch.setattr(server.workspace_settings, "get_workspace", lambda wid, org=None: readable(org)[wid])
    world.waiting.look()
    [job] = world.jobs
    assert (job.tmux_name, job.config["workspace_org"], job.config["primer_text"]) == (name, "library", WORDS)


def test_an_old_and_a_new_dashboard_beside_each_other_start_it_once(world):
    name = world.create()
    old = world.waiting
    world.dashboard()
    world.image = True
    both = [threading.Thread(target=each.look) for each in (old, world.waiting)]
    [t.start() for t in both], [t.join() for t in both]
    assert [job.tmux_name for job in world.jobs] == [name]


def test_one_that_was_ended_never_starts_later(world):
    name = world.create()
    world.writer.set_state(name, "stopping")
    world.writer.set_state(name, "dead")
    world.image = True
    world.waiting.look()
    assert world.jobs == [] and _row(name)["state"] == "ENDED"
    # nor when it is ended between the look and the going on
    late = world.create() or _row(name)["tmux_name"]
    world.image = False
    late = world.create()
    real = image_build_worker.look

    def ended_meanwhile(*a, **k):
        world.writer.set_state(late, "stopping")
        return True
    image_build_worker.look = ended_meanwhile
    try:
        world.jobs.clear()
        world.waiting.look()
    finally:
        image_build_worker.look = real
    assert world.jobs == [] and _row(late)["state"] == "STOPPING"


def test_an_image_that_cannot_be_made_ends_it_with_its_reason_and_a_way_on(world):
    name = world.create()
    world.image = launch_failures.LaunchFailure("workspace-image-no-download")
    world.waiting.look()
    told = launch_failures.shown(_row(name), "FAILED")
    assert told["reason"] == launch_failures.KINDS["workspace-image-no-download"][0] and told["start_again"]
    assert "log" not in told["reason"] and world.jobs == []


def test_a_member_whose_secrets_were_carried_along_is_told_after_a_new_start(world):
    name = world.create()
    dashboard_db.set_launch_provenance(name, launched_by="persona:x", home_machine="m", launch_op_id="o", owner_persona="x")
    world.waiting.look()
    assert _row(name)["startup_state"] == "waiting_image"  # this process still has them
    world.dashboard()
    world.waiting.look()
    assert _row(name)["state"] == "FAILED"
    assert launch_failures.shown(_row(name), "FAILED")["reason"].startswith("Preparation was interrupted")


def test_neither_the_recovery_at_a_new_start_nor_the_reaper_ends_one_that_waits(world):
    name = world.create()
    assert not server._recoverable(_row(name))
    from tools.dashboard.session_lifecycle_worker import STEP_TIMEOUTS_S
    assert waiting_starts.PHASE not in STEP_TIMEOUTS_S


def test_a_full_queue_lets_it_wait_on(world, monkeypatch):
    name = world.create()
    world.image = True
    monkeypatch.setattr(server._SESSION_LIFECYCLE_WORKER, "try_enqueue", lambda job: False)
    world.dashboard()
    world.waiting.look()
    assert _row(name)["startup_state"] == "waiting_image"


def test_a_retry_or_a_restart_goes_on_as_a_start(world):
    name = world.create()
    world.waiting.wait(LifecycleJob("restart", name, {"project_id": "books"}))
    world.image = True
    world.waiting.look()
    assert [job.action for job in world.jobs] == ["start"]


def test_its_card_and_page_say_that_it_is_being_prepared(world):
    name = world.create()
    body = TestClient(server.app).get(f"/api/session/{name}").json()
    assert body["state"] == "LAUNCHING" and body["start_failure"] is None


def test_a_start_that_begins_to_wait_while_somebody_looks_is_not_taken_for_ended(world):
    """The one with secrets carried along has nothing but this process."""
    name = world.create()
    dashboard_db.set_launch_provenance(name, launched_by="persona:x", home_machine="m", launch_op_id="o", owner_persona="x")
    job = world.waiting._jobs[name]
    world.writer.set_state(name, "preparing")
    world.waiting._jobs.clear()
    rows, meanwhile = world.waiting._rows, []

    def slowly():
        """The rows as they are, and the start begins to wait right after."""
        seen = rows()
        if not meanwhile:
            meanwhile.append(threading.Thread(target=world.waiting.wait, args=(job,)))
            meanwhile[0].start()
            meanwhile[0].join(0.3)
        return seen
    world.waiting._rows = slowly
    world.waiting.look()
    meanwhile[0].join()
    world.waiting.look()
    assert _row(name)["startup_state"] == "waiting_image"


@pytest.mark.parametrize("ended", ["dead", "stopping"])
def test_one_that_was_ended_is_not_brought_back_by_beginning_to_wait(world, monkeypatch, ended):
    """Ended between the first look and the waiting, or between the going on
    and a full queue: an ended session may enter LAUNCHING, as a resume does."""
    name = world.create()
    job = world.waiting._jobs[name]
    world.writer.set_state(name, "stopping")
    world.writer.set_state(name, ended)
    world.waiting.wait(job)
    assert _row(name)["state"] == {"dead": "ENDED", "stopping": "STOPPING"}[ended]
    late = world.create()

    def full(job):
        world.writer.set_state(late, "stopping")
        world.writer.set_state(late, "dead")
        return False
    world.waiting._enqueue = full
    world.image = True
    world.waiting.look()
    assert _row(late)["state"] == "ENDED"


def test_the_words_leave_the_row_for_the_start_only(world, tmp_path, monkeypatch):
    """What every session may ask for is the whole row of every other one."""
    import json

    from tools.graph.db import GraphDB

    # no stores: the shared place holds what other tests left there
    (tmp_path / "none").mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "none"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    GraphDB.close_all_pooled()

    name = world.create(primer_text=WORDS)
    client = TestClient(server.app)
    for asked in ("/api/dao/session_status", "/api/dao/session_status?since=1h", "/api/dao/active_sessions",
                  "/api/dao/recent_sessions", f"/api/session/{name}"):
        answer = client.get(asked)
        assert answer.status_code == 200, asked
        assert WORDS not in answer.text and "launch_choices" not in answer.text, asked
    assert name in client.get("/api/dao/session_status").text
    monitor = json.dumps(server.session_monitor.get_registry(), default=str) if hasattr(server.session_monitor, "get_registry") else ""
    assert WORDS not in monitor
