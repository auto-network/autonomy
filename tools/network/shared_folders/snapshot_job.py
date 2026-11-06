"""The host's re-chop (graph://0fba493b-78d v19, component 3 step 4): index
the new version the host built in staging and chop it against the old. The
result's delta is the host delta, which ships and which the approval limit
applies to; the candidate a session handed over never ships.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SnapshotResult:
    manifest_sha256: str
    delta_path: str
    delta_sha256: str
    delta_bytes: int
    folder_bytes: int
    changed: list
    deleted: list

    @property
    def unchanged(self) -> bool:
        return not self.changed and not self.deleted


def run(folder: Path, parent: str | None, index_root: Path, out_path: Path) -> SnapshotResult:
    """Index *folder* against *parent* and write the delta to *out_path*."""
    from tools.network import folderkit

    indexes = folderkit.IndexStore(Path(index_root))
    snap = folderkit.snapshot(Path(folder), parent, indexes, Path(out_path))
    changed, deleted = folderkit.changed_files(parent, snap.index, indexes)
    return SnapshotResult(
        manifest_sha256=snap.index,
        delta_path=str(snap.delta.object.path),
        delta_sha256=snap.delta.object.sha256,
        delta_bytes=snap.delta_bytes,
        folder_bytes=indexes.folder_bytes(snap.index),
        changed=changed,
        deleted=deleted,
    )
