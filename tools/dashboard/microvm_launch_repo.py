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
import io
import logging
import subprocess
import tarfile
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

#: Where the bundles sit inside the launch tar.
TAR_DIR = "repos"
#: Where the platform's files land in the guest when no workspace repository
#: claims it (the container's rule: session_launcher, the platform snapshot
#: mounted read-only at /workspace/repo), and the marker naming its commit.
PLATFORM_MOUNT = "/workspace/repo"
PLATFORM_MARKER = ".platform-commit"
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


def mirror_shares(project: str, org: str | None) -> dict[str, tuple[str, str]]:
    """``{repo name: (folder id, container path)}`` of workspace *project*'s
    git_mirror mounts (autonomy.workspace.mount#4, auto-7hn16)."""
    from agents.workspace_settings import load_mounts

    out = {}
    for member in load_mounts(project, org=org).values():
        payload = member.payload
        mirror = getattr(payload, "git_mirror", None)
        if mirror is not None and payload.shared_folder:
            out[mirror.repo] = (payload.shared_folder, payload.container_path)
    return out


def mirror_entry(org: str, folder_id: str, container_path: str, repo: str,
                 host_folders: dict | None, *, root: Path | None = None) -> dict | None:
    """The launch.json source of *repo* from the host's copy of its mirror
    (graph://5c028ad6-074 §6.7), or None to ship its bundle as today (D5):
    ``{mirror, ref, base_commit}`` only when the host holds the folder's
    version (its status ``folders``) and this dashboard's own copy is that
    same version (manifest_sha256), the base commit read from this copy's
    ``<repo>.git``, so the guest's clone has it."""
    from tools.network.shared_folders import paths as folder_paths
    from tools.network.shared_folders import state as folder_state

    held = (host_folders or {}).get(folder_id)
    if not isinstance(held, dict):
        return None
    fdir = folder_state.FolderDir(folder_paths.folder_root(org, folder_id, root=root))
    local = fdir.read_state()
    if local is None or local.manifest_sha256 != held.get("manifest_sha256"):
        return None
    mirror = fdir.current / f"{repo}.git"
    ref = _git(mirror, "symbolic-ref", "HEAD")
    return {"mirror": f"{container_path.rstrip('/')}/{repo}.git", "ref": ref,
            "base_commit": _git(mirror, "rev-parse", "--verify", f"{ref}^{{commit}}")}


def add_base_bundle(tar: tarfile.TarFile, project: str, *, session: str,
                    org: str | None = None, host_folders: dict | None = None) -> dict:
    """Bundle every repository of workspace *project* into *tar* for session
    *session*: ``{"repos": [{mount, writable, path, sha256, size, ref,
    base_commit, session_branch, git?}]}``. The guest clones ``path`` at
    ``mount``, at ``base_commit``, onto ``session_branch`` (a writable
    repository; a read-only one stays detached at ``base_commit``). A
    writable one carries ``git``, what a container's worktree setup writes
    into its checkout (the commit policy's config and the commit-msg and
    invalidation hooks, workspace_manager.session_commit_setup), which the
    guest applies (auto-5xjcf).

    A repository whose workspace declares a git_mirror share for it (mount#4)
    ships no bundle when the host holds the share's version (*host_folders*,
    its status) and this dashboard's own copy is that version: its entry is
    ``{mirror, ref, base_commit, ...}``, the guest clones from the share
    mounted at its container path, and its managed clone is not refreshed
    from its origin (auto-ge2s4, graph://5c028ad6-074 §6.7). Otherwise the
    managed clone is refreshed and its bundle ships, as before (D5)."""
    from agents.workspace_manager import (
        _worktree_basename, commit_repo_slug, ensure_managed_clone, session_commit_setup,
    )
    from agents.workspace_settings import get_workspace

    workspace = get_workspace(project, org=org)
    org_slug = getattr(workspace, "graph_project", None)
    shares = mirror_shares(project, org) if host_folders else {}
    repos = []
    for repo in workspace.repos:
        name = _worktree_basename(repo.url)
        share = shares.get(name.removesuffix(".git"))
        entry = mirror_entry(org_slug, share[0], share[1], name.removesuffix(".git"),
                             host_folders) if share and org_slug else None
        if entry is not None:
            # The host holds the mirror's version: no bundle, and no fetch
            # from the origin (auto-ge2s4, §6.7).
            logger.info("microvm launch %s: %s cloned from the host's mirror %s at %s; "
                        "no bundle", session, name, entry["mirror"], entry["base_commit"][:12])
        else:
            clone = ensure_managed_clone(repo.url, org=org_slug)
            entry = bundle_repo(clone, tar, f"{TAR_DIR}/{name}.bundle")
        entry.update(mount=repo.mount, writable=bool(repo.writable),
                     session_branch=f"session/{session}" if repo.writable else None)
        if repo.writable:
            entry["git"] = session_commit_setup(
                repo_slug=commit_repo_slug(repo.url), repo_name=name,
                org=getattr(workspace, "graph_project", None),
                workspace_id=getattr(workspace, "workspace_id", None)
                or getattr(workspace, "id", None))
        if "path" in entry:
            logger.info("microvm launch %s: %s bundled at %s (%d bytes)",
                        session, name, entry["base_commit"][:12], entry["size"])
        repos.append(entry)
    if not any(r.mount == PLATFORM_MOUNT for r in workspace.repos):
        add_platform(tar, session=session)
    return {"repos": repos}


def add_platform(tar: tarfile.TarFile, *, session: str) -> None:
    """The platform's files at /workspace/repo, read-only, as a container
    session gets them (auto-lb9wv): the tip of the SAME read-only snapshot
    the container launcher mounts there (session_launcher's
    _ensure_platform_snapshot: the managed clone at its integration tip,
    none of the live root's data/). Its files, not its history: a git
    archive (11 MiB gzipped against a 173 MiB history pack, 2026-11-20).
    Every member loses its write bits, so the guest's untar (at '/') leaves
    them read-only; ``.platform-commit`` names the commit.

    Nothing added, logged, when there is no snapshot: the session launches
    without the platform, as a container does then (never the live root)."""
    from agents.session_launcher import _ensure_platform_snapshot

    snapshot = _ensure_platform_snapshot()
    if snapshot is None:
        logger.warning("microvm launch %s: no platform snapshot; launching without "
                       "%s", session, PLATFORM_MOUNT)
        return
    commit = _git(Path(snapshot), "rev-parse", "--verify", "HEAD^{commit}")
    root = PLATFORM_MOUNT.lstrip("/")
    with tempfile.TemporaryFile(prefix="microvm-platform-") as archive:
        subprocess.run(["git", "-C", str(snapshot), "archive", "--format=tar", commit],
                       stdout=archive, check=True, timeout=BUNDLE_TIMEOUT_S)
        archive.seek(0)
        files = 0
        with tarfile.open(fileobj=archive, mode="r:") as source:
            for member in source:
                if member.isfile():
                    data = source.extractfile(member)
                elif member.isdir() or member.issym():
                    data = None
                else:
                    continue
                member.name = f"{root}/{member.name}"
                member.mode &= ~0o222              # read-only, as the container's mount
                tar.addfile(member, data)
                files += member.isfile()
    marker = (commit + "\n").encode()
    info = tarfile.TarInfo(f"{root}/{PLATFORM_MARKER}")
    info.size, info.mode = len(marker), 0o444
    tar.addfile(info, io.BytesIO(marker))
    logger.info("microvm launch %s: the platform at %s, %d files, at %s",
                session, PLATFORM_MOUNT, files, commit[:12])
