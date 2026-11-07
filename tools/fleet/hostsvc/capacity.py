"""Host capacity and admission (bead auto-4w0fb, A5; design
graph://11b8d0f1-4b0 §6.3 "Host capacity rule", §10.2 Contract H).

A new VM is admitted only if all three checks pass, in order; otherwise the
create is refused ``host-at-capacity`` naming the check and the measured
values:

1. **memory**: the lowest ``MemAvailable`` seen in the last 15 minutes,
   minus a 16 GB host reserve, covers the new session's expected memory: the
   90th percentile of what that workspace's sessions actually used on this
   host over the last 7 days (each session's peak), or 1 GB with no history;
2. **cpu**: the 15-minute load average is below the hardware thread count;
3. **disk**: the pool's free space stays above 10% of the pool.

A machine type's memory is only that VM's ceiling (its cgroup), never a
reservation. The constants below change only by a commit. Every measurement
comes from a :class:`Measures`, so the rule is tested with fakes; the live
one reads /proc/meminfo (machine_resources), the load average, each VM's
cgroup as the resource monitor reads a container's (cgroup_sample), and
``zpool``.
"""

from __future__ import annotations

import json
import logging
import math
import os
import threading
import time
from collections import deque
from pathlib import Path

from tools.network.session_grant import MACHINE_TYPES

logger = logging.getLogger(__name__)

RESERVE_MIB = 16 * 1024
MEM_WINDOW_S = 15 * 60
HISTORY_WINDOW_S = 7 * 24 * 3600
PERCENTILE = 90
DEFAULT_EXPECTED_MIB = 1024
POOL_FREE_MIN_PCT = 10.0

HOST_AT_CAPACITY = "host-at-capacity"
HISTORY_UNREADABLE = "capacity-history-unreadable"


class HistoryUnreadable(Exception):
    """The usage history exists and cannot be read: never taken as empty
    (§7), so no admission rests on a history that was lost."""

    def __init__(self, path: str, detail: str):
        super().__init__(f"{path}: {detail}")
        self.path, self.detail = path, detail


class Measures:
    """The live measurements of this host."""

    def __init__(self, run=None, *, pool: str = "data", cgroup_parent: str = "/sys/fs/cgroup/firecracker"):
        self.run = run
        self.pool = pool
        self.cgroup_parent = cgroup_parent

    def mem_available_mib(self) -> int:
        from tools.dashboard import machine_resources

        available = machine_resources._meminfo().get("MemAvailable")
        if available is None:
            raise OSError("MemAvailable not in /proc/meminfo")
        return available // (1024 * 1024)

    def load_15m(self) -> float:
        return os.getloadavg()[2]

    def threads(self) -> int:
        return os.cpu_count() or 1

    def pool_free_pct(self) -> float:
        out = self.run(["zpool", "list", "-Hp", "-o", "size,free", self.pool]).stdout.split()
        size, free = int(out[0]), int(out[1])
        return 100.0 * free / size if size else 0.0

    def vm_memory_mib(self, vmid: str) -> int:
        """A running VM's memory now, as the resource monitor measures a
        container's (cgroup_sample.memory_bytes: usage minus inactive file
        cache). Raises OSError or ValueError when its cgroup cannot be read."""
        from tools.dashboard import cgroup_sample

        return cgroup_sample.memory_bytes(Path(self.cgroup_parent) / vmid) // (1024 * 1024)


def percentile(values: list[int], pct: int = PERCENTILE) -> int:
    """The nearest-rank percentile of *values* (non-empty)."""
    ordered = sorted(values)
    return ordered[max(0, math.ceil(pct / 100 * len(ordered)) - 1)]


class Capacity:
    """The capacity rule over this host's measurements. Usage history (each
    session's peak memory, by workspace) is kept in *state_dir* so a restart
    keeps the 7 days; the 15-minute MemAvailable window is in memory."""

    def __init__(self, measures, *, state_dir: str, clock=time.time):
        self.measures = measures
        self.state_dir = state_dir
        self.clock = clock
        self.lock = threading.Lock()
        self.mem_samples: deque = deque()

    # ---- samples -----------------------------------------------------------
    def _history_path(self) -> str:
        return os.path.join(self.state_dir, "usage.json")

    def _history(self) -> dict:
        """The usage history; {} when there is none yet. Raises
        :class:`HistoryUnreadable` when it exists and does not read."""
        path = self._history_path()
        try:
            with open(path) as f:
                doc = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            raise HistoryUnreadable(path, str(exc)) from None
        if not isinstance(doc, dict):
            raise HistoryUnreadable(path, "not a JSON object")
        return doc

    def _save_history(self, history: dict) -> None:
        os.makedirs(self.state_dir, exist_ok=True)
        tmp = self._history_path() + ".tmp"
        with open(tmp, "w") as f:
            json.dump(history, f, sort_keys=True)
        os.replace(tmp, self._history_path())

    def sample(self, vms: list[dict]) -> None:
        """One sampling pass: MemAvailable, and the memory of each running
        VM (*vms*: ``{session, vmid, workspace}``) into its session's peak."""
        now = self.clock()
        with self.lock:
            self.mem_samples.append((now, self.measures.mem_available_mib()))
            while self.mem_samples and self.mem_samples[0][0] < now - MEM_WINDOW_S:
                self.mem_samples.popleft()
            history = self._history()
            for vm in vms:
                if not vm.get("workspace"):
                    continue
                try:
                    used = self.measures.vm_memory_mib(vm["vmid"])
                except (OSError, ValueError) as exc:
                    logger.error("capacity: memory of VM %s (%s) unreadable, sample "
                                 "skipped: %s", vm["vmid"], vm["session"], exc)
                    continue
                sessions = history.setdefault(vm["workspace"], {})
                seen = sessions.get(vm["session"], {"peak_mib": 0})
                sessions[vm["session"]] = {"peak_mib": max(seen["peak_mib"], used), "at": now}
            for workspace in list(history):
                kept = {s: v for s, v in history[workspace].items()
                        if v["at"] >= now - HISTORY_WINDOW_S}
                if kept:
                    history[workspace] = kept
                else:
                    del history[workspace]
            self._save_history(history)

    def mem_available_min_15m_mib(self) -> int:
        """The lowest MemAvailable in the window, now's reading included."""
        now_value = self.measures.mem_available_mib()
        with self.lock:
            window = [v for t, v in self.mem_samples if t >= self.clock() - MEM_WINDOW_S]
        return min([now_value, *window])

    def expected_mib(self, workspace: str | None) -> int:
        """A session of *workspace*'s expected memory: the p90 of its
        sessions' peaks here over 7 days, or 1 GB with none."""
        # Read first, whatever the workspace: an unreadable history refuses
        # (and shows in status) rather than admitting by default.
        history = self._history()
        if not workspace:
            return DEFAULT_EXPECTED_MIB
        now = self.clock()
        peaks = [v["peak_mib"] for v in history.get(workspace, {}).values()
                 if v["at"] >= now - HISTORY_WINDOW_S]
        return percentile(peaks) if peaks else DEFAULT_EXPECTED_MIB

    # ---- the rule ----------------------------------------------------------
    def usage(self, vms: int) -> dict:
        """The figures of §10.2's ``firecracker.usage``."""
        return {"mem_available_min_15m_mib": self.mem_available_min_15m_mib(),
                "reserve_mib": RESERVE_MIB,
                "load_15m": round(self.measures.load_15m(), 2),
                "threads": self.measures.threads(),
                "pool_free_pct": round(self.measures.pool_free_pct(), 1),
                "vms": vms}

    def check(self, workspace: str | None) -> dict | None:
        """None when a new session of *workspace* is admitted; else the
        refusal: ``{refusal, check, measured, error}``, the first check
        that fails, in order memory, cpu, disk."""
        mem_min = self.mem_available_min_15m_mib()
        try:
            expected = self.expected_mib(workspace)
        except HistoryUnreadable as exc:
            return {"refusal": HISTORY_UNREADABLE, "check": None,
                    "error": f"the usage history {exc.path} cannot be read: {exc.detail}"}
        if mem_min - RESERVE_MIB < expected:
            return _refusal("memory", {"mem_available_min_15m_mib": mem_min,
                                       "reserve_mib": RESERVE_MIB, "expected_mib": expected},
                            f"{mem_min} MiB available at least (15 min) minus the "
                            f"{RESERVE_MIB} MiB reserve does not cover {expected} MiB")
        load, threads = self.measures.load_15m(), self.measures.threads()
        if not load < threads:
            return _refusal("cpu", {"load_15m": round(load, 2), "threads": threads},
                            f"15-minute load {load:.2f} is not below {threads} threads")
        free = self.measures.pool_free_pct()
        if not free > POOL_FREE_MIN_PCT:
            return _refusal("disk", {"pool_free_pct": round(free, 1),
                                     "min_pct": POOL_FREE_MIN_PCT},
                            f"the pool is {free:.1f}% free, not above {POOL_FREE_MIN_PCT}%")
        return None

    def firecracker_status(self, vms: int, workspace: str | None = None) -> dict:
        """§10.2's top-level ``firecracker`` block of the status answer."""
        refusal = self.check(workspace)
        admits = [{**t, "ok": refusal is None, "check": refusal["check"] if refusal else None,
                   **({"refusal": refusal["refusal"]}
                      if refusal and refusal["refusal"] != HOST_AT_CAPACITY else {})}
                  for t in MACHINE_TYPES]
        return {"machine_types": [dict(t) for t in MACHINE_TYPES], "admits": admits,
                "usage": self.usage(vms)}


def _refusal(check: str, measured: dict, detail: str) -> dict:
    return {"refusal": HOST_AT_CAPACITY, "check": check, "measured": measured, "error": detail}
