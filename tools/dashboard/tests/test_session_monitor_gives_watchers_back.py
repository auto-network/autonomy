"""A stopped session monitor gives its inotify instance back: a user has 128
for all their sessions and dashboards (2026-12-23: a test run used them up)."""
import gc
import os

import pytest

from tools.dashboard.session_monitor import SessionMonitor


def _instances() -> int:
    n = 0
    for fd in os.listdir("/proc/self/fd"):
        try:
            n += os.readlink(f"/proc/self/fd/{fd}") == "anon_inode:inotify"
        except OSError:
            continue
    return n


def test_an_app_that_was_started_and_stopped_holds_none(test_app):
    from starlette.testclient import TestClient
    gc.collect()                                # what earlier tests in this process left behind
    before = _instances()
    for _ in range(3):
        with TestClient(test_app):
            assert _instances() == before + 1
        assert _instances() == before


def test_a_second_start_takes_the_place_of_the_first_and_watches_anew(test_app, tmp_path):
    mon, before = SessionMonitor(), _instances()
    mon._init_inotify()
    assert mon._use_inotify, "test requires real inotify_simple"
    (tmp_path / "a").mkdir()
    mon._add_dir_watch("auto-one", str(tmp_path / "a"))
    first = mon._inotify
    assert mon._dir_path_to_wd
    mon._init_inotify()
    assert _instances() == before + 1 and first.closed
    assert str(tmp_path / "a") not in mon._dir_path_to_wd      # else it would count as watched, by nobody
    mon._add_dir_watch("auto-one", str(tmp_path / "a"))
    (tmp_path / "a" / "x.jsonl").write_text("{}")
    assert [e.name for e in mon._inotify.read(timeout=1000)] == ["x.jsonl"]
    mon._close_inotify()
    mon._close_inotify()
    assert _instances() == before and not mon._use_inotify


@pytest.mark.parametrize("what", ["_add_file_watch", "_add_dir_watch"])
def test_a_stopped_monitor_takes_a_late_registration_quietly(tmp_path, what):
    mon = SessionMonitor()
    mon._init_inotify()
    mon._close_inotify()
    path = tmp_path / "s.jsonl"
    path.write_text("{}")
    getattr(mon, what)("auto-one", str(path if "file" in what else tmp_path))
