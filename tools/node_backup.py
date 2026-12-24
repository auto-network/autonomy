"""One backup of a node at work, into a folder or disk its owner chose.

Runs in a small container of its own that sees the data volume at ``/from`` and
the chosen folder at ``/to`` (tools/dashboard/plugins/backup/node_run.py starts
it), so choosing a place changes nothing in the installation. What it says goes
to standard output, one JSON line each: ``{"step": ...}`` while it works, and
last ``{"ok": true, ...}`` or ``{"ok": false, "why": ...}``.

It runs as root there, because the copy needs files that only their session
may read, and hands what it writes to the owner of the chosen folder: that is
the person, who has to be able to open and carry it.

A place is known by a file this writes there once. A disk that isn't connected
leaves an empty folder where it is mounted, and without the file nothing is
written into that: the copy would fill the computer's own disk.
"""
from __future__ import annotations

import argparse
import errno
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from tools import portability

PLACE = ".autonomy-backup-place"
#: A computer's own name for good: what it is called, and a random piece that
#: two computers of one name don't share.
NODE = re.compile(r"[a-z0-9-]{1,40}-[0-9a-f]{6}")
NAME = re.compile(r"autonomy-([a-z0-9-]{1,40}-[0-9a-f]{6})-\d{8}-\d{6}\.tar\.gz")
HALF = re.compile(r"\." + NAME.pattern + r"\.[^.]+\.tmp")
MARK = re.compile(r"[0-9a-f]{32}")
#: Always left free on the chosen disk.
SPARE = 1024 ** 3
#: How often a copy is tried anew because a shared folder changed under it.
TRIES = 3


class NoBackup(Exception):
    """*why* is one of the words of autonomy.backup.state."""

    def __init__(self, why: str, detail: str = "") -> None:
        super().__init__(detail or why)
        self.why = why


def say(**what) -> None:
    print(json.dumps(what), flush=True)


def _plain(path: Path, flags: int) -> int:
    """Open a file in the chosen folder, which may be a stick from anywhere,
    and never through a link there: this runs as root beside the data."""
    descriptor = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600)
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise OSError(errno.ELOOP, "not a plain file")
    return descriptor


def _read_mark(to: Path) -> str:
    """The place's mark; empty when there is none."""
    try:
        with os.fdopen(_plain(to / PLACE, os.O_RDONLY), "rb") as stream:
            return stream.read(200).decode("ascii", "replace").strip()
    except FileNotFoundError:
        return ""


def _hand_over(path: Path, to: Path) -> None:
    """Give *path* to the owner of the chosen folder, where the disk knows
    owners and this runs as root."""
    if os.geteuid() == 0:
        owner = to.stat()
        try:
            os.chown(path, owner.st_uid, owner.st_gid, follow_symlinks=False)
        except OSError:                         # exFAT, FAT, a shared Windows folder
            pass


def _own(to: Path, node: str) -> list[Path]:
    """This computer's copies there, oldest first. Another's are never touched."""
    return sorted(p for p in to.iterdir() if (m := NAME.fullmatch(p.name)) and m[1] == node
                  and stat.S_ISREG(p.lstat().st_mode))


_VOLUME = re.compile(r"(.*/)volumes/[^/]+/_data/")


def inside(mountinfo: str, to: str, ours: tuple[str, ...], sub: str = "") -> bool:
    """Whether the folder mounted at *to* (or *sub* in it) and one of the
    volumes mounted at *ours* lie in one another, or it lies in Docker's own
    folder: a copy there would be among what is copied, or go with it. The
    computer itself says where a mount really lies, so no link hides it."""
    at = {}
    for line in mountinfo.splitlines():
        fields = line.partition(" - ")[0].split()
        if len(fields) > 4:
            at[fields[4]] = (fields[2], fields[3].rstrip("/") + "/")
    if to not in at:
        return False
    device, root = at[to]
    root += f"{sub}/" if sub else ""
    for place in ours:
        if place in at and at[place][0] == device:
            volume = at[place][1]
            docker = _VOLUME.fullmatch(volume)
            if root.startswith(docker[1] if docker and docker[1] != "/" else volume) or volume.startswith(root):
                return True
    return False


#: Under WSL: Windows' own drive, where the file lies that is Linux's whole
#: disk. That file says how large it may become, not what is left.
UNDER = Path("/under")


def _room(to: Path):
    """What is left for a place: on its own disk, or on the one under that."""
    disk = shutil.disk_usage(to)
    if UNDER.is_dir():
        under = shutil.disk_usage(UNDER)
        return under if under.free < disk.free else disk
    return disk


def _size_of(copies: list[Path]) -> int:
    return sum(p.stat().st_size for p in copies)


def try_place(to: Path, mount: Path | None = None, sub: str = "", node: str = "") -> dict:
    """Whether a folder can be written to, by writing: ``{free, total, mine, wsl}``,
    *mine* being what *node*'s copies take there already. The
    copies will lie in *sub* of what is mounted at *mount*."""
    mounts = Path("/proc/self/mountinfo")
    if mounts.is_file() and inside(mounts.read_text(errors="surrogateescape"), str(mount or to), ("/from", "/from-orgs", "/app"), sub):
        raise NoBackup("inside")
    probe = to / f".autonomy-try-{secrets.token_hex(8)}"
    try:
        with os.fdopen(_plain(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "wb") as stream:
            stream.write(b"x" * 4096)
            stream.flush()
            os.fsync(stream.fileno())
        if probe.read_bytes() != b"x" * 4096:
            raise NoBackup("not-writable")
    except OSError as exc:
        raise NoBackup("full" if exc.errno == errno.ENOSPC else "not-writable", str(exc)) from exc
    finally:
        probe.unlink(missing_ok=True)
    disk, ours = _room(to), to / sub if mount == to else to
    return {"free": disk.free, "total": disk.total, "mine": _size_of(_own(ours, node)) if node and ours.is_dir() else 0,
            "wsl": "microsoft" in os.uname().release.lower()}


#: Our own folder on a disk or in a home folder. Without the disk there is no
#: such folder, so Docker refuses to mount it and nothing lands elsewhere.
FOLDER = "Autonomy backups"


def choose(to: Path, *, own_folder: bool = False, node: str = "") -> dict:
    """Make *to*, or our folder in it, a place, or take over the mark another
    computer of the person left there: ``{place, free, total, mine, same_disk}``."""
    mount, sub = to, FOLDER if own_folder else ""
    if own_folder:
        ours = to / FOLDER
        try:
            ours.mkdir(mode=0o700, exist_ok=True)
            if ours.is_symlink():
                raise OSError(errno.ELOOP, "a link")
        except OSError as exc:
            raise NoBackup("not-writable", str(exc)) from exc
        _hand_over(ours, to)
        to = ours
    found = try_place(to, mount, sub, node)
    mounts = _mounts(Path("/proc/self/mountinfo").read_text(errors="surrogateescape")) if Path("/proc/self/mountinfo").is_file() else {}
    there, ours_ = mounts.get(str(mount)), mounts.get("/from")
    found["same_disk"] = same_disk(there, ours_) if there and ours_ else True
    mark = to / PLACE
    try:
        place = _read_mark(to)
        if not MARK.fullmatch(place):
            place = secrets.token_hex(16)
            mark.unlink(missing_ok=True)
            with os.fdopen(_plain(mark, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "w") as stream:
                stream.write(place + "\n")
            _hand_over(mark, to)
    except OSError as exc:
        raise NoBackup("not-writable", f"the mark there can't be used: {exc.strerror}") from exc
    return {"place": place, **found}


#: Where systems put a person's other disks: Linux desktops, Windows drives
#: under WSL, and a folder of its own at the top, as on a server. A Mac's are
#: not looked for until this was tried on one: its person names the folder.
DISKS = re.compile(r"(?:/run)?/media/[^/]+/[^/]+|/media/[^/]+|/mnt/[^/]+")
AT_THE_TOP = re.compile(r"/(?!(?:bin|boot|dev|efi|etc|gnu|home|lib\w*|lost[+]found|media|mnt|nix|opt|proc|recovery|root|run|"
                        r"s?bin|snap|srv|sys|tmp|usr|var|host_mnt|private|Users|Volumes)$)[^/]+")
NOT_DISKS = {"/mnt/wsl", "/mnt/wslg", "/mnt/host"}
NETWORK = {"nfs", "nfs4", "cifs", "smb3"}
FILE_SYSTEMS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "zfs", "exfat", "vfat", "ntfs", "ntfs3", "fuseblk",
                "hfsplus", "apfs", "9p", "drvfs", *NETWORK}
SYS = Path("/sys")


def _whole_disks(device: str) -> set[str]:
    """The disks a device (``major:minor``) lies on, through partitions, LVM
    and encryption, as far as this can tell."""
    path = Path(os.path.realpath(SYS / "dev" / "block" / device))
    if not path.exists():
        return {device}
    below = sorted((path / "slaves").glob("*"))
    if below:
        return set().union(*(_whole_disks((b / "dev").read_text().strip()) for b in below))
    return {path.parent.name if (path / "partition").exists() else path.name}


def _mounts(mountinfo: str) -> dict[str, tuple[str, str, str, str]]:
    """Of each place where something is mounted: device, options, kind, source."""
    found = {}
    for line in mountinfo.splitlines():
        left, _, right = line.partition(" - ")
        fields, what = left.split(), right.split()
        if len(fields) > 5 and len(what) > 1:
            path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
            found[path] = (fields[2], fields[5], what[0], what[1])
    return found


def _lies_on(mount: tuple[str, str, str, str]) -> set[str] | None:
    """What a mount lies on, in names two mounts can be compared by; None when
    that can't be told."""
    device, _options, kind, source = mount
    if kind in ("9p", "drvfs"):                           # Windows' own drive holds WSL's disk file too
        drive = re.match(r"([A-Za-z]):", source.replace("\\134", ""))
        return {f"drive {drive[1].upper()}"} if drive else None
    if kind == "zfs":
        return {f"pool {source.partition('/')[0]}"}
    if kind in NETWORK:
        return {source}
    if not device.startswith("0:"):
        return _whole_disks(device)
    known = SYS / "class" / "block" / source.rsplit("/", 1)[-1] / "dev"      # btrfs
    return _whole_disks(known.read_text().strip()) if source.startswith("/dev/") and known.is_file() else None


def same_disk(place: tuple[str, str, str, str], ours: tuple[str, str, str, str]) -> bool:
    """Whether a place lies on the disk Autonomy lies on. Who can't be told
    that it doesn't is told that it does."""
    there, here = _lies_on(place), _lies_on(ours)
    if there is None or there == {"drive C"}:
        return True
    if place[2] in ("9p", "drvfs", *NETWORK):
        return False
    return here is None or bool(there & here)


def find_disks(mountinfo: str, ours: tuple[str, str, str, str]) -> list[dict]:
    """The other disks in a computer's list of mounts: ``[{path, same_disk,
    drive}]``, *drive* being Windows' own name for it."""
    found = {}
    for path, mount in _mounts(mountinfo).items():
        if mount[2] not in FILE_SYSTEMS or "ro" in mount[1].split(",") or path in NOT_DISKS or "," in path:
            continue
        if DISKS.fullmatch(path) or (AT_THE_TOP.fullmatch(path) and not same_disk(mount, ours)):
            on = _lies_on(mount) or set()
            drive = next((name[6:] + ":" for name in on if name.startswith("drive ")), "")
            found[path] = {"path": path, "same_disk": same_disk(mount, ours), **({"drive": drive} if drive else {})}
    return [found[path] for path in sorted(found)]


def reserve(total: int, same: bool) -> int:
    """What stays free. The computer's own disk needs room: a full one stops
    Docker and every session. Of a small other one a twentieth is enough."""
    return max(10 * SPARE, total // 10) if same else min(SPARE, total // 20)


def next_takes(taken: int, last: int) -> int:
    """What the next copy takes at most: *taken* is the data's size as it lies
    there, *last* what the newest copy takes, 0 without one."""
    return min(taken, last + last // 4) if last else taken


def _check_place(to: Path, place: str) -> None:
    try:
        known = _read_mark(to)
    except OSError as exc:
        raise NoBackup("no-place", "the chosen place can't be read") from exc
    if not known:
        raise NoBackup("no-place", "the chosen place isn't there")
    if known != place:
        raise NoBackup("no-place", "this is another place than the chosen one")


def run(volume: Path, to: Path, *, node: str, place: str, keep: int, org_files: Path | None = None, same: bool = True) -> dict:
    """Make one copy, read it back, and only then let the oldest go. *same*:
    the place lies on the computer's own disk."""
    if not NODE.fullmatch(node):
        raise ValueError(f"not a computer's name here: {node!r}")
    _check_place(to, place)
    for half in to.iterdir():                             # of a run that died with the computer
        if (m := HALF.fullmatch(half.name)) and m[1] == node:
            half.unlink(missing_ok=True)
    before = _own(to, node)
    # A copy is about half the data; the first one has nothing to go by.
    taken, largest = portability.taken_sizes(volume, org_files)
    need = next_takes(taken, before[-1].stat().st_size if before else 0)
    disk = _room(to)
    spare = reserve(disk.total, same)
    if disk.free < need + spare:
        raise NoBackup("full", f"{need} bytes needed there, and {spare} stay free")
    # One database at a time lies in the container, so on the computer's disk.
    if shutil.disk_usage(tempfile.gettempdir()).free < largest + SPARE:
        raise NoBackup("own-disk-full", f"{largest + SPARE} bytes needed here")
    target = to / f"autonomy-{node}-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}.tar.gz"
    busy: frozenset = frozenset()
    say(step="copy")
    for attempt in range(1, TRIES + 1):
        try:
            manifest = portability.create_snapshot(
                volume, target, running=True, org_files=org_files, leave_out=busy if attempt == TRIES else frozenset(),
                on_verify=lambda: say(step="check"))
            break
        except portability.SnapshotBusy as exc:
            busy |= exc.folders
            if attempt == TRIES:                            # yet another one: out with it too
                manifest = portability.create_snapshot(volume, target, running=True, org_files=org_files,
                                                       leave_out=_every_folder(volume),
                                                       on_verify=lambda: say(step="check"))
                break
            time.sleep(attempt * 5)
    say(step="save")
    _hand_over(target, to)
    copies = _own(to, node)
    # Room for the next one is made now that this one is whole. Two are left in
    # any case, where there was room for two: better no new one, which is said.
    need = next_takes(taken, target.stat().st_size)
    while len(copies) > max(1, keep) or (len(copies) > min(2, keep) and _room(to).free < need + spare):
        copies.pop(0).unlink(missing_ok=True)
    return {"file": target.name, "bytes": target.stat().st_size, "kept": len(_own(to, node)),
            "skipped": manifest["skipped"], "left_out": manifest["left_out"], "links": manifest["links_left_out"],
            "free": _room(to).free}


def _every_folder(volume: Path) -> frozenset:
    home = volume / portability.LINKED_HOME
    return frozenset(p.relative_to(volume).as_posix() for p in home.glob("*/*"))


def _step_back() -> None:
    """Let everybody else go first at the disk; Docker sees to the rest."""
    try:
        subprocess.run(["ionice", "-c", "3", "-p", str(os.getpid())], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        pass


def main(argv: list[str] | None = None) -> int:
    _step_back()
    parser = argparse.ArgumentParser(prog="python -m tools.node_backup", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="verb", required=True)
    for verb in ("try", "choose", "run", "disks", "size"):
        p = sub.add_parser(verb)
        p.add_argument("--to", type=Path, default=Path("/to"))
        if verb == "choose":
            p.add_argument("--own-folder", action="store_true")
        if verb in ("try", "choose"):
            p.add_argument("--node", default="")
        if verb in ("run", "size"):
            p.add_argument("--from", dest="volume", type=Path, default=Path("/from"))
            p.add_argument("--org-files", type=Path, default=Path("/from-orgs"))
        if verb == "run":
            p.add_argument("--place", required=True)
            p.add_argument("--other-disk", action="store_true")
            p.add_argument("--node", required=True)
            p.add_argument("--keep", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        if args.verb == "try":
            done = try_place(args.to, args.to, FOLDER, args.node)      # a disk; ours will be a folder on it
        elif args.verb == "choose":
            done = choose(args.to, own_folder=args.own_folder, node=args.node)
        elif args.verb == "disks":                      # --to is the computer's root, read-only
            done = {"disks": find_disks((args.to / "proc/1/mountinfo").read_text(errors="surrogateescape"),
                                        _mounts(Path("/proc/self/mountinfo").read_text(errors="surrogateescape"))["/from"])}
        elif args.verb == "size":
            done = {"taken": portability.taken_sizes(args.volume, args.org_files)[0]}
        else:
            done = run(args.volume, args.to, node=args.node, place=args.place, keep=args.keep, org_files=args.org_files,
                       same=not args.other_disk)
    except NoBackup as exc:
        say(ok=False, why=exc.why, detail=str(exc)[:300])
        return 1
    except OSError as exc:
        say(ok=False, why="full" if exc.errno == errno.ENOSPC else "error", detail=str(exc)[:300])
        return 1
    except Exception as exc:  # noqa: BLE001 -- the last line always says how it ended
        say(ok=False, why="error", detail=f"{type(exc).__name__}: {exc}"[:300])
        return 1
    say(ok=True, **done)
    return 0


if __name__ == "__main__":
    sys.exit(main())
