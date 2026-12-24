"""Run an image build until it ends or stands still, however long it takes.

A build moves while it says something, or while the step it is in uses the
processor or writes. What a step does is read from the control group of its
own container, which the builder names; no other build and nothing else on this
computer counts. The builder says nothing and names no container while it
stores a finished step; then, and where its steps can't be read at all,
silence counts for longer.

It is given a terminal, because only then does Docker say how a download gets
on.
"""

from __future__ import annotations

import codecs
import fcntl
import os
import pty
import re
import select
import signal
import struct
import subprocess
import termios
import time
from contextlib import suppress
from pathlib import Path

#: Nothing said, nearly no processor time and nothing written for this long.
STANDSTILL_S = 15 * 60
#: Nothing said for this long, while nobody can see what is being done.
UNSEEN_S = 60 * 60
#: How often a quiet step is looked at.
LOOK_S = 10
#: What a step does at least to count as moving: seconds of processor time or
#: bytes written since it last moved.
CPU_S, WRITTEN = 1.0, 1 << 20

STOOD_STILL = "The build was ended: nothing in it had moved for"

_ROOT = Path("/sys/fs/cgroup")
_LAYOUTS = ("system.slice/docker-{}*.scope", "docker/{}*", "cpu,cpuacct/docker/{}*", "cpuacct/docker/{}*")
_STEP = re.compile(r"---> (?:Running in ([0-9a-f]{12})|Removed intermediate container|\w)")
_CONTROL = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _done_by(container: str) -> tuple[float, int] | None:
    """The processor time in seconds and the bytes written by a step's
    *container* so far; None when it can't be read."""
    for layout in _LAYOUTS:
        for group in _ROOT.glob(layout.format(container)):
            try:
                if (group / "cpu.stat").is_file() and "usage_usec" in (said := (group / "cpu.stat").read_text()):
                    cpu = int(said.split("usage_usec", 1)[1].split()[0]) / 1e6
                else:
                    cpu = int((group / "cpuacct.usage").read_text()) / 1e9
                written = 0
                with suppress(OSError):
                    written = sum(map(int, re.findall(r"\bwbytes=(\d+)", (group / "io.stat").read_text())))
                return cpu, written
            except (OSError, ValueError, IndexError):
                continue
    return None


def _plain(said: str) -> str:
    """What was said, without the terminal's signs and the progress bars that
    were written over."""
    lines = (line.rstrip("\r").rsplit("\r", 1)[-1] for line in _CONTROL.sub("", said).split("\n"))
    return "\n".join(line for line in lines if not re.search(r"\[=*>? *\]", line))


def run(command: list[str], *, cwd: str | None = None) -> subprocess.CompletedProcess:
    """*command*, which builds images; what it said is ``stdout``. A build that
    stands still is ended and fails with :data:`STOOD_STILL` at its end."""
    ours, theirs = pty.openpty()
    try:
        fcntl.ioctl(theirs, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 200, 0, 0))
        child = subprocess.Popen(
            command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=theirs, stderr=theirs, start_new_session=True,
            env={**os.environ, "BUILDKIT_PROGRESS": "plain", "DOCKER_CLI_HINTS": "false"})
    except BaseException:
        os.close(ours)
        raise
    finally:
        os.close(theirs)
    said, line, step, ended = "", "", None, None
    decode = codecs.getincrementaldecoder("utf-8")("replace").decode
    moved = looked = time.monotonic()
    before: tuple[float, int] | None = None
    try:
        while True:
            if select.select([ours], [], [], 1)[0]:
                try:
                    chunk = os.read(ours, 65536)
                except OSError:  # its last writer is gone
                    break
                if not chunk:
                    break
                text = decode(chunk)
                said = (said + text)[-200_000:]
                *whole, line = (line + text)[-10_000:].split("\n")
                for one in whole:
                    if known := _STEP.search(one):
                        step = known[1]
                moved, before = time.monotonic(), None
                continue
            now = time.monotonic()
            if child.poll() is not None:
                break
            if now - looked < LOOK_S:
                continue
            looked = now
            done = _done_by(step) if step else None
            if done and before is None:
                before = done
            elif done and (done[0] - before[0] >= CPU_S or done[1] - before[1] >= WRITTEN):
                moved, before = now, done
            limit = STANDSTILL_S if done else UNSEEN_S
            if now - moved > limit:
                ended = f"{STOOD_STILL} {limit / 60:g} minutes."
                break
        if ended is None:
            child.wait()
    finally:
        if child.poll() is None:
            for signum, wait in ((signal.SIGTERM, 20), (signal.SIGKILL, 5)):
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signum)
                with suppress(subprocess.TimeoutExpired):
                    child.wait(wait)
                    break
        os.close(ours)
    text = _plain(said)
    if ended:
        return subprocess.CompletedProcess(command, child.returncode or 1, f"{text.rstrip()}\n{ended}", "")
    return subprocess.CompletedProcess(command, child.returncode, text, "")
