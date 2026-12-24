"""Whether this computer restarted since the dashboard last looked, and which
sessions ran until then.

The kernel's boot id is kept beside this machine's dashboard.db. When it is
another one at the start, the sessions the dashboard still has as running
ended with the computer. The old id stays there until each of them is decided,
so a dashboard that ends in between knows it the next time too.

Known is only what can be known. Under WSL and in the virtual machine of Docker
Desktop or OrbStack that id is the virtual machine's, which also restarts by
itself: there nothing is said of the computer.
"""
from __future__ import annotations

import logging
import platform
from pathlib import Path

logger = logging.getLogger(__name__)
VIRTUAL = ("microsoft", "wsl", "linuxkit", "orbstack")
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


def boot_id() -> str:
    """This computer's, "" where it isn't the computer's own or can't be read."""
    if any(x in platform.uname().release.lower() for x in VIRTUAL):
        return ""
    try:
        return BOOT_ID.read_text().strip()
    except OSError:
        return ""


class Restart:
    """One for a dashboard.db, for the life of the process. *kept*: the file
    with the last boot id. *running*: the sessions on record as running now."""

    def __init__(self, kept: Path, running: set[str]) -> None:
        self._kept, self._before, self._now = kept, set(), boot_id()
        if not self._now:
            return
        try:
            last = self._kept.read_text().strip()
        except OSError:
            last = ""
        if last and last != self._now:
            self._before = set(running)
        self._write()

    def ended(self, name: str) -> bool:
        """Whether the session *name*, found gone, ended because the computer restarted."""
        known = name in self._before
        self.decided(name)
        return known

    def decided(self, name: str) -> None:
        if name in self._before:
            self._before.discard(name)
            self._write()

    def _write(self) -> None:
        if self._before:
            return
        try:
            self._kept.write_text(self._now + "\n")
        except OSError:
            logger.warning("the boot id of this computer can't be kept", exc_info=True)


_LOOKS: dict[str, Restart] = {}


def look() -> Restart:
    """The one of the open dashboard.db. The first call compares; it has to come
    before any session is started or marked as ended (session_monitor, mark_dead)."""
    from tools.dashboard.dao import dashboard_db

    conn = dashboard_db.get_conn()
    beside = conn.execute("PRAGMA database_list").fetchone()[2] or ""
    if beside not in _LOOKS:
        # Those that are looked after here: each of them is found gone, or alive. One that
        # nobody decides would keep the old id, and a later end would be laid to this restart.
        running = {r[0] for r in conn.execute(
            "SELECT tmux_name FROM tmux_sessions WHERE state='ACTIVE' AND COALESCE(backend, '') != ?"
            " AND type NOT IN ('dispatch', 'librarian', 'agentic')", (dashboard_db.BACKEND_MICROVM,))}
        _LOOKS[beside] = Restart(Path(beside or "/nonexistent/x").parent / "computer_boot.state", running)
    return _LOOKS[beside]
