"""The workspace's repositories, as git bundles inside a microvm launch bundle
(graph://11b8d0f1-4b0 §10.4 v6: repos empty, the base branch as a git bundle
in the launch tar; auto-s99lk, E1).

A VM session's host holds no GitHub credential in milestone 1. The member's
dashboard already has each repository in its managed clone (refreshed as a
container launch refreshes it, ``ensure_managed_clone``), so it bundles the
clone's integration base -- the commit a container session's worktree would
start from (``_repo_integration_base_ref``) -- into the launch tar. The guest
clones the bundle onto the session disk at the repository's mount and
checks out ``session/<name>`` at that commit. The host's repository cache
(milestone 3) replaces this.

The tar entries: ``repos/<name>.bundle`` per repository. The returned
manifest is what lane 2's launch.json carries for the guest.
"""

from __future__ import annotations

import hashlib
import logging
import subprocess
import tarfile
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

#: Where the bundles sit inside the launch tar.
TAR_DIR = "repos"
BUNDLE_TIMEOUT_S = 600


class RepoBundleError(RuntimeError):
    """A repository could not be bundled for a microvm launch."""


def _git(clone: Path, *args: str, timeout: int = 60) -> str:
    r = subprocess.run(["git", "-C", str(clone), *args], capture_output=True, text=True,
                       timeout=timeout)
    if r.returncode != 0:
        raise RepoBundleError(f"git {args[0]} in {clone.name}: {r.stderr.strip()}")
    return r.stdout.strip()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def bundle_repo(clone: Path, tar: tarfile.TarFile, arcname: str) -> dict:
    """Add *clone*'s integration base, with its history, to *tar* as
    *arcname*: ``{path, sha256, size, ref, base_commit}``. The bundle is
    written to a temporary file and streamed into the tar, never held whole
    in memory."""
    from agents.workspace_manager import _repo_integration_base_ref

    base = _repo_integration_base_ref(clone)
    commit = _git(clone, "rev-parse", "--verify", f"{base}^{{commit}}")
    with tempfile.TemporaryDirectory(prefix="microvm-bundle-") as tmp:
        path = Path(tmp) / "repo.bundle"
        _git(clone, "bundle", "create", str(path), base, timeout=BUNDLE_TIMEOUT_S)
        heads = _git(clone, "bundle", "list-heads", str(path)).splitlines()
        ref = next((h.split(" ", 1)[1] for h in heads
                    if h.startswith(commit + " ") and " " in h), None)
        if ref is None:
            raise RepoBundleError(f"the bundle of {clone.name} does not name {commit}")
        entry = {"path": arcname, "sha256": _sha256(path), "size": path.stat().st_size,
                 "ref": ref, "base_commit": commit}
        tar.add(str(path), arcname=arcname, recursive=False)
    return entry


def add_base_bundle(tar: tarfile.TarFile, project: str, *, session: str,
                    org: str | None = None) -> dict:
    """Bundle every repository of workspace *project* into *tar* for session
    *session*: ``{"repos": [{mount, writable, path, sha256, size, ref,
    base_commit, session_branch}]}``. The guest clones ``path`` at
    ``mount``, at ``base_commit``, onto ``session_branch`` (a writable
    repository; a read-only one stays detached at ``base_commit``)."""
    from agents.workspace_manager import _worktree_basename, ensure_managed_clone
    from agents.workspace_settings import get_workspace

    workspace = get_workspace(project, org=org)
    repos = []
    for repo in workspace.repos:
        clone = ensure_managed_clone(repo.url, org=getattr(workspace, "graph_project", None))
        name = _worktree_basename(repo.url)
        entry = bundle_repo(clone, tar, f"{TAR_DIR}/{name}.bundle")
        entry.update(mount=repo.mount, writable=bool(repo.writable),
                     session_branch=f"session/{session}" if repo.writable else None)
        logger.info("microvm launch %s: %s bundled at %s (%d bytes)",
                    session, name, entry["base_commit"][:12], entry["size"])
        repos.append(entry)
    return {"repos": repos}
