"""The commit pipeline's hand-off (graph://0fba493b-78d v19, component 3).

1. At a lease grant the host places the base version's manifest and desync
   indexes beside the writer's copy: :func:`place_base` writes
   ``base.bundle`` and ``base.json`` into the session's commit directory.
2. In the writer's environment desync builds a **candidate** delta from the
   edited copy against those indexes (:func:`build`, run by
   ``graph folder commit`` inside the session).
3. The candidate is handed to the host as a file in that directory.
4. The host applies it onto its own copy of the current version in fresh
   staging (:func:`stage`, then :func:`process`): it refuses a candidate not
   built on the current version, refuses one whose files would exceed the
   size limit before extracting anything, lets desync and folderkit verify
   every chunk and file against its sha256, recomputes the manifest, and
   re-chops the new version against the old. That **host delta** is what
   ships, and its size is what the approval limit applies to.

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

#: The size limit's current rule (pending the operator's value): the files a
#: candidate rebuilds may not need more than the folder filesystem's free
#: space less this fraction of the filesystem.
FREE_SPACE_RESERVE = 0.10


class CandidateRefused(Exception):
    """The host will not take this candidate. ``code`` names why."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# ── 1. the base, beside the writer's copy ───────────────────────────────


def place_base(commit_dir: Path, indexes, base: str | None, generation: int) -> None:
    """Write the base version's bundle and its description into the commit
    directory. A folder with no generation yet has no bundle."""
    commit_dir = Path(commit_dir)
    clear(commit_dir)
    if base is not None:
        tmp = commit_dir / f".{BUNDLE_NAME}.tmp"
        indexes.bundle(base, tmp)
        os.replace(tmp, commit_dir / BUNDLE_NAME)
    (commit_dir / f".{BASE_NAME}.tmp").write_text(
        json.dumps({"manifest": base, "generation": generation}))
    os.replace(commit_dir / f".{BASE_NAME}.tmp", commit_dir / BASE_NAME)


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


# ── 4. on the host ──────────────────────────────────────────────────────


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


def size_limit(path: Path, reserve: float = FREE_SPACE_RESERVE) -> int:
    usage = shutil.disk_usage(path)
    return max(0, usage.free - int(usage.total * reserve))


def process(candidate: Path, staging: Path, *, current: str | None, indexes,
            out: Path, limit_bytes: int):
    """Apply *candidate* in *staging*, then recompute and re-chop.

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
        needed = _declared_bytes(unpacked.head, current, indexes)
        if needed > limit_bytes:
            raise CandidateRefused(
                "candidate_too_large",
                f"the candidate's files need {needed} bytes; the limit is {limit_bytes}")
        try:
            staged = folderkit.extract(unpacked.head, current, tree, unpacked.store,
                                       staging / "files", indexes)
            folderkit.swap_in(staged, tree, indexes)
        except (folderkit.FolderError, folderkit.DesyncError) as exc:
            # LocalDamage included: a rebuilt file that does not match its
            # sha256 is the candidate's fault here, not this machine's.
            raise CandidateRefused("candidate_invalid", f"the candidate does not verify: {exc}") from None
        try:
            return snapshot_job.run(tree, current, indexes.root, out)
        except (folderkit.FolderError, folderkit.DesyncError) as exc:
            raise CandidateRefused("rechop_failed", f"re-chopping the new version failed: {exc}") from None
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _declared_bytes(head: str, current: str | None, indexes) -> int:
    """What extracting *head* would write: the size each changed file's
    desync index declares (desync writes exactly that), checked against the
    manifest's own size for that file."""
    from tools.network import folderkit

    changed, _deleted = folderkit.changed_files(current, head, indexes)
    entries = {e["path"]: e for e in indexes.manifest(head)["entries"]}
    total = 0
    for path in changed:
        entry = entries[path]
        if entry["type"] != "file":
            continue
        size = indexes.blob_index(entry["index"]).size
        if size != entry["size"]:
            raise CandidateRefused("candidate_invalid",
                                   f"{path}: its index and manifest disagree on its size")
        total += size
    return total
