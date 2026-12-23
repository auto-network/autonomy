"""The background loop is visible: it says that it started, and says where it
is stuck while it is stuck (a line written afterwards never comes from a hang)."""
import asyncio
import logging
import threading
from types import SimpleNamespace

import pytest

from tools.dashboard.plugins.summary import runtime
from tools.dashboard.plugins.summary.entrypoints import api


@pytest.fixture
def loop_env(monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    calls = []
    env = SimpleNamespace(calls=calls, ask=lambda: calls.append("ask"), status=lambda: calls.append("status"),
                          waiting=lambda: calls.append("waiting"), seen=lambda: calls.append("seen"),
                          attention=lambda: calls.append("attention"))
    monkeypatch.setattr(api, "MOCK", False)
    monkeypatch.setattr(api, "SLOW_PASS_S", 0.15)
    monkeypatch.setattr(runtime, "bind_loop", lambda loop: None)
    monkeypatch.setattr(runtime, "status_mode", lambda: "manual")
    monkeypatch.setattr(runtime, "not_writable", lambda org: "")
    monkeypatch.setattr(runtime, "ask_service", lambda: SimpleNamespace(tick=lambda org, owner: env.ask()))
    monkeypatch.setattr(runtime, "status_service", lambda: SimpleNamespace(tick=lambda org: env.status()))
    monkeypatch.setattr(runtime, "overview_service", lambda: SimpleNamespace(tick=lambda org: None))
    monkeypatch.setattr(runtime, "refresh_previews", lambda org: None)
    monkeypatch.setattr(runtime, "message_service", lambda: SimpleNamespace(tick=lambda org, owner: None))
    monkeypatch.setattr(runtime, "waiting_service", lambda: SimpleNamespace(tick=lambda org: env.waiting()))
    monkeypatch.setattr(runtime, "attention_service", lambda: SimpleNamespace(tick=lambda org: env.attention()))
    monkeypatch.setattr(runtime, "rechecks", lambda: SimpleNamespace(tick=lambda org: calls.append("recheck")))
    monkeypatch.setattr(runtime, "flush_seen", lambda: env.seen())
    monkeypatch.setattr(runtime, "asked_service", lambda: SimpleNamespace(refresh_tasks=lambda org: calls.append("tasks")))
    monkeypatch.setattr(api.asked, "RUNNING", SimpleNamespace(read=lambda: calls.append("code")))

    async def go(seconds):
        task = asyncio.create_task(api.ask_librarian_loop())
        await asyncio.sleep(seconds)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    env.run = lambda seconds: asyncio.run(go(seconds))
    env.lines = lambda: [r.getMessage() for r in caplog.records if "asks loop" in r.getMessage()]
    return env


async def until(done, most=20.0):
    """A busy machine takes its time; the clock is only there for a loop that hangs."""
    for _ in range(int(most / 0.02)):
        if done():
            return
        await asyncio.sleep(0.02)


def test_it_says_that_it_started_and_a_quick_pass_says_nothing_more(loop_env, monkeypatch):
    monkeypatch.setattr(api, "SLOW_PASS_S", 30)         # quick is what this pass is, also on a busy machine

    async def go():
        task = asyncio.create_task(api.ask_librarian_loop())
        await until(lambda: "seen" in loop_env.calls)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    assert loop_env.calls == ["ask", "recheck", "status", "waiting", "attention", "tasks", "code", "seen"]
    assert loop_env.lines() == ["summary: the asks loop has started (status cards: manual)"]


def test_a_stuck_step_is_named_while_it_is_stuck(loop_env):
    release = threading.Event()
    said = []

    def stuck():
        release.wait(5)
    loop_env.status = stuck

    async def go():
        task = asyncio.create_task(api.ask_librarian_loop())
        await asyncio.sleep(0.5)
        said.extend(loop_env.lines())                   # before it is let go
        release.set()
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    assert len(said) == 2 and said[1].endswith("at: status cards of autonomy"), said


def test_a_failing_step_never_stops_the_others(loop_env, caplog):
    def broken():
        raise OSError("database is locked")
    loop_env.ask = loop_env.status = loop_env.waiting = loop_env.attention = broken
    loop_env.run(0.1)
    assert loop_env.calls == ["recheck", "tasks", "code", "seen"]
    text = caplog.text
    assert "ask tick failed" in text and "project status tick failed" in text and "waiting review tick failed" in text
    assert "attention review tick failed" in text


def test_what_is_asked_after_the_first_sign_in_is_worked_on_without_a_restart(loop_env, monkeypatch):
    """A new dashboard's loop runs before anybody has signed in. Until 2026-12-23 it kept the tag from then,
    and the first questions of a new organization stayed off the page up to the next start."""
    owners = []
    note = lambda org, owner: owners.append(owner)      # noqa: E731
    monkeypatch.setattr(runtime, "ask_service", lambda: SimpleNamespace(tick=note))
    monkeypatch.setattr(runtime, "message_service", lambda: SimpleNamespace(tick=note))
    monkeypatch.setattr(runtime, "comment_service", lambda: SimpleNamespace(tick=note))
    tag = ["local"]
    monkeypatch.setattr(api.librarian, "machine_tag", lambda: tag[0])

    async def go():
        task = asyncio.create_task(api.ask_librarian_loop())
        await until(lambda: len(owners) >= 3)
        tag[0] = "2b2b2b2b2b2b"
        await until(lambda: api._kick() or len(owners) >= 6)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    asyncio.run(go())
    assert owners[:6] == ["@local:"] * 3 + ["@2b2b2b2b2b2b:"] * 3
