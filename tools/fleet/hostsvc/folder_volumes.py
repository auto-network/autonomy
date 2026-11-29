"""Folder volumes, version snapshots and squashfs images on the host (bead
auto-2uklq; design graph://e76eed17-f80 §8.1.3, §8.1.4; P1 approved by the
operator 2026-11-25: "One storage volume for folder sounds right to me.").

* **Volume.** Each folder the host keeps lives on a sparse zvol
  ``data/fc/folders/<genesis>/<folder_id>`` (the full genesis id: a prefix
  can be ground, and two organizations sharing one would share volumes and
  a close-out's destroy, auto-od8ch), ext4, mounted with ``discard``
  at the folder's FolderDir root ``<folders root>/<genesis>/<folder_id>``, so
  the folder's whole copy is on one filesystem. Created at
  ``max(1 GiB, 2 x folder_bytes)`` (:func:`volume_size`); grown (``zfs set
  volsize``, then online ``resize2fs``) when free space falls below
  ``max(1 GiB, folder_bytes)`` (:func:`grown_volsize`).
* **Snapshot.** One per version, ``@m<manifest[:16]>``, taken with the folder's
  ext4 frozen (``fsfreeze``) by the caller holding the folder service's lock
  at the head (fleet_runtime: ``FolderService.at_head``).
* **Image.** The zvol has ``snapdev=visible``; the host mounts its own
  snapshot ``ro,noload`` and runs ``mksquashfs current/`` (zstd, 16 threads)
  onto the zvol ``data/fc/folders-img/<genesis>/<folder_id>/m<manifest16>``,
  written as ``…/m<manifest16>.building`` and renamed once finished
  (:func:`image_build_plan`), so a VM is only ever given a finished image.
* **Lifetime** (:func:`collect_plan`): a version that is not current has its
  image destroyed when no VM has it attached, then its snapshot when no image
  and no writer's clone of it remains.

zfs runs in the host's namespaces, as vmlife does, device nodes after the
host's ``udevadm settle``. Names of volumes and images never leave this
machine: nothing here writes a row.
"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
from pathlib import Path

from tools.fleet.firecracker.lib import microvm
from tools.fleet.hostsvc.vmlife import HOST, VOLBLOCKSIZE_ARG

logger = logging.getLogger(__name__)

POOL_ROOT = "data/fc/folders"
IMAGE_ROOT = "data/fc/folders-img"
GIB = 1024 ** 3


def volume_size(folder_bytes: int) -> int:
    """A new folder volume's size: max(1 GiB, 2 x folder_bytes), in whole GiB."""
    return _round_up(max(GIB, 2 * int(folder_bytes)))


def grown_volsize(volsize: int, free: int, folder_bytes: int) -> int | None:
    """The size a volume with *free* bytes free grows to, so that max(1 GiB,
    folder_bytes) is free, in whole GiB; None when that much is free already."""
    need = max(GIB, int(folder_bytes))
    return None if free >= need else _round_up(volsize + need - free)


def image_build_plan(built: bool, building: bool) -> list[str]:
    """The steps that give a version its image. The image is written under a
    temporary name and renamed to its own only once mksquashfs succeeded
    (write-then-rename, as the folder service writes a version), so the
    image's name only ever names a finished image: none when *built*;
    otherwise an orphaned temporary from an interrupted build (*building*) is
    destroyed first."""
    if built:
        return []
    return (["destroy-building"] if building else []) + ["create-building", "squash", "rename"]


def collect_plan(snapshots: list[str], current: str, images: set, attached: set,
                 cloned: set) -> list[tuple[str, str]]:
    """What the lifetime pass destroys, in order, for one folder: each version
    tag (``m<manifest16>``) in *snapshots* other than *current*: its image
    (present in *images*) unless a VM has it attached (*attached*), then its
    snapshot once it has no image left and no clone (*cloned*)."""
    plan = []
    for tag in snapshots:
        if tag == current:
            continue
        if tag in images:
            if tag in attached:
                continue
            plan.append(("image", tag))
        if tag not in cloned:
            plan.append(("snapshot", tag))
    return plan


def destroy_plan(genesis: str, volumes: list[str], mounted: set, images: bool) -> list[tuple]:
    """What destroying organization *genesis*'s folder content on this host
    does, in order (auto-od8ch; graph://e76eed17-f80 S8): unmount each of its
    folder volumes that is mounted (*volumes*: its folder ids, *mounted*:
    those mounted), then destroy its images (when it has any) and then its
    volumes with their version snapshots. A writer's clone of a snapshot is
    the VM's (its run dataset), gone with the VM the close-out stopped
    first; a snapshot that still had one would refuse its destroy."""
    plan = [("umount", folder_id) for folder_id in volumes if folder_id in mounted]
    if images:
        plan.append(("destroy", f"{IMAGE_ROOT}/{genesis}"))
    if volumes:
        plan.append(("destroy", f"{POOL_ROOT}/{genesis}"))
    return plan


class FolderVolumes:
    def __init__(self, root: Path, *, run=microvm._run):
        #: The folder service's root: a folder's FolderDir root is
        #: <root>/<genesis>/<folder_id> (shared_folders.paths.folder_root).
        self.root = Path(root)
        self.run = run
        #: Folders whose prefix-named datasets were looked for (_migrate).
        self._migrated: set = set()

    # ---- names -----------------------------------------------------------------
    @staticmethod
    def dataset(genesis: str, folder_id: str) -> str:
        return f"{POOL_ROOT}/{genesis}/{folder_id}"

    @staticmethod
    def image(genesis: str, folder_id: str, manifest: str) -> str:
        return f"{IMAGE_ROOT}/{genesis}/{folder_id}/m{manifest[:16]}"

    def mountpoint(self, genesis: str, folder_id: str) -> Path:
        return self.root / genesis / folder_id

    # ---- host commands ---------------------------------------------------------
    def _exists(self, dataset: str) -> bool:
        return self.run(["zfs", "list", "-H", "-o", "name", dataset], check=False).returncode == 0

    def _zget(self, prop: str, dataset: str) -> str:
        return self.run(["zfs", "get", "-H", "-p", "-o", "value", prop, dataset]).stdout.strip()

    def _device(self, dataset: str) -> str:
        self.run(HOST + ["udevadm", "settle"])
        return f"/dev/zvol/{dataset}"

    def _parents(self, dataset: str) -> None:
        parent = dataset.rsplit("/", 1)[0]
        if not self._exists(parent):
            self.run(["zfs", "create", "-p", "-o", "mountpoint=none", "-o", "canmount=off", parent])

    # ---- the volume ------------------------------------------------------------
    def ensure(self, genesis: str, folder_id: str, folder_bytes: int) -> Path:
        """The folder's volume, created at its first arrival and mounted at
        its FolderDir root (again after a restart of the host service)."""
        ds, mount = self.dataset(genesis, folder_id), self.mountpoint(genesis, folder_id)
        if (genesis, folder_id) not in self._migrated:
            self._migrate(genesis, folder_id)
            self._migrated.add((genesis, folder_id))
        if not self._exists(ds):
            self._parents(ds)
            self.run(["zfs", "create", "-s", "-o", f"volblocksize={VOLBLOCKSIZE_ARG}",
                      "-o", "snapdev=visible", "-V", str(volume_size(folder_bytes)), ds])
            self.run(["mkfs.ext4", "-q", "-E", "nodiscard", self._device(ds)])
        if self.run(["mountpoint", "-q", str(mount)], check=False).returncode != 0:
            mount.mkdir(parents=True, exist_ok=True)
            self.run(["mount", "-o", "discard", self._device(ds), str(mount)])
        return mount

    def _migrate(self, genesis: str, folder_id: str) -> None:
        """A folder's volume and images named by the genesis id's first 12
        characters (before auto-od8ch) are renamed to the full id's names, at
        the folder's first ensure (only SJC-3 test hosts had any)."""
        for root, new in ((POOL_ROOT, self.dataset(genesis, folder_id)),
                          (IMAGE_ROOT, f"{IMAGE_ROOT}/{genesis}/{folder_id}")):
            old = f"{root}/{genesis[:12]}/{folder_id}"
            if old != new and self._exists(old) and not self._exists(new):
                self._parents(new)
                self.run(["zfs", "rename", old, new])
                logger.warning("hostsvc: folder dataset %s renamed %s", old, new)

    def grow_if_needed(self, genesis: str, folder_id: str, folder_bytes: int) -> int | None:
        """Grow the volume when an apply could not fit (:func:`grown_volsize`);
        returns the new size, or None."""
        ds = self.dataset(genesis, folder_id)
        stat = os.statvfs(self.mountpoint(genesis, folder_id))
        grown = grown_volsize(int(self._zget("volsize", ds)), stat.f_bavail * stat.f_frsize,
                              folder_bytes)
        if grown is not None:
            # A zvol's volsize change invalidates its block device, and the
            # mounted ext4 loses every dirty inode: files written and not yet
            # flushed read back 0 bytes (SJC-3, 2026-11-29: a VM's first
            # commit to a new shared folder lost its delta, manifest and
            # indexes this way, reproduced on a throwaway zvol). Frozen, the
            # filesystem has flushed everything and takes no write until the
            # size has changed; resize2fs then grows it online, thawed.
            mount = str(self.mountpoint(genesis, folder_id))
            self.run(["fsfreeze", "-f", mount])
            try:
                self.run(["zfs", "set", f"volsize={grown}", ds])
            finally:
                self.run(["fsfreeze", "-u", mount])
            self.run(["resize2fs", self._device(ds)])
        return grown

    # ---- versions --------------------------------------------------------------
    def snapshot(self, genesis: str, folder_id: str, manifest: str) -> str:
        """The version's snapshot ``@m<manifest16>``, the filesystem frozen
        around it. One per version: a version already snapshotted (before a
        restart of the host service) is not snapshotted again."""
        snap = f"{self.dataset(genesis, folder_id)}@m{manifest[:16]}"
        if self._exists(snap):
            return snap
        mount = str(self.mountpoint(genesis, folder_id))
        self.run(["fsfreeze", "-f", mount])
        try:
            self.run(["zfs", "snapshot", snap])
        finally:
            self.run(["fsfreeze", "-u", mount])
        return snap

    def build_image(self, genesis: str, folder_id: str, manifest: str) -> str:
        """The version's squashfs image of current/, from the host's own
        snapshot mounted ro,noload, onto a sparse zvol the size of the
        folder's volume, written under a temporary name and renamed to the
        image's own once finished (:func:`image_build_plan`)."""
        image = self.image(genesis, folder_id, manifest)
        building = f"{image}.building"
        ds = self.dataset(genesis, folder_id)
        for step in image_build_plan(self._exists(image), self._exists(building)):
            if step == "destroy-building":
                # udev may still be probing the zvol (SJC-3: "dataset is busy"
                # for one destroyed just after it was made): settle first, as
                # microvm does before it touches a zvol.
                self.run(HOST + ["udevadm", "settle"])
                self.run(["zfs", "destroy", building])
            elif step == "create-building":
                self._parents(image)
                self.run(["zfs", "create", "-s", "-o", f"volblocksize={VOLBLOCKSIZE_ARG}",
                          "-V", self._zget("volsize", ds), building])
            elif step == "squash":
                source = tempfile.mkdtemp(prefix="folder-snap-")
                self.run(["mount", "-o", "ro,noload", self._device(f"{ds}@m{manifest[:16]}"),
                          source])
                self.run(["mksquashfs", os.path.join(source, "current"), self._device(building),
                          "-noappend", "-quiet", "-comp", "zstd", "-processors", "16"])
                self.run(["umount", source])
                os.rmdir(source)
            elif step == "rename":
                self.run(["zfs", "rename", building, image])
        return image

    def current_image(self, genesis: str, folder_id: str, manifest: str | None) -> str | None:
        """The image of *manifest* when the host holds it, else None. The name
        only exists once the image is finished (build_image)."""
        image = self.image(genesis, folder_id, manifest) if manifest else None
        return image if image and self._exists(image) else None

    def destroy_org(self, genesis: str) -> list[tuple]:
        """Destroy organization *genesis*'s folder content on this host
        (:func:`destroy_plan`): its volumes unmounted, its images, then its
        volumes and their snapshots, then its FolderDir roots' directory.
        Every step is tried; returns those that failed, ``[(kind, target,
        error)]`` (empty: nothing of it is left), for the caller to report."""
        pool = f"{POOL_ROOT}/{genesis}"
        volumes = _children(self.run(["zfs", "list", "-H", "-o", "name", "-d", "1", pool],
                                     check=False).stdout) if self._exists(pool) else []
        mounted = {f for f in volumes if self.run(
            ["mountpoint", "-q", str(self.mountpoint(genesis, f))], check=False).returncode == 0}
        plan = destroy_plan(genesis, volumes, mounted, self._exists(f"{IMAGE_ROOT}/{genesis}"))
        failed = []
        for kind, target in plan:
            try:
                if kind == "umount":
                    self.run(["umount", str(self.mountpoint(genesis, target))])
                else:
                    self.run(["zfs", "destroy", "-r", target])
            except Exception as exc:
                failed.append((kind, target, str(exc)))
        if any(kind == "umount" for kind, _, _ in failed):
            # rmtree would cross a volume still mounted there
            failed.append(("rmtree", str(self.root / genesis), "skipped: a volume is still mounted"))
            return failed
        try:
            shutil.rmtree(self.root / genesis)
        except FileNotFoundError:
            pass
        except OSError as exc:
            failed.append(("rmtree", str(self.root / genesis), str(exc)))
        return failed

    def collect(self, genesis: str, folder_id: str, current: str, attached: set) -> list[str]:
        """Destroy, per :func:`collect_plan`, what versions other than
        *current* no longer need; *attached*: image datasets VMs attach.
        Returns the datasets destroyed."""
        ds = self.dataset(genesis, folder_id)
        image_parent = f"{IMAGE_ROOT}/{genesis}/{folder_id}"
        tags = [s.rsplit("@", 1)[-1] for s in self.run(
            ["zfs", "list", "-H", "-o", "name", "-t", "snapshot", "-d", "1", ds]).stdout.split()]
        tags = [t for t in tags if t.startswith("m")]
        images = {t for t in tags if self._exists(f"{image_parent}/{t}")}
        cloned = {t for t in tags if self._zget("clones", f"{ds}@{t}") not in ("", "-")}
        plan = collect_plan(tags, f"m{current[:16]}", images,
                            {a.rsplit("/", 1)[-1] for a in attached
                             if a.startswith(image_parent + "/")}, cloned)
        destroyed = []
        for kind, tag in plan:
            target = f"{image_parent}/{tag}" if kind == "image" else f"{ds}@{tag}"
            self.run(["zfs", "destroy", target])
            destroyed.append(target)
        return destroyed


def _children(lines: str) -> list[str]:
    return [line.rsplit("/", 1)[-1] for line in lines.split()[1:]]


def _round_up(size: int) -> int:
    """Up to a whole GiB."""
    return -(-int(size) // GIB) * GIB
