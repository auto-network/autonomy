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
        ("destroy", "data/fc/folders-img/abababababab"),
        ("destroy", "data/fc/folders/abababababab")]
    assert destroy_plan(g, ["docs"], mounted=set(), images=False) == [
        ("destroy", "data/fc/folders/abababababab")]
    assert destroy_plan(g, [], mounted=set(), images=False) == []
