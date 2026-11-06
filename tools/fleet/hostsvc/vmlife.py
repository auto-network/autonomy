"""Session VM lifecycle for the host service (work breakdown A3).

The fc-vm script's logic, as the host service's own code. A session VM has:

- a root disk: a ZFS clone of the golden image's @base snapshot (/dev/vda);
- a session disk: a sparse zvol keyed by the grant's session_disk_id, created
  on first start and kept across stops (/dev/vdb);
- a scratch disk: a sparse zvol created empty at every start (/dev/vdc);
- a tap with its own routed /30 in 10.201.0.0/16, confined by fc-net-up's
  fcs+ rules to the internet (design §11 P5);
- Firecracker under the jailer, as uid 30000+slot, with cgroup CPU and memory
  limits;
- one vsock Unix socket inside its jail (<jail>/v.sock) and a guest CID unique
  on this host: the socket a connection arrives on is the VM's identity
  (design §10.3).

Firecracker runs as a transient systemd unit on the host (started through
nsenter into PID 1's mount namespace), so it lives outside the host-service
container's process group and cgroup: restarting or updating the container
leaves every VM running (§11 P10).

Stop removes the VM, its tap, jail, cgroup, root clone and scratch disk, and
keeps only the session disk (§11 P13).

ZFS: every zvol is created with volblocksize=16K (ZFS 2.1.5 defaults to 8K)
and primarycache=metadata (the guest caches its own data). Clones inherit
volblocksize from the golden, so a golden that is not 16K is refused.
Drive cache: Writeback for the root and session disks (guest flushes reach
ZFS), Unsafe for the scratch disk, which is discarded at every stop.

Machine-local state (which VM runs in which slot) is a JSON file per VM in
STATE_DIR. It is a fact about processes on this box, never replicated.
"""
from __future__ import annotations

import fcntl
import ipaddress
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass

POOL_ROOT = "data/fc/session"
DISK_ROOT = f"{POOL_ROOT}/disk"
RUN_ROOT = f"{POOL_ROOT}/run"
GOLDEN_ROOT = "data/fc/golden"
JAIL_BASE = "/srv/jailer"
STATE_DIR = "/var/lib/autonomy-hostsvc/vms"
LOCK_FILE = "/var/lib/autonomy-hostsvc/lock"
CGROUP_PARENT = "/sys/fs/cgroup/firecracker"
FC_DIR = "/opt/firecracker/current"
KERNEL_DEFAULT = "/opt/firecracker/kernels/vmlinux-current"
HOST = ["nsenter", "--target", "1", "--mount", "--"]  # host systemd, outside our cgroup

SESSION_NET = ipaddress.IPv4Network("10.201.0.0/16")
MAX_SLOTS = SESSION_NET.num_addresses // 4
CID_BASE = 10000   # fc-vm's node VMs all use CID 3; session VMs get 10000+slot
UID_BASE = 30000   # fc-vm uses 20000+idx (idx <= 1127)
VOLBLOCKSIZE = 16384
VOLBLOCKSIZE_ARG = "16K"
MEM_OVERHEAD_MIB = 256

SESSION_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
GOLDEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
DISK_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class HostError(Exception):
    """A typed refusal: `code` is a stable token, `detail` says what was seen."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Slot:
    n: int

    @property
    def vmid(self) -> str:
        return f"fcs-{self.n}"

    @property
    def tap(self) -> str:
        return f"fcs{self.n}"

    @property
    def cid(self) -> int:
        return CID_BASE + self.n

    @property
    def uid(self) -> int:
        return UID_BASE + self.n

    @property
    def host_ip(self) -> str:
        return str(SESSION_NET.network_address + self.n * 4 + 1)

    @property
    def guest_ip(self) -> str:
        return str(SESSION_NET.network_address + self.n * 4 + 2)

    @property
    def mac(self) -> str:
        return "06:00:0a:c9:%02x:%02x" % (self.n // 256, self.n % 256)


def validate_start(session, golden, vcpu, mem_mib, session_gib, session_disk_id, scratch_gib):
    if not SESSION_RE.match(session or ""):
        raise HostError("bad-request", f"session name {session!r}")
    if not GOLDEN_RE.match(golden or ""):
        raise HostError("bad-request", f"golden name {golden!r}")
    if not DISK_ID_RE.match(session_disk_id or ""):
        raise HostError("bad-request", f"session_disk_id {session_disk_id!r} is not a lowercase uuid")
    for name, v, lo, hi in (("vcpu", vcpu, 1, 32), ("mem_mib", mem_mib, 128, 262144),
                            ("session_gib", session_gib, 1, 4096), ("scratch_gib", scratch_gib, 1, 4096)):
        if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
            raise HostError("bad-request", f"{name}={v!r} outside {lo}..{hi}")


def boot_args(slot: Slot, session: str) -> str:
    return (f"console=ttyS0 reboot=k panic=1 pci=off "
            f"ip={slot.guest_ip}::{slot.host_ip}:255.255.255.252:{slot.vmid}:eth0:off "
            f"init=/sbin/fc-init fc_name={session}")


def vm_config(slot: Slot, session: str, vcpu: int, mem_mib: int) -> dict:
    """Firecracker's --config-file, with paths inside the jail."""
    return {
        "boot-source": {"kernel_image_path": "/vmlinux", "boot_args": boot_args(slot, session)},
        "drives": [
            {"drive_id": "rootfs", "path_on_host": "/rootfs", "is_root_device": True,
             "is_read_only": False, "cache_type": "Writeback"},
            {"drive_id": "session", "path_on_host": "/session", "is_root_device": False,
             "is_read_only": False, "cache_type": "Writeback"},
            {"drive_id": "scratch", "path_on_host": "/scratch", "is_root_device": False,
             "is_read_only": False, "cache_type": "Unsafe"},
        ],
        "machine-config": {"vcpu_count": vcpu, "mem_size_mib": mem_mib},
        "network-interfaces": [{"iface_id": "eth0", "guest_mac": slot.mac, "host_dev_name": slot.tap}],
        "vsock": {"guest_cid": slot.cid, "uds_path": "/v.sock"},
    }


def jailer_argv(slot: Slot, vcpu: int, mem_mib: int, fc_dir: str = FC_DIR) -> list[str]:
    """The host-side command: a transient systemd unit running the jailer."""
    return HOST + [
        "systemd-run", "--quiet", "--unit", slot.vmid, "--collect",
        "-p", "KillMode=mixed",
        f"{fc_dir}/jailer", "--id", slot.vmid, "--exec-file", f"{fc_dir}/firecracker",
        "--uid", str(slot.uid), "--gid", str(slot.uid),
        "--chroot-base-dir", JAIL_BASE, "--cgroup-version", "2",
        "--cgroup", f"cpu.max={vcpu * 100000} 100000",
        "--cgroup", f"memory.max={(mem_mib + MEM_OVERHEAD_MIB) * 1048576}",
        "--", "--config-file", "/vm.json", "--api-sock", "/api.sock",
    ]


def _run(argv, check=True):
    return subprocess.run(argv, capture_output=True, text=True, check=check)


class Lifecycle:
    """Start and stop session VMs. Every host action goes through `self.run`."""

    def __init__(self, run=_run, state_dir=STATE_DIR, lock_file=LOCK_FILE, jail_base=JAIL_BASE,
                 cgroup_parent=CGROUP_PARENT, sleep=time.sleep):
        self.run = run
        self.state_dir = state_dir
        self.lock_file = lock_file
        self.jail_base = jail_base
        self.cgroup_parent = cgroup_parent
        self.sleep = sleep

    # ---- state ---------------------------------------------------------
    @contextmanager
    def locked(self):
        os.makedirs(os.path.dirname(self.lock_file), exist_ok=True)
        with open(self.lock_file, "a") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def _state_path(self, vmid):
        return os.path.join(self.state_dir, f"{vmid}.json")

    def records(self) -> list[dict]:
        out = []
        if os.path.isdir(self.state_dir):
            for name in sorted(os.listdir(self.state_dir)):
                if name.endswith(".json"):
                    with open(os.path.join(self.state_dir, name)) as f:
                        out.append(json.load(f))
        return out

    def _write_state(self, rec):
        os.makedirs(self.state_dir, exist_ok=True)
        tmp = self._state_path(rec["vmid"]) + ".tmp"
        with open(tmp, "w") as f:
            json.dump(rec, f, indent=1, sort_keys=True)
        os.replace(tmp, self._state_path(rec["vmid"]))

    def find(self, session) -> dict | None:
        return next((r for r in self.records() if r["session"] == session), None)

    def jail_dir(self, slot: Slot):
        return os.path.join(self.jail_base, "firecracker", slot.vmid)

    # ---- probes ----------------------------------------------------------
    def _exists(self, dataset) -> bool:
        return self.run(["zfs", "list", "-H", "-o", "name", dataset], check=False).returncode == 0

    def _zget(self, prop, dataset) -> str:
        return self.run(["zfs", "get", "-Hp", "-o", "value", prop, dataset]).stdout.strip()

    def unit_active(self, slot: Slot) -> bool:
        r = self.run(HOST + ["systemctl", "is-active", "--quiet", f"{slot.vmid}.service"], check=False)
        return r.returncode == 0

    def _tap_exists(self, slot: Slot) -> bool:
        return self.run(["ip", "link", "show", slot.tap], check=False).returncode == 0

    def leftovers(self, slot: Slot) -> list[str]:
        """Everything a stopped VM must not leave behind; empty means clean."""
        found = []
        if self.unit_active(slot):
            found.append(f"unit {slot.vmid}.service active")
        if self._tap_exists(slot):
            found.append(f"tap {slot.tap}")
        if os.path.exists(self.jail_dir(slot)):
            found.append(f"jail {self.jail_dir(slot)}")
        if os.path.exists(os.path.join(self.cgroup_parent, slot.vmid)):
            found.append(f"cgroup {self.cgroup_parent}/{slot.vmid}")
        if self._exists(f"{RUN_ROOT}/{slot.vmid}"):
            found.append(f"dataset {RUN_ROOT}/{slot.vmid}")
        if os.path.exists(self._state_path(slot.vmid)):
            found.append(f"state {self._state_path(slot.vmid)}")
        return found

    def _free_slot(self) -> Slot:
        used = {r["slot"] for r in self.records()}
        for n in range(MAX_SLOTS):
            if n in used:
                continue
            s = Slot(n)
            if not self.leftovers(s):
                return s
        raise HostError("no-slot", f"all {MAX_SLOTS} slots in use")

    def check_network(self, slot: Slot | None = None):
        """Fail closed: never start a VM whose tap the isolation rules do not cover."""
        for chain, rule in (("FC-IN", ["-i", "fcs+", "-j", "DROP"]),
                            ("FC-FWD", ["-i", "fcs+", "-j", "DROP"]),
                            ("FC-FWD", ["-o", "fcs+", "-j", "DROP"])):
            if self.run(["iptables", "-C", chain] + rule, check=False).returncode != 0:
                raise HostError("network-rules-missing", f"{chain} {' '.join(rule)} (run fc-net-up)")

    # ---- device helpers (overridden in tests) ------------------------------
    def _device(self, dataset) -> tuple[int, int]:
        path = f"/dev/zvol/{dataset}"
        for _ in range(100):
            if os.path.exists(path):
                st = os.stat(path)
                if stat.S_ISBLK(st.st_mode):
                    return os.major(st.st_rdev), os.minor(st.st_rdev)
            self.sleep(0.1)
        raise HostError("disk-unavailable", f"{path} did not appear")

    def _mknod(self, path, major, minor, uid):
        os.mknod(path, 0o600 | stat.S_IFBLK, os.makedev(major, minor))
        os.chown(path, uid, uid)

    def _install_kernel(self, src, dst, uid):
        shutil.copyfile(os.path.realpath(src), dst)
        os.chown(dst, uid, uid)

    def _write_config(self, path, cfg, uid):
        with open(path, "w") as f:
            json.dump(cfg, f)
        os.chown(path, uid, uid)

    def _firecracker_pid(self, slot: Slot) -> int | None:
        try:
            with open(os.path.join(self.jail_dir(slot), "root", "firecracker.pid")) as f:
                return int(f.read().strip())
        except (OSError, ValueError):
            return None

    def _alive(self, pid) -> bool:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False
        except PermissionError:
            return True

    # ---- start -------------------------------------------------------------
    def start(self, *, session, golden, vcpu, mem_mib, session_gib, session_disk_id, scratch_gib,
              kernel=KERNEL_DEFAULT) -> dict:
        validate_start(session, golden, vcpu, mem_mib, session_gib, session_disk_id, scratch_gib)
        with self.locked():
            existing = self.find(session)
            if existing:
                if self.unit_active(Slot(existing["slot"])):
                    return {**existing, "already_running": True}
                self._teardown(Slot(existing["slot"]))  # a VM that died: clear it, start fresh
            for r in self.records():
                if r["session_disk_id"] == session_disk_id:
                    raise HostError("session-disk-in-use", f"{session_disk_id} is attached to {r['session']}")
            golden_ds = f"{GOLDEN_ROOT}/{golden}"
            if not self._exists(f"{golden_ds}@base"):
                raise HostError("image-unavailable", f"{golden_ds}@base")
            vbs = self._zget("volblocksize", golden_ds)
            if vbs != str(VOLBLOCKSIZE):
                raise HostError("image-unavailable", f"{golden_ds} volblocksize {vbs}, need {VOLBLOCKSIZE}")
            self.check_network()
            slot = self._free_slot()
            rec = {
                "session": session, "vmid": slot.vmid, "slot": slot.n, "cid": slot.cid, "uid": slot.uid,
                "tap": slot.tap, "host_ip": slot.host_ip, "guest_ip": slot.guest_ip, "golden": golden,
                "vcpu": vcpu, "mem_mib": mem_mib, "session_disk_id": session_disk_id,
                "session_gib": session_gib, "scratch_gib": scratch_gib,
                "disks": {"root": f"{RUN_ROOT}/{slot.vmid}/root",
                          "session": f"{DISK_ROOT}/{session_disk_id}",
                          "scratch": f"{RUN_ROOT}/{slot.vmid}/scratch"},
                "vsock": os.path.join(self.jail_dir(slot), "root", "v.sock"),
                "unit": f"{slot.vmid}.service", "started_at": time.time(),
            }
            self._write_state(rec)
            try:
                self._prepare_and_boot(slot, rec, golden_ds, kernel)
            except Exception as e:
                self._teardown(slot)
                if isinstance(e, HostError):
                    raise
                if isinstance(e, subprocess.CalledProcessError):
                    raise HostError("start-failed", f"{' '.join(e.cmd)}: {(e.stderr or '').strip()}") from e
                raise HostError("start-failed", repr(e)) from e
            return rec

    def _prepare_and_boot(self, slot: Slot, rec, golden_ds, kernel):
        z = self.run
        mc = ["-o", "primarycache=metadata"]
        zvol = ["-s", "-o", f"volblocksize={VOLBLOCKSIZE_ARG}"] + mc
        for ds in (POOL_ROOT, DISK_ROOT, RUN_ROOT):
            if not self._exists(ds):
                z(["zfs", "create", "-p", "-o", "mountpoint=none", "-o", "canmount=off"] + mc + [ds])
        z(["zfs", "create", "-o", "mountpoint=none", "-o", "canmount=off"] + mc + [f"{RUN_ROOT}/{slot.vmid}"])
        z(["zfs", "clone"] + mc + [f"{golden_ds}@base", rec["disks"]["root"]])
        if not self._exists(rec["disks"]["session"]):
            z(["zfs", "create"] + zvol + ["-V", f"{rec['session_gib']}G", rec["disks"]["session"]])
        z(["zfs", "create"] + zvol + ["-V", f"{rec['scratch_gib']}G", rec["disks"]["scratch"]])

        z(["ip", "tuntap", "add", "dev", slot.tap, "mode", "tap", "user", str(slot.uid), "group", str(slot.uid)])
        z(["sysctl", "-qw", f"net.ipv6.conf.{slot.tap}.disable_ipv6=1"])
        z(["ip", "addr", "add", f"{slot.host_ip}/30", "dev", slot.tap])
        z(["ip", "link", "set", slot.tap, "up"])

        jail = os.path.join(self.jail_dir(slot), "root")
        os.makedirs(jail)
        self._install_kernel(kernel, os.path.join(jail, "vmlinux"), slot.uid)
        for name, ds in (("rootfs", rec["disks"]["root"]), ("session", rec["disks"]["session"]),
                         ("scratch", rec["disks"]["scratch"])):
            major, minor = self._device(ds)
            self._mknod(os.path.join(jail, name), major, minor, slot.uid)
        self._write_config(os.path.join(jail, "vm.json"),
                           vm_config(slot, rec["session"], rec["vcpu"], rec["mem_mib"]), slot.uid)
        z(jailer_argv(slot, rec["vcpu"], rec["mem_mib"]))

    # ---- stop --------------------------------------------------------------
    def stop(self, session) -> dict:
        with self.locked():
            rec = self.find(session)
            if not rec:
                raise HostError("no-such-session", session)
            slot = Slot(rec["slot"])
            self._teardown(slot)
            left = self.leftovers(slot)
            if left:
                raise HostError("stop-incomplete", "; ".join(left))
            return {"session": session, "vmid": slot.vmid, "stopped": True,
                    "kept": rec["disks"]["session"]}

    def _teardown(self, slot: Slot):
        """Remove everything but the session disk. Tolerates any part being absent."""
        pid = self._firecracker_pid(slot)
        self.run(HOST + ["systemctl", "stop", f"{slot.vmid}.service"], check=False)
        if pid:
            # The jailer moves Firecracker into its own cgroup; make sure it is gone.
            for sig, wait in ((signal.SIGTERM, 50), (signal.SIGKILL, 50)):
                if not self._alive(pid):
                    break
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    break
                for _ in range(wait):
                    if not self._alive(pid):
                        break
                    self.sleep(0.1)
        self.run(HOST + ["systemctl", "reset-failed", f"{slot.vmid}.service"], check=False)
        self.run(["ip", "link", "del", slot.tap], check=False)
        shutil.rmtree(self.jail_dir(slot), ignore_errors=True)
        try:
            os.rmdir(os.path.join(self.cgroup_parent, slot.vmid))
        except FileNotFoundError:
            pass
        except OSError:
            pass  # reported by leftovers()
        run_ds = f"{RUN_ROOT}/{slot.vmid}"
        for _ in range(20):  # the zvols can stay busy for a moment after Firecracker exits
            if not self._exists(run_ds):
                break
            if self.run(["zfs", "destroy", "-r", run_ds], check=False).returncode == 0:
                break
            self.sleep(0.25)
        try:
            os.unlink(self._state_path(slot.vmid))
        except FileNotFoundError:
            pass

    # ---- inventory -----------------------------------------------------------
    def status(self) -> list[dict]:
        out = []
        for r in self.records():
            slot = Slot(r["slot"])
            out.append({**r, "running": self.unit_active(slot), "firecracker_pid": self._firecracker_pid(slot)})
        return out

    def stray(self) -> list[str]:
        """Host-service artifacts on this host that no state file accounts for."""
        known = {r["vmid"] for r in self.records()}
        found = []
        links = self.run(["ip", "-o", "link", "show"], check=False).stdout
        for m in re.finditer(r"^\d+: (fcs\d+)[:@]", links, re.M):
            if f"fcs-{m.group(1)[3:]}" not in known:
                found.append(f"tap {m.group(1)}")
        jails = os.path.join(self.jail_base, "firecracker")
        if os.path.isdir(jails):
            found += [f"jail {n}" for n in sorted(os.listdir(jails))
                      if n.startswith("fcs-") and n not in known]
        if self._exists(RUN_ROOT):
            for ds in self.run(["zfs", "list", "-H", "-o", "name", "-d", "1", RUN_ROOT]).stdout.split():
                if ds != RUN_ROOT and ds.rsplit("/", 1)[1] not in known:
                    found.append(f"dataset {ds}")
        units = self.run(HOST + ["systemctl", "list-units", "--all", "--plain", "--no-legend", "fcs-*"],
                         check=False).stdout
        for line in units.splitlines():
            u = line.split()[0] if line.split() else ""
            if u.endswith(".service") and u[:-8] not in known:
                found.append(f"unit {u}")
        return found
