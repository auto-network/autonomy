"""Follows files without the kernel's help, for as long as it gives none.

Linux allows 128 inotify instances for each user, all their programs together.
A dashboard that got none showed no new line of any transcript until its next
restart (auto-2sah9). :class:`Looker` takes the place of ``INotify`` then: the
same calls and the same events, found by looking. The session monitor asks it
once a second and goes back to an instance when one is free.
"""

from __future__ import annotations

import errno
import os
import threading
from typing import NamedTuple

# Linux's own numbers (inotify(7)), also where inotify_simple is not installed.
MODIFY, CREATE, IGNORED = 0x2, 0x100, 0x8000


class Event(NamedTuple):
    wd: int
    mask: int
    cookie: int
    name: str


class _Watch:
    """Holds what it watches open: the number of a file that is deleted goes
    to the next new one, and a transcript replaced under its name would pass
    for the old one."""

    def __init__(self, path: str, mask: int) -> None:
        self.path, self.mask = path, mask
        self.fd = os.open(path, getattr(os, "O_PATH", os.O_RDONLY) | os.O_CLOEXEC)
        try:
            st = os.fstat(self.fd)
            self.inode = (st.st_dev, st.st_ino)
            self.seen = (st.st_size, st.st_mtime_ns)
            self.names = self.listing() if mask & CREATE else {}
        except OSError:
            os.close(self.fd)
            raise

    def listing(self) -> dict[str, int]:
        with os.scandir(self.path) as entries:
            return {e.name: e.inode() for e in entries}

    def look(self, wd: int) -> list[Event]:
        """What happened since the last look; IGNORED when what was watched
        is gone, as the kernel says it."""
        try:
            st = os.stat(self.path)
            if (st.st_dev, st.st_ino) != self.inode:
                return [Event(wd, IGNORED, 0, "")]
            if self.mask & CREATE:
                before, self.names = self.names, self.listing()
                return [Event(wd, CREATE, 0, name) for name, inode in self.names.items()
                        if before.get(name) != inode]
        except OSError:
            return [Event(wd, IGNORED, 0, "")]
        before, self.seen = self.seen, (st.st_size, st.st_mtime_ns)
        return [Event(wd, MODIFY, 0, "")] if before != self.seen else []


class Looker:
    """``INotify`` as the session monitor uses it, except that :meth:`read`
    never waits: it looks now. One watch is for MODIFY of a file or for CREATE
    in a directory."""

    def __init__(self) -> None:
        self._watches: dict[int, _Watch] = {}
        self._last_wd = 0
        self._lock = threading.Lock()       # read() runs in a thread
        self.closed = False

    def add_watch(self, path, mask: int) -> int:
        watch = _Watch(os.fspath(path), int(mask))
        with self._lock:
            for wd, known in self._watches.items():
                if known.inode == watch.inode:      # one number for each inode
                    os.close(watch.fd)
                    return wd
            self._last_wd += 1
            self._watches[self._last_wd] = watch
            return self._last_wd

    def rm_watch(self, wd: int) -> None:
        with self._lock:
            watch = self._watches.pop(wd, None)
        if watch is None:
            raise OSError(errno.EINVAL, os.strerror(errno.EINVAL))
        os.close(watch.fd)

    def read(self, timeout=None) -> list[Event]:
        with self._lock:
            # Files first: of a file replaced under its name the end is told
            # before the beginning, as the kernel does.
            watches = sorted(self._watches.items(), key=lambda w: bool(w[1].mask & CREATE))
            events = [event for wd, watch in watches for event in watch.look(wd)]
            for event in events:
                if event.mask & IGNORED:
                    os.close(self._watches.pop(event.wd).fd)
            return events

    def close(self) -> None:
        with self._lock:
            for watch in self._watches.values():
                os.close(watch.fd)
            self._watches.clear()
            self.closed = True
