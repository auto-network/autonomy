"""Folder volumes, version snapshots and images on the host (auto-2uklq;
graph://e76eed17-f80 §8.1.3, §8.1.4): the host commands each step issues,
against a recorded stand-in for zfs, mount and the filesystem tools."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from tools.fleet.hostsvc import folder_volumes
from tools.fleet.hostsvc.folder_volumes import GIB, FolderVolumes

G = "a0d22266b6ff" + "0" * 52
F = "f" + "0" * 15
M1, M2, M3 = "1" * 64, "2" * 64, "3" * 64
DS = f"data/fc/folders/{G[:12]}/{F}"


class Host:
    """zfs datasets, properties and snapshots, mounts, and every command."""

    def __init__(self):
        self.datasets: dict[str, dict] = {}
        self.mounted: set[str] = set()
        self.calls: list[list[str]] = []
        self.fail: str | None = None

    def __call__(self, argv, check=True):
        self.calls.append(list(argv))
        out, rc = "", 0
        if self.fail and self.fail in argv:
            rc = 1
        elif argv[:2] == ["zfs", "list"] and "-t" in argv:
            parent = argv[-1]
            out = "\n".join(d for d in self.datasets if d.startswith(parent + "@"))
        elif argv[:2] == ["zfs", "list"]:
            rc = 0 if argv[-1] in self.datasets else 1
        elif argv[:2] == ["zfs", "create"]:
            props = {"volsize": argv[argv.index("-V") + 1]} if "-V" in argv else {}
            self.datasets[argv[-1]] = props
        elif argv[:2] == ["zfs", "snapshot"]:
            self.datasets[argv[-1]] = {"clones": "-"}
        elif argv[:2] == ["zfs", "destroy"]:
            self.datasets.pop(argv[-1], None)
        elif argv[:2] == ["zfs", "get"]:
            out = self.datasets.get(argv[-1], {}).get(argv[-2], "-")
        elif argv[:2] == ["zfs", "set"]:
            key, value = argv[2].split("=", 1)
            self.datasets[argv[3]][key] = value
        elif argv[0] == "mountpoint":
            rc = 0 if argv[-1] in self.mounted else 1
        elif argv[0] == "mount":
            self.mounted.add(argv[-1])
        elif argv[0] == "umount":
            self.mounted.discard(argv[-1])
        if rc and check:
            raise subprocess.CalledProcessError(rc, argv, "", "failed")
        return SimpleNamespace(returncode=rc, stdout=out, stderr="")

    def ran(self, *prefixes):
        return [c for c in self.calls if any(c[:len(p)] == list(p) for p in prefixes)]


class Volumes(FolderVolumes):
    def _device(self, dataset):
        self.run(["udevadm", "settle"])
        return f"/dev/zvol/{dataset}"


@pytest.fixture
def host(tmp_path):
    h = Host()
    return h, Volumes(tmp_path / "folders", run=h)


def test_a_folder_volume_is_sparse_ext4_mounted_with_discard_at_its_folderdir_root(host, tmp_path):
    h, v = host
    mount = v.ensure(G, F, folder_bytes=3 * GIB)
    assert mount == tmp_path / "folders" / G / F
    (create,) = [c for c in h.ran(("zfs", "create")) if c[-1] == DS]
    assert "-s" in create and "snapdev=visible" in create
    assert create[create.index("-V") + 1] == str(6 * GIB)            # max(1 GiB, 2 x 3 GiB)
    assert h.ran(("mkfs.ext4",))[0][-1] == f"/dev/zvol/{DS}"
    assert ["mount", "-o", "discard", f"/dev/zvol/{DS}", str(mount)] in h.calls
    h.calls.clear()
    v.ensure(G, F, folder_bytes=3 * GIB)                               # made and mounted
    assert h.ran(("zfs", "create"), ("mkfs.ext4",), ("mount",)) == []


def test_a_small_folder_gets_one_gib_and_a_restart_only_remounts(host):
    h, v = host
    v.ensure(G, F, folder_bytes=10)
    assert h.datasets[DS]["volsize"] == str(GIB)
    h.mounted.clear()                                                  # the service restarted
    h.calls.clear()
    v.ensure(G, F)
    assert h.ran(("zfs", "create"), ("mkfs.ext4",)) == [] and len(h.ran(("mount",))) == 1


def test_the_volume_grows_when_free_space_is_below_max_one_gib_folder_bytes(host, monkeypatch):
    h, v = host
    v.ensure(G, F, folder_bytes=GIB)                                   # 2 GiB
    free = {"bytes": 3 * GIB}
    monkeypatch.setattr(folder_volumes.os, "statvfs",
                        lambda path: SimpleNamespace(f_bavail=free["bytes"] // 4096, f_frsize=4096))
    assert v.grow_if_needed(G, F, folder_bytes=2 * GIB) is False       # 3 GiB free >= 2 GiB
    free["bytes"] = GIB // 2
    assert v.grow_if_needed(G, F, folder_bytes=2 * GIB) is True        # 0.5 GiB free < 2 GiB
    assert h.datasets[DS]["volsize"] == str(4 * GIB)                   # 2 GiB + 1.5 GiB, rounded up
    assert h.calls[-1] == ["resize2fs", f"/dev/zvol/{DS}"]
    assert h.calls.index(["zfs", "set", f"volsize={4 * GIB}", DS]) < len(h.calls) - 1


def test_a_version_snapshot_is_taken_with_the_filesystem_frozen(host):
    h, v = host
    mount = str(v.ensure(G, F))
    h.calls.clear()
    assert v.snapshot(G, F, M1) == f"{DS}@m{M1[:16]}"
    assert h.ran(("fsfreeze",), ("zfs", "snapshot")) == [
        ["fsfreeze", "-f", mount], ["zfs", "snapshot", f"{DS}@m{M1[:16]}"], ["fsfreeze", "-u", mount]]
    h.calls.clear()
    v.snapshot(G, F, M1)                                               # already taken
    assert h.ran(("fsfreeze",), ("zfs", "snapshot")) == []


def test_a_failed_snapshot_still_thaws(host):
    h, v = host
    mount = str(v.ensure(G, F))
    h.fail = "snapshot"
    with pytest.raises(subprocess.CalledProcessError):
        v.snapshot(G, F, M1)
    assert h.calls[-1] == ["fsfreeze", "-u", mount]


def test_the_image_is_mksquashfs_of_current_from_the_snapshot_onto_a_zvol(host):
    h, v = host
    v.ensure(G, F, folder_bytes=GIB)
    v.snapshot(G, F, M1)
    h.calls.clear()
    image = v.build_image(G, F, M1)
    assert image == f"data/fc/folders-img/{G[:12]}/{F}/m{M1[:16]}"
    (create,) = [c for c in h.ran(("zfs", "create")) if c[-1] == image]
    assert "-s" in create and create[create.index("-V") + 1] == str(2 * GIB)
    (mount,) = h.ran(("mount",))
    assert mount[:4] == ["mount", "-o", "ro,noload", f"/dev/zvol/{DS}@m{M1[:16]}"]
    (squash,) = h.ran(("mksquashfs",))
    assert squash[1] == f"{mount[-1]}/current" and squash[2] == f"/dev/zvol/{image}"
    assert squash[squash.index("-comp") + 1] == "zstd"
    assert squash[squash.index("-processors") + 1] == "16" and "-noappend" in squash
    assert h.ran(("umount",)) == [["umount", mount[-1]]]
    assert h.datasets[image][folder_volumes.IMAGE_DONE] == "complete"
    assert v.current_image(G, F, M1) == image


def test_a_failed_image_build_leaves_no_image_and_an_interrupted_one_is_rebuilt(host):
    h, v = host
    v.ensure(G, F)
    v.snapshot(G, F, M1)
    h.fail = "mksquashfs"
    with pytest.raises(subprocess.CalledProcessError):
        v.build_image(G, F, M1)
    image = v.image(G, F, M1)
    assert image not in h.datasets and h.mounted == {str(v.mountpoint(G, F))}
    h.fail = None
    h.datasets[image] = {"volsize": str(GIB)}                          # unmarked: interrupted
    assert v.current_image(G, F, M1) is None
    v.build_image(G, F, M1)
    assert ["zfs", "destroy", image] in h.calls and v.current_image(G, F, M1) == image


def test_lifetime_destroys_an_unused_old_versions_image_then_its_snapshot(host):
    h, v = host
    v.ensure(G, F)
    for m in (M1, M2, M3):
        v.snapshot(G, F, m)
        v.build_image(G, F, m)
    in_vm = v.image(G, F, M1)                                          # a VM has M1 attached
    h.datasets[f"{DS}@m{M2[:16]}"]["clones"] = "data/fc/session/run/vm1/w-f"  # a writer's clone of M2
    h.calls.clear()
    destroyed = v.collect(G, F, current=M3, attached={in_vm})
    assert destroyed == [v.image(G, F, M2)]                            # M2's image; its snapshot has a clone
    assert in_vm in h.datasets and f"{DS}@m{M1[:16]}" in h.datasets    # attached: kept with its snapshot
    assert v.image(G, F, M3) in h.datasets and f"{DS}@m{M3[:16]}" in h.datasets  # current
    h.datasets[f"{DS}@m{M2[:16]}"]["clones"] = "-"                     # the writer is gone
    assert v.collect(G, F, current=M3, attached=set()) == [
        in_vm, f"{DS}@m{M1[:16]}", f"{DS}@m{M2[:16]}"]                 # images first, then snapshots
    assert [d for d in h.datasets if "@" in d] == [f"{DS}@m{M3[:16]}"]
