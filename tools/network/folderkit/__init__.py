"""folderkit — the snapshot-and-delta layer of org-shared folders.

Design of record ``graph://0fba493b-78d``. desync does the chunking and
the delta detection; this package only packs its output into one
deterministic object and applies it. No networking, lease or Settings.

The interface other components call::

    snap = snapshot(folder, parent_index, indexes, out_path)
    snap.index, snap.delta.object, snap.delta_bytes

    delta = build_delta(head_folder, head_index, older_index, indexes, out_path)

    apply(delta_object_path, folder, current_index, indexes)
    # or in steps: unpack_delta → extract → swap_in; changed_files(old, new)
"""

from .desync import VERSION as DESYNC_VERSION, DesyncError, desync_path, fetch_pinned
from .folder import (
    CHUNK_KIB,
    ApplyResult,
    Delta,
    FolderChanged,
    FolderError,
    IndexStore,
    LocalDamage,
    Snapshot,
    Staged,
    UnpackedDelta,
    apply,
    build_delta,
    changed_files,
    check_manifest,
    extract,
    index_folder,
    is_sha,
    require_sha,
    snapshot,
    swap_in,
    unpack_delta,
    verify,
)
from .pack import PackError, PackedObject, pack_dir, pack_store, unpack, unpack_store

__all__ = [
    "DESYNC_VERSION",
    "CHUNK_KIB",
    "ApplyResult",
    "Delta",
    "DesyncError",
    "FolderChanged",
    "FolderError",
    "IndexStore",
    "LocalDamage",
    "PackError",
    "PackedObject",
    "Snapshot",
    "Staged",
    "UnpackedDelta",
    "apply",
    "build_delta",
    "changed_files",
    "check_manifest",
    "extract",
    "desync_path",
    "fetch_pinned",
    "index_folder",
    "is_sha",
    "require_sha",
    "pack_dir",
    "pack_store",
    "snapshot",
    "swap_in",
    "unpack",
    "unpack_delta",
    "unpack_store",
    "verify",
]
