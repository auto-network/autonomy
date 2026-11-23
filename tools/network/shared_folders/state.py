"""A kept folder's local state on disk, and its retention
(graph://0fba493b-78d v6, "Delta objects and indexes").

    <store>/<org>/<folder_id>/
      current/            the machine's one copy (the read path)
      index/              folderkit.IndexStore: manifests/ and files/
      deltas/<from>-<to>  the commit delta (kept until the next commit) and
                          catch-up deltas (kept only while being pulled)
      staging/            folderkit's scratch (same filesystem as current/)
      state.json          {generation, manifest_sha256, applied_at, synced_elsewhere}
      work/<session>/     per-session working directories (the launcher's)

``state.json`` is a file, not a Settings row, because it is a fact about the
bytes in ``current/`` and is replaced atomically after them; a row could
disagree with the disk after a crash. It names no other machine and is never
replicated.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

#: Old manifests kept, per folder, up to this multiple of the current one.
MANIFEST_RETENTION_MULTIPLE = 16


@dataclass(frozen=True)
class LocalState:
    generation: int
    manifest_sha256: str
    applied_at: int
    #: Another machine has this generation (v15): true when this machine
    #: received it from another machine, or a puller reported applying it;
    #: false when this machine committed it and nobody has confirmed yet.
    #: The disable confirmation warns when it is false.
    synced_elsewhere: bool = False


class FolderDir:
    """Paths and state of one folder on this machine."""

    def __init__(self, root: Path):
        self.root = Path(root)

    current = property(lambda self: self.root / "current")
    index_root = property(lambda self: self.root / "index")
    deltas = property(lambda self: self.root / "deltas")
    staging = property(lambda self: self.root / "staging")
    state_file = property(lambda self: self.root / "state.json")

    def indexes(self):
        from tools.network.folderkit import IndexStore
        return IndexStore(self.index_root)

    def delta(self, from_sha: str | None, to_sha: str) -> Path:
        # Both names can come from another machine's request: only a
        # sha256 may become part of a file name.
        from tools.network.folderkit import require_sha
        base = "none" if from_sha is None else require_sha(from_sha)
        return self.deltas / f"{base}-{require_sha(to_sha)}"

    def read_state(self) -> LocalState | None:
        try:
            raw = json.loads(self.state_file.read_text())
            return LocalState(int(raw["generation"]), str(raw["manifest_sha256"]),
                              int(raw.get("applied_at", 0)),
                              bool(raw.get("synced_elsewhere", False)))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def write_state(self, state: LocalState) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.state_file.with_suffix(f".{os.getpid()}.tmp")
        with open(tmp, "w") as fh:
            json.dump({"generation": state.generation,
                       "manifest_sha256": state.manifest_sha256,
                       "applied_at": state.applied_at,
                       "synced_elsewhere": state.synced_elsewhere}, fh)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(self.state_file)

    def clear_state(self) -> None:
        self.state_file.unlink(missing_ok=True)

    def fresh_staging(self) -> Path:
        shutil.rmtree(self.staging, ignore_errors=True)
        self.staging.mkdir(parents=True)
        return self.staging


def retain_manifests(folder: FolderDir, current_sha: str) -> list[str]:
    """Keep the current manifest plus old ones up to 16× its index size,
    oldest (by mtime, refreshed when one is used to serve a request) deleted
    first. Returns the removed hashes. Removing one never strands a lagging
    machine: it can always offer its own.

    folderkit's ``index_bytes`` counts a blob index shared by two
    generations once per generation, so the sum over-counts: conservative.
    """
    indexes = folder.indexes()
    try:
        budget = MANIFEST_RETENTION_MULTIPLE * indexes.index_bytes(current_sha)
    except (OSError, KeyError, ValueError):
        return []
    manifests = folder.index_root / "manifests"
    old = []
    for path in manifests.glob("*.json") if manifests.is_dir() else ():
        sha = path.stem
        if sha == current_sha:
            continue
        try:
            old.append((path.stat().st_mtime, indexes.index_bytes(sha), sha))
        except (OSError, KeyError, ValueError):
            continue
    old.sort(reverse=True)            # newest first: those are kept
    kept, used, removed = [current_sha], 0, []
    for _mtime, size, sha in old:
        if used + size <= budget:
            used += size
            kept.append(sha)
    for _mtime, _size, sha in old:
        if sha not in kept:
            indexes.remove_manifest(sha, keep=kept)
            removed.append(sha)
    return removed


def touch_manifest(folder: FolderDir, sha: str) -> None:
    """Mark *sha* as recently used, so retention keeps it longest."""
    try:
        os.utime(folder.indexes().manifest_path(sha))
    except OSError:
        pass


def deltas_not_to(folder: FolderDir, to_sha: str) -> list[Path]:
    """Delta files that do not lead to *to_sha*: once this machine is at a
    new head it can no longer build or vouch for them, and the commit delta
    they include was replaced by the next commit."""
    if not folder.deltas.is_dir():
        return []
    return sorted(p for p in folder.deltas.iterdir()
                  if p.is_file() and not p.name.endswith(f"-{to_sha}"))


def sha256_file(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def remove_unindexed(folder: FolderDir, head_sha: str) -> list[str]:
    """After a full join, delete files in ``current/`` the head does not
    name (leftovers of the damaged copy). Directories are left in place."""
    names = {entry["path"] for entry in folder.indexes().manifest(head_sha)["entries"]}
    removed = []
    root = folder.current
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            path = Path(dirpath) / name
            rel = path.relative_to(root).as_posix()
            if rel not in names:
                path.unlink(missing_ok=True)
                removed.append(rel)
    return removed
