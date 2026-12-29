"""The guard ends a test process that grows or hangs, and says where it was."""
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]


def run(tmp_path, body, **guard):
    args = ", ".join(f"{k}={v!r}" for k, v in {"mem_mb": 300, "max_s": 60, **guard}.items())
    code = f"from tools.test_guard import Guard\ng = Guard({args}); g.start(); g.enter('a_test')\n" + textwrap.dedent(body)
    out = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=60,
                         env={**os.environ, "PYTHONPATH": str(REPO), "AUTONOMY_TEST_GUARD_DIR": str(tmp_path), "AUTONOMY_TEST_GUARD_LOG": ""})
    return out, "\n".join(p.read_text() for p in sorted(tmp_path.glob("*.txt")))


def test_a_loop_that_collects_without_end_is_named_with_what_grew(tmp_path):
    out, said = run(tmp_path, """
        import threading, time
        time.sleep = time.monotonic = lambda *a: 0      # as tests do, for the whole process
        calls = []
        while True:
            calls.append('x' * 50 + str(len(calls)))
            if len(calls) > 8_000_000:                  # about 1 GB: enough to be seen, and the guard of whoever runs this isn't faster
                threading.Event().wait()
    """)
    assert out.returncode == 86 and "test: a_test" in said and "this worker grew to" in said and "calls: list of" in said
    assert "[test guard]" in out.stderr and "a_test" in out.stderr


def test_a_test_cannot_switch_it_off_by_replacing_what_it_uses(tmp_path):
    out, said = run(tmp_path, """
        import builtins, os, threading, time
        from unittest.mock import MagicMock
        def gone(*a, **k): raise OSError('replaced')
        for where, names in ((os, ('listdir', 'kill', 'getpid', 'write')), (time, ('monotonic', 'sleep', 'strftime')), (threading, ('Event', 'Lock'))):
            for n in names: setattr(where, n, gone)
        time.strftime = lambda *a: 'now'
        real, builtins.open = builtins.open, gone
        x = [b'x' * 1000 * i for i in range(1, 1000)]
        real_wait.acquire()
    """.replace("import builtins, os", "import _thread; real_wait = _thread.allocate_lock(); real_wait.acquire()\n        import builtins, os"))
    assert out.returncode == 86 and "this worker grew to" in said


def test_so_is_one_that_never_ends(tmp_path):
    out, said = run(tmp_path, "import threading; threading.Event().wait()", max_s=1)
    assert out.returncode == 86 and "more than 1 seconds" in said and "in wait" in said


def test_a_program_the_test_started_is_ended_and_the_test_goes_on(tmp_path):
    out, said = run(tmp_path, """
        import subprocess, sys
        p = subprocess.run([sys.executable, '-c', 'b=bytearray(600<<20); b[::4096]=b"x"*len(b[::4096]); import time; time.sleep(50)'])
        print('ended by', p.returncode)
    """)
    assert out.returncode == 0 and "ended by -9" in out.stdout and "a program it started" in said


def test_one_call_that_never_lets_go_is_refused_the_memory(tmp_path):
    out, _said = run(tmp_path, "x = bytearray(5000 << 20)")
    assert out.returncode != 0 and ("MemoryError" in out.stderr or out.returncode == 86)


def test_between_tests_time_does_not_count(tmp_path):
    out, said = run(tmp_path, "import time; g.leave(); time.sleep(2)", max_s=1)
    assert out.returncode == 0 and said == ""


@pytest.mark.skipif(os.environ.get("AGENT_TEST_INTERNAL") != "1", reason="only where the root conftest runs the tests")
def test_every_process_that_runs_tests_has_one():
    import threading
    for _ in range(20):
        if any(t.name == "test-guard" and t.is_alive() for t in threading.enumerate()):
            return
        time.sleep(0.05)
    pytest.fail("no guard in this process")


def test_waiting_for_a_turn_does_not_count_and_the_limit_runs_from_its_end(tmp_path):
    out, said = run(tmp_path, """
        import time
        from tools.test_guard import waiting
        with waiting():
            time.sleep(2)
        print('had its turn', flush=True)
        time.sleep(30)
    """, max_s=1)
    assert out.returncode == 86 and "had its turn" in out.stdout and "one test ran for more than 1 seconds" in said
