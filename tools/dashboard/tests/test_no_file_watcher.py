"""No inotify instance is free: transcripts are followed all the same
(auto-2sah9). A user has 128 for all their programs; a dashboard that started
without one showed no new line until its next restart."""
import asyncio
import errno
import logging
import os
import time
from unittest.mock import patch

import pytest

from tools.dashboard import file_looker
from tools.dashboard import session_monitor as sm
from tools.dashboard.event_bus import EventBus
from tools.dashboard.tests.test_inotify_tailer import (  # noqa: F401 — setup_env is a fixture
    _insert_session, _make_assistant_entry, _parse_jsonl_entry, _write_jsonl_entry, setup_env)

INotify = pytest.importorskip("inotify_simple").INotify


def _none_free(times=None):
    """A stand-in for _new_inotify that refuses *times* times, else always."""
    left = [times]

    def new():
        if left[0] is None or left[0] > 0:
            left[0] = left[0] and left[0] - 1
            raise OSError(errno.EMFILE, os.strerror(errno.EMFILE))
        return INotify(nonblocking=True)
    return staticmethod(new)


async def _shown(bus_queue, text: str) -> float:
    """Seconds until the page is sent a message with *text*."""
    begun = time.monotonic()
    while True:
        topic, data, _seq = await asyncio.wait_for(bus_queue.get(), timeout=10)
        if topic == "session:messages" and text in str(data["entries"]):
            return time.monotonic() - begun


def _following(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if "file watcher" in r.getMessage()]


@pytest.mark.asyncio
async def test_a_new_line_is_shown_within_two_seconds_with_and_without_a_watcher(
        setup_env, monkeypatch, caplog):  # noqa: F811
    tmp_path, db_path = setup_env
    directory = tmp_path / "sessions"
    directory.mkdir()
    transcript = directory / "one.jsonl"
    transcript.touch()
    _insert_session(db_path, "auto-one", str(transcript), str(directory))
    monkeypatch.setattr(sm, "_INOTIFY_RETRY_S", 1.0)
    monkeypatch.setattr(sm.SessionMonitor, "_new_inotify", _none_free(3))
    monitor, bus = sm.SessionMonitor(), EventBus()
    with patch.object(sm.SessionMonitor, "_check_tmux", staticmethod(lambda name: True)), \
            caplog.at_level(logging.WARNING):
        await monitor.start(event_bus=bus, entry_parser=_parse_jsonl_entry)
        queue = bus.subscribe()
        try:
            assert isinstance(monitor._inotify, file_looker.Looker)
            _write_jsonl_entry(transcript, _make_assistant_entry("while there is none"))
            assert await _shown(queue, "while there is none") < 2
            assert len(_following(caplog)) == 1             # however often it asks

            for _ in range(200):
                if isinstance(monitor._inotify, INotify):
                    break
                # Never a moment in which a line is lost, the change included.
                _write_jsonl_entry(transcript, _make_assistant_entry(f"line {_}."))
                assert await _shown(queue, f"line {_}.") < 2
            assert isinstance(monitor._inotify, INotify)
            _write_jsonl_entry(transcript, _make_assistant_entry("and watched again"))
            assert await _shown(queue, "and watched again") < 2
            assert [m.split(" (")[0].split(" after")[0] for m in _following(caplog)] == [
                "session_monitor: no file watcher", "session_monitor: file watcher back"]
        finally:
            await monitor.stop()


def _watching(monitor, tmp_path, count=3):
    """*monitor* follows *count* files, each in its own directory."""
    files = []
    for i in range(count):
        file = tmp_path / f"d{i}" / "s.jsonl"
        file.parent.mkdir()
        file.write_text("{}\n")
        monitor._add_file_watch(f"auto-{i}", str(file))
        monitor._add_dir_watch(f"auto-{i}", str(file.parent))
        files.append(file)
    return files


def _told(monitor, events) -> set:
    """Who is told what: numbers mean nothing outside one watcher."""
    out = set()
    for e in events:
        if e.mask & file_looker.MODIFY:
            out |= {("line", s[1]) for s in
                    monitor._inode_watches[monitor._wd_to_inode[e.wd]]["subscribers"]}
        if e.mask & file_looker.CREATE:
            out |= {("file", s, e.name) for s in monitor._dir_wd_sessions[e.wd]}
    return out


@pytest.fixture
def looking(setup_env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(sm.SessionMonitor, "_new_inotify", _none_free())
    monitor = sm.SessionMonitor()
    monitor._init_inotify()
    yield monitor
    monitor._close_inotify()


def test_what_is_written_during_the_change_is_told_afterwards(looking, tmp_path):
    files = _watching(looking, tmp_path)
    looking._inotify.read()
    with files[1].open("a") as f:
        f.write("{}\n")
    (files[2].parent / "new.jsonl").write_text("{}")
    looking._move_watches(INotify(nonblocking=True))
    assert _told(looking, looking._take_moved_events()) == {
        ("line", "auto-1"), ("file", "auto-2", "new.jsonl")}
    with files[0].open("a") as f:
        f.write("{}\n")
    assert _told(looking, looking._inotify.read(timeout=1000)) == {("line", "auto-0")}


def test_a_change_that_fails_half_way_changes_nothing(looking, tmp_path):
    class Refuses(INotify):
        given = 0

        def add_watch(self, path, mask):
            self.given += 1
            if self.given > 2:
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            return super().add_watch(path, mask)

    files, before = _watching(looking, tmp_path), looking._inotify
    looking._inotify.read()
    target = Refuses(nonblocking=True)
    with pytest.raises(OSError):
        looking._move_watches(target)
    assert looking._inotify is before and target.closed
    for f in files:
        f.write_text("{}\n{}\n")
    assert _told(looking, looking._inotify.read()) == {("line", f"auto-{i}") for i in range(3)}


def test_when_the_kernel_has_no_more_watches_everything_is_looked_at(
        setup_env, tmp_path, monkeypatch, caplog):  # noqa: F811
    """The other limit: an instance, but no watch for one more file."""
    monitor = sm.SessionMonitor()
    monitor._init_inotify()
    assert isinstance(monitor._inotify, INotify)
    real, given = INotify.add_watch, []

    def add_watch(self, path, mask):
        given.append(path)
        if len(given) > 3:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        return real(self, path, mask)
    monkeypatch.setattr(INotify, "add_watch", add_watch)
    files = _watching(monitor, tmp_path)
    assert isinstance(monitor._inotify, file_looker.Looker)
    monitor._inotify.read()
    for f in files:
        f.write_text("{}\n{}\n")
    assert _told(monitor, monitor._inotify.read()) == {("line", f"auto-{i}") for i in range(3)}
    assert "no more file watches" in caplog.text
    monitor._close_inotify()


def _what_it_tells(watcher, directory) -> list:
    """The events *watcher* reports for a transcript's life, step by step."""
    directory.mkdir()
    file, other = directory / "a.jsonl", directory / "b.jsonl"
    file.write_text("1\n")
    assert watcher.add_watch(str(file), file_looker.MODIFY) == 1
    assert watcher.add_watch(str(directory), file_looker.CREATE) == 2
    assert watcher.add_watch(str(file), file_looker.MODIFY) == 1    # one number for one file

    def told():
        return sorted({(e.wd, e.mask & 0xFFFF, e.name) for e in watcher.read(timeout=0)})
    steps = []
    with file.open("a") as f:
        f.write("2\n")
    steps.append(told())
    other.write_text("")
    (directory / "sub").mkdir()
    steps.append(told())
    other.unlink()
    file.unlink()                               # compaction: replaced under its name, at once
    file.write_text("new\n")
    steps.append(told())
    watcher.close()
    return steps


def test_a_looker_tells_what_the_kernel_tells(tmp_path):
    # Each its own files: one that holds a file open changes what the other sees.
    looked = _what_it_tells(file_looker.Looker(), tmp_path / "looker")
    assert looked == _what_it_tells(INotify(nonblocking=True), tmp_path / "kernel")
    assert looked == [
        [(1, file_looker.MODIFY, "")],
        [(2, file_looker.CREATE, "b.jsonl"), (2, file_looker.CREATE, "sub")],
        [(1, file_looker.IGNORED, ""), (2, file_looker.CREATE, "a.jsonl")]]


def test_a_looker_gives_back_every_file_it_held_open(tmp_path):
    before = len(os.listdir("/proc/self/fd"))
    looker = file_looker.Looker()
    for i in range(4):
        (tmp_path / f"{i}").write_text("")
        looker.add_watch(tmp_path / f"{i}", file_looker.MODIFY)
        looker.add_watch(tmp_path / f"{i}", file_looker.MODIFY)
    assert len(os.listdir("/proc/self/fd")) == before + 4
    looker.rm_watch(1)
    (tmp_path / "1").unlink()
    looker.read()
    assert len(os.listdir("/proc/self/fd")) == before + 2
    with pytest.raises(OSError):
        looker.rm_watch(1)
    looker.close()
    assert len(os.listdir("/proc/self/fd")) == before


def test_without_inotify_simple_it_looks_and_asks_for_nothing(setup_env, monkeypatch, caplog):  # noqa: F811
    monkeypatch.setattr(sm, "_HAS_INOTIFY", False)
    monitor = sm.SessionMonitor()
    monitor._init_inotify()
    assert monitor._use_inotify and isinstance(monitor._inotify, file_looker.Looker)
    assert "not installed" in caplog.text
