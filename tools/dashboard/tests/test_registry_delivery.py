"""Every lifecycle transition and model change reaches connected pages.

auto-b1pkz: the transcript drain stored the registry in the bus cache, and the
lifecycle hook's broadcast of the same rows was then dropped as a duplicate, so
an open page stayed on "Awaiting first reply" for an ACTIVE session.
"""
from __future__ import annotations

import asyncio
import threading

import pytest

from tools.dashboard import remote_sessions
from tools.dashboard.event_bus import EventBus
from tools.dashboard.session_lifecycle_worker import SessionLifecycleStateWriter
from tools.dashboard.tests.test_rollout_ingestion import (  # noqa: F401 - env is a fixture
    _meta_line, _msg_line, _settle, env,
)

_UUID = "aaaaaaaa-0000-0000-0000-000000000001"


def _rows(queue, name="auto-x"):
    """The session's row in each registry event the subscriber received."""
    out = []
    while not queue.empty():
        topic, data, _seq = queue.get_nowait()
        if topic == "session:registry":
            out += [row for row in data if row["session_id"] == name]
    return out


def _session(env, *lines, **row):
    sessions = env.tmp_path / "sessions"
    sessions.mkdir()
    path = sessions / f"rollout-2026-08-10T12-00-00-{_UUID}.jsonl"
    path.write_text("".join(f"{line}\n" for line in (_meta_line(_UUID), *lines)))
    env.make_session("auto-x", sessions, jsonl_path=str(path), **row)
    monitor = env.make_monitor()
    monitor._event_bus = EventBus()
    return monitor


@pytest.mark.asyncio
async def test_a_cache_only_write_does_not_count_as_sent():
    bus = EventBus()
    await bus.broadcast("session:registry", ["launching"])
    queue = bus.subscribe()
    queue.get_nowait()  # the replayed cache
    bus.update_cache("session:registry", ["active"])

    assert await bus.broadcast("session:registry", ["active"]) == 1
    assert queue.get_nowait()[1] == ["active"]
    # Once sent, the same value is a duplicate again.
    assert await bus.broadcast("session:registry", ["active"]) == 0
    bus.update_cache("session:registry", ["active"])
    assert await bus.broadcast("session:registry", ["active"]) == 0


@pytest.mark.asyncio
async def test_a_page_opened_on_a_cache_only_value_gets_the_next_one():
    """Sent A, cached B, a page opens and is given B, then A again."""
    bus = EventBus()
    await bus.broadcast("session:registry", ["a"])
    bus.update_cache("session:registry", ["b"])
    queue = bus.subscribe()
    assert queue.get_nowait()[1] == ["b"]

    await bus.broadcast("session:registry", ["a"])
    assert queue.get_nowait()[1] == ["a"]


@pytest.mark.asyncio
async def test_active_is_sent_when_a_drain_stores_the_registry_first(env, monkeypatch):
    """The worker thread commits ACTIVE while a drain is acknowledging its
    window; the hook's broadcast runs after the drain's cache write."""
    monitor = _session(env, _msg_line("orientation"), state="LAUNCHING")
    loop = asyncio.get_running_loop()
    writer = SessionLifecycleStateWriter(on_transition=lambda _t: asyncio.run_coroutine_threadsafe(
        monitor._broadcast_registry(), loop))
    queue = monitor._event_bus.subscribe()
    persist = env.db.persist_tail_state

    def persist_then_commit(*args, **kwargs):
        acknowledged = persist(*args, **kwargs)
        monkeypatch.setattr(env.db, "persist_tail_state", persist)
        worker = threading.Thread(target=writer.set_state, args=("auto-x", "running"))
        worker.start()
        worker.join()
        return acknowledged

    monkeypatch.setattr(env.db, "persist_tail_state", persist_then_commit)
    await monitor._drain_as_owner("auto-x")
    await asyncio.sleep(0.1)

    assert env.db.get_session("auto-x")["state"] == "ACTIVE"
    assert [row["state"] for row in _rows(queue)][-1:] == ["ACTIVE"]


@pytest.mark.asyncio
async def test_a_model_change_reaches_the_other_computer(env):
    """A resume on another model: the first reply names it. The operator's
    page on their other computer shows the rows this registry sends it."""
    reply = ('{"timestamp":"2026-08-10T12:00:02Z","type":"turn_context",'
             '"payload":{"model":"new-model"}}')
    monitor = _session(env, reply)
    queue = monitor._event_bus.subscribe()

    monitor.request_drain("auto-x")
    await _settle(monitor)
    await asyncio.sleep(0.05)

    forwarded = []
    while not queue.empty():
        topic, data, _seq = queue.get_nowait()
        if topic == "session:registry":
            _topic, out = remote_sessions.addressed(
                topic, remote_sessions.project(topic, data), "pub", {"machine": "SJC"})
            forwarded += [row for row in out["rows"] if row["session_id"] == "auto-x@pub"]
    assert [row["model"] for row in forwarded][-1:] == ["new-model"]
