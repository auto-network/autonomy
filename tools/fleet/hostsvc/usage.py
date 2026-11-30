"""What this host's disk, memory and CPU are used by: ``GET /api/machine/usage``
(auto-6ojyn; design: Design Studio db9b8aab, plan "Host utilization + reclaim").

Every figure is read from its source when asked: the pool from ``zfs list``
and ``zpool list``, host Docker from ``docker system df``, memory from
``/proc/meminfo``, the ZFS ARC's kstats and each VM's cgroup, CPU from
``/proc/stat`` and each VM's ``cpu.stat``. Nothing here is stored; usage
history is kept elsewhere (auto-c6byu).

Attribution, from the start (operator, 2026-11-30): a session's figures carry
its organization (the grant's genesis ``org``), member (``persona_pub``, the
org-scoped persona key, never a display name), session and workspace, all
from the host's session record. Shared consumers (builder and node images,
drives, Docker, the ARC, the host itself) are the host's; workspace images and
folders are their organization's. The caller sees its own organization in
detail and every other organization only as one aggregate.

Disk kinds, by dataset under the pool (vmlife, folder_volumes, fc-vm):

====================  ==========================================  ==========
kind                  datasets                                    owner
====================  ==========================================  ==========
builder_images        data/fc/golden/session-builder-*            host
node_images           data/fc/golden/node-*                       host
workspace_images      data/fc/golden/<genesis>/<workspace>-<id>   org
                      data/fc/golden/<name> (unnamespaced)        host
session_disks         data/fc/session/disk/<disk id>              session
run                   data/fc/session/run/<vmid>                  session
test_node_vms         data/fc/vm/<vm>                             host
folders               data/fc/folders{,-img}/<genesis>/<folder>   org
drives                data/fc/guest/*, data/fc/platform/*         host
docker                data/docker                                 host
other                 the rest of the pool's allocation           host
====================  ==========================================  ==========

Off the pool, on the host's root filesystem: ``source_trees``
(/opt/firecracker/src) and ``spools`` (the transfer objects).
"""

from __future__ import annotations

import os
import re
import shutil
import time
from pathlib import Path

from tools.fleet.hostsvc.vmlife import HOST

GOLDEN = "data/fc/golden"
SESSION_DISK = "data/fc/session/disk"
SESSION_RUN = "data/fc/session/run"
TEST_NODE_VMS = "data/fc/vm"
FOLDERS = ("data/fc/folders", "data/fc/folders-img")
DRIVES = ("data/fc/guest", "data/fc/platform")
DOCKER = "data/docker"
KINDS = ("builder_images", "node_images", "workspace_images", "session_disks", "run",
         "test_node_vms", "folders", "drives", "docker", "other")
#: Directories on the host's root filesystem, by kind.
FILES = {"source_trees": "/opt/firecracker/src",
         "spools": "/var/lib/autonomy-hostsvc/transfer"}
#: ``du`` over the directories is slow on a large tree: read at most this often.
FILES_TTL_S = 300.0
#: CPU rates come from two samples: the previous call's when it is at least
#: this old (and younger than CPU_STALE_S), else one taken this long apart now.
CPU_MIN_S = 1.0
CPU_STALE_S = 300.0
_GENESIS = re.compile(r"^[0-9a-f]{64}$")
_DOCKER_UNITS = {"B": 1, "kB": 10**3, "KB": 10**3, "MB": 10**6, "GB": 10**9, "TB": 10**12}


def classify(name: str) -> tuple[str, str | None, str] | None:
    """``(kind, organization or None, label)`` for an item dataset, or None
    for a dataset that only holds items (a parent) or is not one."""
    parts = name.split("/")
    if name.startswith(GOLDEN + "/"):
        rest = parts[3:]
        if len(rest) == 1:
            if rest[0].startswith("session-builder-"):
                return "builder_images", None, rest[0]
            if rest[0].startswith("node-"):
                return "node_images", None, rest[0]
            if _GENESIS.match(rest[0]):
                return None
            return "workspace_images", None, rest[0]
        if len(rest) == 2 and _GENESIS.match(rest[0]):
            return "workspace_images", rest[0], rest[1]
        return None
    for root, kind in ((SESSION_DISK, "session_disks"), (SESSION_RUN, "run"),
                       (TEST_NODE_VMS, "test_node_vms")):
        if name.startswith(root + "/") and len(parts) == len(root.split("/")) + 1:
            return kind, None, parts[-1]
    for root in FOLDERS:
        if name.startswith(root + "/") and len(parts) == 5 and _GENESIS.match(parts[3]):
            return "folders", parts[3], parts[4]
    for root in DRIVES:
        if name.startswith(root + "/") and len(parts) == 4:
            return "drives", None, parts[-1]
    if name == DOCKER:
        return "docker", None, "docker"
    return None


def docker_bytes(text: str) -> int:
    """``docker system df``'s human size (decimal units, as Docker prints
    them: ``42.14GB``, ``914.8kB``, ``0B``; a reclaimable figure may carry
    ``(29%)``) in bytes."""
    m = re.match(r"^\s*([0-9.]+)\s*([kKMGT]?B)", text or "")
    if not m:
        raise ValueError(f"not a docker size: {text!r}")
    return int(float(m.group(1)) * _DOCKER_UNITS[m.group(2)])


def _empty_kind() -> dict:
    return {"bytes": 0, "count": 0, "items": [], "other_orgs": {"bytes": 0, "count": 0}}


class Usage:
    """The usage report of one host.

    *records* returns ``[(session name, record)]`` for every session with a
    record here (SessionService's); *life* is the VM lifecycle (its ``run``,
    ``status()`` and ``cgroup_parent``); *measures* the capacity Measures
    (its ARC kstats)."""

    def __init__(self, life, records, measures, *, pool: str = "data", clock=time.time,
                 sleep=time.sleep, proc: str = "/proc", root_fs: str = "/opt/firecracker"):
        self.life, self.records, self.measures = life, records, measures
        self.pool, self.clock, self.sleep = pool, clock, sleep
        self.proc, self.root_fs = Path(proc), root_fs
        self._cpu_last: tuple | None = None
        self._files: tuple[float, dict] | None = None

    # ---- the report ------------------------------------------------------
    def report(self, org: str | None) -> dict:
        """The usage of this host as organization *org*'s caller sees it
        (None: every organization is another's)."""
        vms = {vm["session"]: vm for vm in self.life.status() if vm.get("running")}
        records = dict(self.records())
        cpu = self._cpu(vms)
        mem = self._vm_memory(vms)
        datasets = self._datasets()
        disk_ids, vmids = {}, {}
        for name, record in records.items():
            disk_id = ((record.get("grant") or {}).get("disk") or {}).get("session_disk_id")
            if disk_id:
                disk_ids[disk_id] = name
        for name, vm in vms.items():
            vmids[vm["vmid"]] = name

        kinds = {kind: _empty_kind() for kind in KINDS}
        per_session: dict[str, dict] = {}
        classified = 0
        for name, used in datasets.items():
            found = classify(name)
            if found is None:
                continue
            kind, owner, label = found
            classified += used
            session = None
            if kind == "session_disks":
                session = disk_ids.get(label)
            elif kind == "run":
                session = vmids.get(label)
            if session is not None:
                owner = (records[session].get("grant") or {}).get("org")
                per_session.setdefault(session, {})[kind] = used
            entry = kinds[kind]
            entry["bytes"] += used
            entry["count"] += 1
            if owner is not None and owner != org:
                entry["other_orgs"]["bytes"] += used
                entry["other_orgs"]["count"] += 1
                continue
            item = {"name": label, "bytes": used}
            if owner is not None:
                item["org"] = owner
            if session is not None:
                item["session"] = session
            entry["items"].append(item)
        pool = self._pool()
        other = max(0, pool["alloc"] - classified)
        kinds["other"].update(bytes=other, count=1 if other else 0)
        for entry in kinds.values():
            entry["items"].sort(key=lambda i: (-i["bytes"], i["name"]))
        kinds["docker"]["breakdown"] = self._docker()

        sessions, others = [], {"sessions": 0, "running": 0, "vcpu": 0, "mem_mib": 0,
                                "mem_bytes": 0, "cpu_cores": 0.0, "disk_bytes": 0}
        for name, record in sorted(records.items()):
            grant = record.get("grant") or {}
            running = name in vms
            disks = per_session.get(name, {})
            if not running and not disks:
                continue                    # holds nothing on this host
            size = grant.get("size") or {}
            row = {"session": name, "org": grant.get("org"), "persona_pub": grant.get("persona_pub"),
                   "workspace": grant.get("workspace"),
                   "state": "running" if running else ("stopped" if record.get("stopped") else "starting"),
                   "created_at": record.get("created_at"),
                   "vcpu": size.get("vcpu"), "mem_mib": size.get("mem_mib"),
                   "cpu_cores": cpu["vms"].get(name) if running else None,
                   "mem_bytes": mem.get(name) if running else None,
                   "disk": {"session_disk": disks.get("session_disks", 0), "run": disks.get("run", 0)}}
            if row["org"] == org and org is not None:
                sessions.append(row)
                continue
            others["sessions"] += 1
            others["disk_bytes"] += sum(row["disk"].values())
            if running:
                others["running"] += 1
                others["vcpu"] += row["vcpu"] or 0
                others["mem_mib"] += row["mem_mib"] or 0
                others["mem_bytes"] += row["mem_bytes"] or 0
                others["cpu_cores"] += row["cpu_cores"] or 0.0
        others["cpu_cores"] = round(others["cpu_cores"], 2)

        own = [s for s in sessions if s["state"] == "running"]
        meminfo = self._meminfo()
        arc_size, arc_min = self._arc()
        vms_mem = sum(mem.values())
        used = meminfo["MemTotal"] - meminfo["MemAvailable"]
        own_mem = sum(s["mem_bytes"] or 0 for s in own)
        own_cpu = round(sum(s["cpu_cores"] or 0.0 for s in own), 2)
        vms_cpu = sum(cpu["vms"].values())
        return {
            "sampled_at": self.clock(),
            "disk": {"pool": pool, "kinds": kinds, "files": self._files_usage()},
            "memory": {"total_bytes": meminfo["MemTotal"], "available_bytes": meminfo["MemAvailable"],
                       "consumers": {"sessions": own_mem, "other_orgs": others["mem_bytes"],
                                     "arc": arc_size, "host": max(0, used - vms_mem - arc_size)},
                       "arc_reclaimable_bytes": max(0, arc_size - arc_min)},
            "cpu": {"cpus": cpu["cpus"], "interval_s": cpu["interval_s"],
                    "consumers": {"sessions": own_cpu, "other_orgs": others["cpu_cores"],
                                  "host": round(max(0.0, cpu["busy"] - vms_cpu), 2)},
                    "idle": round(max(0.0, cpu["cpus"] - cpu["busy"]), 2)},
            "sessions": sessions,
            "other_orgs": others,
        }

    # ---- disk ------------------------------------------------------------
    def _datasets(self) -> dict[str, int]:
        out = self.life.run(["zfs", "list", "-Hp", "-o", "name,used", "-r", "data/fc"]).stdout
        out += self.life.run(["zfs", "list", "-Hp", "-o", "name,used", DOCKER], check=False).stdout
        rows = {}
        for line in out.splitlines():
            name, _, used = line.partition("\t")
            if used.strip().isdigit():
                rows[name] = int(used)
        return rows

    def _pool(self) -> dict:
        size, alloc, free = self.life.run(
            ["zpool", "list", "-Hp", "-o", "size,alloc,free", self.pool]).stdout.split()
        return {"name": self.pool, "size": int(size), "alloc": int(alloc), "free": int(free)}

    def _docker(self) -> dict | None:
        """Host Docker by type: ``{images|containers|volumes|build_cache:
        {bytes, reclaimable, count}}``, or None where Docker does not answer."""
        r = self.life.run(HOST + ["docker", "system", "df", "--format",
                                  "{{.Type}}\t{{.TotalCount}}\t{{.Size}}\t{{.Reclaimable}}"],
                          check=False)
        if r.returncode != 0:
            return None
        names = {"Images": "images", "Containers": "containers", "Local Volumes": "volumes",
                 "Build Cache": "build_cache"}
        out = {}
        for line in r.stdout.splitlines():
            kind, count, size, reclaimable = line.split("\t")
            if kind in names:
                out[names[kind]] = {"bytes": docker_bytes(size), "reclaimable": docker_bytes(reclaimable),
                                    "count": int(count)}
        return out

    def _files_usage(self) -> dict:
        now = self.clock()
        if self._files is not None and now - self._files[0] < FILES_TTL_S:
            return self._files[1]
        out = {}
        for kind, path in FILES.items():
            r = self.life.run(HOST + ["du", "-sb", path], check=False)
            first = r.stdout.split()
            out[kind] = {"path": path, "bytes": int(first[0]) if r.returncode == 0 and first else None}
        try:
            disk = shutil.disk_usage(self.root_fs)
            root = {"size": disk.total, "free": disk.free}
        except OSError:
            root = None
        out = {"root_fs": root, "kinds": out, "sampled_at": now}
        self._files = (now, out)
        return out

    # ---- memory ----------------------------------------------------------
    def _meminfo(self) -> dict[str, int]:
        from tools.dashboard import machine_resources

        info = machine_resources._meminfo(self.proc / "meminfo")
        return {"MemTotal": info.get("MemTotal", 0), "MemAvailable": info.get("MemAvailable", 0)}

    def _arc(self) -> tuple[int, int]:
        try:
            with open(self.measures.arcstats) as f:
                rows = dict(line.split()[0::2] for line in f.read().splitlines()[2:] if line.strip())
        except FileNotFoundError:
            return 0, 0
        return int(rows["size"]), int(rows["c_min"])

    def _vm_memory(self, vms: dict) -> dict[str, int]:
        from tools.dashboard import cgroup_sample

        out = {}
        for name, vm in vms.items():
            try:
                out[name] = cgroup_sample.memory_bytes(Path(self.life.cgroup_parent) / vm["vmid"])
            except (OSError, ValueError):
                continue
        return out

    # ---- cpu -------------------------------------------------------------
    def _cpu_sample(self, vms: dict) -> tuple:
        from tools.dashboard import cgroup_sample

        fields = (self.proc / "stat").read_text().splitlines()[0].split()[1:]
        ticks = [int(v) for v in fields[:8]]
        total = sum(ticks)
        idle = ticks[3] + ticks[4]               # idle + iowait
        usec = {}
        for name, vm in vms.items():
            try:
                usec[name] = cgroup_sample.read_stat_field(
                    Path(self.life.cgroup_parent) / vm["vmid"] / "cpu.stat", "usage_usec")
            except (OSError, ValueError):
                continue
        return self.clock(), total, total - idle, usec

    def _cpu(self, vms: dict) -> dict:
        """CPU in cores over an interval: ``{cpus, interval_s, busy, vms:
        {session: cores}}``."""
        cpus = os.cpu_count() or 1
        last = self._cpu_last
        if last is None or not CPU_MIN_S <= self.clock() - last[0] <= CPU_STALE_S:
            last = self._cpu_sample(vms)
            self.sleep(CPU_MIN_S)
        now = self._cpu_sample(vms)
        self._cpu_last = now
        wall = max(1e-6, now[0] - last[0])
        total = max(1e-6, now[1] - last[1])
        busy = cpus * (now[2] - last[2]) / total
        per_vm = {}
        for name, usec in now[3].items():
            before = last[3].get(name)
            if usec is not None and before is not None:
                per_vm[name] = round(max(0, usec - before) / 1e6 / wall, 2)
        return {"cpus": cpus, "interval_s": round(wall, 2), "busy": round(busy, 2), "vms": per_vm}
