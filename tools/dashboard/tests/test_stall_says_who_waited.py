"""The log line of a standstill says which process stood still, and whether
anybody waited: one that is still starting beside its predecessor keeps nobody
waiting (seen at the hand-overs of 2026-12-23: 74 s on SJC, read as an outage)."""
import asyncio
import logging
import os
import time

import pytest

from tools.dashboard import server, worker_handoff


@pytest.mark.parametrize("answers, before, says", [
    (True, 41, "all requests hung this long"),
    (True, None, "all requests hung this long"),
    (False, 41, "was starting, process 41 serves until it is ready"),
    (False, None, "was starting, nothing answered meanwhile")])
def test_the_line_names_the_process_and_who_waited(monkeypatch, caplog, answers, before, says):
    monkeypatch.setattr(server, "_answers_requests", answers)
    monkeypatch.setattr(worker_handoff, "predecessor_pid", lambda: before)
    caplog.set_level(logging.WARNING)

    async def stands_still():
        watchdog = asyncio.create_task(server._event_loop_watchdog())
        await asyncio.sleep(0.02)
        time.sleep(0.8)
        # Ready the moment it ends: what it was while it stood still counts.
        server._answers_requests = True
        await asyncio.sleep(0.05)
        watchdog.cancel()
    asyncio.run(stands_still())
    line, = [r.getMessage() for r in caplog.records if "EVENT-LOOP" in r.getMessage()]
    assert f"process {os.getpid()}" in line and says in line


def test_a_process_answers_from_the_end_of_its_start():
    """Set just before it reports ready, on both ways through the start."""
    import inspect

    lines = [line.strip() for line in inspect.getsource(server._on_startup).splitlines()]
    ready = [i for i, line in enumerate(lines) if line == "worker_handoff.mark_ready()"]
    assert len(ready) == 2 and all(lines[i - 1] == "_answers_requests = True" for i in ready)
