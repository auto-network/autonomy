"""One backup into a chosen place: never into an unplugged disk's folder, never
below one good copy, never over a full disk, and nothing half left behind."""
import errno
import json
from collections import namedtuple
from pathlib import Path

import pytest

from tools import node_backup as nb
from tools import portability
from tools.portability import PortabilityError, restore_snapshot
from tools.tests.test_portability import _clear_store_environment, _seed_node, _share  # noqa: F401 -- the fixture gives the seeded node its own stores

Disk = namedtuple("Disk", "total used free")
ATTIC, ATTIC_TWO = "attic-0a1b2c", "attic-ffffff"


@pytest.fixture
def node(tmp_path, monkeypatch):
    volume, to = tmp_path / "volume", tmp_path / "disk"
    _seed_node(volume)
    to.mkdir()
    place = nb.choose(to)["place"]
    monkeypatch.setattr(nb.time, "sleep", lambda s: None)
    clock = iter(range(100))
    real = nb.datetime

    class Clock:
        @staticmethod
        def now(tz):
            return real(2026, 12, 24, 10, 0, next(clock), tzinfo=tz)
    monkeypatch.setattr(nb, "datetime", Clock)

    def run(**how):
        return nb.run(volume, to, **{"node": ATTIC, "place": place, "keep": 3, "same": False, **how})
    run.volume, run.to, run.place = volume, to, place
    return run


def _copies(to: Path) -> list[str]:
    return sorted(p.name for p in to.iterdir() if p.name != nb.PLACE)


def test_a_copy_that_can_be_restored(node, tmp_path):
    done = node()
    assert _copies(node.to) == [done["file"]] and done["kept"] == 1 and done["bytes"] > 0
    restore_snapshot(node.to / done["file"], tmp_path / "restored")


def test_the_oldest_go_and_nobody_elses(node):
    # the second computer is called "attic" too, and the third "attic-..." and more
    others = [f"autonomy-{ATTIC_TWO}-20200101-000000.tar.gz", f"autonomy-{ATTIC}-2-0a1b2c-20200101-000000.tar.gz",
              "holiday.tar.gz", "autonomy-attic-notes.txt"]
    for name in others:
        (node.to / name).write_text("mine")
    names = [node()["file"] for _ in range(5)]
    assert _copies(node.to) == sorted([*names[-3:], *others])


@pytest.mark.parametrize("keep", [0, -1, 1])
def test_one_good_copy_always_stays(node, keep):
    node()
    last = node(keep=keep)["file"]
    assert _copies(node.to) == [last]


def test_an_old_copy_goes_only_after_the_new_one_is_whole(node, monkeypatch):
    first = node()["file"]

    def spoiled(_path):
        raise PortabilityError("the copy differs from what was written")
    monkeypatch.setattr(portability, "verify_snapshot", spoiled)
    with pytest.raises(PortabilityError):
        node(keep=1)
    assert _copies(node.to) == [first]


@pytest.mark.parametrize("gone", ["unplugged", "another"])
def test_a_disk_that_is_not_there_gets_nothing(node, gone):
    """What is left of an unplugged disk is an empty folder on the own disk."""
    if gone == "unplugged":
        (node.to / nb.PLACE).unlink()
    else:
        (node.to / nb.PLACE).write_text("someone-elses")
    with pytest.raises(nb.NoBackup) as said:
        node()
    assert said.value.why == "no-place" and _copies(node.to) == []


def test_a_disk_is_never_filled_up(node, monkeypatch):
    first = node()["file"]
    monkeypatch.setattr(nb.shutil, "disk_usage", lambda _p: Disk(10 ** 12, 0, nb.SPARE + 10))
    with pytest.raises(nb.NoBackup) as said:
        node()
    assert said.value.why == "full" and _copies(node.to) == [first]


def test_the_computers_own_disk_keeps_more_room(node, monkeypatch):
    """A full one stops Docker and every session."""
    left = 80 * nb.SPARE                                     # of 885, a tenth has to stay
    monkeypatch.setattr(nb.shutil, "disk_usage", lambda _p: Disk(885 * nb.SPARE, 0, left))
    assert node(same=False)
    with pytest.raises(nb.NoBackup) as said:
        node(same=True)
    assert said.value.why == "full" and len(_copies(node.to)) == 1


def test_fewer_are_kept_where_there_is_little_room(node, monkeypatch):
    first = node()["bytes"]
    need = nb.next_takes(portability.taken_sizes(node.volume, None)[0], first)
    room = [nb.SPARE + need + first * 5 // 2]

    def usage(path):
        if Path(path) != node.to:
            return Disk(10 ** 12, 0, 10 ** 12)
        used = sum(p.stat().st_size for p in node.to.iterdir())
        return Disk(10 ** 12, 0, room[0] - used)
    monkeypatch.setattr(nb.shutil, "disk_usage", usage)
    names = [node(keep=7)["file"] for _ in range(4)]
    assert _copies(node.to) == names[-2:]                    # and there is room for the next one
    room[0] = nb.SPARE + need + first // 2                   # somebody else fills the disk
    with pytest.raises(nb.NoBackup) as said:
        node(keep=7)
    assert said.value.why == "full" and _copies(node.to) == names[-2:]


def test_what_a_run_left_that_died_with_the_computer_goes_with_the_next(node):
    (node.to / f".autonomy-{ATTIC}-20261223-000000.tar.gz.x1.tmp").write_bytes(b"half")
    at_work = [f".autonomy-{ATTIC}-office-aaaaaa-20261223-000000.tar.gz.x1.tmp", f".autonomy-{ATTIC_TWO}-20261223-000000.tar.gz.x1.tmp"]
    for name in at_work:
        (node.to / name).write_bytes(b"another computer's, being written")
    made = node()["file"]
    assert _copies(node.to) == sorted([made, *at_work])


def test_two_computers_share_a_place(node):
    """The second one that chooses it takes over the mark: the first goes on."""
    second = nb.choose(node.to)["place"]
    assert second == node.place
    node()
    node(node=ATTIC_TWO)
    node()
    assert len(_copies(node.to)) == 3
    (node.to / nb.PLACE).write_text("scribbled")
    assert nb.choose(node.to)["place"] not in ("scribbled", node.place)


@pytest.mark.parametrize("which", ["there", "here"])
def test_which_disk_is_full(node, monkeypatch, which):
    monkeypatch.setattr(nb.shutil, "disk_usage",
                        lambda p: Disk(10 ** 13, 0, 10 if (Path(p) == node.to) == (which == "there") else 10 ** 12))
    with pytest.raises(nb.NoBackup) as said:
        node()
    assert said.value.why == ("full" if which == "there" else "own-disk-full")


def test_the_first_copy_asks_only_for_what_it_takes(node, monkeypatch):
    """Sixty gigabytes that sessions built are no reason to refuse a stick."""
    for beside in ("worktrees/s1/node_modules", "repos/o/r.git/node_modules"):
        (node.volume / beside).mkdir(parents=True)
        with (node.volume / beside / "big").open("wb") as stream:
            stream.truncate(60 * 10 ** 9)
    (node.volume / "repos/o/r.git/.git/objects").mkdir(parents=True)
    monkeypatch.setattr(nb.shutil, "disk_usage", lambda p: Disk(32 * 10 ** 9, 0, 30 * 10 ** 9))
    assert node()["kept"] == 1


@pytest.mark.parametrize("disk_knows_owners", [True, False])
def test_the_copy_belongs_to_the_folders_owner(node, monkeypatch, disk_knows_owners):
    given = []

    def chown(path, uid, gid, *, follow_symlinks):
        assert follow_symlinks is False
        if not disk_knows_owners:
            raise PermissionError("no owners here")
        given.append((Path(path).name, uid, gid))
    monkeypatch.setattr(nb.os, "geteuid", lambda: 0)
    monkeypatch.setattr(nb.os, "chown", chown)
    done = node()
    owner = node.to.stat()
    assert given == ([(done["file"], owner.st_uid, owner.st_gid)] if disk_knows_owners else [])


def test_a_shared_folder_that_never_rests_is_left_out_and_named(node, monkeypatch, tmp_path):
    folder = _share(node.volume)
    (node.volume / "shared-folders/o/quiet/current").mkdir(parents=True)
    (node.volume / "shared-folders/o/quiet/current/q.txt").write_text("q")
    directory, count = portability._Archive.directory, []

    def busy(self, path, **kwargs):
        directory(self, path, **kwargs)
        if path.name == "shared-folders":
            count.append(1)
            (folder / "current" / f"n{len(count)}").write_text("n")
    monkeypatch.setattr(portability._Archive, "directory", busy)
    done = node()
    assert len(count) == nb.TRIES and done["skipped"]["first"] == ["shared-folders/o/f1"]
    restore_snapshot(node.to / done["file"], tmp_path / "restored")
    assert not (tmp_path / "restored/shared-folders/o/f1").exists()
    assert (tmp_path / "restored/shared-folders/o/quiet/current/q.txt").exists()


def test_the_last_line_says_how_it_ended(node, capsys):
    argv = ["run", "--from", str(node.volume), "--to", str(node.to), "--node", ATTIC, "--keep", "3", "--place"]
    assert nb.main([*argv, node.place]) == 0
    said = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [s.get("step") for s in said] == ["copy", "check", "save", None] and said[-1]["ok"] is True
    assert nb.main([*argv, "other"]) == 1
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["why"] == "no-place"


@pytest.mark.parametrize("code,why", [(errno.ENOSPC, "full"), (errno.EROFS, "not-writable"), (errno.EACCES, "not-writable")])
def test_a_place_is_tried_by_writing(tmp_path, monkeypatch, code, why):
    assert nb.try_place(tmp_path)["free"] > 0 and not list(tmp_path.iterdir())
    monkeypatch.setattr(nb.os, "fsync", lambda _fd: (_ for _ in ()).throw(OSError(code, "no")))
    with pytest.raises(nb.NoBackup) as said:
        nb.try_place(tmp_path)
    assert said.value.why == why and not list(tmp_path.iterdir())


@pytest.mark.parametrize("target", ["volume/personal.db", "volume/not-yet"])
def test_a_link_on_the_stick_is_never_followed(node, target):
    """It may come from anywhere, and this runs as root beside the data."""
    aim = node.volume.parent / target
    was = aim.read_bytes() if aim.exists() else None
    mark = node.to / nb.PLACE
    mark.unlink()
    mark.symlink_to(aim)
    with pytest.raises(nb.NoBackup) as said:
        nb.choose(node.to)
    assert said.value.why == "not-writable"
    with pytest.raises(nb.NoBackup) as said:
        node()
    assert said.value.why == "no-place"
    assert (aim.read_bytes() if aim.exists() else None) == was
    assert _copies(node.to) == []


def test_links_named_like_our_files_hurt_nothing(node):
    precious = node.volume / "personal.db"
    was = precious.read_bytes()
    (node.to / f".autonomy-{ATTIC}-20261223-000000.tar.gz.x1.tmp").symlink_to(precious)
    (node.to / f"autonomy-{ATTIC}-20200101-000000.tar.gz").symlink_to(precious)
    for _ in range(3):
        node(keep=1)
    assert precious.read_bytes() == was
    assert len([p for p in node.to.glob("autonomy-*") if not p.is_symlink()]) == 1


MOUNTS = r"""36 1 8:2 / / rw - ext4 /dev/sda2 rw
40 36 8:17 / /media/ann/T7 rw - exfat /dev/sdb1 rw
41 36 8:33 / /run/media/ann/My\040Stick rw - vfat /dev/sdc1 rw
42 36 0:50 / /mnt/c rw - 9p C:\134 rw
43 36 0:51 / /mnt/d rw - 9p D:\134 rw
44 36 0:52 / /mnt/wslg rw - tmpfs none rw
45 36 7:1 / /media/cdrom ro - iso9660 /dev/sr0 ro
46 36 0:60 / /host_mnt/c rw - virtiofs x rw
47 36 0:61 / /var/lib/docker/overlay2/x rw - overlay x rw"""


@pytest.fixture
def disks(tmp_path, monkeypatch):
    """A computer whose main disk sda is split by LVM and encryption."""
    sys, block = tmp_path / "sys", tmp_path / "sys/devices/block"
    for disk, parts in {"sda": {"8:1": "sda1", "8:3": "sda3"}, "sdb": {"8:17": "sdb1"}, "sdc": {"8:33": "sdc1"}}.items():
        for number, part in parts.items():
            (block / disk / part).mkdir(parents=True)
            (block / disk / part / "partition").write_text("1")
            (block / disk / part / "dev").write_text(number + "\n")
    for name, number, below in (("dm-0", "253:0", "sda/sda3"), ("dm-1", "253:1", "dm-0"), ("dm-2", "253:2", "sda/sda3"), ("dm-3", "253:3", "sdb/sdb1")):
        (block / name / "slaves").mkdir(parents=True)
        (block / name / "dev").write_text(number + "\n")
        (block / name / "slaves" / Path(below).name).symlink_to(block / below)
    numbers = sys / "dev/block"
    numbers.mkdir(parents=True)
    for dev in block.rglob("dev"):
        (numbers / dev.read_text().strip()).symlink_to(dev.parent)
    monkeypatch.setattr(nb, "SYS", sys)


MAIN = ("253:1", "rw", "ext4", "/dev/mapper/main")


def test_a_persons_other_disks_on_linux_and_windows(disks):
    found = MOUNTS + r"""
48 36 253:2 / /mnt/archive rw - ext4 /dev/mapper/archive rw
49 36 253:3 / /data rw - xfs /dev/mapper/big rw
50 36 0:70 / /pool rw - zfs pool/files rw
51 36 253:2 / /space rw - ext4 /dev/mapper/space rw
52 36 8:17 / /boot rw - ext4 /dev/sdb1 rw
53 36 0:71 / /mnt/nas rw - nfs4 nas:/x rw"""
    assert nb.find_disks(found, MAIN) == [
        {"path": "/data", "same_disk": False},               # below LVM another disk
        {"path": "/media/ann/T7", "same_disk": False},
        {"path": "/mnt/archive", "same_disk": True},         # looks like another one, and is a part of the main one
        {"path": "/mnt/c", "same_disk": True, "drive": "C:"}, {"path": "/mnt/d", "same_disk": False, "drive": "D:"},
        {"path": "/mnt/nas", "same_disk": False},
        {"path": "/pool", "same_disk": False}, {"path": "/run/media/ann/My Stick", "same_disk": False}]
    pool = ("0:40", "rw", "zfs", "pool/root")
    assert not [d for d in nb.find_disks(found, pool) if d["path"] == "/pool"]


@pytest.mark.parametrize("place,same", [
    (("8:1", "rw", "ext4", "/dev/sda1"), True), (("8:17", "rw", "ext4", "/dev/sdb1"), False),
    (("0:9", "rw", "9p", "C:\\134"), True), (("0:9", "rw", "9p", "D:\\134"), False),
    (("0:9", "rw", "virtiofs", "x"), True), (("0:9", "rw", "overlay", "overlay"), True)])
def test_who_cannot_be_told_that_it_is_another_disk_is_told_that_it_is_not(disks, place, same):
    assert nb.same_disk(place, MAIN) is same


def test_linux_under_windows_has_only_the_room_its_drive_has(node, tmp_path, monkeypatch):
    """The file that is its disk may become a terabyte; C: has 60 GB."""
    gb = 2 ** 30
    under = tmp_path / "c"
    monkeypatch.setattr(nb.shutil, "disk_usage", lambda p: Disk(107 * gb, 0, 9 * gb) if Path(p) == under else Disk(1007 * gb, 0, 1000 * gb))
    assert node(same=True) and nb.try_place(node.to)["free"] == 1000 * gb
    under.mkdir()
    monkeypatch.setattr(nb, "UNDER", under)
    assert nb.try_place(node.to)["free"] == 9 * gb and nb.try_place(node.to)["total"] == 107 * gb
    with pytest.raises(nb.NoBackup) as said:
        node(same=True)
    assert said.value.why == "full"


def test_the_drives_of_windows_under_wsl(disks):
    """What such a computer lists, made up: Linux's own disk, the folders WSL
    puts there itself, and two drives."""
    mounts = r"""1 0 8:16 / / rw - ext4 /dev/sdb rw
2 1 0:1 / /mnt/wsl rw - tmpfs none rw
3 1 0:2 / /mnt/wslg rw - tmpfs none rw
4 3 8:16 / /mnt/wslg/distro ro - ext4 /dev/sdb rw
5 1 0:3 / /mnt/c rw - 9p C:\134 rw,aname=drvfs;path=C:\;uid=1
6 1 0:4 / /mnt/d rw - 9p D:\134 rw,aname=drvfs;path=D:\;uid=1"""
    assert nb.find_disks(mounts, ("8:16", "rw", "ext4", "/dev/sdb")) == [
        {"path": "/mnt/c", "same_disk": True, "drive": "C:"}, {"path": "/mnt/d", "same_disk": False, "drive": "D:"}]


def test_what_stays_free():
    gb = 2 ** 30
    assert (nb.reserve(50 * gb, True), nb.reserve(885 * gb, True), nb.reserve(885 * gb, False)) == (10 * gb, 885 * gb // 10, gb)
    assert nb.reserve(2 * gb, False) == 2 * gb // 20


def test_our_own_folder_on_a_disk(tmp_path):
    first = nb.choose(tmp_path, own_folder=True)
    assert (tmp_path / nb.FOLDER / nb.PLACE).is_file() and nb.choose(tmp_path, own_folder=True)["place"] == first["place"]
    aside = tmp_path / "other"
    aside.mkdir()
    (aside / nb.FOLDER).symlink_to(tmp_path)
    with pytest.raises(nb.NoBackup):
        nb.choose(aside, own_folder=True)


@pytest.mark.parametrize("root,device,said", [
    ("/docker/volumes/n_data/_data", "8:2", True), ("/docker/volumes/n_data/_data/attachments", "8:2", True),
    ("/docker/volumes/n_orgs/_data/x", "8:2", True), ("/docker2", "8:2", False),
    ("/docker/volumes/n_data/_data", "8:17", False), ("/home/ann", "8:2", False), ("/", "8:17", False),
    ("/docker/overlay2", "8:2", True), ("/docker/volumes/other/_data", "8:2", True), ("/", "8:2", True), ("/docker", "8:2", True)])
def test_a_folder_that_is_among_what_is_copied(root, device, said):
    mounts = f"""1 0 8:2 /docker/volumes/n_data/_data /from rw - ext4 a rw
2 0 8:2 /docker/volumes/n_orgs/_data /from-orgs ro - ext4 a rw
3 0 {device} {root} /to rw - ext4 a rw"""
    assert nb.inside(mounts, "/to", ("/from", "/from-orgs", "/app")) is said
    if root == "/" and device == "8:2":                     # a disk that Docker lies on too: ours is a folder beside it
        assert not nb.inside(mounts, "/to", ("/from", "/from-orgs", "/app"), nb.FOLDER)
