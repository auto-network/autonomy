"""Host-side workspace image builder worker.

Watches ``autonomy.workspace.provision`` writes on the process EventBus
(``setting.changed``, emitted post-commit by the settings hook) and runs
:func:`agents.image_builder.refresh` (the base images, then the workspace
sweep, auto-eamj8) — a fallback pass also runs every 15 minutes so a build
missed while the process was down, or a base Dockerfile deployed without a
software update, still builds. Builds are gated by content hash and base
identity, so a quiet pass costs a few settings reads, a hash of the base
Dockerfiles and docker inspects.

While a base image is absent no session can start (auto-4g2yv). A failed
build of them is tried again when it is due (image_builder.next_base_try), at
every start of this worker, and when somebody asks (:func:`try_now`: a session
start, the page's "Try now"), never beside a running one.

The docker work runs in a thread; one sweep at a time — a change
arriving mid-sweep sets the wake flag again and triggers a fresh pass,
which the hash gate makes cheap for everything already built.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from agents import image_builder
from tools.dashboard import launch_failures
from tools.dashboard.event_bus import event_bus

logger = logging.getLogger(__name__)

_SWEEP_FALLBACK_SECONDS = 900
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent

_task: asyncio.Task | None = None
_stop = asyncio.Event()
_queue: asyncio.Queue | None = None
_loop: asyncio.AbstractEventLoop | None = None
_trying = False   # a sweep that begins a new series runs
_asked = False
_TRY = "image-build.try"


#: How long after this process started nobody preparing them is no fault yet.
_STARTING_S = 120
_process_started = time.monotonic()


NOBODY = "Nothing is preparing your sessions."
_KIND_OF_REASON = {image_builder.NOT_DOWNLOADED: "images-no-download", NOBODY: "images-nobody",
                   image_builder.NO_ROOM: "images-no-space"}

#: How soon to look again at a build that waits (image_builder: a full test
#: pass, too little disk space), and those that wait: image -> why.
_WAITING_LOOK_S = 300
_waiting: dict[str, str] = {}


def state() -> dict:
    """image_builder.base_state, except that images nobody prepares are not
    said to be building. ``waiting`` names the images whose renewal waits, and
    why; sessions start on the present ones meanwhile."""
    now = {**image_builder.base_state(_REPO_ROOT),
           "waiting": [{"image": image, "why": why} for image, why in _waiting.items()]}
    base = _waiting.get(",".join(image_builder.BASE_IMAGES))
    if now.get("renewal"):
        now["renewal"] = {**now["renewal"], "waits": image_builder.waits_for(base) if base else None}
    if now["state"] == "building" and now["started_at"] is None and not (_trying or _asked) \
            and time.monotonic() - _process_started > _STARTING_S:
        return {**now, "state": "failed", "reason": NOBODY}
    return now


def try_now() -> bool:
    """Begin a new series of tries, from any thread, unless one runs or is
    about to. A sweep that turns out not to build leaves the wish standing.
    False when this process builds nothing."""
    global _asked
    if _queue is None or _loop is None:
        return False
    if _trying or _asked:
        return True
    _asked = True
    _loop.call_soon_threadsafe(_queue.put_nowait, (_TRY, None, 0))
    return True


def require_session_images(image: str, dockerfile: str | None = None) -> None:
    """Raise, in plain words, when a session on *image* cannot start because a
    base image is absent; a failed build of them is tried again at once."""
    if not image_builder.absent_base(image, dockerfile):
        return
    try:
        now = state()
    except Exception:
        logger.warning("the session images' state could not be read; launching", exc_info=True)
        return
    if now["state"] == "ready":
        return
    try_now()
    raise launch_failures.LaunchFailure(
        "images-preparing" if now["state"] == "building" else
        _KIND_OF_REASON.get(now["reason"], "images-not-built"))


def renew_for_start(org: str, workspace_id: str) -> None:
    """Build a workspace's own image, stale or absent, for a session that
    starts on it. When the disk has no space for it, or the build's memory
    limit killed it, the session starts on the present image. Any other
    failure raises: no other stale image starts silently."""
    result = image_builder.build_workspace(org, workspace_id, repo_root=_REPO_ROOT, starting=True)
    if result is not None and result.action == "waiting":
        _waiting[result.image] = result.detail
        logger.warning("a session starts on the present image %s, which is not renewed: %s",
                       result.image, result.detail)
    elif result is None or result.action not in ("built", "skipped"):
        raise RuntimeError(
            f"workspace image {org}/{workspace_id} could not be built: "
            f"{result.detail if result else 'no dockerfile resolved'}"
            f" (full build status: autonomy.workspace.image-build"
            f" row {org}:{workspace_id}, machine store)")


def _seconds_to_next_look() -> float:
    due = image_builder.next_base_try(image_builder._base_row())
    if due is None:
        return _SWEEP_FALLBACK_SECONDS
    wait = (due - datetime.now(timezone.utc)).total_seconds() + 1
    # Due already, right after a look: that look did not act on it.
    return min(wait, _SWEEP_FALLBACK_SECONDS) if wait > 0 else 60


def _note_waiting(results) -> bool:
    """Keep what waits for :func:`state`; the log hears of it once."""
    global _waiting
    before, _waiting = _waiting, {r.image: r.detail for r in results if r.action == "waiting"}
    for image, why in _waiting.items():
        # The free space differs at every look.
        if re.sub(r"\d+", "", before.get(image, "")) != re.sub(r"\d+", "", why):
            logger.warning("session image build waits: %s: %s", image, why)
    return bool(_waiting)


async def _run() -> None:
    global _queue, _loop, _trying, _asked
    queue = event_bus.subscribe(client_id="image-build-worker")
    _queue, _loop = queue, asyncio.get_running_loop()
    asked = False
    wake = again = True   # one sweep at startup reconciles anything missed
    look_again = _SWEEP_FALLBACK_SECONDS
    look_at = 0.0
    try:
        while not _stop.is_set():
            if wake:
                wake = False
                if again:
                    _trying, _asked = True, False
                try:
                    results = await asyncio.to_thread(
                        image_builder.refresh, repo_root=_REPO_ROOT, again=again, asked=asked, background=True,
                    )
                    for r in results:
                        if r.action in ("skipped", "waiting"):
                            continue
                        log = logger.info if r.action == "built" \
                            else logger.warning
                        log("session image %s: %s %s",
                            # Its end says why; a build's output begins with notices.
                            r.action, r.image, r.detail[-600:])
                    if any(r.tried for r in results[:1]):   # the base
                        _asked = False  # what was asked for meanwhile has run
                    look_again = await asyncio.to_thread(_seconds_to_next_look)
                    if _note_waiting(results):
                        look_again = min(look_again, _WAITING_LOOK_S)
                except Exception:
                    look_again = _SWEEP_FALLBACK_SECONDS
                    logger.warning("session image refresh failed",
                                   exc_info=True)
                finally:
                    _trying = again = asked = False
                look_at = time.monotonic() + look_again
            try:
                # Until a set time: the bus is never quiet for long, and a
                # wait that began anew with every event never ended.
                topic, data, _seq = await asyncio.wait_for(
                    queue.get(), timeout=max(look_at - time.monotonic(), 0),
                )
            except asyncio.TimeoutError:
                wake = True
                continue
            if topic == _TRY:
                wake = again = asked = _asked
            elif topic == "setting.changed" and isinstance(data, dict) \
                    and data.get("set_id") == image_builder.PROVISION_SET_ID:
                wake = True
    finally:
        _queue, _loop, _asked = None, None, False
        event_bus.unsubscribe(queue)


async def start_worker() -> None:
    global _task
    # Off only by explicit choice: the test suite sets it so a dashboard a test
    # runs as its own process never builds the session images or takes the
    # machine's refresh lock under the checkout's data/.
    if os.environ.get("DASHBOARD_IMAGE_BUILD_WORKER") == "off":
        return
    if _task is not None and not _task.done():
        return
    _stop.clear()
    _task = asyncio.create_task(_run(), name="workspace-image-builder")


async def stop_worker() -> None:
    global _task
    if _task is None:
        return
    _stop.set()
    _task.cancel()
    try:
        await _task
    except (asyncio.CancelledError, Exception):
        pass
    _task = None
