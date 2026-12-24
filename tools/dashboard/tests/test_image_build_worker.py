"""image_build_worker — wake-on-provision-write, quiet otherwise."""

from __future__ import annotations

import asyncio
import time

import pytest

from tools.dashboard import image_build_worker
from tools.dashboard.event_bus import event_bus


@pytest.mark.asyncio
@pytest.mark.image_build_worker
async def test_provision_write_triggers_sweep(monkeypatch):
    sweeps = []

    def refresh(*, repo_root, again, background, **_):
        sweeps.append(repo_root)
        return []

    monkeypatch.setattr(image_build_worker.image_builder, "refresh", refresh)
    await image_build_worker.start_worker()
    try:
        for _ in range(50):        # startup reconcile sweep
            if sweeps:
                break
            await asyncio.sleep(0.02)
        assert len(sweeps) == 1

        event_bus.broadcast_sync("setting.changed", {
            "set_id": image_build_worker.image_builder.PROVISION_SET_ID,
            "key": "ai-recon", "org": "autonomy",
            "schema_revision": 1, "publication_state": "raw",
            "deprecated": False, "operation": "upsert",
        }, dedup=False)
        for _ in range(50):
            if len(sweeps) >= 2:
                break
            await asyncio.sleep(0.02)
        assert len(sweeps) == 2

        # an unrelated setting write does NOT wake the builder
        event_bus.broadcast_sync("setting.changed", {
            "set_id": "dashboard.feature_flags", "key": "x", "org": "autonomy",
            "schema_revision": 1, "publication_state": "raw",
            "deprecated": False, "operation": "upsert",
        }, dedup=False)
        await asyncio.sleep(0.2)
        assert len(sweeps) == 2
    finally:
        await image_build_worker.stop_worker()


# ── tries again (auto-4g2yv) ──────────────────────────────────────────────


async def _until(true, seconds=2.0):
    for _ in range(int(seconds / 0.02)):
        if true():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("did not happen")


@pytest.mark.asyncio
@pytest.mark.image_build_worker
async def test_it_tries_when_due_and_when_asked_and_never_beside_a_running_one(monkeypatch):
    import threading
    import time

    asked, by_somebody, running, most, hold = [], [], [], [], threading.Event()

    def refresh(*, repo_root, again, background, **by):
        by_somebody.append(by["asked"])
        running.append(1)
        most.append(len(running))
        asked.append(again)
        hold.wait(5)
        running.pop()
        return [image_build_worker.image_builder.BuildResult("", "base", "x", "failed", tried=builds[0])]

    builds = [True]
    looks = iter([0.05] + [900] * 20)
    monkeypatch.setattr(image_build_worker.image_builder, "refresh", refresh)
    monkeypatch.setattr(image_build_worker, "_seconds_to_next_look", lambda *_: next(looks))
    assert image_build_worker.try_now() is False  # nothing builds here yet
    await image_build_worker.start_worker()
    try:
        await _until(lambda: asked == [True])  # a start begins a new series
        assert all(image_build_worker.try_now() for _ in range(3))  # one runs: no second
        hold.set()
        await _until(lambda: asked == [True, False])  # due by itself
        await asyncio.sleep(0.1)
        assert asked == [True, False]
        hold.clear()
        assert all(await asyncio.to_thread(
            lambda: [image_build_worker.try_now() for _ in range(3)]))  # from a launch's thread
        await _until(lambda: asked == [True, False, True])
        hold.set()
        await asyncio.sleep(0.2)
        assert asked == [True, False, True] and max(most) == 1
        # A start is nobody's asking: it does not try a renewal before its day.
        assert by_somebody == [False, False, True]
        # A sweep that only looks is no try: what is asked for meanwhile
        # still comes. One that builds, because it was due, was the try.
        for builds[0], expected in ((False, [False, True]), (True, [False])):
            hold.clear()
            event_bus.broadcast_sync("setting.changed", {
                "set_id": image_build_worker.image_builder.PROVISION_SET_ID, "n": len(asked)}, dedup=False)
            before = len(asked)
            await _until(lambda: len(asked) == before + 1)
            assert image_build_worker.try_now() and image_build_worker.try_now()
            hold.set()
            await asyncio.sleep(0.2)
            assert asked[before:] == expected
    finally:
        hold.set()
        await image_build_worker.stop_worker()
    assert image_build_worker.try_now() is False


@pytest.mark.asyncio
@pytest.mark.image_build_worker
async def test_a_busy_dashboard_does_not_put_the_next_try_off(monkeypatch):
    """Every event on the bus began the wait anew: on a real machine the
    second try never came."""
    asked = []
    monkeypatch.setattr(image_build_worker.image_builder, "refresh",
                        lambda *, repo_root, again, background, **_: asked.append(again) or [])
    monkeypatch.setattr(image_build_worker, "_seconds_to_next_look", lambda *_: 0.2)
    await image_build_worker.start_worker()
    try:
        for n in range(80):
            event_bus.broadcast_sync("something.else", {"n": n}, dedup=False)
            await asyncio.sleep(0.01)
        assert len(asked) >= 3
    finally:
        await image_build_worker.stop_worker()


def test_the_next_look_is_when_the_next_try_is_due(monkeypatch):
    from datetime import datetime, timedelta, timezone

    row = {}
    monkeypatch.setattr(image_build_worker.image_builder, "_base_row", lambda: row)
    assert image_build_worker._seconds_to_next_look() == 900
    row["next_try_at"] = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    assert 55 < image_build_worker._seconds_to_next_look() <= 61
    row["next_try_at"] = "2020-01-01T00:00:00+00:00"
    assert image_build_worker._seconds_to_next_look() == 60  # never every second


@pytest.mark.image_build_worker
@pytest.mark.parametrize("state,reason,kind", [
    ("building", None, "images-preparing"),
    ("failed", image_build_worker.image_builder.NOT_DOWNLOADED, "images-no-download"),
    ("failed", image_build_worker.image_builder.NOT_BUILT, "images-not-built"),
    ("failed", image_build_worker.NOBODY, "images-nobody"),
])
def test_somebody_who_starts_a_session_is_told_and_a_try_begins(monkeypatch, state, reason, kind):
    asked = []
    monkeypatch.setattr(image_build_worker.image_builder, "absent_base", lambda image, dockerfile: True)
    monkeypatch.setattr(image_build_worker, "state", lambda: {"state": state, "reason": reason})
    monkeypatch.setattr(image_build_worker, "try_now", lambda: asked.append(1))
    with pytest.raises(image_build_worker.launch_failures.LaunchFailure) as told:
        image_build_worker.require_session_images("autonomy-session-platform")
    assert told.value.kind == kind and asked


@pytest.mark.image_build_worker
def test_a_state_that_cannot_be_read_refuses_no_session(monkeypatch):
    def unreadable(root):
        raise RuntimeError("docker is busy")
    monkeypatch.setattr(image_build_worker.image_builder, "absent_base", lambda *_: True)
    monkeypatch.setattr(image_build_worker.image_builder, "base_state", unreadable)
    image_build_worker.require_session_images("autonomy-session-platform")


@pytest.mark.image_build_worker
def test_with_the_images_there_a_session_does_not_even_ask(monkeypatch):
    monkeypatch.setattr(image_build_worker.image_builder, "absent_base", lambda *_: False)
    monkeypatch.setattr(image_build_worker.image_builder, "base_state", lambda *_: pytest.fail("asked"))
    image_build_worker.require_session_images("autonomy-session-platform")


@pytest.fixture
def images(monkeypatch, tmp_path):
    """Of organization "library": desk builds its image, large starts desk's,
    photo one that nobody here builds. ``there``: the images that are here;
    ``build``: what building does."""
    import threading
    from types import SimpleNamespace

    builder = image_build_worker.image_builder
    w = SimpleNamespace(there=set(builder.BASE_IMAGES), docker=True, built=[], go=threading.Event(), fails=None)
    monkeypatch.setattr(builder, "resolve_provision", lambda key, org: {
        "dockerfile": "FROM autonomy-session-platform"} if (org, key) == ("library", "desk") else {})
    monkeypatch.setattr(builder, "images_here", lambda names, **_: builder.UNKNOWN if not w.docker else (
        builder.THERE if set(names) <= w.there else builder.ABSENT))
    monkeypatch.setattr(builder, "image_staleness",
                        lambda org, key, **_: None if f"{org}/{key}" in w.there else "image absent on this machine")

    def build(org, key):
        w.built.append((org, key))
        assert w.go.wait(5)
        if w.fails:
            raise w.fails
        w.there.add(f"{org}/{key}")
    monkeypatch.setattr(image_build_worker, "renew_for_start", build)
    monkeypatch.setattr(image_build_worker, "_for_starts", {})
    monkeypatch.setattr(builder, "_refresh_lock_path", lambda: tmp_path / "image-build" / "refresh.lock")
    monkeypatch.setattr(image_build_worker, "try_now", lambda: False)

    def until(image="library/desk"):
        for _ in range(500):
            if image_build_worker.look(image, "library"):
                return True
            time.sleep(0.01)
    w.until = until
    return w


@pytest.mark.image_build_worker
def test_an_image_is_made_once_for_all_who_wait_for_it(images):
    """One's own or another workspace's (seen 2026-12-24: such a start ended
    in "Its container didn't start")."""
    looks = [image_build_worker.look("library/desk", "library") for _ in range(3)]
    images.go.set()
    assert looks == [False] * 3 and images.until() and images.built == [("library", "desk")]


@pytest.mark.image_build_worker
@pytest.mark.parametrize("fails, kind", [
    (RuntimeError("workspace image library/desk could not be built: fatal: unable to access 'https://x/': Could not resolve host"),
     "workspace-image-no-download"),
    (RuntimeError(f"workspace image library/desk could not be built: {image_build_worker.image_builder.NO_SPACE} 2 GB"),
     "workspace-image-no-space"),
    (RuntimeError("workspace image library/desk could not be built: exit code 1"), "workspace-image-not-built"),
    (RuntimeError(f"workspace image library/desk could not be built: timeout\n"
                  f"{image_build_worker.image_builder.image_build_run.STOOD_STILL} 15 minutes."),
     "workspace-image-stands-still"),
    (__import__("subprocess").TimeoutExpired("docker image inspect", 60), "workspace-image-not-built"),
])
def test_a_build_that_fails_says_why_and_the_next_start_begins_a_new_one(images, fails, kind):
    images.fails = fails
    images.go.set()
    with pytest.raises(image_build_worker.launch_failures.LaunchFailure) as told:
        images.until()
    assert told.value.kind == kind and "log" not in str(told.value)
    images.fails = None
    assert images.until() and len(images.built) == 2


@pytest.mark.image_build_worker
@pytest.mark.parametrize("image", ["library/photo", "elsewhere/desk", "nowhere:latest"])
def test_an_image_that_nobody_here_builds_is_said_in_plain_words(images, image):
    with pytest.raises(image_build_worker.launch_failures.LaunchFailure) as told:
        image_build_worker.look(image, "library")
    assert told.value.kind == "image-not-here" and "log" not in str(told.value)
    images.there.add(image)
    assert image_build_worker.look(image, "library")
    # a Docker that doesn't answer refuses nobody
    images.there.clear()
    images.docker = False
    assert image_build_worker.look(image, "library")


@pytest.mark.image_build_worker
@pytest.mark.parametrize("image", ["library/desk", "autonomy-session-platform"])
def test_a_start_waits_for_the_base_images_as_long_as_somebody_makes_them(images, monkeypatch, image):
    images.there.clear()
    now, asked = {"state": "building", "reason": None}, []
    monkeypatch.setattr(image_build_worker, "state", lambda: now)
    monkeypatch.setattr(image_build_worker, "try_now", lambda: asked.append(1) or True)
    assert not image_build_worker.look(image, "library") and asked and images.built == []
    now.update(state="failed", reason=image_build_worker.image_builder.NOT_DOWNLOADED)
    # somebody who starts a session begins a new try; one that waited is told
    assert not image_build_worker.look(image, "library", begins=True)
    with pytest.raises(image_build_worker.launch_failures.LaunchFailure) as told:
        image_build_worker.look(image, "library")
    assert told.value.kind == "images-no-download"
    now.update(reason=image_build_worker.NOBODY)
    monkeypatch.setattr(image_build_worker, "try_now", lambda: False)
    with pytest.raises(image_build_worker.launch_failures.LaunchFailure):
        image_build_worker.look(image, "library", begins=True)


@pytest.mark.image_build_worker
def test_two_dashboards_build_it_one_after_the_other(images, monkeypatch, tmp_path):
    import fcntl
    held = tmp_path / "image-build" / "start-library-desk.lock"
    held.parent.mkdir()
    images.go.set()
    with open(held, "a") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        image_build_worker.look("library/desk", "library")
        time.sleep(0.1)
        assert images.built == []
    assert images.until() and images.built == [("library", "desk")]


# ── the page's routes ─────────────────────────────────────────────────────


@pytest.fixture
def client(monkeypatch):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tools.dashboard import session_images_routes

    monkeypatch.setattr(session_images_routes.api_auth, "require_global_api_authority", lambda r: None)
    return TestClient(Starlette(routes=session_images_routes.ROUTES))


@pytest.mark.parametrize("state,builds,status,answer", [
    ("ready", True, 200, "ready"), ("building", True, 202, "building"),
    ("building", False, 503, "building"),
    ("failed", True, 202, "building"), ("failed", False, 503, "failed")])
def test_try_now(monkeypatch, client, state, builds, status, answer):
    asked = []
    monkeypatch.setattr(image_build_worker, "state", lambda: {
        "state": state, "started_at": None, "step": None, "reason": "r", "error_end": "e",
        "next_try_at": None, "tries": 4})
    monkeypatch.setattr(image_build_worker, "try_now", lambda: asked.append(1) or builds)
    assert client.get("/api/session-images").json()["state"] == state
    assert not asked
    reply = client.post("/api/session-images/try")
    assert (reply.status_code, reply.json()["state"]) == (status, answer)
    assert bool(asked) is (state != "ready")


@pytest.mark.parametrize("image, waits", [
    (",".join(image_build_worker.image_builder.BASE_IMAGES), "It waits until the tests running on this computer are done."),
    ("acme/tools", None)])
def test_a_renewal_says_what_it_waits_for(monkeypatch, image, waits):
    monkeypatch.setattr(image_build_worker.image_builder, "base_state", lambda root: {
        "state": "ready", "started_at": None, "renewal": {"trying": False}})
    monkeypatch.setattr(image_build_worker, "_waiting", {image: "a full test pass is running on this machine"})
    assert image_build_worker.state()["renewal"]["waits"] == waits


@pytest.mark.parametrize("builds, status", [(True, 202), (False, 503)])
def test_try_now_begins_a_renewal_while_sessions_start(monkeypatch, client, builds, status):
    asked = []
    renewal = {"failed_since": "2026-12-23T18:54:32+00:00", "reason": "Building them failed.",
               "next_try_at": "2026-12-24T18:54:32+00:00", "trying": False}
    monkeypatch.setattr(image_build_worker, "state", lambda: {"state": "ready", "started_at": None, "renewal": renewal})
    monkeypatch.setattr(image_build_worker, "try_now", lambda: asked.append(1) or builds)
    reply = client.post("/api/session-images/try")
    assert reply.status_code == status and asked == [1]
    assert reply.json()["state"] == "ready" and reply.json()["renewal"]["trying"] is builds


def test_only_the_operator_is_answered(monkeypatch):
    from starlette.testclient import TestClient

    from tools.dashboard import server, unlock_routes
    monkeypatch.setattr(unlock_routes, "human_auth_enrolled", lambda: True)
    client = TestClient(server.app)
    header = {"authorization": "Bearer made-up"}
    assert client.get("/api/session-images", headers=header).status_code in (401, 403)
    assert client.post("/api/session-images/try", headers=header).status_code in (401, 403)


@pytest.mark.image_build_worker
@pytest.mark.parametrize("kind", ["host", "container"])
def test_a_launch_without_images_fails_with_the_sentence_alone(monkeypatch, kind):
    from types import SimpleNamespace

    from tools.dashboard import server

    def preparing(image):
        assert image == ("autonomy-host-terminal" if kind == "host" else "autonomy-session-platform")
        raise image_build_worker.launch_failures.LaunchFailure("images-preparing")
    failed = {}
    monkeypatch.setattr(image_build_worker, "require_session_images", preparing)
    monkeypatch.setattr(server, "_fail_lifecycle_start_with_cleanup", lambda **said: failed.update(said))
    server._run_simple_session_start(
        SimpleNamespace(tmux_name="auto-1", config={"kind": kind, "by_operator": True}),
        SimpleNamespace(set_state=lambda *a, **k: None))
    assert failed["kind"] == "images-preparing"


@pytest.mark.image_build_worker
def test_images_nobody_prepares_are_not_said_to_be_building(monkeypatch):
    now = {"state": "building", "started_at": None, "reason": None}
    monkeypatch.setattr(image_build_worker.image_builder, "base_state", lambda root: now)
    monkeypatch.setattr(image_build_worker, "_process_started", time.monotonic())
    assert image_build_worker.state()["state"] == "building"  # just started
    monkeypatch.setattr(image_build_worker, "_process_started", -1000.0)
    told = image_build_worker.state()
    assert (told["state"], told["reason"]) == ("failed", "Nothing is preparing your sessions.")
    monkeypatch.setattr(image_build_worker, "_asked", True)
    assert image_build_worker.state()["state"] == "building"
    monkeypatch.setattr(image_build_worker, "_asked", False)
    now["started_at"] = "2026-12-23T08:00:00+00:00"  # whoever builds them
    assert image_build_worker.state()["state"] == "building"


def test_a_renewal_that_waits_is_logged_once_and_shown(monkeypatch, caplog):
    monkeypatch.setattr(image_build_worker, "_waiting", {})
    monkeypatch.setattr(image_build_worker.image_builder, "base_state", lambda root: {"state": "ready"})
    def waits(why):
        return [image_build_worker.image_builder.BuildResult("o", "w", "o/w", "waiting", why)]
    assert image_build_worker._note_waiting(waits("50 GB are free")) and image_build_worker._note_waiting(waits("49 GB are free"))
    assert len(caplog.records) == 1
    assert image_build_worker.state() == {"state": "ready", "waiting": [{"image": "o/w", "why": "49 GB are free"}]}
    assert not image_build_worker._note_waiting([])
    assert image_build_worker.state()["waiting"] == []


@pytest.mark.parametrize("action, detail, starts", [
    ("built", "", True), ("skipped", "unchanged", True),
    ("waiting", image_build_worker.image_builder.NO_SPACE, True),
    ("waiting", image_build_worker.image_builder.KILLED, True),
    ("failed", "fatal: unable to access x", False), ("collision", "two sources", False)])
def test_a_session_starts_on_the_present_image_only_without_space_or_memory(
        monkeypatch, caplog, action, detail, starts):
    monkeypatch.setattr(image_build_worker, "_waiting", {})
    monkeypatch.setattr(image_build_worker.image_builder, "build_workspace",
                        lambda org, wid, **kw: image_build_worker.image_builder.BuildResult(
                            org, wid, f"{org}/{wid}", action, detail))
    if not starts:
        with pytest.raises(RuntimeError, match=detail):
            image_build_worker.renew_for_start("o", "w")
        return
    image_build_worker.renew_for_start("o", "w")
    present = action == "waiting"
    assert image_build_worker._waiting == ({"o/w": detail} if present else {})
    assert ("starts on the present image o/w" in caplog.text) is present


LEASE = 'failed to export layer: lease "moby-image-1b": does not exist'


@pytest.mark.image_build_worker
@pytest.mark.parametrize("faults, kind", [(2, None), (3, "workspace-image-not-built")])
def test_a_start_waits_through_two_faults_of_dockers_own_store(images, monkeypatch, faults, kind):
    left = [RuntimeError(f"workspace image library/desk could not be built: {LEASE}")] * faults

    def build(org, key):
        images.built.append(1)
        if left:
            raise left.pop()
        images.there.add(f"{org}/{key}")
    monkeypatch.setattr(image_build_worker, "renew_for_start", build)
    monkeypatch.setattr(image_build_worker, "_START_WAITS_S", (0.01, 0.01))
    if kind is None:
        assert images.until()
    else:
        with pytest.raises(image_build_worker.launch_failures.LaunchFailure) as told:
            images.until()
        assert told.value.kind == kind
    assert len(images.built) == 3


@pytest.mark.image_build_worker
def test_a_start_waits_through_two_such_faults_of_the_base_images_too(images, monkeypatch):
    images.there.clear()
    now = {"state": "failed", "reason": image_build_worker.image_builder.NOT_BUILT, "error_end": LEASE,
           "tries": 2, "next_try_at": "2026-12-24T03:00:00+00:00"}
    monkeypatch.setattr(image_build_worker, "state", lambda: now)
    monkeypatch.setattr(image_build_worker, "_queue", object())
    assert not image_build_worker.look("library/desk", "library")
    for ends in ({"tries": 3}, {"tries": 1, "error_end": "apt failed"}):
        now.update(ends)
        with pytest.raises(image_build_worker.launch_failures.LaunchFailure):
            image_build_worker.look("library/desk", "library")
    # with nobody here to try it again there is nothing to wait for
    now.update(error_end=LEASE)
    monkeypatch.setattr(image_build_worker, "_queue", None)
    with pytest.raises(image_build_worker.launch_failures.LaunchFailure):
        image_build_worker.look("library/desk", "library")


def test_a_workspaces_next_try_is_looked_at_when_it_is_due(monkeypatch):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setattr(image_build_worker.image_builder, "_base_row", dict)
    due = (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat()
    results = [image_build_worker.image_builder.BuildResult("o", "w", "o/w", "failed", again_at=due),
               image_build_worker.image_builder.BuildResult("o", "x", "o/x", "skipped")]
    assert 55 < image_build_worker._seconds_to_next_look(results) <= 61
    assert image_build_worker._seconds_to_next_look(results[1:]) == 900
