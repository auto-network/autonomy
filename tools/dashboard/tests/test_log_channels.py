"""Log channels (C): routing, no duplication, stdout = WARNING+, the map line."""

from __future__ import annotations

import logging
import logging.handlers
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tools.dashboard import log_channels as lc


@pytest.fixture
def channels(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_LOG_CHANNELS", "on")
    monkeypatch.delenv("DASHBOARD_LOG_STDOUT_LEVEL", raising=False)
    monkeypatch.delenv("DASHBOARD_LOG_MAX_BYTES", raising=False)
    monkeypatch.delenv("DASHBOARD_LOG_BACKUPS", raising=False)
    # An in-process uvicorn run earlier on this worker (--log-level warning)
    # leaves uvicorn.error at WARNING, which drops the INFO lifecycle line
    # before any handler sees it. Uvicorn sets this level in production.
    uv = logging.getLogger("uvicorn.error")
    monkeypatch.setattr(uv, "level", logging.INFO)
    monkeypatch.setattr(uv, "disabled", False)
    line = lc.configure()
    yield tmp_path, line
    # Leave logging as the rest of the suite expects it: no channel handlers.
    lc.configure_plain()


def _flush():
    for h in logging.getLogger().handlers:
        h.flush()
    for _, prefix in lc._routed_loggers():
        for h in logging.getLogger(prefix).handlers:
            h.flush()


def _read(tmp_path, channel):
    p = tmp_path / f"{channel}.log"
    return p.read_text() if p.exists() else ""


def test_channel_for_routes_by_prefix_and_defaults_to_catch_all():
    assert lc.channel_for("tools.dashboard.server.http") == "http"
    assert lc.channel_for("tools.dashboard.server.stall") == "stalls"
    assert lc.channel_for("tools.dashboard.server.voice") == "voice"
    assert lc.channel_for("tools.dashboard.voice_whisperlive") == "voice"
    assert lc.channel_for("tools.dashboard.session_monitor") == "monitors"
    assert lc.channel_for("agents.workspace_manager") == "monitors"
    assert lc.channel_for("tools.network.fleet_sync.sync") == "fleet"
    assert lc.channel_for("tools.network") == "fleet"
    assert lc.channel_for("tools.dashboard.link_serving_supervisor") == "fleet"
    assert lc.channel_for("tools.dashboard.server") == "dashboard"
    assert lc.channel_for("tools.dashboard.server.httpx") == "dashboard"   # prefix, not substring
    assert lc.channel_for("tools.graph.db") == "dashboard"


def test_routed_records_land_in_their_file_and_nowhere_else(channels):
    tmp_path, _ = channels
    logging.getLogger("tools.dashboard.server.http").info("GET /api/ping 200 0.5ms client=1.2.3.4")
    logging.getLogger("tools.network.fleet_sync.sync").info("fleet delta applied")
    logging.getLogger("tools.dashboard.session_monitor").warning("worktree preserved x")
    logging.getLogger("tools.dashboard.server").info("startup phase: TOTAL 1.0ms")
    _flush()
    assert "GET /api/ping" in _read(tmp_path, "http")
    assert "fleet delta applied" in _read(tmp_path, "fleet")
    assert "worktree preserved" in _read(tmp_path, "monitors")
    catch_all = _read(tmp_path, "dashboard")
    assert "startup phase: TOTAL" in catch_all
    for routed in ("GET /api/ping", "fleet delta applied", "worktree preserved"):
        assert routed not in catch_all, "routed channels must not duplicate into the catch-all"
    assert "GET /api/ping" not in _read(tmp_path, "fleet")


def test_stdout_gets_warnings_only_from_everything(capsys, channels):
    logging.getLogger("tools.dashboard.server.http").info("quiet request line")
    logging.getLogger("tools.dashboard.server.http").warning("SLOW-REQUEST GET /x 200 1500ms client=-")
    logging.getLogger("tools.graph.db").info("quiet catch-all line")
    logging.getLogger("tools.graph.db").error("something broke")
    _flush()
    out = capsys.readouterr().out
    assert "quiet request line" not in out
    assert "quiet catch-all line" not in out
    assert "SLOW-REQUEST GET /x" in out
    assert "something broke" in out


def test_map_line_names_every_channel_and_reaches_stdout(capsys, channels):
    tmp_path, line = channels
    assert line.startswith("log channels: ")
    for channel in ("dashboard", *lc.CHANNELS):
        assert f"{channel}={tmp_path / (channel + '.log')}" in line
    assert "(INFO catch-all)" in line
    assert "stdout=WARNING+" in line
    assert "rotation 50MB x 5" in line
    _flush()
    assert line in capsys.readouterr().out            # discoverable from the stdout capture
    assert line in _read(tmp_path, "dashboard")       # and from the file


def test_rotation_parameters_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_LOG_CHANNELS", "on")
    monkeypatch.setenv("DASHBOARD_LOG_MAX_BYTES", str(7 * 1024 * 1024))
    monkeypatch.setenv("DASHBOARD_LOG_BACKUPS", "3")
    try:
        line = lc.configure()
        assert "rotation 7MB x 3" in line
        http = logging.getLogger("tools.dashboard.server.http")
        files = [h.file for h in http.handlers if isinstance(h, lc._Beside)]
        assert len(files) == 1
        assert files[0].maxBytes == 7 * 1024 * 1024 and files[0].backupCount == 3
    finally:
        lc.configure_plain()


def test_reconfigure_is_idempotent(channels):
    tmp_path, _ = channels
    lc.configure()
    lc.configure()
    root = logging.getLogger()
    tagged = [h for h in root.handlers if getattr(h, lc._TAG, None)]
    assert len(tagged) == 2                          # one file, one stdout — not six
    http = logging.getLogger("tools.dashboard.server.http")
    assert len([h for h in http.handlers if getattr(h, lc._TAG, None)]) == 2
    assert http.propagate is False


def test_uvicorn_lifecycle_lines_are_copied_into_the_catch_all(channels):
    tmp_path, _ = channels
    uv = logging.getLogger("uvicorn.error")
    uv.info("hand-off complete: worker [1] -> [2]")
    _flush()
    assert "hand-off complete" in _read(tmp_path, "dashboard")


def test_off_mode_installs_nothing_but_a_plain_stream(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_LOG_DIR", str(tmp_path))
    monkeypatch.setenv("DASHBOARD_LOG_CHANNELS", "off")
    assert lc.configure() is None
    assert not list(tmp_path.glob("*.log"))
    assert logging.getLogger("tools.dashboard.server.http").propagate is True
    assert logging.getLogger().level == logging.INFO


def test_mock_mode_defaults_off():
    assert lc.enabled({"DASHBOARD_MOCK": "1"}) is False
    assert lc.enabled({"DASHBOARD_MOCK": "1", "DASHBOARD_LOG_CHANNELS": "on"}) is True
    assert lc.enabled({}) is True
    assert lc.enabled({"DASHBOARD_LOG_CHANNELS": "false"}) is False


# ── written beside whoever logs (seen 2026-12-24: 32 s of dead page) ──────

@pytest.fixture
def slow_disk(channels, monkeypatch):
    """The disk takes nothing until ``go`` is set."""
    go, real = threading.Event(), logging.StreamHandler.emit

    def emit(self, record):
        if isinstance(self, lc._File):
            go.wait(20)
        real(self, record)
    monkeypatch.setattr(logging.StreamHandler, "emit", emit)
    yield go
    go.set()
    lc._writer.drain(5)


def test_a_busy_disk_holds_nobody_up_and_the_order_holds(channels, slow_disk):
    tmp_path, _ = channels
    http, fleet = logging.getLogger("tools.dashboard.server.http"), logging.getLogger("tools.network")
    changing = ["GET"]
    began = time.monotonic()
    for n in range(500):
        http.info("%s /page/%d", changing[0], n)
        fleet.info("round %d", n)
    changing[0] = "changed since"
    try:
        raise ValueError("why it failed")
    except ValueError:
        http.info("with its reason", exc_info=True)
    assert time.monotonic() - began < 0.5
    assert "/page/" not in _read(tmp_path, "http")
    slow_disk.set()
    _flush()
    lines = _read(tmp_path, "http").splitlines()
    assert [line.rsplit(" INFO ", 1)[1] for line in lines[:500]] == [f"GET /page/{n}" for n in range(500)]
    assert "with its reason" in lines[500] and lines[-1] == "ValueError: why it failed"
    assert [line.rsplit(" ", 1)[1] for line in _read(tmp_path, "fleet").splitlines()] == [str(n) for n in range(500)]


def test_what_waits_has_a_limit_and_one_line_says_what_is_missing(channels, slow_disk, monkeypatch, capsys):
    tmp_path, _ = channels
    monkeypatch.setattr(lc, "MAX_WAITING", 100)
    http = logging.getLogger("tools.dashboard.server.http")
    for n in range(1000):
        http.info("line %d", n)
    assert len(lc._writer._waiting) <= 100
    assert capsys.readouterr().out.count("the disk is too slow for the logs") == 1
    slow_disk.set()
    _flush()
    http.info("after it")
    _flush()
    written = _read(tmp_path, "http").splitlines()
    missing = [line for line in written if "are missing here" in line]
    kept = len([line for line in written if " line " in line and "missing" not in line])
    assert len(missing) == 1 and f" {1000 - kept} log lines" in missing[0] and written[-1].endswith("after it")
    monkeypatch.setattr(lc, "MAX_WAITING", 10**6)
    monkeypatch.setattr(lc, "MAX_WAITING_CHARS", 50_000)
    slow_disk.clear()
    for n in range(20):
        http.info("x" * 10_000)
    assert lc._writer._chars <= 50_000


def test_a_full_disk_is_said_once_and_again_when_it_is_over(channels, monkeypatch, capsys):
    tmp_path, _ = channels
    http, real, full = logging.getLogger("tools.dashboard.server.http"), lc._File.shouldRollover, [True]

    def should(self, record):
        if full:
            raise OSError(28, "No space left on device")
        return real(self, record)
    monkeypatch.setattr(lc._File, "shouldRollover", should)
    for n in range(50):
        http.info("lost %d", n)
    _flush()
    said = capsys.readouterr()
    assert said.out.count("can't be written to") == 1 and "No space left" in said.out and "Traceback" not in said.err
    full.clear()
    http.info("here again")
    _flush()
    assert capsys.readouterr().out.count("is written to again") == 1 and "here again" in _read(tmp_path, "http")


def _process(tmp_path, body):
    code = ("import logging, os, signal, sys, time\nfrom tools.dashboard import log_channels as lc\nlc.configure()\n"
            "http = logging.getLogger('tools.dashboard.server.http')\n" + body)
    env = {**os.environ, "DASHBOARD_LOG_DIR": str(tmp_path), "DASHBOARD_LOG_CHANNELS": "on",
           "PYTHONPATH": str(Path(lc.__file__).resolve().parents[2])}
    began = time.monotonic()
    done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=40)
    return done, time.monotonic() - began


def test_what_waits_is_written_when_the_process_ends(tmp_path):
    done, _ = _process(tmp_path, "for n in range(3000): http.info('line %d', n)\nlogging.getLogger('uvicorn.error')"
                                 ".info('Finished server process')\n")
    assert done.returncode == 0, done.stderr
    assert len((tmp_path / "http.log").read_text().splitlines()) == 3000
    assert "Finished server process" in (tmp_path / "dashboard.log").read_text()


def test_uvicorns_end_is_written_though_it_kills_itself_right_after(tmp_path):
    """It raises the signal it got once more, so nothing runs at exit."""
    done, _ = _process(tmp_path, "for n in range(3000): http.info('line %d', n)\n"
                                 "logging.getLogger('uvicorn.error').info('Finished server process [%d]', 7)\n"
                                 "signal.signal(signal.SIGTERM, signal.SIG_DFL)\nsignal.raise_signal(signal.SIGTERM)\n")
    assert done.returncode == -15
    assert len((tmp_path / "http.log").read_text().splitlines()) == 3000
    assert "Finished server process [7]" in (tmp_path / "dashboard.log").read_text()


def test_a_process_that_dies_leaves_its_reason_on_stdout(tmp_path):
    done, _ = _process(tmp_path, "http.error('the reason')\nos.kill(os.getpid(), signal.SIGKILL)\n")
    assert done.returncode == -9 and "the reason" in done.stdout


def test_a_stuck_disk_does_not_keep_the_process_from_ending(tmp_path):
    """A pipe nobody reads takes 64 KB and then nothing, as a stuck disk."""
    os.mkfifo(tmp_path / "http.log")
    reader = os.open(tmp_path / "http.log", os.O_RDONLY | os.O_NONBLOCK)
    try:
        done, took = _process(tmp_path, "lc.DRAIN_S = 1.0\nbegan = time.monotonic()\n"
                                        "for n in range(2000): http.info('x' * 200)\n"
                                        "print('went on after', time.monotonic() - began < 1)\n"
                                        "sys.stdout.flush()\n")
    finally:
        os.close(reader)
    assert "went on after True" in done.stdout and done.stdout.count("the disk doesn't take the logs") == 1
    assert took < 15
