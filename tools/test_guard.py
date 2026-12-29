"""No test may take the machine down with it.

On 2026-12-23 one worker of a test run grew to 30 GB and took a machine its
owner was working on with it; the killed run could not even say which test it
was. So every process that runs tests watches itself: its own memory, that of
the programs it started, and how long the test it is in has taken. Past a limit
it writes down the test and where every thread stands, and ends. pytest-xdist
then reports the test as failed and carries on with a new worker.

Limits, per process: ``AUTONOMY_TEST_MEM_MB`` (4096) and ``AUTONOMY_TEST_MAX_S``
(600) for one test. The reports are in ``AUTONOMY_TEST_GUARD_DIR``
(<temp>/autonomy-test-guard)."""
from __future__ import annotations

import os
import resource
import signal
import sys
import tempfile
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path

MEM_MB = int(os.environ.get("AUTONOMY_TEST_MEM_MB") or 4096)
MAX_S = float(os.environ.get("AUTONOMY_TEST_MAX_S") or 600)
EVERY_S = 0.5
EXIT = 86
_PAGE = os.sysconf("SC_PAGE_SIZE")

# Tests replace functions of these modules for the whole process: what the
# guard needs is taken before the first of them runs.
_clock, _wait_lock, _open, _listdir, _kill, _getpid, _write = (
    time.monotonic, threading.Lock, open, os.listdir, os.kill, os.getpid, os.write)


def rss_mb(pid: int | str = "self") -> float:
    try:
        with _open(f"/proc/{pid}/statm") as fh:
            return int(fh.read().split()[1]) * _PAGE / 1048576
    except (OSError, IndexError, ValueError):
        return 0.0


def children(root: int) -> list[int]:
    """Every process *root* started, and those they started."""
    kids: dict[int, list[int]] = {}
    for name in _listdir("/proc"):
        if name.isdigit():
            try:
                with _open(f"/proc/{name}/stat") as fh:
                    kids.setdefault(int(fh.read().rpartition(")")[2].split()[1]), []).append(int(name))
            except (OSError, IndexError, ValueError):
                continue
    out, todo = [], [root]
    while todo:
        found = kids.get(todo.pop(), [])
        out += found
        todo += found
    return out


def _large(frame) -> list[str]:
    """The big things a frame holds: what grew is usually one of them."""
    out = []
    for name, value in list(frame.f_locals.items()):
        try:
            n = len(value) if isinstance(value, (list, dict, set, tuple, str, bytes, bytearray)) else len(value.mock_calls) \
                if hasattr(type(value), "mock_calls") else 0
        except Exception:  # noqa: BLE001
            continue
        if n > 50_000:
            out.append(f"      {name}: {type(value).__name__} of {n:,}")
    return out


def report(test: str, why: str) -> str:
    names = {t.ident: t.name for t in threading.enumerate()}
    lines = [f"{why}\ntest: {test}\nworker: {os.environ.get('PYTEST_XDIST_WORKER', 'main')} pid {_getpid()}\n"]
    for ident, frame in sys._current_frames().items():
        if ident == threading.get_ident():
            continue
        lines.append(f"--- thread {names.get(ident, ident)}")
        for f, line in traceback.walk_stack(frame):
            lines.append(f"  {f.f_code.co_filename}:{line} in {f.f_code.co_name}")
            lines += _large(f)
    return "\n".join(lines) + "\n"


#: The guards that are watching this process.
_watching: list = []


@contextmanager
def waiting():
    """For a test that waits for its turn, with no bound of its own: that time isn't the test running. Its limit counts from
    the moment the wait ends."""
    held = [g for g in _watching if g.test]
    for g in held:
        g.since = float("inf")
    try:
        yield
    finally:
        for g in held:
            g.since = _clock()


class Guard:
    """One per process that runs tests."""

    def __init__(self, *, mem_mb: float = MEM_MB, max_s: float = MAX_S, end=os._exit) -> None:
        self.mem_mb, self.max_s, self.end = mem_mb, max_s, end
        #: Off in a process that only hands tests to workers: each of those
        #: watches itself, and only it can say where it stood.
        self.watch_children = True
        self.test, self.since, self.peak = "", 0.0, 0.0
        self._stop = _wait_lock()               # held until it should stop; a bare lock needs no clock
        self._stop.acquire()

    def enter(self, test: str) -> None:
        self.since, self.test = _clock(), test

    @staticmethod
    def rss() -> float:
        return rss_mb()

    def leave(self, before: float = 0.0) -> None:
        """Done with the test. With ``AUTONOMY_TEST_GUARD_LOG`` naming a file,
        each test is written there: seconds, MB before and after, its name."""
        log = os.environ.get("AUTONOMY_TEST_GUARD_LOG")
        if log:
            with open(log, "a") as fh:
                fh.write(f"{_clock() - self.since:.1f}\t{before:.0f}\t{rss_mb():.0f}\t{os.environ.get('PYTEST_XDIST_WORKER', 'main')}\t{self.test}\n")
        self.test = ""

    def check(self) -> str:
        """Why this process must end now, "" = it may go on. A program a test
        started and that grew past the limit is only ended itself."""
        mine = rss_mb()
        self.peak = max(self.peak, mine)
        if mine > self.mem_mb:
            return f"this worker grew to {mine:,.0f} MB (limit {self.mem_mb:,.0f})"
        for pid in children(_getpid()) if self.watch_children else ():
            if rss_mb(pid) > self.mem_mb:
                self.write(f"a program it started, pid {pid}, grew to {rss_mb(pid):,.0f} MB (limit {self.mem_mb:,.0f}) and was ended")
                try:
                    _kill(pid, signal.SIGKILL)
                except OSError:
                    pass
        test, since = self.test, self.since
        if test and _clock() - since > self.max_s:
            return f"one test ran for more than {self.max_s:,.0f} seconds"
        return ""

    def write(self, why: str) -> Path | None:
        text = report(self.test or "(between two tests)", why)
        try:
            where = Path(os.environ.get("AUTONOMY_TEST_GUARD_DIR") or Path(tempfile.gettempdir()) / "autonomy-test-guard")
            where.mkdir(parents=True, exist_ok=True)
            path = where / f"{time.strftime('%Y%m%dT%H%M%S')}-{_getpid()}.txt"
            with _open(path, "w") as fh:
                fh.write(text)
        except OSError:
            path = None
        try:
            _write(2, f"\n[test guard] {text.splitlines()[0]}; {self.test}; {path}\n".encode())
        except OSError:
            pass
        return path

    def run(self) -> None:
        while not self._stop.acquire(timeout=EVERY_S):
            try:
                why = self.check()
            except Exception:  # noqa: BLE001 - whatever a test did to the process, it goes on watching
                continue
            if not why:
                continue
            try:
                self.write(why)
                for pid in children(_getpid()):
                    _kill(pid, signal.SIGKILL)
            except Exception:  # noqa: BLE001
                pass
            self.end(EXIT)
            return

    def start(self) -> None:
        # Where even this thread cannot run (one call that never lets go):
        # well past the limit the system refuses more, and the test fails.
        try:
            hard = resource.getrlimit(resource.RLIMIT_DATA)[1]
            want = int((self.mem_mb + max(self.mem_mb, 4096)) * 1048576)
            resource.setrlimit(resource.RLIMIT_DATA, (want if hard == resource.RLIM_INFINITY else min(want, hard), hard))
        except (OSError, ValueError):
            pass
        _watching.append(self)
        threading.Thread(target=self.run, name="test-guard", daemon=True).start()

    def stop(self) -> None:
        self._stop.release()
