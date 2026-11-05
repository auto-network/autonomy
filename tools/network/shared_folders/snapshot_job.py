"""A commit's snapshot step (graph://0fba493b-78d v8, component 3 step 1),
runnable in-process or as ``python -m tools.network.shared_folders.snapshot_job``.

desync snapshots the writer's copy against the head: the new manifest, the
commit delta, and its size. The host runs it where the writer's copy is
visible. On a host-process node that is the dashboard itself. On a
containerized node the overlay is mounted in the host's mount namespace,
which the dashboard's data volume does not propagate, so the host runs this
module in a one-shot helper container that binds the overlay's mountpoint.

As a module it reads one JSON request on stdin and writes one JSON result on
stdout; a failure is ``{"error": ..., "detail": ...}`` with exit status 1.
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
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


def main() -> int:
    try:
        request = json.load(sys.stdin)
        result = run(Path(request["folder"]), request.get("parent"),
                     Path(request["index_root"]), Path(request["out"]))
    except Exception as exc:  # reported to the host, which maps it
        json.dump({"error": type(exc).__name__, "detail": str(exc)[-2000:]}, sys.stdout)
        return 1
    json.dump(asdict(result), sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
