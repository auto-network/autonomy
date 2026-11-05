"""Deterministic pack and unpack: a directory of files ↔ one byte object.

The object is a POSIX ustar archive with every degree of freedom fixed:
entries sorted by name (bytewise), regular files only, mode 0644,
uid/gid 0, empty owner names, mtime 0, no directory entries. Two
machines that pack the same files therefore produce identical bytes, so
they announce the same object id and serve one transfer together, no
matter in which order or at what time the files were written.

Unpack accepts only that canonical form. Anything else (unsorted or
duplicate names, links, devices, absolute or ``..`` paths, other
metadata) is refused, so an accepted object always re-packs to itself.

tar rather than a new framing: it is the standard container, any tool
can list an object when something goes wrong, and the chunks inside are
already zstd-compressed, so there is nothing to gain from an outer codec.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import shutil
import struct
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, Mapping, Optional, Tuple, Union

_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9._-]+$")
_FILE_MODE = 0o644
_COPY_BUFFER = 1 << 20

Source = Union[bytes, Path, Tuple[Path, ...]]  # a tuple is concatenated in order


class PackError(ValueError):
    """An object is not in canonical pack form, or a name is unsafe."""


@dataclass(frozen=True)
class PackedObject:
    path: Path
    size: int
    sha256: str


def check_name(name: str) -> str:
    parts = name.split("/")
    if not name or any(p in ("", ".", "..") or not _SAFE_COMPONENT.match(p) for p in parts):
        raise PackError(f"unsafe name in pack: {name!r}")
    if len(name.encode()) > 100:
        raise PackError(f"name longer than 100 bytes: {name!r}")
    return name


def _tarinfo(name: str, size: int) -> tarfile.TarInfo:
    info = tarfile.TarInfo(check_name(name))
    info.size = size
    info.mode = _FILE_MODE
    info.mtime = 0
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.type = tarfile.REGTYPE
    return info


class _HashingWriter(io.RawIOBase):
    def __init__(self, out):
        self._out = out
        self.digest = hashlib.sha256()
        self.size = 0

    def writable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.size

    def write(self, data) -> int:
        self._out.write(data)
        self.digest.update(data)
        self.size += len(data)
        return len(data)


class _Concat:
    """Read several files as one stream, for one tar entry.

    ``read(n)`` returns exactly *n* bytes until the end, as tarfile
    expects (a short read is taken as end of data).
    """

    def __init__(self, paths: Tuple[Path, ...]):
        self._paths = list(paths)
        self._handle = None

    def read(self, size: int = -1) -> bytes:
        parts = []
        wanted = size
        while wanted != 0:
            if self._handle is None:
                if not self._paths:
                    break
                self._handle = open(self._paths.pop(0), "rb")
            block = self._handle.read(wanted if wanted > 0 else -1)
            if not block:
                self._handle.close()
                self._handle = None
                continue
            parts.append(block)
            if wanted > 0:
                wanted -= len(block)
        return b"".join(parts)


def pack(entries: Mapping[str, Source], out_path: Path) -> PackedObject:
    """Write *entries* (name → bytes or file path) as one canonical object."""
    out_path = Path(out_path)
    tmp = out_path.with_name(out_path.name + ".partial")
    with open(tmp, "wb") as raw:
        writer = _HashingWriter(raw)
        with tarfile.open(fileobj=writer, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            for name in sorted(entries, key=lambda n: n.encode()):
                source = entries[name]
                if isinstance(source, bytes):
                    tar.addfile(_tarinfo(name, len(source)), io.BytesIO(source))
                elif isinstance(source, tuple):
                    size = sum(os.stat(p).st_size for p in source)
                    tar.addfile(_tarinfo(name, size), _Concat(source))
                else:
                    with open(source, "rb") as handle:
                        size = os.fstat(handle.fileno()).st_size
                        tar.addfile(_tarinfo(name, size), handle)
        raw.flush()
        os.fsync(raw.fileno())
    os.replace(tmp, out_path)
    return PackedObject(out_path, writer.size, writer.digest.hexdigest())


def tree_entries(root: Path, prefix: str = "") -> Dict[str, Path]:
    """Every regular file under *root*, keyed by its pack name."""
    root = Path(root)
    found: Dict[str, Path] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for filename in filenames:
            path = Path(dirpath) / filename
            if path.is_symlink() or not path.is_file():
                raise PackError(f"not a regular file: {path}")
            name = prefix + path.relative_to(root).as_posix()
            found[check_name(name)] = path
    return found


def pack_dir(root: Path, out_path: Path, *, prefix: str = "", extra: Optional[Mapping[str, Source]] = None) -> PackedObject:
    """Pack a directory (for example a desync store) plus extra entries."""
    entries: Dict[str, Source] = dict(tree_entries(root, prefix))
    for name, source in (extra or {}).items():
        if name in entries:
            raise PackError(f"duplicate name in pack: {name!r}")
        entries[name] = source
    return pack(entries, out_path)


def _check_canonical(info: tarfile.TarInfo) -> None:
    if not info.isreg():
        raise PackError(f"pack entry is not a regular file: {info.name!r}")
    if (info.mode, info.mtime, info.uid, info.gid, info.uname, info.gname) != (_FILE_MODE, 0, 0, 0, "", ""):
        raise PackError(f"pack entry has non-canonical metadata: {info.name!r}")
    if info.pax_headers:
        raise PackError(f"pack entry has extended headers: {info.name!r}")


def members(obj_path: Path) -> Iterable[Tuple[tarfile.TarInfo, tarfile.TarFile]]:
    """Yield the canonical members of an object in order, validating each."""
    previous: Optional[bytes] = None
    with tarfile.open(obj_path, mode="r:", format=tarfile.USTAR_FORMAT) as tar:
        for info in tar:
            check_name(info.name)
            _check_canonical(info)
            key = info.name.encode()
            if previous is not None and key <= previous:
                raise PackError(f"pack entries are not strictly sorted at {info.name!r}")
            previous = key
            yield info, tar


def unpack(obj_path: Path, dest: Path, *, accept=None) -> Dict[str, Path]:
    """Unpack a canonical object into *dest* (which must not exist yet).

    *accept*, if given, is called with each name and must return True;
    callers use it to restrict an object to the layout they expect.
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=False)
    written: Dict[str, Path] = {}
    try:
        for info, tar in members(obj_path):
            if accept is not None and not accept(info.name):
                raise PackError(f"unexpected entry in object: {info.name!r}")
            target = dest / info.name
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(info)
            assert source is not None
            with open(target, "wb") as out:
                shutil.copyfileobj(source, out, _COPY_BUFFER)
            written[info.name] = target
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return written


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(_COPY_BUFFER), b""):
            digest.update(block)
    return digest.hexdigest()


# ── desync stores ───────────────────────────────────────────────────────
#
# A desync store directory is <xxxx>/<id>.cacnk per chunk. As tar entries
# that costs a 512-byte header plus up to 511 bytes of padding per chunk,
# 10-15% of a delta at 16 KiB average chunks. So a store packs as two
# entries instead: ``chunks.idx`` (per chunk, sorted by id: 32-byte id,
# u32 little-endian stored length) and ``chunks.pack`` (the stored chunk
# files concatenated in the same order): 36 bytes per chunk.

CHUNK_TABLE = "chunks.idx"
CHUNK_BODY = "chunks.pack"
_CHUNK_ROW = struct.Struct("<32sI")
_CHUNK_FILE = re.compile(r"^([0-9a-f]{4})/([0-9a-f]{64})\.cacnk$")


def store_entries(store_dir: Path) -> Dict[str, Source]:
    """The two pack entries for a desync store directory (empty store: none)."""
    chunks = []
    for name, path in tree_entries(store_dir).items():
        match = _CHUNK_FILE.match(name)
        if not match or not match.group(2).startswith(match.group(1)):
            raise PackError(f"not a desync chunk file: {name!r}")
        chunks.append((match.group(2), path))
    if not chunks:
        return {}
    chunks.sort()
    table = b"".join(_CHUNK_ROW.pack(bytes.fromhex(cid), os.stat(p).st_size) for cid, p in chunks)
    return {CHUNK_TABLE: table, CHUNK_BODY: tuple(p for _, p in chunks)}


def pack_store(store_dir: Path, out_path: Path, *, extra: Optional[Mapping[str, Source]] = None) -> PackedObject:
    """Pack a desync store directory, plus extra entries, as one object."""
    entries: Dict[str, Source] = dict(store_entries(store_dir))
    for name, source in (extra or {}).items():
        if name in entries:
            raise PackError(f"duplicate name in pack: {name!r}")
        entries[name] = source
    return pack(entries, out_path)


def unpack_store(obj_path: Path, dest: Path, *, accept=None) -> Tuple[Path, Dict[str, Path]]:
    """Unpack an object made by :func:`pack_store` into *dest* (must not exist).

    Chunks go to ``dest/store`` in desync's layout, streamed straight
    from the object; other entries are written under *dest* and
    returned. Chunk contents are verified later by desync, which checks
    every chunk it reads against its id.
    """
    dest = Path(dest)
    store = dest / "store"
    dest.mkdir(parents=True, exist_ok=False)
    store.mkdir()
    written: Dict[str, Path] = {}
    table: Optional[list] = None
    try:
        for info, tar in members(obj_path):
            source = tar.extractfile(info)
            assert source is not None
            if info.name == CHUNK_TABLE:
                raw = source.read()
                if len(raw) % _CHUNK_ROW.size:
                    raise PackError("chunk table is not a whole number of rows")
                table = [(cid.hex(), size) for cid, size in _CHUNK_ROW.iter_unpack(raw)]
                ids = [cid for cid, _ in table]
                if ids != sorted(set(ids)):
                    raise PackError("chunk table is not sorted and unique")
                continue
            if info.name == CHUNK_BODY:
                if table is None or sum(size for _, size in table) != info.size:
                    raise PackError("chunk body does not match the chunk table")
                for cid, size in table:
                    target = store / cid[:4] / f"{cid}.cacnk"
                    target.parent.mkdir(exist_ok=True)
                    with open(target, "wb") as out:
                        remaining = size
                        while remaining:
                            block = source.read(min(remaining, _COPY_BUFFER))
                            if not block:
                                raise PackError("chunk body is truncated")
                            out.write(block)
                            remaining -= len(block)
                table = []
                continue
            if accept is not None and not accept(info.name):
                raise PackError(f"unexpected entry in object: {info.name!r}")
            target = dest / info.name
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as out:
                shutil.copyfileobj(source, out, _COPY_BUFFER)
            written[info.name] = target
        if table:
            raise PackError("chunk table without a chunk body")
    except Exception:
        shutil.rmtree(dest, ignore_errors=True)
        raise
    return store, written
