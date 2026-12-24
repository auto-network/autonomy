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


def try_place(to: Path, mount: Path | None = None, sub: str = "") -> dict:
    """Whether a folder can be written to, by writing: ``{free, total}``. The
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
    disk = shutil.disk_usage(to)
    return {"free": disk.free, "total": disk.total}


#: Our own folder on a disk or in a home folder. Without the disk there is no
#: such folder, so Docker refuses to mount it and nothing lands elsewhere.
FOLDER = "Autonomy backups"


def choose(to: Path, *, own_folder: bool = False) -> dict:
    """Make *to*, or our folder in it, a place, or take over the mark another
    computer of the person left there: ``{place, free, total}``."""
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
    found = try_place(to, mount, sub)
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
#: under WSL. A Mac's are not looked for until this was tried on one: its person
#: names the folder.
DISKS = re.compile(r"(?:/run)?/media/[^/]+/[^/]+|/media/[^/]+|/mnt/[^/]+")
NOT_DISKS = {"/mnt/wsl", "/mnt/wslg", "/mnt/host"}
FILE_SYSTEMS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "zfs", "exfat", "vfat", "ntfs", "ntfs3", "fuseblk",
                "hfsplus", "apfs", "9p", "drvfs", "virtiofs", "fuse.grpcfuse", "nfs", "nfs4", "cifs", "smb3"}


def _whole_disk(device: str) -> str:
    """The disk a partition (``major:minor``) lies on, as far as this can tell."""
    try:
        path = os.path.realpath(f"/sys/dev/block/{device}")
        return os.path.basename(os.path.dirname(path) if os.path.exists(path + "/partition") else path)
    except OSError:
        return device


def find_disks(mountinfo: str, data_device: str) -> list[dict]:
    """The other disks in a computer's list of mounts: ``[{path, same_disk}]``."""
    ours, found = _whole_disk(data_device), {}
    for line in mountinfo.splitlines():
        left, _, right = line.partition(" - ")
        fields, kind = left.split(), right.split(" ", 1)[0]
        if len(fields) < 6 or kind not in FILE_SYSTEMS or "ro" in fields[5].split(","):
            continue
        path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
        if DISKS.fullmatch(path) and path not in NOT_DISKS and "," not in path:
            # Windows' own drive holds WSL's disk file too.
            found[path] = path == "/mnt/c" or (kind not in ("9p", "drvfs", "virtiofs", "nfs", "nfs4", "cifs", "smb3")
                                               and _whole_disk(fields[2]) == ours)
    return [{"path": path, "same_disk": same} for path, same in sorted(found.items())]


def _check_place(to: Path, place: str) -> None:
    try:
        known = _read_mark(to)
    except OSError as exc:
        raise NoBackup("no-place", "the chosen place can't be read") from exc
    if not known:
        raise NoBackup("no-place", "the chosen place isn't there")
    if known != place:
        raise NoBackup("no-place", "this is another place than the chosen one")


def run(volume: Path, to: Path, *, node: str, place: str, keep: int, org_files: Path | None = None) -> dict:
    """Make one copy, read it back, and only then let the oldest go."""
    if not NODE.fullmatch(node):
        raise ValueError(f"not a computer's name here: {node!r}")
    _check_place(to, place)
    for half in to.iterdir():                             # of a run that died with the computer
        if (m := HALF.fullmatch(half.name)) and m[1] == node:
            half.unlink(missing_ok=True)
    before = _own(to, node)
    # A copy is about half the data; the first one has nothing to go by.
    taken, largest = portability.taken_sizes(volume, org_files)
    need = min(taken, 2 * before[-1].stat().st_size) if before else taken
    if shutil.disk_usage(to).free < need + SPARE:
        raise NoBackup("full", f"{need + SPARE} bytes needed there")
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
    for old in copies[:max(0, len(copies) - max(1, keep))]:
        old.unlink(missing_ok=True)
    return {"file": target.name, "bytes": target.stat().st_size, "kept": len(_own(to, node)),
            "skipped": manifest["skipped"], "left_out": manifest["left_out"], "links": manifest["links_left_out"],
            "free": shutil.disk_usage(to).free}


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
    for verb in ("try", "choose", "run", "disks"):
        p = sub.add_parser(verb)
        p.add_argument("--to", type=Path, default=Path("/to"))
        if verb == "choose":
            p.add_argument("--own-folder", action="store_true")
        if verb == "run":
            p.add_argument("--place", required=True)
            p.add_argument("--from", dest="volume", type=Path, default=Path("/from"))
            p.add_argument("--org-files", type=Path, default=Path("/from-orgs"))
            p.add_argument("--node", required=True)
            p.add_argument("--keep", type=int, required=True)
    args = parser.parse_args(argv)
    try:
        if args.verb == "try":
            done = try_place(args.to, args.to, FOLDER)      # a disk; ours will be a folder on it
        elif args.verb == "choose":
            done = choose(args.to, own_folder=args.own_folder)
        elif args.verb == "disks":                      # --to is the computer's root, read-only
            device = os.stat("/from").st_dev
            done = {"disks": find_disks((args.to / "proc/1/mountinfo").read_text(),
                                        f"{os.major(device)}:{os.minor(device)}")}
        else:
            done = run(args.volume, args.to, node=args.node, place=args.place, keep=args.keep, org_files=args.org_files)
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
