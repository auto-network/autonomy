"""Snapshot, delta and apply for one shared folder, on top of desync.

A generation's **index** is a manifest: one entry per path (file,
directory or symlink), each file naming its own desync blob index
(``.caibx``) by sha256 plus the file's size, sha256 and exec bit. The
manifest's sha256 (over its canonical JSON) is the index hash the
folder head row carries. Per-file blob indexes are content-addressed
beside it, so a file that did not change keeps its index across
generations and a moved file keeps it under the new path.

Why one blob index per file and not one tree index (``desync tar``):
``desync untar`` takes no seeds, so a tree index can never reuse the
machine's own files; and when extracting a file here every current file
whose chunks overlap it is passed as a seed, whatever its path, so a
moved or renamed file is rebuilt from its old copy with no bytes sent.

A **delta object** is one canonical pack (:mod:`.pack`) holding:

- ``delta.json``: ``{"format", "base", "head"}`` (base null = whole folder)
- ``manifest.json``: the head manifest, exactly the bytes its hash covers
- ``index/<sha256>.caibx``: every head blob index the base does not have
- ``chunks.idx`` + ``chunks.pack``: every chunk of the head not in the
  base, written by ``desync chop --ignore-chunks`` and packed by
  :func:`.pack.pack_store` (36 bytes of framing per chunk)

Every holder of the head builds identical bytes for the same base, so
holders serve one transfer together.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from tools.network.idkit import canonical_json

from . import caibx, desync, pack

MANIFEST_FORMAT = "autonomy.folder.index/1"
DELTA_FORMAT = "autonomy.folder.delta/1"
# min:avg:max KiB, a constant (operator decision from the measurements in
# measure.py): deltas only match between generations chunked the same way.
CHUNK_KIB = (4, 16, 64)

_SHA = re.compile(r"^[0-9a-f]{64}$")
_OBJECT_NAME = re.compile(
    r"^(delta\.json|manifest\.json|index/[0-9a-f]{64}\.caibx)$"
)
_TMP_PREFIX = ".folderkit-"
#: Concurrent desync processes when indexing, chopping or extracting: each
#: file is one desync run, and a small file is dominated by its start-up, so
#: more runs than CPUs pay (1000 x 1 KB files: 8 workers 5.1 s, 16 2.8 s, 32
#: 1.9 s, 64 1.7 s; auto-cfbfg).
_INDEX_WORKERS = min(32, 2 * (os.cpu_count() or 1))


class FolderError(RuntimeError):
    """A snapshot, delta or apply could not be completed."""


class FolderChanged(FolderError):
    """A file changed while it was being indexed; snapshot again."""


class LocalDamage(FolderError):
    """This machine's files no longer match its index; join with nothing."""


def is_sha(value) -> bool:
    """A sha256 in lowercase hex: the only form a manifest, blob index or
    delta is ever named by, and the only form that may reach a file path."""
    return isinstance(value, str) and _SHA.match(value) is not None


def require_sha(value) -> str:
    if not is_sha(value):
        raise FolderError(f"not a sha256: {value!r}")
    return value


def sha256_bytes(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


# ── index store ─────────────────────────────────────────────────────────


class IndexStore:
    """Content-addressed manifests and blob indexes on one machine.

    Layout: ``manifests/<sha>.json`` and ``files/<sha>.caibx``. Which old
    ones to keep is the folder service's decision; this class only
    stores, reads and reports sizes.
    """

    def __init__(self, root: Path):
        self.root = Path(root)
        (self.root / "manifests").mkdir(parents=True, exist_ok=True)
        (self.root / "files").mkdir(parents=True, exist_ok=True)
        self._parsed: Dict[str, caibx.BlobIndex] = {}

    def file_index_path(self, sha: str) -> Path:
        return self.root / "files" / f"{require_sha(sha)}.caibx"

    def manifest_path(self, sha: str) -> Path:
        return self.root / "manifests" / f"{require_sha(sha)}.json"

    def _put(self, target: Path, data: bytes) -> None:
        if target.exists():
            return
        tmp = target.with_name(f"{target.name}.{secrets.token_hex(4)}.partial")
        tmp.write_bytes(data)
        os.replace(tmp, target)

    def put_file_index(self, data: bytes) -> str:
        caibx.parse(data)
        sha = sha256_bytes(data)
        self._put(self.file_index_path(sha), data)
        return sha

    def blob_index(self, sha: str) -> caibx.BlobIndex:
        if sha not in self._parsed:
            path = self.file_index_path(sha)
            if not path.exists():
                raise FolderError(f"blob index {sha} is not on this machine")
            self._parsed[sha] = caibx.parse(path.read_bytes())
        return self._parsed[sha]

    def put_manifest(self, manifest: dict) -> str:
        data = canonical_json(manifest)
        sha = sha256_bytes(data)
        self._put(self.manifest_path(sha), data)
        return sha

    def put_manifest_bytes(self, data: bytes) -> str:
        manifest = json.loads(data)
        if canonical_json(manifest) != data:
            raise FolderError("manifest is not canonical JSON")
        _check_manifest(manifest)
        return self.put_manifest(manifest)

    def has_manifest(self, sha: str) -> bool:
        return self.manifest_path(sha).exists()

    def manifest(self, sha: str) -> dict:
        path = self.manifest_path(sha)
        if not path.exists():
            raise FolderError(f"index {sha} is not on this machine")
        return json.loads(path.read_bytes())

    def has_index(self, sha: str) -> bool:
        """True when the manifest and every blob index it names are here."""
        if not self.has_manifest(sha):
            return False
        return all(self.file_index_path(e["index"]).exists() for e in _files(self.manifest(sha)))

    def index_bytes(self, sha: str) -> int:
        """Size of one generation's index: its manifest plus its blob indexes."""
        manifest = self.manifest(sha)
        names = {e["index"] for e in _files(manifest)}
        return self.manifest_path(sha).stat().st_size + sum(self.file_index_path(n).stat().st_size for n in names)

    def folder_bytes(self, sha: str) -> int:
        """Total size of the files of one generation (the head row's folder bytes)."""
        return sum(e["size"] for e in _files(self.manifest(sha)))

    def remove_manifest(self, sha: str, keep: Iterable[str]) -> int:
        """Delete one old index; blob indexes still named by *keep* stay.

        Which indexes to drop is the folder service's policy; this keeps
        the per-file blob indexes consistent with whatever it retains.
        Returns the bytes freed.
        """
        if sha in set(keep):
            raise FolderError("cannot remove an index that is being kept")
        needed = {e["index"] for k in keep if self.has_manifest(k) for e in _files(self.manifest(k))}
        freed = 0
        if self.has_manifest(sha):
            for name in {e["index"] for e in _files(self.manifest(sha))} - needed:
                path = self.file_index_path(name)
                if path.exists():
                    freed += path.stat().st_size
                    path.unlink()
                    self._parsed.pop(name, None)
            freed += self.manifest_path(sha).stat().st_size
            self.manifest_path(sha).unlink()
        return freed

    def bundle(self, sha: str, out_path: Path) -> pack.PackedObject:
        """One object carrying a whole index, for a machine to offer its own."""
        manifest = self.manifest(sha)
        entries: Dict[str, pack.Source] = {"manifest.json": self.manifest_path(sha)}
        for name in {e["index"] for e in _files(manifest)}:
            entries[f"index/{name}.caibx"] = self.file_index_path(name)
        return pack.pack(entries, out_path)

    def import_bundle(self, obj_path: Path) -> str:
        """Store an index offered by another machine; return its hash."""
        with tempfile.TemporaryDirectory(dir=self.root) as scratch:
            unpacked = pack.unpack(obj_path, Path(scratch) / "u", accept=lambda n: n == "manifest.json" or n.startswith("index/"))
            if "manifest.json" not in unpacked:
                raise FolderError("index bundle has no manifest")
            self._import_file_indexes(unpacked)
            sha = self.put_manifest_bytes(unpacked["manifest.json"].read_bytes())
        if not self.has_index(sha):
            raise FolderError("index bundle is missing blob indexes its manifest names")
        return sha

    def _import_file_indexes(self, unpacked: Dict[str, Path]) -> None:
        for name, path in unpacked.items():
            if name.startswith("index/"):
                data = path.read_bytes()
                if self.put_file_index(data) != name[len("index/") : -len(".caibx")]:
                    raise FolderError(f"blob index {name} does not match its hash")


# ── manifests ───────────────────────────────────────────────────────────


def _files(manifest: dict) -> List[dict]:
    return [e for e in manifest["entries"] if e["type"] == "file"]


def check_manifest(manifest) -> None:
    """Refuse a manifest this machine must not apply.

    Beyond format: every entry's parent directories are themselves ``dir``
    entries of the manifest. Entries are sorted, so a parent precedes its
    contents, and swap_in makes each ``dir`` entry a real directory before
    anything is written below it. No file is therefore ever written or
    removed THROUGH a symlink the manifest (or an older generation) put in
    the folder; a symlink's target is stored, never followed.
    """
    if not isinstance(manifest, dict) or manifest.get("format") != MANIFEST_FORMAT \
            or manifest.get("digest") != "sha256":
        raise FolderError("unsupported index format")
    entries = manifest.get("entries")
    if not isinstance(entries, list) or not all(
            isinstance(e, dict) and isinstance(e.get("path"), str) for e in entries):
        raise FolderError("index entries are malformed")
    paths = [e["path"] for e in entries]
    if paths != sorted(paths) or len(set(paths)) != len(paths):
        raise FolderError("index entries are not sorted and unique")
    dirs: Set[str] = set()
    for entry in entries:
        path = entry["path"]
        _check_relpath(path)
        parent = path.rpartition("/")[0]
        if parent and parent not in dirs:
            raise FolderError(f"{path!r} is not inside a directory of the index")
        kind = entry.get("type")
        if kind == "dir":
            dirs.add(path)
        elif kind == "file":
            if not (is_sha(entry.get("index")) and is_sha(entry.get("sha256"))):
                raise FolderError(f"bad hashes for {path!r}")
            size = entry.get("size")
            if not isinstance(size, int) or isinstance(size, bool) or size < 0 \
                    or not isinstance(entry.get("exec"), bool):
                raise FolderError(f"bad size or exec bit for {path!r}")
        elif kind == "symlink":
            target = entry.get("target")
            if not isinstance(target, str) or not target or "\x00" in target:
                raise FolderError(f"bad symlink target for {path!r}")
        else:
            raise FolderError(f"unknown entry type for {path!r}")


_check_manifest = check_manifest


def _check_relpath(path: str) -> None:
    parts = path.split("/")
    if not path or path.startswith("/") or "\x00" in path \
            or any(p in ("", ".", "..") for p in parts):
        raise FolderError(f"unsafe path in index: {path!r}")
    if parts[-1].startswith(_TMP_PREFIX):
        raise FolderError(f"reserved name in index: {path!r}")


def _real_parent(folder: Path, rel: str) -> bool:
    """True when every directory between *folder* and *rel* is a real
    directory on disk (none is a symlink, none is missing)."""
    path = folder
    for part in rel.split("/")[:-1]:
        path = path / part
        try:
            mode = path.lstat().st_mode
        except OSError:
            return False
        if not stat.S_ISDIR(mode):
            return False
    return True


def _chunk_arg(chunk_kib: Sequence[int]) -> str:
    return ":".join(str(int(k)) for k in chunk_kib)


def _make_index(path: Path, chunk_kib: Sequence[int], scratch: Path) -> Tuple[bytes, str]:
    """desync make for one file; also its sha256, failing if it changed meanwhile."""
    before = path.stat()
    out = scratch / f"{secrets.token_hex(8)}.caibx"
    desync.run(["make", "-m", _chunk_arg(chunk_kib), str(out), str(path)])
    file_sha = pack.file_sha256(path)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise FolderChanged(f"{path} changed while being indexed")
    data = out.read_bytes()
    out.unlink()
    return data, file_sha


def index_folder(folder: Path, indexes: IndexStore) -> str:
    """Index every file of *folder* with desync; store and return the manifest hash."""
    return _index_folder(folder, indexes, CHUNK_KIB)


def _index_folder(folder: Path, indexes: IndexStore, chunk_kib: Sequence[int]) -> str:
    """index_folder at another chunk size: for measure.py only."""
    folder = Path(folder)
    entries = []
    jobs = []
    with tempfile.TemporaryDirectory(dir=indexes.root) as scratch:
        for dirpath, dirnames, filenames in os.walk(folder):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(_TMP_PREFIX))
            base = Path(dirpath)
            for name in dirnames:
                full = base / name
                rel = full.relative_to(folder).as_posix()
                if full.is_symlink():
                    entries.append({"path": rel, "type": "symlink", "target": os.readlink(full)})
                else:
                    entries.append({"path": rel, "type": "dir"})
            dirnames[:] = [d for d in dirnames if not (base / d).is_symlink()]
            for name in sorted(filenames):
                if name.startswith(_TMP_PREFIX):
                    continue
                full = base / name
                rel = full.relative_to(folder).as_posix()
                st = full.lstat()
                if stat.S_ISLNK(st.st_mode):
                    entries.append({"path": rel, "type": "symlink", "target": os.readlink(full)})
                elif stat.S_ISREG(st.st_mode):
                    jobs.append((rel, full, st))
                else:
                    raise FolderError(f"{full} is not a file, directory or symlink")

        def make(job):
            rel, full, st = job
            data, file_sha = _make_index(full, chunk_kib, Path(scratch))
            return {
                "path": rel,
                "type": "file",
                "exec": bool(st.st_mode & 0o100),
                "size": st.st_size,
                "sha256": file_sha,
                "index": indexes.put_file_index(data),
            }

        # One desync process per file; small files are dominated by start-up.
        with ThreadPoolExecutor(max_workers=_INDEX_WORKERS) as pool:
            entries.extend(pool.map(make, jobs))
    entries.sort(key=lambda e: e["path"])
    manifest = {
        "format": MANIFEST_FORMAT,
        "digest": "sha256",
        "chunk_kib": [int(k) for k in chunk_kib],
        "entries": entries,
    }
    _check_manifest(manifest)
    return indexes.put_manifest(manifest)


# ── deltas ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Delta:
    base: Optional[str]
    head: str
    object: pack.PackedObject
    chunks: int  # distinct chunks carried
    chunk_bytes: int  # their uncompressed size
    stored_bytes: int  # their compressed size
    index_files: int  # blob indexes carried

    @property
    def bytes(self) -> int:
        return self.object.size


def chunk_set(manifest: dict, indexes: IndexStore) -> Set[str]:
    ids: Set[str] = set()
    for entry in _files(manifest):
        ids.update(indexes.blob_index(entry["index"]).ids())
    return ids


def build_delta(folder: Path, head: str, base: Optional[str], indexes: IndexStore, out_path: Path) -> Delta:
    """The object "generation *head* minus index *base*", from *folder*'s files.

    *folder* must hold the head generation. *base* None builds the whole
    folder, for a machine joining with nothing.
    """
    folder = Path(folder)
    head_manifest = indexes.manifest(head)
    base_manifest = indexes.manifest(base) if base else None
    if base and not indexes.has_index(base):
        raise FolderError(f"index {base} is incomplete on this machine")
    base_ids = chunk_set(base_manifest, indexes) if base_manifest else set()
    base_index_names = {e["index"] for e in _files(base_manifest)} if base_manifest else set()

    with tempfile.TemporaryDirectory(dir=Path(out_path).parent, prefix=_TMP_PREFIX) as scratch:
        scratch_dir = Path(scratch)
        store = scratch_dir / "store"
        store.mkdir()
        ignore = scratch_dir / "ignore.txt"
        ignore.write_text("".join(f"{i}\n" for i in sorted(base_ids)))
        needed: Dict[str, int] = {}
        chops = []
        for entry in _files(head_manifest):
            index = indexes.blob_index(entry["index"])
            missing = {cid: size for cid, size in index.chunks if cid not in base_ids and cid not in needed}
            if not missing:
                continue
            needed.update(missing)
            chops.append(entry)

        def chop(entry):
            args = ["chop", "-s", str(store)]
            if base_ids:
                args += ["--ignore-chunks", str(ignore)]
            args += [str(indexes.file_index_path(entry["index"])), str(folder / entry["path"])]
            try:
                desync.run(args)
            except desync.DesyncError as exc:
                raise LocalDamage(f"cannot chop {entry['path']}: {exc}") from exc

        # One desync process per file, as in indexing; desync writes each chunk
        # to a temporary file and renames it, so concurrent chops share the store.
        with ThreadPoolExecutor(max_workers=_INDEX_WORKERS) as pool:
            list(pool.map(chop, chops))
        stored = 0
        for cid in needed:
            chunk = store / cid[:4] / f"{cid}.cacnk"
            if not chunk.exists():
                raise FolderError(f"desync chop did not write chunk {cid}")
            stored += chunk.stat().st_size
        extra: Dict[str, pack.Source] = {
            "delta.json": canonical_json({"format": DELTA_FORMAT, "base": base, "head": head}),
            "manifest.json": indexes.manifest_path(head),
        }
        carried = sorted({e["index"] for e in _files(head_manifest)} - base_index_names)
        for name in carried:
            extra[f"index/{name}.caibx"] = indexes.file_index_path(name)
        obj = pack.pack_store(store, Path(out_path), extra=extra)
    return Delta(base, head, obj, len(needed), sum(needed.values()), stored, len(carried))


@dataclass(frozen=True)
class Snapshot:
    """A commit's snapshot: everything the commit needs, nothing re-read later.

    ``delta_bytes`` is the whole cost of the commit: the object carries
    the new manifest and the changed files' blob indexes with the chunks.
    """

    parent: Optional[str]
    index: str
    delta: Delta

    @property
    def delta_bytes(self) -> int:
        return self.delta.bytes

    @property
    def unchanged(self) -> bool:
        """The folder is byte-for-byte the parent generation: nothing to commit."""
        return self.index == self.parent


def snapshot(folder: Path, parent: Optional[str], indexes: IndexStore, out_path: Path) -> Snapshot:
    """Index *folder* as a new generation and build its delta from *parent*.

    This is commit's first step, run by the host over the writer's copy,
    which may be read-only: each file is read once (desync make, then
    desync chop of only the files with new chunks) and nothing is
    written inside it. The new manifest and blob indexes land in
    *indexes*; ``delta_bytes`` is the size shown before commit and gated
    at 100 MB. A commit that is not made leaves only content-addressed
    indexes behind, which retention removes.
    """
    return _snapshot(folder, parent, indexes, out_path, CHUNK_KIB)


def _snapshot(folder: Path, parent: Optional[str], indexes: IndexStore, out_path: Path, chunk_kib: Sequence[int]) -> Snapshot:
    """snapshot at another chunk size: for measure.py only."""
    if parent and indexes.manifest(parent)["chunk_kib"] != list(chunk_kib):
        raise FolderError(f"parent {parent} was chunked at {indexes.manifest(parent)['chunk_kib']}, not {list(chunk_kib)}")
    head = _index_folder(folder, indexes, chunk_kib)
    return Snapshot(parent, head, build_delta(folder, head, parent, indexes, out_path))


# ── apply ───────────────────────────────────────────────────────────────
#
# Three steps, callable separately (the folder service keeps its own
# state file between them) or together through apply():
#   unpack_delta  object → temporary store; imports the head index
#   extract       builds every changed file in a staging directory
#   swap_in       renames them into the folder, removes what is gone


@dataclass(frozen=True)
class UnpackedDelta:
    base: Optional[str]
    head: str
    store: Path  # a desync store directory holding only the delta's chunks


def unpack_delta(obj_path: Path, store_dir: Path, indexes: IndexStore,
                 *, expect_head: Optional[str] = None) -> UnpackedDelta:
    """Unpack a delta object; its chunks go to *store_dir*/store.

    The head manifest and the blob indexes it carries are verified
    against their hashes and stored in *indexes*. *store_dir* must not
    exist yet. *expect_head* is the manifest hash the caller was told to
    reach (the head row's): an object whose manifest is any other is
    refused before anything of it is stored, so one holder cannot hand
    over a different folder under the head's name.
    """
    store_dir = Path(store_dir)
    store, unpacked = pack.unpack_store(obj_path, store_dir, accept=_OBJECT_NAME.match)
    try:
        if "delta.json" not in unpacked or "manifest.json" not in unpacked:
            raise FolderError("object is not a folder delta")
        meta = json.loads(unpacked["delta.json"].read_bytes())
        if meta.get("format") != DELTA_FORMAT:
            raise FolderError("unsupported delta format")
        if not isinstance(meta, dict) or not is_sha(meta.get("head")) or not (
                meta.get("base") is None or is_sha(meta.get("base"))):
            raise FolderError("delta names no valid base and head")
        manifest_bytes = unpacked["manifest.json"].read_bytes()
        if sha256_bytes(manifest_bytes) != meta["head"]:
            raise FolderError("delta manifest does not match its head hash")
        if expect_head is not None and meta["head"] != expect_head:
            raise FolderError(
                f"delta leads to {meta['head']}, not to the expected {expect_head}")
        indexes._import_file_indexes(unpacked)
        head = indexes.put_manifest_bytes(manifest_bytes)
        if not indexes.has_index(head):
            raise FolderError("delta lacks blob indexes this machine does not have")
    except Exception:
        shutil.rmtree(store_dir, ignore_errors=True)
        raise
    return UnpackedDelta(meta["base"], head, store)


@dataclass(frozen=True)
class Staged:
    head: str
    current: Optional[str]
    files: Dict[str, Path]  # path in the folder → its new file (or symlink) in staging
    kept: Tuple[str, ...]


def changed_files(old: Optional[str], new: str, indexes: IndexStore) -> Tuple[List[str], List[str]]:
    """Paths whose entry differs between two indexes, and paths *new* drops."""
    old_entries = {e["path"]: e for e in indexes.manifest(old)["entries"]} if old else {}
    new_entries = {e["path"]: e for e in indexes.manifest(new)["entries"]}
    changed = sorted(p for p, e in new_entries.items() if old_entries.get(p) != e)
    deleted = sorted(p for p in old_entries if p not in new_entries)
    return changed, deleted


def _same_file(entry: dict, old: Optional[dict], path: Path) -> bool:
    if old != entry:  # content, size or exec bit differ
        return False
    try:
        st = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(st.st_mode) and st.st_size == entry["size"] and bool(st.st_mode & 0o100) == entry["exec"]


def extract(
    head: str,
    current: Optional[str],
    folder: Path,
    store: Path,
    staging: Path,
    indexes: IndexStore,
) -> Staged:
    """Build every file of *head* that *folder* (at *current*) lacks, into *staging*.

    Each file is rebuilt by ``desync extract`` from *store*, seeded with
    every current file that shares chunks with it, whatever its path, so
    a moved or renamed file costs nothing. Raises :class:`LocalDamage`
    when a seed does not match its index, so the caller can join with
    nothing instead. *staging* must be on the same filesystem as
    *folder*; nothing in *folder* is changed.
    """
    # The folder is changed only by new file + rename and by unlink, never
    # in place: the writer's overlay lower is hard-linked to its files.
    folder, staging = Path(folder), Path(staging)
    staging.mkdir(parents=True, exist_ok=True)
    head_manifest = indexes.manifest(head)
    old_entries = {e["path"]: e for e in indexes.manifest(current)["entries"]} if current else {}
    seed_of: Dict[str, Set[str]] = {}
    for path, entry in old_entries.items():
        if entry["type"] == "file" and (folder / path).is_file():
            for cid in indexes.blob_index(entry["index"]).ids():
                seed_of.setdefault(cid, set()).add(path)

    files: Dict[str, Path] = {}
    kept: List[str] = []
    rebuilds = []
    for entry in head_manifest["entries"]:
        rel = entry["path"]
        old = old_entries.get(rel)
        path = folder / rel
        if entry["type"] == "dir":
            continue
        tmp = staging / f"{_TMP_PREFIX}{len(files)}"
        if entry["type"] == "symlink":
            if old == entry and path.is_symlink():
                kept.append(rel)
                continue
            os.symlink(entry["target"], tmp)
            files[rel] = tmp
            continue
        if _same_file(entry, old, path):
            kept.append(rel)
            continue
        index = indexes.blob_index(entry["index"])
        seeds = sorted({p for cid in index.ids() for p in seed_of.get(cid, ())})
        args = ["extract", "-s", str(store)]
        for seed in seeds:
            args += ["--seed", f"{indexes.file_index_path(old_entries[seed]['index'])}:{folder / seed}"]
        args += [str(indexes.file_index_path(entry["index"])), str(tmp)]
        files[rel] = tmp
        rebuilds.append((rel, entry, tmp, args))

    def rebuild(job):
        rel, entry, tmp, args = job
        try:
            desync.run(args)
        except desync.DesyncError as exc:
            if "seed" in str(exc).lower():
                raise LocalDamage(f"current files do not match index {current}: {exc}") from exc
            raise FolderError(f"cannot rebuild {rel}: {exc}") from exc
        if pack.file_sha256(tmp) != entry["sha256"]:
            raise LocalDamage(f"rebuilt {rel} does not match its sha256")
        os.chmod(tmp, 0o755 if entry["exec"] else 0o644)
        with open(tmp, "rb") as handle:
            os.fsync(handle.fileno())

    # One desync process per file, as in indexing; each writes only its own
    # staging file and reads the folder's current files as seeds.
    with ThreadPoolExecutor(max_workers=_INDEX_WORKERS) as pool:
        list(pool.map(rebuild, rebuilds))
    return Staged(head, current, files, tuple(kept))


@dataclass
class ApplyResult:
    head: str
    rebuilt: List[str] = field(default_factory=list)
    kept: List[str] = field(default_factory=list)
    removed: List[str] = field(default_factory=list)


def swap_in(staged: Staged, folder: Path, indexes: IndexStore) -> ApplyResult:
    """Rename staged files into *folder*, then remove what the head drops.

    Directories are created in path order before their contents; paths
    are removed deepest first, and a directory still holding files no
    index names is left in place.
    """
    folder = Path(folder)
    head_manifest = indexes.manifest(staged.head)
    old_entries = {e["path"]: e for e in indexes.manifest(staged.current)["entries"]} if staged.current else {}
    result = ApplyResult(staged.head, kept=list(staged.kept))
    for entry in head_manifest["entries"]:
        rel = entry["path"]
        path = folder / rel
        # check_manifest made every parent a ``dir`` entry, already turned
        # into a real directory above; this is the same rule read off the
        # disk, so nothing is created or renamed through a link whatever
        # the folder held before.
        if not _real_parent(folder, rel):
            raise FolderError(f"{rel!r}: a directory above it is not a real directory")
        if entry["type"] == "dir":
            if path.is_symlink() or (path.exists() and not path.is_dir()):
                path.unlink()
            path.mkdir(exist_ok=True)
        elif rel in staged.files:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            os.replace(staged.files[rel], path)
            result.rebuilt.append(rel)

    head_paths = {e["path"] for e in head_manifest["entries"]}
    gone = sorted((p for p in old_entries if p not in head_paths), key=lambda p: (-p.count("/"), p))
    for rel in gone:
        path = folder / rel
        if not _real_parent(folder, rel):
            # Its directory was replaced (by a file or a symlink of the new
            # head) and went with it: nothing of this folder is left there,
            # and the path now leads somewhere else.
            result.removed.append(rel)
            continue
        if old_entries[rel]["type"] == "dir":
            try:
                path.rmdir()
            except OSError:
                continue  # holds files no index names; leave them
        elif path.is_symlink() or path.is_file():
            path.unlink()
        result.removed.append(rel)
    _fsync_dirs(folder, head_manifest)
    return result


def apply(
    obj_path: Path,
    folder: Path,
    current: Optional[str],
    indexes: IndexStore,
    *,
    work_dir: Optional[Path] = None,
    expect_head: Optional[str] = None,
) -> ApplyResult:
    """Bring *folder* from generation *current* to the object's head, which
    must be *expect_head* when given (see :func:`unpack_delta`).

    unpack_delta, extract and swap_in in one call. Temporary files go to
    a staging directory in *work_dir*, by default beside the folder (in
    its parent directory); it must be on the folder's filesystem so the
    renames are atomic. It is deleted afterwards.
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    work = Path(work_dir) if work_dir else folder.parent
    scratch = work / f"{_TMP_PREFIX}{folder.name}-{secrets.token_hex(6)}"
    scratch.mkdir(parents=True)
    try:
        delta = unpack_delta(obj_path, scratch / "object", indexes, expect_head=expect_head)
        if delta.base is not None and delta.base != current:
            raise FolderError(f"delta is from {delta.base}, this machine is at {current}")
        staged = extract(delta.head, current, folder, delta.store, scratch / "files", indexes)
        shutil.rmtree(scratch / "object")
        return swap_in(staged, folder, indexes)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _fsync_dirs(folder: Path, manifest: dict) -> None:
    dirs = {folder} | {(folder / e["path"]).parent for e in manifest["entries"]}
    for path in dirs:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            continue
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def verify(folder: Path, head: str, indexes: IndexStore) -> List[str]:
    """Paths of *folder* that do not match index *head* (empty = matches)."""
    folder = Path(folder)
    bad = []
    for entry in indexes.manifest(head)["entries"]:
        path = folder / entry["path"]
        if entry["type"] == "dir":
            ok = path.is_dir() and not path.is_symlink()
        elif entry["type"] == "symlink":
            ok = path.is_symlink() and os.readlink(path) == entry["target"]
        else:
            ok = path.is_file() and not path.is_symlink() and pack.file_sha256(path) == entry["sha256"]
        if not ok:
            bad.append(entry["path"])
    return bad
