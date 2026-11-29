"""What the folder volumes decide (auto-2uklq; graph://e76eed17-f80 §8.1.3,
§8.1.4): a new volume's size, when and how far a volume grows, what the
lifetime pass destroys and in which order, and the order an image is built
in. The zfs, ext4 and squashfs steps themselves are exercised on a real pool
by the SJC-3 check."""

from __future__ import annotations

from tools.fleet.hostsvc.folder_volumes import (
    GIB, collect_plan, grown_volsize, image_build_plan, volume_size,
)


def test_a_new_volume_is_max_one_gib_two_folder_sizes_in_whole_gib():
    assert volume_size(0) == GIB
    assert volume_size(GIB // 2) == GIB                       # 2 x 0.5 GiB
    assert volume_size(GIB // 2 + 1) == 2 * GIB               # just over: rounded up
    assert volume_size(3 * GIB) == 6 * GIB


def test_a_volume_grows_only_below_max_one_gib_folder_bytes_free_and_then_to_that_much():
    assert grown_volsize(4 * GIB, free=GIB, folder_bytes=GIB // 2) is None      # 1 GiB free
    assert grown_volsize(4 * GIB, free=GIB - 1, folder_bytes=0) == 5 * GIB      # needs 1 GiB
    assert grown_volsize(4 * GIB, free=GIB, folder_bytes=3 * GIB) == 6 * GIB    # needs 3 GiB
    assert grown_volsize(4 * GIB, free=3 * GIB, folder_bytes=3 * GIB) is None


def test_the_lifetime_pass_keeps_the_current_version_and_what_a_vm_or_writer_uses():
    tags = ["m1", "m2", "m3", "m4"]
    plan = collect_plan(tags, current="m4", images={"m1", "m2", "m3", "m4"},
                        attached={"m1"}, cloned={"m2"})
    # m1: its image is attached, so image and snapshot stay. m2: its image
    # goes (images do not wait for clones), its snapshot stays for the clone.
    # m3: image, then snapshot. m4: current.
    assert plan == [("image", "m2"), ("image", "m3"), ("snapshot", "m3")]


def test_a_snapshot_goes_only_after_its_image_and_never_while_an_image_remains():
    assert collect_plan(["m1", "m2"], current="m2", images={"m1"}, attached=set(),
                        cloned=set()) == [("image", "m1"), ("snapshot", "m1")]
    assert collect_plan(["m1", "m2"], current="m2", images=set(), attached=set(),
                        cloned=set()) == [("snapshot", "m1")]           # never imaged
    assert collect_plan(["m1", "m2"], current="m2", images={"m1"}, attached={"m1"},
                        cloned=set()) == []


def test_an_image_is_written_under_a_temporary_name_and_renamed_only_once_finished():
    """§8.1.4: a VM gets an image of the folder's version, so the image's
    name never names a partial one: mksquashfs writes the temporary, the
    rename comes after it, and an interrupted build's temporary is destroyed
    before the next build of that version."""
    assert image_build_plan(built=False, building=False) == ["create-building", "squash", "rename"]
    assert image_build_plan(built=False, building=True) == [
        "destroy-building", "create-building", "squash", "rename"]
    assert image_build_plan(built=True, building=False) == []
    assert image_build_plan(built=True, building=True) == []


def test_an_organizations_content_is_unmounted_then_its_images_then_its_volumes_destroyed():
    """auto-od8ch (S8): the removed organization's mounted volumes are
    unmounted first, then its images go, then its volumes with their
    snapshots (a snapshot cannot go while an image built from it is in use;
    the images are separate zvols, destroyed first)."""
    from tools.fleet.hostsvc.folder_volumes import destroy_plan

    g = "ab" * 32
    assert destroy_plan(g, ["docs", "data"], mounted={"docs"}, images=True) == [
        ("umount", "docs"),
        ("destroy", f"data/fc/folders-img/{g}"),
        ("destroy", f"data/fc/folders/{g}")]
    assert destroy_plan(g, ["docs"], mounted=set(), images=False) == [
        ("destroy", f"data/fc/folders/{g}")]
    assert destroy_plan(g, [], mounted=set(), images=False) == []


class _Zfs:
    """The zfs commands FolderVolumes runs, over a set of dataset names (no
    pool here): list, create, destroy -r, rename, get; everything else
    (mkfs, mount, mountpoint, udevadm) answers success, mountpoint 'not
    mounted'."""

    def __init__(self):
        self.datasets: set = set()

    def __call__(self, cmd, check=True):
        import subprocess

        def done(rc=0, out=""):
            if check and rc:
                raise subprocess.CalledProcessError(rc, cmd)
            return subprocess.CompletedProcess(cmd, rc, out, "")

        if cmd[:1] == ["mountpoint"]:
            return done(1)
        if cmd[:1] != ["zfs"]:
            return done()
        verb, name = cmd[1], cmd[-1]
        under = sorted(d for d in self.datasets if d == name or d.startswith(name + "/")
                       or d.startswith(name + "@"))
        if verb == "list":
            if name not in self.datasets:
                return done(1)
            if "-d" in cmd:
                depth = name.count("/") + 1
                under = [d for d in under if "@" not in d and d.count("/") <= depth]
            return done(0, "\n".join(under if "-d" in cmd else [name]) + "\n")
        if verb == "create":
            parts = name.split("/")
            self.datasets.update("/".join(parts[:i]) for i in range(1, len(parts) + 1))
        elif verb == "snapshot":
            self.datasets.add(name)
        elif verb == "destroy":
            self.datasets -= set(under)
        elif verb == "rename":
            old = cmd[-2]
            moved = {d for d in self.datasets if d == old or d.startswith(old + "/")
                     or d.startswith(old + "@")}
            self.datasets = (self.datasets - moved) | {name + d[len(old):] for d in moved}
        elif verb == "get":
            return done(0, str(GIB) + "\n")
        return done()


def test_a_close_out_leaves_an_organization_sharing_the_genesis_prefix_untouched(tmp_path):
    """auto-od8ch (security review): datasets are named by the full genesis
    id, so an organization whose genesis shares the first 12 characters
    (a prefix can be ground) neither shares volumes with another nor loses
    its own when the other's content is destroyed."""
    from tools.fleet.hostsvc.folder_volumes import FolderVolumes

    zfs = _Zfs()
    volumes = FolderVolumes(tmp_path, run=zfs)
    victim, attacker = "0d8c" * 4 + "ab" * 24, "0d8c" * 4 + "cd" * 24
    assert victim[:12] == attacker[:12]
    for g in (victim, attacker):
        volumes.ensure(g, "docs", 0)
        zfs.datasets.add(f"{volumes.dataset(g, 'docs')}@m1e1e")
        image = volumes.image(g, "docs", "1e1e").split("/")
        zfs.datasets.update("/".join(image[:i]) for i in range(1, len(image) + 1))
    assert volumes.dataset(victim, "docs") != volumes.dataset(attacker, "docs")
    victims = {d for d in zfs.datasets if victim in d}
    assert volumes.destroy_org(attacker) == []
    assert not any(attacker in d for d in zfs.datasets)
    assert {d for d in zfs.datasets if victim in d} == victims and len(victims) == 6


def test_a_volume_named_by_the_genesis_prefix_is_renamed_at_its_first_ensure(tmp_path):
    from tools.fleet.hostsvc.folder_volumes import FolderVolumes

    zfs = _Zfs()
    g = "0d8c" * 4 + "ab" * 24
    zfs.datasets |= {"data", "data/fc", "data/fc/folders", f"data/fc/folders/{g[:12]}",
                     f"data/fc/folders/{g[:12]}/docs", f"data/fc/folders/{g[:12]}/docs@m1e1e",
                     "data/fc/folders-img", f"data/fc/folders-img/{g[:12]}",
                     f"data/fc/folders-img/{g[:12]}/docs", f"data/fc/folders-img/{g[:12]}/docs/m1e1e"}
    FolderVolumes(tmp_path, run=zfs).ensure(g, "docs", 0)
    assert {f"data/fc/folders/{g}/docs", f"data/fc/folders/{g}/docs@m1e1e",
            f"data/fc/folders-img/{g}/docs/m1e1e"} <= zfs.datasets
    assert not any(d.startswith(f"data/fc/folders/{g[:12]}/") for d in zfs.datasets)


def test_a_failed_unmount_leaves_the_mounted_files_alone(tmp_path):
    """auto-od8ch (security re-review): rmtree would cross a volume still
    mounted under <root>/<genesis>, so a failed unmount skips it and says so."""
    import subprocess
    from types import SimpleNamespace

    from tools.fleet.hostsvc.folder_volumes import FolderVolumes

    zfs = _Zfs()
    g = "0d8c" * 4 + "cd" * 24
    volumes = FolderVolumes(tmp_path, run=zfs)
    volumes.ensure(g, "docs", 0)
    held = tmp_path / g / "docs" / "kept.txt"
    held.parent.mkdir(parents=True, exist_ok=True)
    held.write_text("on the mounted volume")

    def run(cmd, check=True):
        if cmd[0] == "mountpoint":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if cmd[0] == "umount":
            raise subprocess.CalledProcessError(32, cmd, "", "target is busy")
        return zfs(cmd, check=check)

    volumes.run = run
    failed = volumes.destroy_org(g)
    assert ("umount", "docs") in [(k, t) for k, t, _ in failed]
    assert ("rmtree", str(tmp_path / g), "skipped: a volume is still mounted") in failed
    assert held.read_text() == "on the mounted volume"


def test_every_destroy_step_is_tried_and_the_failed_ones_returned(tmp_path):
    """auto-od8ch (validator): a destroy that fails and a FolderDir root that
    cannot be removed are both reported; the other steps still run."""
    import shutil
    import subprocess

    from tools.fleet.hostsvc.folder_volumes import FolderVolumes

    zfs = _Zfs()
    g = "0d8c" * 4 + "ab" * 24
    volumes = FolderVolumes(tmp_path, run=zfs)
    volumes.ensure(g, "docs", 0)
    image = volumes.image(g, "docs", "1e1e").split("/")
    zfs.datasets.update("/".join(image[:i]) for i in range(1, len(image) + 1))

    def run(cmd, check=True):
        if cmd[:3] == ["zfs", "destroy", "-r"] and "folders-img" in cmd[-1]:
            raise subprocess.CalledProcessError(1, cmd, "", "dataset is busy")
        return zfs(cmd, check=check)

    volumes.run = run
    shutil.rmtree(tmp_path / g)                           # ensure made <root>/<genesis>/docs
    (tmp_path / g).write_text("not a directory")          # rmtree refuses it
    failed = volumes.destroy_org(g)
    assert [(kind, target) for kind, target, _err in failed] == [
        ("destroy", f"data/fc/folders-img/{g}"), ("rmtree", str(tmp_path / g))]
    assert not any(d.startswith(f"data/fc/folders/{g}") for d in zfs.datasets)


def test_a_mounted_volume_grows_frozen_so_its_unflushed_files_survive(tmp_path, monkeypatch):
    """SJC-3, 2026-11-29: ``zfs set volsize`` on a mounted folder volume
    dropped the ext4's dirty inodes, and the commit written just before read
    back 0 bytes. The volume is frozen (flushed, no writes) across the size
    change, thawed even when it fails, and only then grown online."""
    import os
    import subprocess

    import pytest
    from types import SimpleNamespace

    from tools.fleet.hostsvc.folder_volumes import FolderVolumes

    g = "0d8c" * 4 + "ab" * 24
    calls = []

    def run(cmd, check=True):
        if cmd[:2] == ["zfs", "get"]:
            return SimpleNamespace(returncode=0, stdout=f"{GIB}\n", stderr="")
        if "udevadm" not in cmd:
            calls.append(" ".join(cmd))
        if cmd[:3] == ["zfs", "set", "volsize=3221225472"]:
            raise subprocess.CalledProcessError(1, cmd, "", "out of space")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    volumes = FolderVolumes(tmp_path, run=run)
    monkeypatch.setattr(os, "statvfs", lambda _p: SimpleNamespace(f_bavail=0, f_frsize=4096))
    mount, ds = volumes.mountpoint(g, "docs"), volumes.dataset(g, "docs")
    assert volumes.grow_if_needed(g, "docs", 0) == 2 * GIB
    assert calls == [f"fsfreeze -f {mount}", f"zfs set volsize=2147483648 {ds}",
                     f"fsfreeze -u {mount}", f"resize2fs /dev/zvol/{ds}"]

    calls.clear()
    with pytest.raises(subprocess.CalledProcessError):
        volumes.grow_if_needed(g, "docs", 2 * GIB)
    assert calls == [f"fsfreeze -f {mount}", f"zfs set volsize=3221225472 {ds}",
                     f"fsfreeze -u {mount}"]
