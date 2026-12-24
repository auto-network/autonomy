"""Portable, fail-closed node-volume snapshot and restore.

A copy is taken from a quiesced node, or from one at work. SQLite's backup API
gives each database a consistent image either way, but without a cross-store
writer barrier several databases and loose files share one moment only when
every writer is stopped. The caller says which of the two it is, and the
copy's manifest repeats it.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import io
import json
import os
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
import zlib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Callable, Iterator
from urllib.parse import quote

from tools import code_bundles, sqlite_snapshot
from tools.data_paths import (
    ATTACHED_DBS,
    ATTACHED_FILE_DIRS,
    REFUSE_REAL_DATA_FALLBACK_ENV,
    STORE_MANIFEST,
    resolve_store,
)


SNAPSHOT_FORMAT_VERSION = 1
VOLUME_SCHEMA_VERSION = 1
SNAPSHOT_MANIFEST = "snapshot-manifest.json"
VOLUME_PAYLOAD = "volume"
BEADS_PAYLOAD = "external/beads.sql"
#: The files given to organizations' workspaces: a volume of their own.
ORG_FILES = "workspace-files"
#: The store whose links belong to its contents (folderkit's generations).
LINKED_STORE = "shared_folders"
VOLUME_STAMP = ".autonomy-volume.json"


#: What is left out on purpose, as it is said to a person.
KEPT_OUT_WORDS = {
    "open sign-ins": {"identity_sessions", "dashboard_session_secret"},
    "the certificate's key": {"tls_cert", "tls_key"},
    "signed-in websites": {"browser_profiles"},
    "the keys of notifications and of ChatGPT": {"web_push", "web_push_keys", "mcp_relay"},
    "the task tracker's password": {"beads"},
    "files sessions never saved": {"kept_work"},
}


class PortabilityError(RuntimeError):
    """A snapshot, restore, or migration contract was refused."""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        # A file name on Linux may be any bytes. One that isn't UTF-8 stands
        # in the list as those bytes, so it comes back as it was.
    ).encode("utf-8", "surrogateescape")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _relative_to(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError as exc:
        raise PortabilityError(f"path escapes the volume: {path}") from exc


def _assert_no_symlink(path: Path, *, root: Path) -> None:
    current = path
    while current != root:
        if current.is_symlink():
            raise PortabilityError(
                f"refusing symlink in portable volume: {_relative_to(current, root)}"
            )
        current = current.parent


def _sqlite_backup(source: Path, target: Path) -> None:
    try:
        sqlite_snapshot.snapshot(source, target)
    except sqlite_snapshot.SnapshotError as exc:
        raise PortabilityError(str(exc)) from exc


class SnapshotBusy(PortabilityError):
    """Shared folders that may only be copied whole changed meanwhile: try
    again, or pass *folders* as ``leave_out``."""

    def __init__(self, folders: frozenset) -> None:
        super().__init__(f"changed while they were copied: {', '.join(sorted(folders))}")
        self.folders = folders


#: Where the shared folders lie in the volume.
LINKED_HOME = next(s.relative for s in STORE_MANIFEST if s.key == LINKED_STORE)


#: Parts of a shared folder that are on their way to or from other computers.
#: Half of one would stand in a restored node as if it were whole; the service
#: makes them anew from the folder itself.
IN_TRANSIT = ("deltas", "staging", "incoming")


def _shared_folder(folder: Path) -> tuple[dict, bool]:
    """What stands in one shared folder, without the parts that belong to
    sessions at work, and whether all of it can be read. A file missing from
    it after a restore would reach the whole organization as a deletion."""
    seen, readable = {}, True
    for base, dirs, files in os.walk(folder, onerror=lambda exc: seen.update({"unreadable": str(exc)})):
        if Path(base) == folder:
            dirs[:] = [d for d in dirs if d not in ("work", *IN_TRANSIT)]
        for name in files:
            path = Path(base) / name
            try:
                info = path.lstat()
            except OSError:
                continue
            seen[str(path)] = (info.st_ino, info.st_size, info.st_mtime_ns)
            if not path.is_symlink() and not os.access(path, os.R_OK):
                readable = False
    return seen, readable and "unreadable" not in seen


class _Reader:
    """The first *size* bytes of an open file, hashed on the way. A file that
    grows meanwhile ends where it was opened; one that shrinks is filled up,
    because its size already stands in the archive."""

    def __init__(self, stream, size: int) -> None:
        self.stream, self.left, self.digest, self.filled = stream, size, hashlib.sha256(), False

    def read(self, count: int = -1) -> bytes:
        count = self.left if count < 0 else min(count, self.left)
        try:
            block = self.stream.read(count)
        except OSError:                         # a bad spot on the disk: this file, not the copy
            block = b""
        if len(block) < count:
            self.filled = True
            block += b"\0" * (count - len(block))
        self.left -= len(block)
        self.digest.update(block)
        return block


class _Archive:
    """What goes into a snapshot, written once and straight into the archive.
    Only one database at a time lies in *scratch*, so a copy needs no room for
    a second volume and nothing of it is built on the destination.

    A link is never followed, and neither it nor a socket or pipe is copied:
    assistants leave them in their folders; they are counted. Among the
    organizations' stores one is refused: nothing may be missing there.

    *running*: the app is at work. A file may then vanish, shrink or be
    unreadable: it is left out and named, never a reason to have no copy. With
    the services stopped it is a fault. A database is never left out."""

    def __init__(self, archive: tarfile.TarFile, root: Path, scratch: Path, *, running: bool,
                 part: str = VOLUME_PAYLOAD) -> None:
        self.archive, self.root, self.scratch, self.running = archive, root, scratch, running
        self.part = part
        self.rows: list[dict] = []
        self.skipped: list[str] = []
        self.links: dict[str, int] = {}
        self.kept_links: list[dict] = []

    def _skip(self, path: Path, why: str) -> None:
        if not self.running:
            raise PortabilityError(f"{why}, so a session may still be at work: {_relative_to(path, self.root)}")
        self.skipped.append(_relative_to(path, self.root))

    def _not_a_file(self, path: Path) -> None:
        top = PurePosixPath(_relative_to(path, self.root)).parts[0]
        if self.part != VOLUME_PAYLOAD:
            top = self.part
        elif top == "orgs":
            raise PortabilityError(f"refusing symlink or special file: {_relative_to(path, self.root)}")
        if top == LINKED_HOME and path.is_symlink():
            self.kept_links.append({"path": _relative_to(path, self.root), "target": os.readlink(path)})
            return
        self.links[top] = self.links.get(top, 0) + 1

    def _info(self, relative: str, info: os.stat_result) -> tarfile.TarInfo:
        member = tarfile.TarInfo(f"{self.part}/{relative}")
        member.mode, member.mtime = stat.S_IMODE(info.st_mode), int(info.st_mtime)
        member.uid, member.gid = info.st_uid, info.st_gid
        return member

    def file(self, source: Path, *, relative: str | None = None, required: bool = False) -> None:
        relative = relative or _relative_to(source, self.root)
        try:
            descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError as exc:
            if required:
                raise PortabilityError(f"could not read {relative}: {exc}") from exc
            if exc.errno in (errno.ELOOP, errno.ENXIO):     # a link, a socket
                return self._not_a_file(source)
            return self._skip(source, "a file can't be read or is gone")
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                return self._not_a_file(source)
            member, reader = self._info(relative, info), _Reader(stream, info.st_size)
            member.size = info.st_size
            self.archive.addfile(member, reader)
        if reader.filled:
            if required or not self.running:
                raise PortabilityError(f"{relative} changed while it was copied")
            self.skipped.append(relative)
        self.rows.append({"path": relative, "sha256": reader.digest.hexdigest(),
                          "size": member.size, "mode": member.mode})

    def database(self, source: Path) -> None:
        _assert_no_symlink(source, root=self.root)
        copy = self.scratch / "store.db"
        try:
            _sqlite_backup(source, copy)
            self.file(copy, relative=_relative_to(source, self.root), required=True)
        finally:
            copy.unlink(missing_ok=True)

    def directory(self, folder: Path, *, but: frozenset = frozenset()) -> None:
        """*folder* with all in it, except the paths in *but*."""
        try:
            info = folder.lstat()
            if not stat.S_ISDIR(info.st_mode):
                return self._not_a_file(folder)
            entries = sorted(folder.iterdir())
        except OSError:
            return self._skip(folder, "a folder can't be read or is gone")
        member = self._info(_relative_to(folder, self.root), info)
        member.type = tarfile.DIRTYPE
        self.archive.addfile(member)
        for entry in entries:
            if entry in but:
                continue
            if entry.is_dir() and not entry.is_symlink():
                self.directory(entry, but=but)
            else:
                self.file(entry)


def _org_databases(orgs: Path) -> tuple[list[Path], frozenset]:
    """The organizations' databases, and what the plain copy of the folder
    skips: them and their sidecars, whose state is in the copy already. They
    lie directly in it; deeper down lie attached files, whatever their name."""
    databases = sorted(orgs.glob("*.db"))
    return databases, frozenset([*databases, *(Path(f"{d}{end}") for d in databases for end in ("-wal", "-shm"))])


def _resolved_store_path(volume_root: Path, key: str, relative: str) -> Path:
    expected = (volume_root / relative).resolve()
    resolved = resolve_store(key, root=volume_root).resolve()
    if resolved != expected:
        raise PortabilityError(
            f"store {key!r} resolves outside the selected volume: "
            f"{resolved} != {expected}"
        )
    return resolved


#: True of this computer alone and wrong on any other, so it is in no snapshot,
#: and not worth a word to the person: the boot id (dashboard/computer_restart.py),
#: and which workspaces its tasks wait for (agents/dispatcher.py), written anew at
#: the dispatcher's next look.
OF_THIS_COMPUTER = ("computer_boot.state", "workspace-reach-waits.json")


def _left_out(root: Path) -> list[dict]:
    """What lies in the volume and is in no snapshot, by name and size: a
    person who relies on the copy has to be told, in names of folders only."""
    taken = {PurePosixPath(store.relative).parts[0] for store in STORE_MANIFEST}
    taken |= {*ATTACHED_FILE_DIRS, *ATTACHED_DBS, VOLUME_STAMP, *code_bundles.HOMES, *OF_THIS_COMPUTER}
    taken |= {f"{db}{end}" for db in (*ATTACHED_DBS, *(store.relative for store in STORE_MANIFEST if store.kind == "db"))
              for end in ("-wal", "-shm", "-journal")}
    rows = []
    for entry in sorted(root.iterdir()):
        if entry.name in taken:
            continue
        size = 0
        for path in [entry, *(entry.rglob("*") if entry.is_dir() and not entry.is_symlink() else ())]:
            try:
                info = path.lstat()
            except OSError:                 # gone meanwhile: the app may be at work
                continue
            size += info.st_size if stat.S_ISREG(info.st_mode) else 0
        rows.append({"name": entry.name, "size": size})
    return rows


def taken_sizes(root: Path, org_files: Path | None = None) -> tuple[int, int]:
    """(bytes a copy takes before it is packed, bytes of its largest
    database, which lies beside the app for a moment)."""
    total = largest = 0
    for store in STORE_MANIFEST:
        if store.kept_out is None:
            places = [root / store.relative]
            for path in places if store.kind != "dir" else (root / store.relative).rglob("*"):
                try:
                    size = path.lstat().st_size
                except OSError:
                    continue
                total += size
                if store.kind == "db" or (store.key == "orgs" and path.parent == root / store.relative):
                    largest = max(largest, size)
    clones = [root / clone for clone in code_bundles.clones(root)]
    for place in (*(root / name for name in (*ATTACHED_DBS, *ATTACHED_FILE_DIRS)),
                  *((clone / ".git" if (clone / ".git").is_dir() else clone) / "objects" for clone in clones),
                  *([org_files] if org_files is not None else [])):
        for path in [place, *place.rglob("*")]:
            try:
                total += path.lstat().st_size
            except OSError:
                continue
    return total, largest


def _snapshot_id(manifest_without_id: dict) -> str:
    return hashlib.sha256(_canonical_json(manifest_without_id)).hexdigest()


def _read_volume_version(volume_root: Path) -> int:
    stamp = volume_root / VOLUME_STAMP
    if not stamp.exists():
        return 0
    if stamp.is_symlink() or not stamp.is_file():
        raise PortabilityError(f"invalid volume version stamp: {stamp}")
    try:
        payload = json.loads(stamp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PortabilityError(f"unreadable volume version stamp: {exc}") from exc
    if payload.get("format") != "autonomy-volume":
        raise PortabilityError("volume version stamp has an unknown format")
    version = payload.get("schema_version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 0:
        raise PortabilityError("volume version stamp has an invalid schema_version")
    return version


def create_snapshot(
    volume_root: Path | str,
    artifact: Path | str,
    *,
    quiesced: bool = False,
    running: bool = False,
    beads_present: bool = False,
    beads_dump: Path | str | None = None,
    leave_out: frozenset = frozenset(),
    org_files: Path | str | None = None,
    on_verify: Callable[[], None] | None = None,
) -> dict:
    """Create one portable artifact from a node data volume.

    *quiesced*: every writer is stopped, and the copy is one moment of the
    whole node. *running*: the app is at work. Each database is whole in
    itself, two of them may be seconds apart; the databases come first and
    the files after them, so no record names a file that isn't there.

    *org_files*: the volume with the files given to organizations' workspaces,
    which is restored to a volume of its own."""
    if quiesced == running:
        raise PortabilityError(
            "portable snapshots require a quiesced node: stop the dashboard and "
            "pass --quiesced, or pass --running for a copy of a node at work"
        )
    root = Path(volume_root).resolve()
    output = Path(artifact).resolve()
    if not root.is_dir():
        raise PortabilityError(f"volume root is not a directory: {root}")
    if output.exists():
        raise PortabilityError(f"refusing to overwrite snapshot artifact: {output}")
    try:
        output.relative_to(root)
    except ValueError:
        pass
    else:
        raise PortabilityError("snapshot artifact must be outside the source volume")
    orgs_path = _resolved_store_path(root, "orgs", "orgs")
    personal_homes = (orgs_path.parent / "personal.db", orgs_path / "personal.db")
    if not any(p.is_file() for p in personal_homes):
        raise PortabilityError(
            "selected volume is not an initialized node "
            "(the personal store is required)"
        )

    dump_path = Path(beads_dump).resolve() if beads_dump is not None else None
    if beads_present and dump_path is None:
        raise PortabilityError(
            "beads is declared present but no consistent --beads-dump was supplied"
        )
    if dump_path is not None:
        if not dump_path.is_file() or dump_path.is_symlink():
            raise PortabilityError(f"invalid beads dump: {dump_path}")
        beads_present = True

    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{output.name}.", suffix=".tmp", dir=str(output.parent))
    temporary_artifact = Path(temporary_name)
    try:
        with tempfile.TemporaryDirectory(prefix="autonomy-snapshot-") as scratch, \
                os.fdopen(descriptor, "wb") as stream:
            with tarfile.open(fileobj=stream, mode="w:gz") as archive:
                into = _Archive(archive, root, Path(scratch), running=running)
                manifest = _fill(into, dump_path, beads_present, leave_out,
                                 Path(org_files).resolve() if org_files is not None else None)
                body = _canonical_json(manifest) + b"\n"
                member = tarfile.TarInfo(SNAPSHOT_MANIFEST)
                member.size, member.mode = len(body), 0o600
                archive.addfile(member, io.BytesIO(body))
            stream.flush()
            os.fsync(stream.fileno())
        if on_verify is not None:
            on_verify()
        verify_snapshot(temporary_artifact)
        _publish(temporary_artifact, output)
    finally:
        temporary_artifact.unlink(missing_ok=True)
    return manifest


def _fill(into: _Archive, dump_path: Path | None, beads_present: bool, leave_out: frozenset,
          org_files: Path | None) -> dict:
    """Write the volume into the archive; returns the manifest."""
    root, stores, taken = into.root, [], []
    for store in STORE_MANIFEST:
        source = _resolved_store_path(root, store.key, store.relative)
        # The tracker's folder is only the way to its data, which is in a copy
        # with a beads dump alone.
        kept_out = source.exists() and (store.kept_out is not None or (store.key == "beads" and not beads_present))
        present = source.exists() and not kept_out
        stores.append({"key": store.key, "relative": store.relative, "kind": store.kind,
                       "present": present, **({"kept_out": True} if kept_out else {})})
        if present:
            taken.append((store, source))
    into.archive.addfile(_folder(VOLUME_PAYLOAD))

    # The databases before the files: a file that arrives meanwhile is one too
    # many, a record without its file would be a loss. The shared folders
    # before the databases that say which generation they are at, and both only
    # if nothing moved until the last of them was copied.
    shared = next((source for store, source in taken if store.key == LINKED_STORE and into.running), None)
    standing = _shared_folders(into, shared, leave_out) if shared is not None else {}
    skip: dict[str, frozenset] = {}
    for store, source in taken:
        if store.kind == "db":
            into.database(source)
        elif store.key == "orgs":
            _assert_no_symlink(source, root=root)
            databases, skip[store.key] = _org_databases(source)
            for database in databases:
                into.database(database)
    for name in ATTACHED_DBS:
        if (root / name).exists():
            into.database(root / name)
    busy = frozenset(_relative_to(folder, root) for folder, was in standing.items() if _shared_folder(folder)[0] != was)
    if busy:
        raise SnapshotBusy(busy)
    for store, source in taken:
        if store.kind == "file":
            into.file(source, required=True)
        elif store.kind == "dir" and source != shared:
            into.directory(source, but=skip.get(store.key, frozenset()))
        elif store.kind not in ("db", "dir"):
            raise PortabilityError(f"unsupported store kind {store.kind!r} for {store.key!r}")

    attached = [{"relative": name, "present": (root / name).exists()}
                for name in (*ATTACHED_DBS, *ATTACHED_FILE_DIRS)]
    for name in ATTACHED_FILE_DIRS:
        if (root / name).exists():
            into.directory(root / name)
    code = code_bundles.bundle_all(
        root, into.scratch, lambda made, name: into.file(made, relative=name, required=True))
    if (root / VOLUME_STAMP).exists():
        into.file(root / VOLUME_STAMP, required=True)

    given: dict = {"present": False}
    if org_files is not None and org_files.is_dir() and any(org_files.iterdir()):
        beside = _Archive(into.archive, org_files, into.scratch, running=into.running, part=ORG_FILES)
        into.archive.addfile(_folder(ORG_FILES))
        for entry in sorted(org_files.iterdir()):
            if entry.is_dir() and not entry.is_symlink():
                beside.directory(entry)
            else:
                beside.file(entry)
        into.skipped += [f"{ORG_FILES}/{name}" for name in beside.skipped]
        into.links.update(beside.links)
        given = {"present": True, "files": sorted(beside.rows, key=lambda row: row["path"])}

    beads: dict = {"present": beads_present}
    if dump_path is not None:
        info = dump_path.stat()
        member = tarfile.TarInfo(BEADS_PAYLOAD)
        member.size, member.mode, member.mtime = info.st_size, stat.S_IMODE(info.st_mode), int(info.st_mtime)
        with dump_path.open("rb") as stream:
            reader = _Reader(stream, info.st_size)
            into.archive.addfile(member, reader)
        if reader.filled:
            raise PortabilityError("the beads dump changed while it was copied")
        beads.update({"path": BEADS_PAYLOAD, "sha256": reader.digest.hexdigest(), "size": info.st_size})

    manifest: dict = {
        "format": "autonomy-node-snapshot",
        "format_version": SNAPSHOT_FORMAT_VERSION,
        "created_at": _utc_now(),
        "consistency": "running" if into.running else "quiesced",
        "volume_schema_version": _read_volume_version(root),
        "stores": stores,
        "attached": attached,
        "org_files": given,
        "code": code,
        "left_out": _left_out(root),
        "links": into.kept_links,
        "links_left_out": into.links,
        "skipped": {"count": len(into.skipped), "first": into.skipped[:50]},
        "files": sorted(into.rows, key=lambda row: row["path"]),
        "beads": beads,
    }
    manifest["snapshot_id"] = _snapshot_id(manifest)
    return manifest


def _shared_folders(into: _Archive, home: Path, leave_out: frozenset) -> dict:
    """Copy the shared folders of a node at work, each whole or not at all.
    One that stays out lacks its state file too, so a restored node takes it
    for one it never had and fetches it; it takes no edit before that.
    Returns what stood in each one that was copied, to be held against later."""
    before, out = {}, set()
    for folder in sorted(p for p in home.glob("*/*") if p.is_dir() and not p.is_symlink()):
        before[folder], readable = _shared_folder(folder)
        if not readable or _relative_to(folder, into.root) in leave_out:
            out.add(folder)
            into.skipped.append(_relative_to(folder, into.root))
    into.directory(home, but=frozenset(out | {folder / part for folder in before for part in IN_TRANSIT}))
    return {folder: was for folder, was in before.items() if folder not in out}


def _folder(name: str) -> tarfile.TarInfo:
    member = tarfile.TarInfo(name)
    member.type, member.mode = tarfile.DIRTYPE, 0o700
    return member


def verify_snapshot(artifact: Path | str) -> dict:
    """Read an artifact back and hold every file against its manifest, without
    unpacking it. The disk's cache is let go first where the system can."""
    path = Path(artifact)
    found: dict[str, tuple[str, int]] = {}
    manifest = None
    try:
        with path.open("rb") as stream:
            if hasattr(os, "posix_fadvise"):
                os.posix_fadvise(stream.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            with tarfile.open(fileobj=stream, mode="r|gz") as archive:
                for member in archive:
                    if not member.isfile():
                        continue
                    content = archive.extractfile(member)
                    if member.name == SNAPSHOT_MANIFEST:
                        manifest = json.loads(content.read().decode("utf-8", "surrogateescape"))
                        continue
                    digest = hashlib.sha256()
                    for block in iter(lambda: content.read(1024 * 1024), b""):
                        digest.update(block)
                    found[member.name] = (digest.hexdigest(), member.size)
    except (OSError, EOFError, zlib.error, tarfile.TarError, ValueError) as exc:
        raise PortabilityError(f"the copy can't be read back: {exc}") from exc
    if not isinstance(manifest, dict) or manifest.get("snapshot_id") != _snapshot_id(
            {k: v for k, v in manifest.items() if k != "snapshot_id"}):
        raise PortabilityError("the copy can't be read back: its manifest is missing or altered")
    wanted = {f"{VOLUME_PAYLOAD}/{r['path']}": (r["sha256"], r["size"]) for r in manifest["files"]}
    wanted.update({f"{ORG_FILES}/{r['path']}": (r["sha256"], r["size"])
                   for r in manifest["org_files"].get("files", [])})
    if manifest["beads"]["present"]:
        wanted[BEADS_PAYLOAD] = (manifest["beads"]["sha256"], manifest["beads"]["size"])
    if found != wanted:
        raise PortabilityError("the copy differs from what was written")
    return manifest


def _publish(temporary: Path, output: Path) -> None:
    """Give a finished artifact its name, never over another one. A link does
    that in one step; exFAT and FAT, the format of most USB disks, have none."""
    try:
        os.link(temporary, output)
    except FileExistsError as exc:
        raise PortabilityError(f"refusing to overwrite snapshot artifact: {output}") from exc
    except OSError:
        if output.exists():
            raise PortabilityError(f"refusing to overwrite snapshot artifact: {output}")
        os.rename(temporary, output)


def _safe_extract(artifact: Path, destination: Path) -> None:
    try:
        archive = tarfile.open(artifact, "r:*")
    except (OSError, tarfile.TarError) as exc:
        raise PortabilityError(f"unreadable snapshot artifact: {exc}") from exc
    with archive:
        seen: set[str] = set()
        for member in archive.getmembers():
            pure = PurePosixPath(member.name)
            canonical_name = pure.as_posix()
            if member.name != canonical_name:
                raise PortabilityError(
                    f"non-canonical path in snapshot artifact: {member.name!r}"
                )
            if canonical_name in seen:
                raise PortabilityError(
                    f"duplicate path in snapshot artifact: {member.name!r}"
                )
            seen.add(canonical_name)
            if (
                pure.is_absolute()
                or ".." in pure.parts
                or not pure.parts
                or pure.parts[0] not in {SNAPSHOT_MANIFEST, VOLUME_PAYLOAD, ORG_FILES, "external"}
                or (
                    pure.parts[0] == SNAPSHOT_MANIFEST
                    and len(pure.parts) != 1
                )
                or (
                    pure.parts[0] == "external"
                    and pure.as_posix() not in {"external", BEADS_PAYLOAD}
                )
            ):
                raise PortabilityError(
                    f"unsafe path in snapshot artifact: {member.name!r}"
                )
            if member.issym() or member.islnk() or member.isdev():
                raise PortabilityError(
                    f"refusing linked/device artifact member: {member.name!r}"
                )
            target = destination.joinpath(*pure.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                target.chmod(member.mode & 0o777)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise PortabilityError(
                        f"could not read artifact member: {member.name!r}"
                    )
                with source, target.open("wb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(member.mode & 0o777)
            else:
                raise PortabilityError(
                    f"unsupported artifact member: {member.name!r}"
                )


def _load_and_validate_snapshot(stage: Path) -> dict:
    manifest_path = stage / SNAPSHOT_MANIFEST
    payload_root = stage / VOLUME_PAYLOAD
    if not manifest_path.is_file() or not payload_root.is_dir():
        raise PortabilityError("snapshot is missing its manifest or volume payload")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8", errors="surrogateescape"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PortabilityError(f"snapshot manifest is unreadable: {exc}") from exc
    if not isinstance(manifest, dict):
        raise PortabilityError("snapshot manifest must be a JSON object")
    if (
        manifest.get("format") != "autonomy-node-snapshot"
        or manifest.get("format_version") != SNAPSHOT_FORMAT_VERSION
        or manifest.get("consistency") not in {"quiesced", "running"}
    ):
        raise PortabilityError("unsupported snapshot format or consistency mode")
    claimed_id = manifest.get("snapshot_id")
    body = dict(manifest)
    body.pop("snapshot_id", None)
    if not isinstance(claimed_id, str) or claimed_id != _snapshot_id(body):
        raise PortabilityError("snapshot manifest identity does not verify")
    snapshot_volume_version = manifest.get("volume_schema_version")
    if (
        not isinstance(snapshot_volume_version, int)
        or isinstance(snapshot_volume_version, bool)
        or snapshot_volume_version < 0
        or snapshot_volume_version != _read_volume_version(payload_root)
    ):
        raise PortabilityError(
            "snapshot volume schema version does not match its payload"
        )

    # A copy from an older release knows fewer stores: the ones it lacks start
    # empty here. One with a store this node doesn't know is from a newer one.
    known = {store.key: store for store in STORE_MANIFEST}
    store_rows = manifest.get("stores", [])
    if not isinstance(store_rows, list) or not all(
        isinstance(row, dict) for row in store_rows
    ):
        raise PortabilityError("snapshot has an invalid store manifest")
    keys = [row.get("key") for row in store_rows]
    if not all(isinstance(key, str) for key in keys) or len(set(keys)) != len(keys):
        raise PortabilityError("snapshot has an invalid store manifest")
    if unknown := sorted(set(keys) - set(known)):
        raise PortabilityError(
            "this snapshot is from a newer release than this node; it has "
            f"{', '.join(unknown)}. Install that release first"
        )
    if not {"orgs", "personal"} <= set(keys):
        raise PortabilityError("snapshot has an invalid store manifest")
    declared: list[tuple[str, str, object]] = []
    for row in store_rows:
        store = known[row["key"]]
        if (row.get("relative"), row.get("kind")) != (store.relative, store.kind):
            raise PortabilityError("snapshot store manifest does not match this node")
        declared.append((store.relative, store.kind, row.get("present")))
    attached = manifest.get("attached", [])
    if not isinstance(attached, list) or not all(
        isinstance(row, dict) and row.get("relative") in (*ATTACHED_DBS, *ATTACHED_FILE_DIRS) for row in attached
    ):
        raise PortabilityError("snapshot has an invalid list of attached files")
    declared += [(row["relative"], "db" if row["relative"] in ATTACHED_DBS else "dir", row.get("present"))
                 for row in attached]
    _check_links(manifest, payload_root)
    for relative, kind, present in declared:
        if not isinstance(present, bool):
            raise PortabilityError(
                f"snapshot store {relative!r} has an invalid presence marker"
            )
        store_path = payload_root / relative
        if present != store_path.exists():
            raise PortabilityError(
                f"snapshot store {relative!r} presence does not match its payload"
            )
        if present and kind == "dir" and not store_path.is_dir():
            raise PortabilityError(f"snapshot store {relative!r} is not a directory")
        if present and kind in {"db", "file"} and not store_path.is_file():
            raise PortabilityError(f"snapshot store {relative!r} is not a file")

    actual_files = _check_files(manifest.get("files", []), payload_root)
    expected_files = set(actual_files)
    try:
        code_bundles.check(manifest.get("code", []), expected_files)
    except code_bundles.NoBundle as exc:
        raise PortabilityError(f"snapshot has {exc}") from exc
    given = manifest.get("org_files", {"present": False})
    if not isinstance(given, dict) or not isinstance(given.get("present"), bool) \
            or given["present"] != (stage / ORG_FILES).is_dir():
        raise PortabilityError("snapshot has an invalid list of workspace files")
    if given["present"]:
        _check_files(given.get("files", []), stage / ORG_FILES)

    sqlite_paths = {
        store.relative
        for store in STORE_MANIFEST
        if store.kind == "db"
    } | set(ATTACHED_DBS)
    sqlite_paths.update(
        relative
        for relative in actual_files
        if PurePosixPath(relative).parent.as_posix() == "orgs" and relative.endswith(".db")
    )
    for relative in sorted(sqlite_paths & actual_files.keys()):
        try:
            conn = sqlite3.connect(
                f"file:{quote(str(actual_files[relative]), safe='/')}?mode=ro",
                uri=True,
            )
            try:
                sqlite_snapshot.verify(conn, relative)
            finally:
                conn.close()
        except (sqlite3.Error, sqlite_snapshot.SnapshotError) as exc:
            raise PortabilityError(
                f"restored SQLite store is unreadable: {relative}: {exc}"
            ) from exc
        for end in ("-wal", "-shm"):    # made by looking; the copy brings none
            Path(f"{actual_files[relative]}{end}").unlink(missing_ok=True)

    beads = manifest.get("beads")
    if not isinstance(beads, dict) or not isinstance(beads.get("present"), bool):
        raise PortabilityError("snapshot has an invalid beads declaration")
    beads_path = stage / BEADS_PAYLOAD
    if beads["present"]:
        if (
            not beads_path.is_file()
            or beads.get("path") != BEADS_PAYLOAD
            or beads.get("size") != beads_path.stat().st_size
            or beads.get("sha256") != _sha256(beads_path)
        ):
            raise PortabilityError("snapshot beads dump is missing or torn")
    elif beads_path.exists():
        raise PortabilityError("snapshot carries an undeclared beads dump")
    return manifest


def _check_files(rows: object, root: Path) -> dict[str, Path]:
    """Hold what was unpacked below *root* against its list."""
    expected: dict[str, dict] = {}
    for row in rows if isinstance(rows, list) else [None]:
        if not isinstance(row, dict) or not isinstance(row.get("path"), str):
            raise PortabilityError("snapshot contains an invalid file manifest row")
        if row["path"] in expected:
            raise PortabilityError(f"duplicate snapshot file row: {row['path']}")
        expected[row["path"]] = row
    actual = {path.relative_to(root).as_posix(): path for path in root.rglob("*") if path.is_file()}
    if set(actual) != set(expected):
        raise PortabilityError("snapshot payload is torn or has unmanifested files")
    for relative, path in actual.items():
        row = expected[relative]
        if path.is_symlink():
            raise PortabilityError(f"snapshot payload contains a symlink: {relative}")
        if row.get("size") != path.stat().st_size or row.get("sha256") != _sha256(path):
            raise PortabilityError(f"snapshot payload hash mismatch: {relative}")
        if row.get("mode") != stat.S_IMODE(path.stat().st_mode):
            raise PortabilityError(f"snapshot payload mode mismatch: {relative}")
    return actual


def _check_links(manifest: dict, payload_root: Path) -> None:
    """The links to make: only among the shared folders, each at a free place
    in a folder the copy brings. What one points to is stored, never followed."""
    links = manifest.get("links", [])
    home = PurePosixPath(next(s.relative for s in STORE_MANIFEST if s.key == LINKED_STORE))
    seen: set[str] = set()
    for row in links if isinstance(links, list) else [None]:
        path, target = (row.get("path"), row.get("target")) if isinstance(row, dict) else (None, None)
        if not isinstance(path, str) or not isinstance(target, str) or not target or "\0" in path + target:
            raise PortabilityError("snapshot has an invalid list of links")
        pure = PurePosixPath(path)
        place = payload_root / path
        if (
            pure.as_posix() != path
            or ".." in pure.parts
            or home not in pure.parents
            or path in seen
            or os.path.lexists(place)
            or not place.parent.is_dir()
        ):
            raise PortabilityError(f"snapshot has a link where none may be: {path!r}")
        seen.add(path)


def restore_snapshot(
    artifact: Path | str,
    target_volume: Path | str,
    *,
    beads_output: Path | str | None = None,
    orgs_output: Path | str | None = None,
) -> dict:
    """Validate and restore an artifact into a fresh volume path."""
    source = Path(artifact).resolve()
    target = Path(target_volume).resolve()
    if not source.is_file():
        raise PortabilityError(f"snapshot artifact not found: {source}")
    target_preexists = target.exists()
    if target_preexists and any(target.iterdir()):
        raise PortabilityError(f"restore target must be fresh and empty: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(
        prefix=".autonomy-restore-",
        dir=str(target.parent),
    ) as temporary:
        stage = Path(temporary)
        staged_beads_output: Path | None = None
        try:
            _safe_extract(source, stage)
        except (EOFError, zlib.error, tarfile.TarError) as exc:
            raise PortabilityError(f"the copy is cut off or damaged: {exc}") from exc
        manifest = _load_and_validate_snapshot(stage)
        beads = manifest["beads"]
        requested_beads = Path(beads_output).resolve() if beads_output else None
        if requested_beads is not None:
            try:
                requested_beads.relative_to(target)
            except ValueError:
                pass
            else:
                raise PortabilityError(
                    "beads output must be outside the restored node volume"
                )
        if beads["present"] and requested_beads is None:
            raise PortabilityError(
                "snapshot contains beads state; pass --beads-output so it is not lost"
            )
        if requested_beads is not None:
            if not beads["present"]:
                raise PortabilityError(
                    "--beads-output was supplied but the snapshot has no beads state"
                )
            if requested_beads.exists():
                raise PortabilityError(
                    f"refusing to overwrite beads output: {requested_beads}"
                )
            requested_beads.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{requested_beads.name}.",
                suffix=".tmp",
                dir=str(requested_beads.parent),
            )
            os.close(descriptor)
            staged_beads_output = Path(temporary_name)
            try:
                shutil.copy2(stage / BEADS_PAYLOAD, staged_beads_output)
                if _sha256(staged_beads_output) != beads["sha256"]:
                    raise PortabilityError(
                        "beads dump changed while staging its restore"
                    )
            except Exception:
                staged_beads_output.unlink(missing_ok=True)
                raise

        given_to = Path(orgs_output).resolve() if orgs_output is not None else None
        if manifest.get("org_files", {}).get("present"):
            if given_to is None:
                raise PortabilityError(
                    "snapshot contains files given to organizations' workspaces; "
                    "pass --orgs-output so they are not lost")
            if given_to.exists() and any(given_to.iterdir()):
                raise PortabilityError(f"the place for the workspace files must be empty: {given_to}")
        restored_payload = stage / VOLUME_PAYLOAD
        # A copy from before may still carry what none carries now: not taken over.
        for store in STORE_MANIFEST:
            place = restored_payload / store.relative
            if store.kept_out is not None and place.exists():
                shutil.rmtree(place) if place.is_dir() else place.unlink()
                next(row for row in manifest["stores"] if row["key"] == store.key)["kept_out"] = True
        try:
            if target_preexists:
                # An existing EMPTY target is a mounted volume (e.g. the
                # container's /app/data): its mount point cannot be replaced
                # by rename (EBUSY) and it sits on a different filesystem than
                # the stage (EXDEV). Fill it child-by-child rather than
                # replacing the directory itself.
                for child in restored_payload.iterdir():
                    shutil.move(str(child), str(target / child.name))
            else:
                os.replace(restored_payload, target)
            if given_to is not None and (stage / ORG_FILES).is_dir():
                given_to.mkdir(parents=True, exist_ok=True)
                for child in (stage / ORG_FILES).iterdir():
                    shutil.move(str(child), str(given_to / child.name))
            if requested_beads is not None and staged_beads_output is not None:
                try:
                    # The temporary and final dump share a filesystem.
                    # Hard-linking publishes without a race-prone overwrite,
                    # even when node and Dolt volumes are different mounts.
                    os.link(staged_beads_output, requested_beads)
                except Exception as exc:
                    # Keep the restore all-or-nothing for expected publication
                    # failures: the payload can move back because stage and
                    # target are on the same filesystem.
                    try:
                        os.replace(target, restored_payload)
                    except OSError as rollback_exc:
                        raise PortabilityError(
                            "could not publish the beads dump and could not "
                            f"roll back the node volume: {rollback_exc}"
                        ) from rollback_exc
                    raise PortabilityError(
                        f"could not publish the beads dump: {exc}"
                    ) from exc
        finally:
            if staged_beads_output is not None:
                staged_beads_output.unlink(missing_ok=True)
    manifest["code_said"] = code_bundles.unpack_all(target, manifest.get("code", []))
    # Last of all: from here on nothing is written, so nothing through a link.
    for row in manifest.get("links", []):
        os.symlink(row["target"], target / row["path"])
    return manifest


@contextmanager
def _root_volume_stores(volume_root: Path) -> Iterator[None]:
    saved: dict[str, str | None] = {}
    # The ambient base roots everything that composes with it — including
    # the graph store, which must NEVER be pinned whole: a GRAPH_DB pin
    # collapses org resolution to one file and conflicts with the join and
    # bootstrap flows' explicit org='personal' writes under the fail-loud
    # resolver (this was the root cause of the join-suite failures).
    from tools.data_paths import DATA_ROOT_ENV

    saved[DATA_ROOT_ENV] = os.environ.get(DATA_ROOT_ENV)
    os.environ[DATA_ROOT_ENV] = str(volume_root)
    # GRAPH_DB is a whole-DB pin, not a store location: never point it at
    # the volume — clearing it lets per-org resolution route normally.
    saved["GRAPH_DB"] = os.environ.get("GRAPH_DB")
    os.environ.pop("GRAPH_DB", None)
    for store in STORE_MANIFEST:
        if store.env:
            saved[store.env] = os.environ.get(store.env)
            os.environ[store.env] = str(volume_root / store.relative)
    saved[REFUSE_REAL_DATA_FALLBACK_ENV] = os.environ.get(
        REFUSE_REAL_DATA_FALLBACK_ENV
    )
    os.environ[REFUSE_REAL_DATA_FALLBACK_ENV] = "1"
    try:
        yield
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def migrate_on_mount(
    volume_root: Path | str,
    *,
    supported_version: int = VOLUME_SCHEMA_VERSION,
    tls: bool = True,
    join_transport=None,
) -> dict:
    """Fail on newer volumes, then run every existing forward initializer."""
    root = Path(volume_root).resolve()
    if root.exists() and not root.is_dir():
        raise PortabilityError(f"volume mount is not a directory: {root}")
    current = _read_volume_version(root) if root.exists() else 0
    if current > supported_version:
        raise PortabilityError(
            f"volume schema v{current} is newer than this node's "
            f"supported v{supported_version}; refusing before migration"
        )

    root.mkdir(parents=True, exist_ok=True)
    from tools.init.first_run import initialize_data_root

    with _root_volume_stores(root):
        report = initialize_data_root(
            root,
            invite=os.environ.get("AUTONOMY_INVITE"),
            join_transport=join_transport,
            fleet_invite=os.environ.get("AUTONOMY_FLEET_INVITE"),
            tls=tls,
        )

    if current != supported_version:
        stamp = {
            "format": "autonomy-volume",
            "schema_version": supported_version,
            "migrated_at": _utc_now(),
        }
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".autonomy-volume.",
            suffix=".tmp",
            dir=str(root),
        )
        temporary = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(_canonical_json(stamp) + b"\n")
                stream.flush()
                os.fsync(stream.fileno())
            temporary.chmod(0o600)
            os.replace(temporary, root / VOLUME_STAMP)
        finally:
            temporary.unlink(missing_ok=True)
    return {
        "from_version": current,
        "to_version": supported_version,
        "changed": current != supported_version or report.changed,
        "steps": [step.to_dict() for step in report.steps],
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.portability",
        description="Quiesced node-volume snapshot, restore, and mount migration",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    snapshot = sub.add_parser("snapshot", help="create a portable snapshot")
    snapshot.add_argument("volume", help="node data-volume root")
    snapshot.add_argument("artifact", help="new .tar.gz artifact path")
    snapshot.add_argument(
        "--running",
        action="store_true",
        help="copy a node at work: each database is whole, two may be seconds apart",
    )
    snapshot.add_argument(
        "--quiesced",
        action="store_true",
        help="acknowledge that all node and Dolt writers are stopped",
    )
    snapshot.add_argument(
        "--beads-present",
        action="store_true",
        help="declare optional Dolt/beads state present (requires --beads-dump)",
    )
    snapshot.add_argument(
        "--beads-dump",
        help="consistent beads.sql exported from the quiesced Dolt volume",
    )

    restore = sub.add_parser("restore", help="restore into an absent fresh volume")
    restore.add_argument("artifact", help="snapshot .tar.gz")
    restore.add_argument("volume", help="fresh target volume path")
    restore.add_argument(
        "--beads-output",
        help="required output path when the artifact contains beads.sql",
    )

    snapshot.add_argument(
        "--org-files",
        help="the volume with the files given to organizations' workspaces",
    )
    restore.add_argument(
        "--orgs-output",
        help="empty place for those files; required when the copy holds some",
    )

    migrate = sub.add_parser(
        "migrate-on-mount",
        help="refuse newer volumes and run forward schema initializers",
    )
    migrate.add_argument("volume", help="mounted node data-volume root")
    migrate.add_argument("--no-tls", action="store_true")
    return parser


def _size(count: int) -> str:
    for unit in ("bytes", "KB", "MB"):
        if count < 1000:
            return f"{count:.0f} {unit}"
        count /= 1000
    return f"{count:.1f} GB"


def lacking(manifest: dict) -> list[str]:
    """What a restored copy did not have, in a person's words."""
    said = []
    if "attached" not in manifest:
        said.append("designs, presentations, and pictures and files attached to your own notes and to sessions "
                    "(copies made before the end of December 2026 have none)")
    if "org_files" not in manifest:
        said.append("files given to an organization's workspaces")
    missing = {store.key for store in STORE_MANIFEST} - {row["key"] for row in manifest["stores"]}
    if missing:
        said.append("newer parts, which start empty: " + ", ".join(sorted(missing)))
    return said


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "snapshot":
            result = create_snapshot(
                args.volume,
                args.artifact,
                quiesced=args.quiesced,
                running=args.running,
                beads_present=args.beads_present,
                beads_dump=args.beads_dump,
                org_files=args.org_files,
            )
        elif args.command == "restore":
            result = restore_snapshot(
                args.artifact,
                args.volume,
                beads_output=args.beads_output,
                orgs_output=args.orgs_output,
            )
        else:
            result = migrate_on_mount(args.volume, tls=not args.no_tls)
    except PortabilityError as exc:
        print(f"portability: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    if args.command == "snapshot":
        left = {row["name"].encode("utf-8", "replace").decode("utf-8"): _size(row["size"]) for row in result["left_out"]}
        code = result["code"]
        if code:
            whole = sum("bundle" in row for row in code)
            print(f"Your sessions' code: {whole} repositor{'y' if whole == 1 else 'ies'}, every branch. "
                  "Files a session never committed are not in this copy.", file=sys.stderr)
        for row in code:
            if "bundle" not in row:
                print(f"NOT in this copy: the code in {row['path']} ({row['why']}).", file=sys.stderr)
        if left:
            print("Not in this copy: " + ", ".join(f"{name} ({size})" for name, size in left.items()), file=sys.stderr)
    if args.command == "snapshot":
        kept = {row["key"] for row in result["stores"] if row.get("kept_out")}
        out = [words for words, keys in KEPT_OUT_WORDS.items() if keys & kept]
        if out:
            print("Left out on purpose: " + ", ".join(out) + ".", file=sys.stderr)
    if args.command == "snapshot" and result["links_left_out"]:
        print("Links are not copied: " + ", ".join(
            f"{count} in {name}" for name, count in result["links_left_out"].items()), file=sys.stderr)
    if args.command == "snapshot" and result["skipped"]["count"]:
        print(f"Couldn't be read or vanished meanwhile: {result['skipped']['count']} file(s) or folder(s), such as "
              + ", ".join(result["skipped"]["first"][:3]).encode("utf-8", "replace").decode("utf-8"), file=sys.stderr)
    if args.command == "restore":
        had = {row["key"] for row in result["stores"] if row.get("kept_out")}
        for what in dict.fromkeys(store.again for store in STORE_MANIFEST if store.key in had and store.again):
            print(what, file=sys.stderr)
        for what in result["code_said"]:
            print(what, file=sys.stderr)
        for what in lacking(result):
            print(f"This copy did not have {what}.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
