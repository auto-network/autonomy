"""The commit pipeline's hand-off (graph://0fba493b-78d v19, component 3).

1. At a lease grant the host places the base version's manifest and desync
   indexes beside the writer's copy: :func:`place_base` writes
   ``base.bundle`` and ``base.json`` into the session's commit directory.
2. In the writer's environment desync builds a **candidate** delta from the
   edited copy against those indexes (:func:`build`, run by
   ``graph folder commit`` inside the session).
3. The candidate is handed to the host as a file in that directory.
4. The host checks it without applying anything (:func:`inspect`): its base
   must be the current head, and its size is the commit's impact, which the
   approval limit applies to (the host's delta cannot exceed the candidate's
   chunks).
5. Only once approved, or not over the limit, the host applies it onto its
   own copy of the current version in fresh staging (:func:`stage`, then
   :func:`process`): desync and folderkit verify every chunk and file
   against its sha256, the host recomputes the manifest and re-chops the new
   version against the old, and the commit proceeds only if that **host
   delta** matches the candidate, the same manifest and the same bytes.

The candidate is untrusted: it comes from a directory the agent controls.
It is copied out without following links, its names and paths are checked
by folderkit, and nothing it claims (its manifest, its sizes) is used
without being recomputed or checked against the bytes.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path

BUNDLE_NAME = "base.bundle"
BASE_NAME = "base.json"
CANDIDATE_NAME = "candidate.delta"

class CandidateRefused(Exception):
    """The host will not take this candidate. ``code`` names why."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ── 1. the base, beside the writer's copy ───────────────────────────────


def place_base(commit_dir: Path, indexes, base: str | None, generation: int) -> None:
    """Write the base version's bundle and its description into the commit
    directory. A folder with no generation yet has no bundle.

    The commit directory is writable by the session, so the host builds
    nothing in it: the bundle is built in the host's own index directory,
    and each file is then put in place by :func:`_place`, which never
    follows a link the session left there."""
    import tempfile

    commit_dir = Path(commit_dir)
    clear(commit_dir)
    if base is not None:
        with tempfile.TemporaryDirectory(dir=indexes.root) as scratch:
            built = Path(scratch) / BUNDLE_NAME
            indexes.bundle(base, built)
            with open(built, "rb") as source:
                _place(commit_dir, BUNDLE_NAME, source)
    import io
    _place(commit_dir, BASE_NAME, io.BytesIO(
        json.dumps({"manifest": base, "generation": generation}).encode()))


def _place(commit_dir: Path, name: str, source) -> None:
    """Create *name* in the session-writable *commit_dir* from *source*.

    Written to a new file under a random name, opened so that an existing
    name or a link is an error and nothing is followed, then renamed onto
    *name* (a rename replaces a link, it does not follow one). The session
    can at worst make this fail or spoil its own copy."""
    directory = os.open(commit_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    tmp = f".{name}.{secrets.token_hex(8)}.tmp"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o644, dir_fd=directory)
        try:
            with os.fdopen(fd, "wb", closefd=False) as out:
                shutil.copyfileobj(source, out, 1 << 20)
        finally:
            os.close(fd)
        try:
            os.rename(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
        except OSError:
            try:
                os.unlink(tmp, dir_fd=directory)
            except OSError:
                pass
            raise
    finally:
        os.close(directory)


def clear(commit_dir: Path) -> None:
    """Empty the commit directory (it stays: it is bound into the session)."""
    try:
        entries = list(Path(commit_dir).iterdir())
    except FileNotFoundError:
        return
    for entry in entries:
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)


# ── 2. in the session ───────────────────────────────────────────────────


def build(commit_dir: Path, working: Path, scratch: Path) -> dict:
    """Build the candidate from the edited copy against the placed base.
    Runs in the session; returns ``{"base", "changed", "deleted",
    "candidate_bytes"}``."""
    from tools.network import folderkit

    commit_dir, working, scratch = Path(commit_dir), Path(working), Path(scratch)
    described = json.loads((commit_dir / BASE_NAME).read_text())
    base = described.get("manifest")
    indexes = folderkit.IndexStore(scratch / "index")
    if base is not None:
        imported = indexes.import_bundle(commit_dir / BUNDLE_NAME)
        if imported != base:
            raise folderkit.FolderError("the base bundle does not match base.json")
    out = commit_dir / CANDIDATE_NAME
    snap = folderkit.snapshot(working, base, indexes, out)
    changed, deleted = folderkit.changed_files(base, snap.index, indexes)
    if not changed and not deleted:
        out.unlink(missing_ok=True)
    return {"base": base, "changed": changed, "deleted": deleted,
            "candidate_bytes": out.stat().st_size if out.exists() else 0}


# ── 3. the hand-off ─────────────────────────────────────────────────────


def take(commit_dir: Path, dest: Path) -> Path:
    """Copy the session's candidate into host-owned *dest* without following
    a link, then remove it from the session's directory."""
    source = Path(commit_dir) / CANDIDATE_NAME
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise CandidateRefused("no_candidate", "no candidate was handed over") from None
    except OSError as exc:
        raise CandidateRefused("bad_candidate", f"the candidate cannot be opened: {exc}") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise CandidateRefused("bad_candidate", "the candidate is not a regular file")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(fd, "rb", closefd=False) as src, open(dest, "wb") as out:
            shutil.copyfileobj(src, out, 1 << 20)
    finally:
        os.close(fd)
    source.unlink(missing_ok=True)
    return dest


# ── 4. on the host, before anything is applied ──────────────────────────


@dataclass(frozen=True)
class CandidateInfo:
    base: str | None
    head: str
    size: int
    sha256: str
    changed: list
    deleted: list
    folder_bytes: int


def inspect(candidate: Path, indexes) -> CandidateInfo:
    """Read the candidate's description and manifest, applying nothing."""
    import hashlib

    from tools.network.folderkit import pack
    from tools.network.folderkit.folder import sha256_bytes

    found: dict[str, bytes] = {}
    try:
        for info, tar in pack.members(candidate):
            if info.name in ("delta.json", "manifest.json"):
                source = tar.extractfile(info)
                found[info.name] = source.read(16 << 20) if source else b""
    except Exception as exc:
        raise CandidateRefused("bad_candidate", f"the candidate is not a delta: {exc}") from None
    from tools.network import folderkit

    try:
        meta = json.loads(found["delta.json"])
        manifest_bytes = found["manifest.json"]
        manifest = json.loads(manifest_bytes)
        head = meta["head"]
        base = meta.get("base")
        if not folderkit.is_sha(head) or not (base is None or folderkit.is_sha(base)):
            raise ValueError("base and head are not sha256 names")
        folderkit.check_manifest(manifest)
    except (KeyError, ValueError, TypeError, AttributeError, folderkit.FolderError) as exc:
        raise CandidateRefused(
            "bad_candidate", f"the candidate has no readable description: {exc}") from None
    if sha256_bytes(manifest_bytes) != head:
        raise CandidateRefused("bad_candidate", "the candidate's manifest does not match its name")
    try:
        old = {e["path"]: e for e in indexes.manifest(base)["entries"]} if base else {}
    except folderkit.FolderError:
        raise CandidateRefused("not_on_current_version",
                               "the candidate was not built on the current version") from None
    new = {e["path"]: e for e in manifest["entries"]}
    digest = hashlib.sha256()
    with open(candidate, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return CandidateInfo(
        base=base, head=head, size=Path(candidate).stat().st_size, sha256=digest.hexdigest(),
        changed=sorted(p for p, e in new.items() if old.get(p) != e),
        deleted=sorted(p for p in old if p not in new),
        folder_bytes=sum(e.get("size", 0) for e in new.values() if e.get("type") == "file"),
    )


# ── 5. on the host, after approval ──────────────────────────────────────


def stage(current: Path, staging_root: Path) -> Path:
    """A fresh staging directory holding a hard-linked copy of the current
    version (no data copied; apply only creates and renames, so the machine
    copy is never touched). The caller holds the folder service's lock."""
    staging = Path(staging_root) / f"commit-{secrets.token_hex(6)}"
    staging.mkdir(parents=True)
    r = subprocess.run(["cp", "-al", "--", str(current), str(staging / "tree")],
                       capture_output=True, text=True, timeout=3600)
    if r.returncode != 0:
        shutil.rmtree(staging, ignore_errors=True)
        raise CandidateRefused("staging_failed", f"cannot stage the current version: {r.stderr.strip()}")
    return staging


def process(candidate: Path, staging: Path, *, current: str | None, indexes,
            out: Path, expect: CandidateInfo):
    """Apply *candidate* in *staging*, recompute and re-chop, and require the
    host's delta to be the candidate: the same manifest, the same bytes.

    Returns the host's :class:`~.snapshot_job.SnapshotResult` (its delta at
    *out*). Raises :class:`CandidateRefused`. *staging* is removed either way.
    """
    from tools.network import folderkit

    from . import snapshot_job

    tree = staging / "tree"
    try:
        try:
            unpacked = folderkit.unpack_delta(candidate, staging / "object", indexes)
        except (folderkit.FolderError, folderkit.PackError, ValueError, OSError) as exc:
            raise CandidateRefused("bad_candidate", f"the candidate is not a delta: {exc}") from None
        if unpacked.base != current:
            raise CandidateRefused("not_on_current_version",
                                   "the candidate was not built on the current version")
        _check_sizes(unpacked.head, current, indexes)
        try:
            staged = folderkit.extract(unpacked.head, current, tree, unpacked.store,
                                       staging / "files", indexes)
            folderkit.swap_in(staged, tree, indexes)
        except (folderkit.FolderError, folderkit.DesyncError) as exc:
            # LocalDamage included: a rebuilt file that does not match its
            # sha256 is the candidate's fault here, not this machine's.
            raise CandidateRefused("candidate_invalid", f"the candidate does not verify: {exc}") from None
        try:
            result = snapshot_job.run(tree, current, indexes.root, out)
        except (folderkit.FolderError, folderkit.DesyncError) as exc:
            raise CandidateRefused("rechop_failed", f"re-chopping the new version failed: {exc}") from None
        if result.manifest_sha256 != expect.head or result.delta_sha256 != expect.sha256:
            Path(out).unlink(missing_ok=True)
            raise CandidateRefused(
                "candidate_mismatch",
                "the host's delta does not match the candidate (manifest or bytes differ)")
        return result
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _check_sizes(head: str, current: str | None, indexes) -> None:
    """Each changed file's desync index must declare the size its manifest
    entry does (desync writes exactly the index's size)."""
    from tools.network import folderkit

    changed, _deleted = folderkit.changed_files(current, head, indexes)
    entries = {e["path"]: e for e in indexes.manifest(head)["entries"]}
    for path in changed:
        entry = entries[path]
        if entry["type"] != "file":
            continue
        size = indexes.blob_index(entry["index"]).size
        if size != entry["size"]:
            raise CandidateRefused("candidate_invalid",
                                   f"{path}: its index and manifest disagree on its size")
