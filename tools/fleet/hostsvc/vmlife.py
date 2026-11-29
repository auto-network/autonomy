"""Session VM lifecycle for the host service (work breakdown A3).

The VM itself (tap, jail, device nodes, Firecracker under the jailer in a host
systemd unit) is started and stopped by tools/fleet/firecracker/lib/microvm.py,
the one Firecracker lifecycle on the host; fc-vm is its other caller. This
module adds what a session VM has beyond that:

- a root disk: a ZFS clone of the golden image's @base snapshot (/dev/vda);
- a session disk: a sparse zvol keyed by the grant's session_disk_id, created
  on first start and kept across stops (/dev/vdb);
- a scratch disk: a sparse zvol created empty at every start (/dev/vdc);
- the guest drive (/dev/vdd), read-only: the host's installed guest agent,
  idkit and session init (/opt/firecracker/guest) as squashfs, named by their
  content hash and made once; the golden's fc-init-stub mounts it and runs the
  session init from it, so a guest change rebuilds no golden;
- the platform drive (/dev/vde), read-only: the platform's files at the commit
  this host runs (its checkout), as squashfs, made once per commit; mounted at
  /workspace/repo when the launch asks for the platform (start_sequence), as a
  container gets the platform snapshot there, instead of shipping the files in
  every launch bundle;
- one read-only drive per shared folder the create request declares
  (graph://e76eed17-f80 §8.2), in declared order from /dev/vdf: the folder's
  current version image when the host holds one (`folder_image`), else an
  empty read-only placeholder zvol made at this start (a session always
  starts);
- the writable slot (drive "slot", not the network slot below): an empty
  64 MiB zvol made at every start, the last drive. On a
  lease grant the writer's copy is swapped in with microvm.Host.patch_drive
  and swapped back on release (Firecracker cannot add a drive to a running VM);
- a slot: a tap with its own routed /30 in 10.201.0.0/16, confined by
  fc-net-up's fcs+ rules to the internet (design §11 P5), uid 30000+slot, and a
  guest CID unique on this host, 10000+slot. The VM's vsock socket in its jail
  is its identity (design §10.3).

Firecracker's unit is started through nsenter into PID 1's mount namespace, so
it lives outside the host-service container's process group and cgroup:
restarting or updating the container leaves every VM running (§11 P10).

Stop removes the VM, its tap, jail, cgroup, root clone, scratch disk,
placeholders and slot, and keeps only the session disk (§11 P13). A folder's
version image is not the VM's: it is never destroyed here.

Machine-local state (which VM runs in which slot) is a JSON file per VM in
STATE_DIR. It is a fact about processes on this box, never replicated.
"""
from __future__ import annotations

import fcntl
import hashlib
import ipaddress
import json
import logging
import os
import subprocess
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass

from tools.fleet.firecracker.lib import microvm
from tools.fleet.firecracker.lib.microvm import HostError  # noqa: F401  (callers import it from here)

POOL_ROOT = "data/fc/session"
DISK_ROOT = f"{POOL_ROOT}/disk"
RUN_ROOT = f"{POOL_ROOT}/run"
GOLDEN_ROOT = "data/fc/golden"
STATE_DIR = "/var/lib/autonomy-hostsvc/vms"
LOCK_FILE = "/var/lib/autonomy-hostsvc/lock"
logger = logging.getLogger(__name__)
HOST = ["nsenter", "--target", "1", "--mount", "--"]  # host systemd, outside our cgroup

SESSION_NET = ipaddress.IPv4Network("10.201.0.0/16")
MAX_SLOTS = SESSION_NET.num_addresses // 4
CID_BASE = 10000   # fc-vm's node VMs all use CID 3; session VMs get 10000+slot
UID_BASE = 30000   # fc-vm uses 20000+idx (idx <= 1127)
VOLBLOCKSIZE = 16384
VOLBLOCKSIZE_ARG = "16K"
MEM_OVERHEAD_MIB = microvm.MEM_OVERHEAD_MIB
SLOT_SIZE = "64M"          # the empty writable slot (R2)
PLACEHOLDER_SIZE = "1M"    # an empty read-only folder drive: no image held yet
GUEST_DIR = "/opt/firecracker/guest"   # what install.sh installs: agent, idkit, inits
GUEST_ROOT = "data/fc/guest"           # the guest drives, data/fc/guest/g-<hash16>
GUEST_SIZE = "64M"
PLATFORM_CHECKOUT = "/opt/firecracker/checkout"   # the platform at the commit this host runs
PLATFORM_ROOT = "data/fc/platform"                 # the platform drives, data/fc/platform/p-<commit12>
PLATFORM_SIZE = "512M"
PLATFORM_MARKER = ".platform-commit"
ZVOL_DEV = "/dev/zvol"                             # a zvol's device, ZVOL_DEV/<dataset>


def guest_tree_hash(root: str) -> str:
    """sha256 of the guest tree's files: each relative path and its bytes,
    in path order (compiled caches left out)."""
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for name in sorted(filenames):
            path = os.path.join(dirpath, name)
            h.update(os.path.relpath(path, root).encode() + b"\0")
            with open(path, "rb") as f:
                h.update(f.read())
            h.update(b"\0")
    return h.hexdigest()


def guest_device(index: int) -> str:
    """The guest's name for the virtio block device at drive *index*
    (vda, ..., vdz, vdaa, ...): Firecracker attaches drives in order."""
    name = ""
    index += 1
    while index:
        index, r = divmod(index - 1, 26)
        name = chr(ord("a") + r) + name
    return f"vd{name}"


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

    def spec(self, rec=None) -> microvm.Spec:
        """The microVM: drives with explicit cache modes (Writeback for the
        root and session disks, so guest flushes reach ZFS; Unsafe for the
        scratch disk, which is new at every start, and for the read-only
        folder drives, which take no writes; Writeback for the slot, which
        backs a writer's copy), a routed /30 tap, its own CID. Order:
        root, session, scratch, the guest drive, the platform drive, one
        read-only drive per folder, the slot."""
        rec = rec or {}
        disks = rec.get("disks", {})
        drives = [microvm.Drive("rootfs", disks.get("root", ""), "Writeback", root=True),
                  microvm.Drive("session", disks.get("session", ""), "Writeback"),
                  microvm.Drive("scratch", disks.get("scratch", ""), "Unsafe")]
        if disks.get("guest"):
            drives.append(microvm.Drive("guest", disks["guest"], "Unsafe", read_only=True))
        if disks.get("platform"):
            drives.append(microvm.Drive("platform", disks["platform"], "Unsafe", read_only=True))
        drives += [microvm.Drive(f["drive_id"], f["dataset"], "Unsafe", read_only=True)
                   for f in rec.get("folders", [])]
        if disks.get("slot"):
            drives.append(microvm.Drive("slot", disks["slot"], "Writeback"))
        return microvm.Spec(
            jail_id=self.vmid, unit=self.vmid, uid=self.uid,
            vcpu=rec.get("vcpu", 1), mem_mib=rec.get("mem_mib", 128),
            drives=tuple(drives),
            net=microvm.Net(self.tap, self.guest_ip, self.host_ip, 30, self.mac),
            cid=self.cid, hostname=self.vmid)


class Lifecycle:
    """Start and stop session VMs: the disks and the slot record here, the
    microVM itself through microvm.Host. Every host action goes through `self.run`."""

    def __init__(self, run=microvm._run, state_dir=STATE_DIR, lock_file=LOCK_FILE,
                 jail_base=microvm.JAIL_BASE, cgroup_parent=microvm.CGROUP_PARENT, sleep=time.sleep,
                 fc: microvm.Host | None = None, folder_image=None, folders_released=None):
        self.run = run
        # (org, folder_id) -> the folder's current version image as
        # {dataset, generation, manifest_sha256}, or None when the host holds
        # none (the folder volumes, E5.5). The drive records the generation
        # and manifest it was attached with (auto-rwlxn).
        self.folder_image = folder_image or (lambda org, folder_id: None)
        # Called with a stopped VM's folder drives, once its record is gone:
        # the folder volumes (E5.5) destroy an old version's image no VM
        # attaches any more (graph://e76eed17-f80 §8.1.4).
        self.folders_released = folders_released or (lambda folders: None)
        self.state_dir = state_dir
        self.lock_file = lock_file
        self.cgroup_parent = cgroup_parent
        self.sleep = sleep
        self.fc = fc or microvm.Host(run=run, host=HOST, jail_base=jail_base,
                                     cgroup_parent=cgroup_parent, sleep=sleep)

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

    def _load(self) -> tuple[list[dict], list[dict]]:
        """(records, unreadable): a state file that does not parse is set
        aside, logged and reported as its own VM's failure, never everyone's."""
        good, bad = [], []
        if os.path.isdir(self.state_dir):
            for name in sorted(os.listdir(self.state_dir)):
                if not name.endswith(".json"):
                    continue
                path = os.path.join(self.state_dir, name)
                try:
                    with open(path) as f:
                        rec = json.load(f)
                    if not isinstance(rec, dict):
                        raise ValueError("not an object")
                    good.append(rec)
                except FileNotFoundError:
                    continue                # removed meanwhile
                except (OSError, ValueError) as exc:
                    logger.warning("hostsvc: unreadable VM state file %s: %s", path, exc)
                    bad.append({"vmid": name[:-5], "session": None, "running": False,
                                "failed": "state-file-unreadable", "reason": f"{path}: {exc}"})
        return good, bad

    def records(self) -> list[dict]:
        return self._load()[0]

    def _write_state(self, rec):
        os.makedirs(self.state_dir, exist_ok=True)
        tmp = f"{self._state_path(rec['vmid'])}.{os.getpid()}.{threading.get_ident()}.tmp"
        with open(tmp, "w") as f:
            json.dump(rec, f, indent=1, sort_keys=True)
        os.replace(tmp, self._state_path(rec["vmid"]))

    def find(self, session) -> dict | None:
        return next((r for r in self.records() if r["session"] == session), None)

    def jail_dir(self, slot: Slot):
        return self.fc.jail_dir(slot.vmid)

    # ---- probes ----------------------------------------------------------
    def _exists(self, dataset) -> bool:
        return self.run(["zfs", "list", "-H", "-o", "name", dataset], check=False).returncode == 0

    def _zget(self, prop, dataset) -> str:
        return self.run(["zfs", "get", "-Hp", "-o", "value", prop, dataset]).stdout.strip()

    def unit_active(self, slot: Slot) -> bool:
        return self.fc.active(slot.vmid)

    def running(self, session) -> bool:
        """Whether *session*'s Firecracker unit is active."""
        rec = self.find(session)
        return rec is not None and self.unit_active(Slot(rec["slot"]))

    def leftovers(self, slot: Slot) -> list[str]:
        """Everything a stopped VM must not leave behind; empty means clean."""
        found = self.fc.leftovers(slot.spec())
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

    def check_network(self):
        """Fail closed: never start a VM whose tap the isolation rules do not cover."""
        nonlocal_ = ["-m", "addrtype", "!", "--dst-type", "LOCAL", "-j", "DROP"]
        rules = [("filter", "FC-IN", ["-i", "fcs+", "-j", "DROP"]),
                 ("filter", "FC-FWD", ["-o", "fcs+", "-j", "DROP"]),
                 ("filter", "FC-FWD", ["-i", "fcs+", "-j", "DROP"]),
                 # Where Tailscale's chains cannot come first (fc-net-up).
                 ("raw", "PREROUTING", ["-j", "FC-RAW"]),
                 ("raw", "FC-RAW", ["-i", "fcs+", "-m", "rpfilter", "--invert", "-j", "DROP"]),
                 ("mangle", "PREROUTING", ["-j", "FC-LOCAL"]),
                 ("mangle", "FC-LOCAL", ["-i", "fcs+", "-m", "addrtype", "--dst-type", "LOCAL", "-m", "conntrack",
                                         "!", "--ctstate", "RELATED,ESTABLISHED", "-j", "DROP"])]
        for d in microvm.PRIVATE_RANGES:
            rules += [("filter", "FC-FWD", ["-i", "fcs+", "-d", d, "-j", "DROP"]),
                      ("raw", "FC-RAW", ["-i", "fcs+", "-d", d] + nonlocal_)]
        for table, chain, rule in rules:
            if self.run(["iptables", "-t", table, "-C", chain] + rule, check=False).returncode != 0:
                raise HostError("network-rules-missing", f"{table} {chain} {' '.join(rule)} (run fc-net-up)")

    # ---- start -------------------------------------------------------------
    def start(self, *, session, golden, vcpu, mem_mib, session_gib, session_disk_id, scratch_gib,
              folders=None, platform: "str | None" = None, resume: bool = False) -> dict:
        """Values come from a verified launch grant (session_grant checks the
        session name, disk id and image formats, and the machine type); each
        reaches a command only as one argv element, never through a shell.
        *folders* is the create request's mount plan, ``[{org, folder_id,
        path, working_path}]``: one read-only drive each, after scratch.
        *platform* is where the launch wants the platform drive mounted
        (launch.json ``platform.mount``), or None."""
        folders = list(folders or [])
        with self.locked():
            existing = self.find(session)
            if existing:
                if self.unit_active(Slot(existing["slot"])):
                    return {**existing, "already_running": True}
                # A VM that died: clear it, start fresh.
                if not self._teardown(Slot(existing["slot"]), existing):
                    raise HostError("start-failed", "the previous VM's root clone or scratch disk could not be destroyed")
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
            guest = self.guest_drive()
            platform_ds = self.platform_drive()
            slot = self._free_slot()
            rec = {
                "session": session, "vmid": slot.vmid, "slot": slot.n, "cid": slot.cid, "uid": slot.uid,
                "tap": slot.tap, "host_ip": slot.host_ip, "guest_ip": slot.guest_ip, "golden": golden,
                "vcpu": vcpu, "mem_mib": mem_mib, "session_disk_id": session_disk_id,
                "session_gib": session_gib, "scratch_gib": scratch_gib,
                "disks": {"root": f"{RUN_ROOT}/{slot.vmid}/root",
                          "session": f"{DISK_ROOT}/{session_disk_id}",
                          "scratch": f"{RUN_ROOT}/{slot.vmid}/scratch",
                          "guest": guest,
                          "platform": platform_ds,
                          "slot": f"{RUN_ROOT}/{slot.vmid}/slot"},
                "folders": self._folder_drives(slot, folders),
                **({"platform": {"device": guest_device(4), "path": platform}} if platform else {}),
                "vsock": self.fc.vsock_path(slot.vmid),
                "unit": f"{slot.vmid}.service",
            }
            self._write_state(rec)
            try:
                self._create_disks(slot, rec, golden_ds, resume=resume)
                self.fc.boot(slot.spec(rec))
            except Exception as e:
                self._teardown(slot, rec)
                if isinstance(e, HostError):
                    raise
                if isinstance(e, subprocess.CalledProcessError):
                    raise HostError("start-failed", f"{' '.join(e.cmd)}: {(e.stderr or '').strip()}") from e
                raise HostError("start-failed", repr(e)) from e
            return rec

    def _folder_drives(self, slot: Slot, folders) -> list[dict]:
        """One read-only drive per declared folder, from /dev/vdf in order:
        the image `folder_image` names when it exists, with the generation and
        manifest it holds, else a placeholder zvol in the VM's run dataset
        (made by _create_disks)."""
        out = []
        for i, f in enumerate(folders):
            image = self.folder_image(f["org"], f["folder_id"])
            if image is not None and not self._exists(image["dataset"]):
                logger.warning("hostsvc: folder image %s for %s/%s is absent; a placeholder is attached",
                               image["dataset"], f["org"], f["folder_id"])
                image = None
            drive = {**f, "drive_id": f"folder{i}", "device": guest_device(5 + i),
                     "image": image is not None,
                     "dataset": image["dataset"] if image else f"{RUN_ROOT}/{slot.vmid}/folder{i}"}
            if image is not None:
                drive["generation"] = image["generation"]
                drive["manifest_sha256"] = image["manifest_sha256"]
            out.append(drive)
        return out

    def collect_drives(self) -> list[str]:
        """Destroy every guest and platform drive no VM uses: not named by a
        running VM's record, and not the current one (the installed guest
        tree's, the commit this host runs). A ``.building`` one is a VM
        start's in progress and is left. Returns what it destroyed; a drive
        that will not go (busy) is left for the next pass."""
        z = self.run
        keep = {self.guest_drive_name(), self.platform_drive_name()}
        for rec in self.records():
            disks = rec.get("disks") or {}
            keep |= {disks.get("guest"), disks.get("platform")}
        destroyed = []
        for root in (GUEST_ROOT, PLATFORM_ROOT):
            if not self._exists(root):
                continue
            listed = z(["zfs", "list", "-H", "-o", "name", "-d", "1", root]).stdout.split()
            for ds in listed:
                if ds == root or ds in keep or ds.endswith(".building"):
                    continue
                if z(["zfs", "destroy", ds], check=False).returncode == 0:
                    destroyed.append(ds)
        return destroyed

    def guest_drive_name(self) -> str:
        return f"{GUEST_ROOT}/g-{guest_tree_hash(GUEST_DIR)[:16]}"

    def platform_drive_name(self) -> str:
        return f"{PLATFORM_ROOT}/p-{self._platform_commit()[:12]}"

    def _platform_commit(self) -> str:
        with open(os.path.join(PLATFORM_CHECKOUT, ".git", "HEAD")) as f:
            commit = f.read().strip()
        if not (len(commit) == 40 and all(c in "0123456789abcdef" for c in commit)):
            raise HostError("start-failed", f"{PLATFORM_CHECKOUT} is not at a commit: {commit[:60]}")
        return commit

    def guest_drive(self) -> str:
        """The guest drive of the installed guest tree: data/fc/guest/g-<16 hex
        of its content>, made once (squashfs on a sparse zvol, written under
        a temporary name and renamed when finished, as folder images are)."""
        ds = self.guest_drive_name()
        if self._exists(ds):
            return ds
        building = f"{ds}.building"
        z = self.run
        if not self._exists(GUEST_ROOT):
            z(["zfs", "create", "-p", "-o", "mountpoint=none", "-o", "canmount=off", GUEST_ROOT])
        if self._exists(building):
            z(HOST + ["udevadm", "settle"])
            z(["zfs", "destroy", building])
        z(["zfs", "create", "-s", "-o", f"volblocksize={VOLBLOCKSIZE_ARG}", "-V", GUEST_SIZE, building])
        z(HOST + ["udevadm", "settle"])
        z(["mksquashfs", GUEST_DIR, f"/dev/zvol/{building}", "-noappend", "-quiet",
           "-e", "__pycache__"])
        z(["zfs", "rename", building, ds])
        return ds

    def platform_drive(self) -> str:
        """The platform drive of the commit this host runs: data/fc/platform/
        p-<12 hex of the commit>, made once. The software update keeps the
        checkout at that commit (checkout --force --detach), so its working
        tree is the platform; the host service has no git, so the commit is
        read from .git/HEAD and .git is left out. The squashfs is made in a
        file (the tree, then .platform-commit appended at its root) and
        copied onto a sparse zvol, written under a temporary name and renamed
        when finished."""
        import shutil
        import tempfile

        z = self.run
        commit = self._platform_commit()
        ds = f"{PLATFORM_ROOT}/p-{commit[:12]}"
        if self._exists(ds):
            return ds
        building = f"{ds}.building"
        if not self._exists(PLATFORM_ROOT):
            z(["zfs", "create", "-p", "-o", "mountpoint=none", "-o", "canmount=off", PLATFORM_ROOT])
        if self._exists(building):
            z(HOST + ["udevadm", "settle"])
            z(["zfs", "destroy", building])
        work = tempfile.mkdtemp(prefix="platform-")
        try:
            image, marker = os.path.join(work, "platform.sqfs"), os.path.join(work, "marker")
            os.mkdir(marker)
            with open(os.path.join(marker, PLATFORM_MARKER), "w") as f:
                f.write(commit + "\n")
            z(["mksquashfs", PLATFORM_CHECKOUT, image, "-noappend", "-quiet", "-all-root",
               "-comp", "zstd", "-e", ".git"])
            z(["mksquashfs", marker, image, "-quiet", "-all-root"])
            z(["zfs", "create", "-s", "-o", f"volblocksize={VOLBLOCKSIZE_ARG}", "-V", PLATFORM_SIZE,
               building])
            z(HOST + ["udevadm", "settle"])
            with open(image, "rb") as src, open(f"{ZVOL_DEV}/{building}", "r+b") as dst:
                shutil.copyfileobj(src, dst, 1 << 20)
                dst.flush()
                os.fsync(dst.fileno())
        finally:
            shutil.rmtree(work, ignore_errors=True)
        z(["zfs", "rename", building, ds])
        return ds

    def _create_disks(self, slot: Slot, rec, golden_ds, *, resume: bool = False):
        """Root clone, kept session disk, fresh scratch disk: zvols at 16K
        (ZFS 2.1.5 defaults to 8K) with primarycache=metadata (the guest caches
        its own data). Clones inherit volblocksize from the golden."""
        z = self.run
        mc = ["-o", "primarycache=metadata"]
        zvol = ["-s", "-o", f"volblocksize={VOLBLOCKSIZE_ARG}"] + mc
        for ds in (POOL_ROOT, DISK_ROOT, RUN_ROOT):
            if not self._exists(ds):
                z(["zfs", "create", "-p", "-o", "mountpoint=none", "-o", "canmount=off"] + mc + [ds])
        z(["zfs", "create", "-o", "mountpoint=none", "-o", "canmount=off"] + mc + [f"{RUN_ROOT}/{slot.vmid}"])
        z(["zfs", "clone"] + mc + [f"{golden_ds}@base", rec["disks"]["root"]])
        if not self._exists(rec["disks"]["session"]):
            if resume:
                # A resume reattaches the kept disk; nothing makes an empty
                # one in its place (graph://c3bb7668-cbf; design §9 Q4, D13).
                raise HostError("session-disk-lost",
                                f"{rec['session_disk_id']} is not on this host")
            z(["zfs", "create"] + zvol + ["-V", f"{rec['session_gib']}G", rec["disks"]["session"]])
        z(["zfs", "create"] + zvol + ["-V", f"{rec['scratch_gib']}G", rec["disks"]["scratch"]])
        for f in rec["folders"]:
            if not f["image"]:
                z(["zfs", "create"] + zvol + ["-V", PLACEHOLDER_SIZE, f["dataset"]])
        z(["zfs", "create"] + zvol + ["-V", SLOT_SIZE, rec["disks"]["slot"]])

    # ---- stop --------------------------------------------------------------
    def stop(self, session) -> dict:
        with self.locked():
            rec = self.find(session)
            if not rec:
                raise HostError("no-such-session", session)
            slot = Slot(rec["slot"])
            self._teardown(slot, rec)
            left = self.leftovers(slot)
            if left:
                raise HostError("stop-incomplete", "; ".join(left))
        self.folders_released(rec.get("folders", []))
        return {"session": session, "vmid": slot.vmid, "stopped": True,
                "kept": rec["disks"]["session"]}

    def _teardown(self, slot: Slot, rec=None) -> bool:
        """Remove everything but the session disk. Tolerates any part being
        absent. The VM's state record goes only once its root clone and
        scratch disk are gone: while they remain, the record keeps the slot
        and a repeated stop tries again (register P13)."""
        self.fc.halt(slot.spec(rec))
        run_ds = f"{RUN_ROOT}/{slot.vmid}"
        for _ in range(20):  # the zvols can stay busy for a moment after Firecracker exits
            if not self._exists(run_ds):
                break
            if self.run(["zfs", "destroy", "-r", run_ds], check=False).returncode == 0:
                break
            self.sleep(0.25)
        if self._exists(run_ds):
            return False
        try:
            os.unlink(self._state_path(slot.vmid))
        except FileNotFoundError:
            pass
        return True

    def exit_detail(self, session) -> str:
        """Why *session*'s VM is no longer running, for §7's "VM process
        dies" row: its unit's exit status and result, and the last lines
        of its journal (Firecracker's serial console is its stdout)."""
        rec = self.find(session)
        if rec is None:
            return "no VM record"
        unit = rec["unit"]
        shown = self.run(HOST + ["systemctl", "show", "-p", "ExecMainStatus", "-p", "Result",
                                 unit], check=False).stdout or ""
        props = dict(line.split("=", 1) for line in shown.splitlines() if "=" in line)
        tail = self.run(HOST + ["journalctl", "-u", unit, "-n", "20", "--no-pager", "-o", "cat"],
                        check=False).stdout or ""
        return (f"exit status {props.get('ExecMainStatus', '?')} ({props.get('Result', '?')})"
                + (f"; console: {tail.strip()[-800:]}" if tail.strip() else ""))

    # ---- inventory -----------------------------------------------------------
    def status(self) -> list[dict]:
        """Every VM with a state file; one whose file is unreadable is listed
        as failed (state-file-unreadable) with the file in its reason."""
        out = []
        good, bad = self._load()
        for r in good:
            slot = Slot(r["slot"])
            out.append({**r, "running": self.unit_active(slot),
                        "firecracker_pid": self.fc.firecracker_pid(slot.vmid)})
        return out + bad
