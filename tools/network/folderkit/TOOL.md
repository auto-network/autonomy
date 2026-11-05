# folderkit — snapshot and delta for org-shared folders

Design of record: `graph://0fba493b-78d` (version 5). This package is the
local layer only: desync used as it is, plus deterministic pack and
unpack. It does no networking and knows nothing of leases or Settings.

## desync

Pinned at **v1.1.5** (`desync.VERSION`, release tarball sha256 in
`desync.RELEASE_SHA256`). It is not in the images yet:
`desync_path()` looks at `$AUTONOMY_DESYNC`, `PATH`, then
`/tmp/desync-bin/desync`, and `fetch_pinned()` downloads and verifies
the release into `/tmp/desync-bin`. Every call passes `--digest sha256`.
Two holders build identical delta bytes only when they run the same
desync, because chunk bytes are its zstd output.

## Model

- **Chunk size 4:16:64 KiB** (`CHUNK_KIB`), a constant: deltas only
  match between generations chunked the same way. Chosen from
  `measure.py` (deltas 2.2–2.3× smaller than desync's default 16:64:256).
- **Index of a generation** = a manifest (canonical JSON, its sha256 is
  the head row's index hash) listing every path: directories, symlinks,
  and files with size, sha256, exec bit and their own desync blob index
  (`.caibx`), addressed by sha256. Mtimes and owners are not recorded.
- **One blob index per file, not one tree index.** `desync untar` takes
  no seeds, so a tree index (`desync tar`) could never reuse local files.
  With per-file indexes, extracting a file passes as seeds *every*
  current file whose chunks overlap it, whatever its path, so a moved or
  renamed file is rebuilt from its old copy at zero transfer cost. An
  unchanged file keeps its blob index, so a commit carries only the
  blob indexes of files that changed.
- **Delta object** = one canonical pack: `delta.json` (base, head),
  `manifest.json`, the head's blob indexes the base lacks, and the
  chunks the base lacks (`desync chop --ignore-chunks`). Base `null` is
  the whole folder, for joining with nothing.
- **Pack** = ustar with every degree of freedom fixed (sorted names,
  mode 0644, uid/gid 0, mtime 0, regular files only). Unpack refuses any
  other form, so an accepted object always re-packs to itself.

## Interface

```python
from tools.network.folderkit import (
    IndexStore, snapshot, build_delta, apply,
    unpack_delta, extract, swap_in, changed_files, LocalDamage)

idx = IndexStore(root)                       # manifests/<sha>.json, files/<sha>.caibx

# commit, on the host, over the writer's copy (may be read-only)
snap = snapshot(folder, parent_index, idx, out_path)
snap.index, snap.delta.object.path, snap.delta.object.sha256, snap.delta_bytes, snap.unchanged
idx.folder_bytes(snap.index)                 # the head row's folder bytes

# holder: "head minus an older index" (base None = whole folder)
d = build_delta(folder, head_index, older_index, idx, out_path)

# receiver, in one call ...
apply(obj_path, folder, current_index, idx)   # staging beside the folder
# ... or in the folder service's steps
u = unpack_delta(obj_path, staging / "store", idx)       # u.base, u.head, u.store
s = extract(u.head, current_index, folder, u.store, staging / "files", idx)
r = swap_in(s, folder, idx)                              # r.rebuilt, r.kept, r.removed
changed, deleted = changed_files(old_index, new_index, idx)

# a lagger offers its own index when no holder kept it
idx.bundle(index, out_path) / idx.import_bundle(obj_path)
# retention policy is the caller's; this keeps blob indexes consistent
idx.index_bytes(index); idx.remove_manifest(index, keep=[...])
```

Errors: `LocalDamage` (local files do not match their index: from
`extract` or from `build_delta` on a holder; join with nothing),
`FolderChanged` (a file changed while being indexed), `FolderError`
(everything else), `PackError` (non-canonical object).

`extract` writes only into its staging directory, which must be on the
same filesystem as the folder; `swap_in` renames into place, creating
directories first and removing dropped paths deepest first.

## Measurements

`python3 -m tools.network.folderkit.measure --db <sqlite> [--sizes ...]`
(synthetic graph-schema database without `--db`). Writes
`desync-measurements.json` to `--out`.
