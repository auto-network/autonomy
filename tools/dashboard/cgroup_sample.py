"""Cgroup memory as the resource monitor measures it, and its sampling
cadences: shared by the dashboard's resource monitor (per container) and the
host service (per session VM: its capacity rule and its resources route), so
both count a session's memory the same way and sample disk on the same
clocks. No imports beyond the standard library: the host
service's image carries this module without the dashboard's stores."""

from __future__ import annotations

import os
from pathlib import Path


def default_cpu_interval() -> float:
    """The resource monitor's CPU and RAM sampling cadence in seconds
    (``RESOURCE_CPU_INTERVAL``, default 6)."""
    return float(os.environ.get("RESOURCE_CPU_INTERVAL", "6"))


#: The fast disk class's clocks, (young interval, old interval) in seconds,
#: and the age below which a session is young: the resource monitor's run-dir
#: components and a session VM's zvols are measured on these.
DISK_FAST_CADENCE = (60.0, 300.0)
DISK_YOUNG_AGE_S = 30 * 60.0


def read_first_int(path: Path) -> int:
    return int(path.read_text().split()[0])


def read_stat_field(path: Path, key: str) -> int | None:
    for line in path.read_text().splitlines():
        k, _, v = line.partition(" ")
        if k == key:
            return int(v)
    return None


def memory_bytes(mem_dir: Path, *, v2: bool = True) -> int:
    """A cgroup's memory, with parity with ``docker stats``: usage minus
    inactive file cache, so a session doing heavy file IO does not read as a
    memory hog. Raises OSError or ValueError when the cgroup cannot be read."""
    if v2:
        usage = read_first_int(mem_dir / "memory.current")
        inactive = read_stat_field(mem_dir / "memory.stat", "inactive_file") or 0
    else:
        usage = read_first_int(mem_dir / "memory.usage_in_bytes")
        inactive = read_stat_field(mem_dir / "memory.stat", "total_inactive_file") or 0
    return max(0, usage - inactive)
