"""Folder volumes, version snapshots and squashfs images on the host (bead
auto-2uklq; design graph://e76eed17-f80 §8.1.3, §8.1.4; P1 approved by the
operator 2026-11-25: "One storage volume for folder sounds right to me.").

* **Volume.** Each folder the host keeps lives on a sparse zvol
  ``data/fc/folders/<genesis12>/<folder_id>``, ext4, mounted with ``discard``
  at the folder's FolderDir root ``<folders root>/<genesis>/<folder_id>``, so
  the folder's whole copy (current/, indexes, staging, deltas) is on one
  filesystem. Created at the folder's first arrival at
  ``max(1 GiB, 2 x folder_bytes)``; grown (``zfs set volsize``, then online
  ``resize2fs``) when free space falls below ``max(1 GiB, folder_bytes)``.
  ``discard`` returns the space ext4 frees to the pool (R2b).
* **Snapshot.** Per version, ``@m<manifest[:16]>``, taken with the folder's
  ext4 frozen (``fsfreeze``) by the caller holding the folder service's lock
  at the head (fleet_runtime: ``FolderService.at_head``).
* **Image.** The zvol has ``snapdev=visible``; the host mounts its own
  snapshot ``ro,noload`` and runs ``mksquashfs current/`` (zstd, 16 threads)
  onto the zvol ``data/fc/folders-img/<genesis12>/<folder_id>/m<manifest16>``.
  A sparse image zvol of the folder volume's size always holds the image and
  costs only what is written. ``autonomy:image=complete`` marks a finished
  image; an unmarked one (an interrupted build) is rebuilt.
* **Lifetime.** A version that is not current: its image is destroyed when no
  VM has it attached, then its snapshot when no image and no writer's clone
  of it remains. Clones are their writers' to destroy (E5.6).

zfs and mount run in the host service's namespaces, as vmlife does; device
nodes are made by the host's udev (``udevadm settle`` through PID 1). Names
of volumes and images never leave this machine: nothing here writes a row.
"""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

from tools.fleet.firecracker.lib import microvm
from tools.fleet.hostsvc.vmlife import HOST, VOLBLOCKSIZE_ARG

logger = logging.getLogger(__name__)

POOL_ROOT = "data/fc/folders"
IMAGE_ROOT = "data/fc/folders-img"
GIB = 1024 ** 3
IMAGE_DONE = "autonomy:image"


class FolderVolumes:
    def __init__(self, root: Path, *, run=microvm._run):
        #: The folder service's root: a folder's FolderDir root is
        #: <root>/<genesis>/<folder_id> (shared_folders.paths.folder_root).
        self.root = Path(root)
        self.run = run

    # ---- names -----------------------------------------------------------------
    @staticmethod
    def dataset(genesis: str, folder_id: str) -> str:
        return f"{POOL_ROOT}/{genesis[:12]}/{folder_id}"

    @staticmethod
    def image(genesis: str, folder_id: str, manifest: str) -> str:
        return f"{IMAGE_ROOT}/{genesis[:12]}/{folder_id}/m{manifest[:16]}"

    def mountpoint(self, genesis: str, folder_id: str) -> Path:
        return self.root / genesis / folder_id

    # ---- host commands ---------------------------------------------------------
    def _exists(self, dataset: str) -> bool:
        return self.run(["zfs", "list", "-H", "-o", "name", dataset], check=False).returncode == 0

    def _zget(self, prop: str, dataset: str) -> str:
        return self.run(["zfs", "get", "-H", "-p", "-o", "value", prop, dataset]).stdout.strip()

    def _device(self, dataset: str) -> str:
        self.run(HOST + ["udevadm", "settle"])
        path = f"/dev/zvol/{dataset}"
        if not os.path.exists(path):
            raise microvm.HostError("disk-unavailable", f"{path} not present after udevadm settle")
        return path

    def _mounted(self, path: Path) -> bool:
        return self.run(["mountpoint", "-q", str(path)], check=False).returncode == 0

    def _parents(self, dataset: str) -> None:
        parent = dataset.rsplit("/", 1)[0]
        if not self._exists(parent):
            self.run(["zfs", "create", "-p", "-o", "mountpoint=none", "-o", "canmount=off", parent])

    # ---- the volume ------------------------------------------------------------
    def ensure(self, genesis: str, folder_id: str, folder_bytes: int = 0) -> Path:
        """The folder's volume, created at its first arrival and mounted at
        its FolderDir root (again after a restart of the host service)."""
        ds, mount = self.dataset(genesis, folder_id), self.mountpoint(genesis, folder_id)
        if not self._exists(ds):
            self._parents(ds)
            size = max(GIB, 2 * int(folder_bytes or 0))
            self.run(["zfs", "create", "-s", "-o", f"volblocksize={VOLBLOCKSIZE_ARG}",
                      "-o", "snapdev=visible", "-V", str(_round_up(size)), ds])
            self.run(["mkfs.ext4", "-q", "-E", "nodiscard", self._device(ds)])
            logger.info("hostsvc: folder volume %s created (%d bytes)", ds, _round_up(size))
        if not self._mounted(mount):
            mount.mkdir(parents=True, exist_ok=True)
            self.run(["mount", "-o", "discard", self._device(ds), str(mount)])
        return mount

    def grow_if_needed(self, genesis: str, folder_id: str, folder_bytes: int) -> bool:
        """Grow the volume when its free space is below max(1 GiB,
        folder_bytes): an apply needs room for a new copy of each changed
        file. Returns whether it grew."""
        ds, mount = self.dataset(genesis, folder_id), self.mountpoint(genesis, folder_id)
        stat = os.statvfs(mount)
        free = stat.f_bavail * stat.f_frsize
        need = max(GIB, int(folder_bytes or 0))
        if free >= need:
            return False
        volsize = int(self._zget("volsize", ds))
        grown = _round_up(volsize + (need - free))
        self.run(["zfs", "set", f"volsize={grown}", ds])
        self.run(["resize2fs", self._device(ds)])
        logger.info("hostsvc: folder volume %s grown to %d bytes", ds, grown)
        return True

    # ---- versions --------------------------------------------------------------
    def snapshot(self, genesis: str, folder_id: str, manifest: str) -> str:
        """``@m<manifest16>`` of the folder's volume, the filesystem frozen
        around it. The caller holds the folder at this manifest."""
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
        snapshot mounted ro,noload."""
        image = self.image(genesis, folder_id, manifest)
        if self._exists(image):
            if self._zget(IMAGE_DONE, image) == "complete":
                return image
            self.run(["zfs", "destroy", image])           # an interrupted build
        snap = f"{self.dataset(genesis, folder_id)}@m{manifest[:16]}"
        self._parents(image)
        self.run(["zfs", "create", "-s", "-o", f"volblocksize={VOLBLOCKSIZE_ARG}",
                  "-V", self._zget("volsize", self.dataset(genesis, folder_id)), image])
        source = tempfile.mkdtemp(prefix="folder-snap-")
        try:
            self.run(["mount", "-o", "ro,noload", self._device(snap), source])
            try:
                self.run(["mksquashfs", os.path.join(source, "current"), self._device(image),
                          "-noappend", "-quiet", "-comp", "zstd", "-processors", "16"])
            finally:
                self.run(["umount", source])
        except BaseException:
            self.run(["zfs", "destroy", image], check=False)
            raise
        finally:
            os.rmdir(source)
        self.run(["zfs", "set", f"{IMAGE_DONE}=complete", image])
        return image

    def current_image(self, genesis: str, folder_id: str, manifest: str | None) -> str | None:
        """The finished image of *manifest*, or None."""
        if not manifest:
            return None
        image = self.image(genesis, folder_id, manifest)
        if self._exists(image) and self._zget(IMAGE_DONE, image) == "complete":
            return image
        return None

    def collect(self, genesis: str, folder_id: str, current: str, attached: set) -> list[str]:
        """Destroy what versions other than *current* no longer need: an image
        no VM has attached (*attached*: image datasets in VMs), then a
        snapshot with no image and no clone left. Returns what it destroyed."""
        ds = self.dataset(genesis, folder_id)
        snaps = self.run(["zfs", "list", "-H", "-o", "name", "-t", "snapshot", "-d", "1", ds],
                         check=False).stdout.split()
        destroyed = []
        for snap in snaps:
            tag = snap.rsplit("@", 1)[-1]
            if not tag.startswith("m") or tag == f"m{current[:16]}":
                continue
            image = f"{IMAGE_ROOT}/{genesis[:12]}/{folder_id}/{tag}"
            if self._exists(image):
                if image in attached:
                    continue
                self.run(["zfs", "destroy", image])
                destroyed.append(image)
            clones = self._zget("clones", snap)
            if clones not in ("", "-"):
                continue
            self.run(["zfs", "destroy", snap])
            destroyed.append(snap)
        return destroyed


def _round_up(size: int) -> int:
    """Up to a whole GiB."""
    return -(-int(size) // GIB) * GIB
