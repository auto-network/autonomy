"""A build ends when it ends or stands still, never for taking long (seen
2026-12-23: thirty minutes were the limit, whatever it was doing). With real
processes; the step's control group is a directory of the test's."""

from __future__ import annotations

import subprocess
import threading
import time

import pytest

from agents import image_build_run as r

STEP = "4e564589a533"


@pytest.fixture
def group(tmp_path, monkeypatch):
    """The control group of the running step's container."""
    monkeypatch.setattr(r, "_ROOT", tmp_path)
    monkeypatch.setattr(r, "STANDSTILL_S", 1.5)
    monkeypatch.setattr(r, "UNSEEN_S", 5)
    monkeypatch.setattr(r, "LOOK_S", 0.1)
    here = tmp_path / "docker" / f"{STEP}{'0' * 52}"
    here.mkdir(parents=True)

    def did(cpu=0.0, written=0):
        (here / "cpu.stat").write_text(f"usage_usec {int(cpu * 1e6)}\nuser_usec 0\n")
        (here / "io.stat").write_text(f"8:0 rbytes=9 wbytes={written} rios=1\n8:16 rbytes=0 wbytes=0 rios=1\n")
    did()
    return did


def _sh(script):
    began = time.monotonic()
    return r.run(["bash", "-c", script]), time.monotonic() - began


def test_a_quiet_step_that_does_nothing_is_ended_with_all_it_started(group, tmp_path):
    left = tmp_path / "left"
    done, took = _sh(f"echo ' ---> Running in {STEP}'; echo begins; (sleep 4; touch {left}) & sleep 60")
    assert done.returncode != 0 and 1.4 < took < 4
    assert done.stdout.endswith(f"begins\n{r.STOOD_STILL} 0.025 minutes.")
    time.sleep(3)
    assert not left.exists()


@pytest.mark.parametrize("moves", ["cpu", "written"])
def test_a_quiet_step_that_works_goes_on(group, moves):
    stop = threading.Event()

    def work():
        n = 0
        while not stop.wait(0.3):
            n += 1
            group(**({"cpu": 1.1 * n} if moves == "cpu" else {"written": n << 21}))
    working = threading.Thread(target=work, daemon=True)
    working.start()
    done, _took = _sh(f"echo ' ---> Running in {STEP}'; sleep 4; echo ok")
    stop.set()
    assert (done.returncode, done.stdout) == (0, f" ---> Running in {STEP}\nok\n")


def test_what_cant_be_seen_has_longer_and_ends_too(group):
    # the step is over and is being stored; nobody names a container
    done, _ = _sh(f"echo ' ---> Running in {STEP}'; echo ' ---> Removed intermediate container {STEP}'; sleep 3; echo ok")
    assert done.returncode == 0
    done, took = _sh("sleep 60")
    assert done.returncode != 0 and 4.9 < took < 9


def test_whoever_says_something_goes_on_and_its_text_is_plain():
    bar = r"printf '\033[1A\033[2K\rab12: Downloading [==>   ] 12MB/300MB\r\n\033[1B'"
    done, _ = _sh(f"[ -t 1 ] && echo terminal; {bar}; echo ab12: Pull complete; echo why >&2; exit 7")
    assert (done.returncode, done.stdout, done.stderr) == (7, "terminal\nab12: Pull complete\nwhy\n", "")


def test_a_command_that_isnt_there_says_so():
    with pytest.raises(FileNotFoundError):
        r.run(["/no/such/docker"])


def test_the_builder_builds_with_it(monkeypatch):
    from agents import image_builder

    asked = []
    monkeypatch.setattr(r, "run", lambda command, *, cwd=None: asked.append((command, cwd)))
    image_builder._build(["docker", "build", "x"], runner=subprocess.run, cwd="/c")
    assert asked == [(["docker", "build", "x"], "/c")]
