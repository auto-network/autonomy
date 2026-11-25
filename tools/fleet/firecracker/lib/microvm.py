"""Start and stop one Firecracker microVM under the jailer: the one lifecycle
implementation on an SJC Firecracker host.

Two callers describe their VMs as a `Spec` and hand it to `Host`:

- fc-vm (bin/fc-vm): node and test-node VMs, jail vm<idx>, unit fc-vm<idx>, a
  kept ZFS clone as the only disk, a bridge port on fcbr0 or a routed fctn tap;
- the host service's session VMs (tools/fleet/hostsvc/vmlife.py): jail and
  unit fcs-<slot>, three disks, a read-only drive per shared folder and the
  writable slot, a routed fcs tap.

A VM is: a tap (deleted first if one is left over), the jail
<jail_base>/firecracker/<jail_id>/root holding the kernel, one block-device
node per drive, vm.json and, once Firecracker runs, its vsock socket v.sock;
and Firecracker under the jailer in a transient host systemd unit, as uid/gid
`uid`, with cgroup v2 cpu.max at the vCPU count and memory.max at the guest's
memory plus MEM_OVERHEAD_MIB. Disks are ZFS zvols the caller has created;
their device nodes are found after `udevadm settle`. A running VM's drive can
be pointed at another zvol with `Host.patch_drive` (Firecracker's
PATCH /drives/{id} over the jail's api.sock); Firecracker cannot add a drive to
a running VM, so every drive is attached at boot.

`host` prefixes every command that must run in the host's own namespaces: empty
for fc-vm, which runs on the host; nsenter into PID 1 for the host-service
container, so that Firecracker lives outside the container's cgroup and
process group.

Standard library only: installed as /opt/firecracker/lib/microvm.py beside
fc-vm, which runs on the host's own python3.
"""
from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
import stat
import subprocess
import time
from dataclasses import dataclass

JAIL_BASE = "/srv/jailer"
CGROUP_PARENT = "/sys/fs/cgroup/firecracker"
FC_DIR = "/opt/firecracker/current"
KERNEL = "/opt/firecracker/kernels/vmlinux-current"
MEM_OVERHEAD_MIB = 256   # memory.max headroom over the guest's memory (fc-vm's formula)
#: Destinations no guest may reach, one list with bin/fc-net-up (private-ranges).
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "private-ranges")) as _f:
    PRIVATE_RANGES = tuple(line.strip() for line in _f if line.strip() and not line.startswith("#"))


class HostError(Exception):
    """A typed refusal: `code` is a stable token, `detail` says what was seen."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Drive:
    drive_id: str        # also the device node's name in the jail
    dataset: str         # the zvol, created by the caller
    cache_type: str      # Firecracker's "Unsafe" or "Writeback", always explicit
    root: bool = False
    read_only: bool = False   # Firecracker's is_read_only: the guest cannot write it


@dataclass(frozen=True)
class Net:
    tap: str
    guest_ip: str
    gateway: str
    prefix: int
    mac: str
    bridge: str | None = None   # None: a routed tap holding gateway/prefix, IPv6 off

    @property
    def netmask(self) -> str:
        bits = (0xFFFFFFFF << (32 - self.prefix)) & 0xFFFFFFFF
        return ".".join(str((bits >> s) & 0xFF) for s in (24, 16, 8, 0))


@dataclass(frozen=True)
class Spec:
    jail_id: str
    unit: str            # systemd unit name, without .service
    uid: int
    vcpu: int
    mem_mib: int
    drives: tuple
    net: Net
    cid: int
    hostname: str


def boot_args(spec: Spec) -> str:
    n = spec.net
    return (f"console=ttyS0 reboot=k panic=1 pci=off "
            f"ip={n.guest_ip}::{n.gateway}:{n.netmask}:{spec.hostname}:eth0:off "
            f"init=/sbin/fc-init fc_name={spec.hostname}")


def vm_config(spec: Spec) -> dict:
    """Firecracker's --config-file, with paths inside the jail."""
    return {
        "boot-source": {"kernel_image_path": "/vmlinux", "boot_args": boot_args(spec)},
        "drives": [{"drive_id": d.drive_id, "path_on_host": f"/{d.drive_id}", "is_root_device": d.root,
                    "is_read_only": d.read_only, "cache_type": d.cache_type} for d in spec.drives],
        "machine-config": {"vcpu_count": spec.vcpu, "mem_size_mib": spec.mem_mib},
        "network-interfaces": [{"iface_id": "eth0", "guest_mac": spec.net.mac,
                                "host_dev_name": spec.net.tap}],
        "vsock": {"guest_cid": spec.cid, "uds_path": "/v.sock"},
    }


def jailer_argv(spec: Spec, host=(), fc_dir: str = FC_DIR) -> list:
    """The command that starts the VM: a transient host systemd unit running the jailer."""
    return list(host) + [
        "systemd-run", "--quiet", "--unit", spec.unit, "--collect", "-p", "KillMode=mixed",
        f"{fc_dir}/jailer", "--id", spec.jail_id, "--exec-file", f"{fc_dir}/firecracker",
        "--uid", str(spec.uid), "--gid", str(spec.uid),
        "--chroot-base-dir", JAIL_BASE, "--cgroup-version", "2",
        "--cgroup", f"cpu.max={spec.vcpu * 100000} 100000",
        "--cgroup", f"memory.max={(spec.mem_mib + MEM_OVERHEAD_MIB) * 1048576}",
        "--", "--config-file", "/vm.json", "--api-sock", "/api.sock",
    ]


def _run(argv, check=True):
    return subprocess.run(argv, capture_output=True, text=True, check=check)


# A deliberate copy of tools/dashboard/service_gateway.UnixHTTPConnection:
# this module is installed standalone in /opt/firecracker/lib and runs on the
# host's own python3, standard library only (install.sh:44), so it cannot
# import service_gateway; and service_gateway cannot import from an
# install-only path.
class _UnixHTTPConnection(http.client.HTTPConnection):
    """HTTP over a Unix socket: Firecracker's API socket."""

    def __init__(self, path):
        super().__init__("localhost")
        self._path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.connect(self._path)


class Host:
    """Boot and halt VMs on this host. Every command goes through `self.run`."""

    def __init__(self, run=_run, host=(), jail_base=JAIL_BASE, cgroup_parent=CGROUP_PARENT,
                 kernel=KERNEL, fc_dir=FC_DIR, sleep=time.sleep):
        self.run = run
        self.host = list(host)
        self.jail_base = jail_base
        self.cgroup_parent = cgroup_parent
        self.kernel = kernel
        self.fc_dir = fc_dir
        self.sleep = sleep

    # ---- probes ------------------------------------------------------------
    def jail_dir(self, jail_id) -> str:
        return os.path.join(self.jail_base, "firecracker", jail_id)

    def vsock_path(self, jail_id) -> str:
        return os.path.join(self.jail_dir(jail_id), "root", "v.sock")

    def api_sock_path(self, jail_id) -> str:
        return os.path.join(self.jail_dir(jail_id), "root", "api.sock")

    def active(self, unit) -> bool:
        r = self.run(self.host + ["systemctl", "is-active", "--quiet", f"{unit}.service"], check=False)
        return r.returncode == 0

    def tap_exists(self, tap) -> bool:
        return self.run(["ip", "link", "show", tap], check=False).returncode == 0

    def cgroup_dir(self, jail_id) -> str:
        return os.path.join(self.cgroup_parent, jail_id)

    def firecracker_pid(self, jail_id) -> int | None:
        """Firecracker's pid, from the VM's cgroup (root's), never from the
        jail's firecracker.pid, which the jailed uid can rewrite."""
        try:
            with open(os.path.join(self.cgroup_dir(jail_id), "cgroup.procs")) as f:
                pids = [int(p) for p in f.read().split()]
        except (OSError, ValueError):
            return None
        return pids[0] if pids else None

    def leftovers(self, spec: Spec) -> list:
        """What a halted VM must not leave behind; empty means clean."""
        found = []
        if self.active(spec.unit):
            found.append(f"unit {spec.unit}.service active")
        if self.tap_exists(spec.net.tap):
            found.append(f"tap {spec.net.tap}")
        if os.path.exists(self.jail_dir(spec.jail_id)):
            found.append(f"jail {self.jail_dir(spec.jail_id)}")
        if os.path.exists(os.path.join(self.cgroup_parent, spec.jail_id)):
            found.append(f"cgroup {self.cgroup_parent}/{spec.jail_id}")
        return found

    # ---- device helpers (overridden in tests) --------------------------------
    def _device(self, dataset) -> tuple:
        path = f"/dev/zvol/{dataset}"
        try:
            st = os.stat(path)
        except FileNotFoundError:
            raise HostError("disk-unavailable", f"{path} not present after udevadm settle") from None
        if not stat.S_ISBLK(st.st_mode):
            raise HostError("disk-unavailable", f"{path} is not a block device")
        return os.major(st.st_rdev), os.minor(st.st_rdev)

    def _mknod(self, path, major, minor, uid):
        os.mknod(path, 0o600 | stat.S_IFBLK, os.makedev(major, minor))
        os.chown(path, uid, uid)

    def _install_kernel(self, dst, uid):
        shutil.copyfile(os.path.realpath(self.kernel), dst)
        os.chown(dst, uid, uid)

    def _node_device(self, path) -> tuple:
        st = os.stat(path)
        return os.major(st.st_rdev), os.minor(st.st_rdev)

    def _write_config(self, path, cfg, uid):
        with open(path, "w") as f:
            json.dump(cfg, f)
        os.chown(path, uid, uid)

    def _api(self, sock, method, path, body) -> tuple:
        """One request to Firecracker's API socket: (status, response text)."""
        conn = _UnixHTTPConnection(sock)
        try:
            conn.request(method, path, body=None if body is None else json.dumps(body),
                         headers={"Content-Type": "application/json", "Accept": "application/json"})
            resp = conn.getresponse()
            return resp.status, resp.read().decode("utf-8", "replace")
        finally:
            conn.close()

    # ---- boot and halt ---------------------------------------------------------
    def boot(self, spec: Spec):
        """Tap, jail and unit for *spec*, whose disks already exist. Raises
        CalledProcessError or HostError; the caller decides whether to halt."""
        z, n = self.run, spec.net
        if self.tap_exists(n.tap):
            z(["ip", "link", "del", n.tap])
        z(["ip", "tuntap", "add", "dev", n.tap, "mode", "tap", "user", str(spec.uid), "group", str(spec.uid)])
        if n.bridge:
            z(["ip", "link", "set", n.tap, "master", n.bridge])
            z(["bridge", "link", "set", "dev", n.tap, "isolated", "on"])
        else:
            z(["sysctl", "-qw", f"net.ipv6.conf.{n.tap}.disable_ipv6=1"])
            z(["ip", "addr", "add", f"{n.gateway}/{n.prefix}", "dev", n.tap])
        z(["ip", "link", "set", n.tap, "up"])

        z(self.host + ["udevadm", "settle"])
        shutil.rmtree(self.jail_dir(spec.jail_id), ignore_errors=True)
        jail = os.path.join(self.jail_dir(spec.jail_id), "root")
        os.makedirs(jail)
        self._install_kernel(os.path.join(jail, "vmlinux"), spec.uid)
        for d in spec.drives:
            major, minor = self._device(d.dataset)
            self._mknod(os.path.join(jail, d.drive_id), major, minor, spec.uid)
        self._write_config(os.path.join(jail, "vm.json"), vm_config(spec), spec.uid)
        z(jailer_argv(spec, self.host, self.fc_dir))

    def patch_drive(self, jail_id, drive_id, path_on_host, *, dataset, uid):
        """Point the running VM's drive *drive_id* at the zvol *dataset*: its
        device node is made in the jail as *path_on_host* (one name at the
        jail's root, as boot() makes them; an existing node of that name is
        replaced), then PATCH /drives/{drive_id} over <jail>/root/api.sock.
        The guest sees the new backing and capacity; the drive keeps the
        read-only flag and cache mode it booted with. Raises HostError."""
        name = path_on_host[1:] if path_on_host.startswith("/") else ""
        if not name or "/" in name or name in (".", "..") or "\0" in name:
            raise HostError("patch-drive-failed", f"path_on_host {path_on_host!r} is not one name at the jail root")
        self.run(self.host + ["udevadm", "settle"])
        major, minor = self._device(dataset)
        node = os.path.join(self.jail_dir(jail_id), "root", name)
        try:
            os.unlink(node)
        except FileNotFoundError:
            pass
        self._mknod(node, major, minor, uid)
        try:
            status, text = self._api(self.api_sock_path(jail_id), "PATCH", f"/drives/{drive_id}",
                                     {"drive_id": drive_id, "path_on_host": path_on_host})
        except OSError as e:
            raise HostError("patch-drive-failed", f"{jail_id} api.sock: {e}") from e
        if status != 204:
            raise HostError("patch-drive-failed", f"PATCH /drives/{drive_id} -> {status} {text.strip()}")

    def drive_path(self, jail_id, drive_id) -> str | None:
        """The path in the jail that Firecracker's drive *drive_id* is backed
        by now, from GET /vm/config over <jail>/root/api.sock (a PATCH that
        failed leaves the earlier one). None when there is no such drive.
        Raises HostError."""
        try:
            status, text = self._api(self.api_sock_path(jail_id), "GET", "/vm/config", None)
        except OSError as e:
            raise HostError("vm-config-unreadable", f"{jail_id} api.sock: {e}") from e
        if status != 200:
            raise HostError("vm-config-unreadable", f"GET /vm/config -> {status} {text.strip()}")
        try:
            drives = json.loads(text).get("drives") or []
        except (ValueError, AttributeError) as e:
            raise HostError("vm-config-unreadable", f"GET /vm/config: {e}") from e
        return next((d.get("path_on_host") for d in drives if d.get("drive_id") == drive_id), None)

    def drive_backed_by(self, jail_id, drive_id, path_on_host, dataset) -> bool:
        """Whether *drive_id* is backed by the zvol *dataset* at
        *path_on_host*: Firecracker reports that path for it, and the node
        there is *dataset*'s device (the stat boot() makes nodes from)."""
        if self.drive_path(jail_id, drive_id) != path_on_host:
            return False
        node = os.path.join(self.jail_dir(jail_id), "root", path_on_host.lstrip("/"))
        try:
            return self._node_device(node) == self._device(dataset)
        except (FileNotFoundError, HostError):
            return False

    def halt(self, spec: Spec):
        """Stop the VM and remove its tap, jail and cgroup; its disks are the
        caller's. Tolerates any part being absent."""
        self.run(self.host + ["systemctl", "stop", f"{spec.unit}.service"], check=False)
        # The jailer moves Firecracker into the VM's own cgroup, outside the
        # unit's: end every process in it (cgroup v2's cgroup.kill), then wait
        # for it to empty. No pid is taken from inside the jail.
        cg = self.cgroup_dir(spec.jail_id)
        if os.path.isdir(cg):
            try:
                with open(os.path.join(cg, "cgroup.kill"), "w") as f:
                    f.write("1")
            except OSError:
                pass       # leftovers() reports a cgroup that stays busy
            for _ in range(50):
                if self.firecracker_pid(spec.jail_id) is None:
                    break
                self.sleep(0.1)
        self.run(self.host + ["systemctl", "reset-failed", f"{spec.unit}.service"], check=False)
        if self.tap_exists(spec.net.tap):
            self.run(["ip", "link", "del", spec.net.tap], check=False)
        shutil.rmtree(self.jail_dir(spec.jail_id), ignore_errors=True)
        try:
            os.rmdir(os.path.join(self.cgroup_parent, spec.jail_id))
        except OSError:
            pass   # absent, or still busy: leftovers() reports the latter
