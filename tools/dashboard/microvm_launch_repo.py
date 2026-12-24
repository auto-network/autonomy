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
#: Where the platform's files land in the guest when no workspace repository
#: claims it (the container's rule: session_launcher, the platform snapshot
#: mounted read-only at /workspace/repo): the host's platform drive.
PLATFORM_MOUNT = "/workspace/repo"
BUNDLE_TIMEOUT_S = 600


class RepoBundleError(RuntimeError):
    """A repository could not be bundled for a microvm launch."""


def _git(clone: Path, *args: str, timeout: int = 60) -> str:
    from agents.git_safe import RefusedCopy
    from agents.workspace_manager import git_at

    try:
        r = git_at(list(args), clone, timeout=timeout)
    except RefusedCopy as exc:
        raise RepoBundleError(f"{clone.name}: {exc}") from exc
    if r.returncode != 0:
        raise RepoBundleError(f"git {args[0]} in {clone.name}: {r.stderr.strip()}")
    return r.stdout.strip()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resume_entry(clone: Path, arcname: str) -> dict:
    """A resume's entry for *clone*'s repository: ``{path, ref, base_commit}``
    with no bundle in the tar (the kept checkout is cloned already)."""
    from agents.workspace_manager import _repo_default_branch, _repo_integration_base_ref

    base = _repo_integration_base_ref(clone)
    commit = _git(clone, "rev-parse", "--verify", f"{base}^{{commit}}")
    branch = _repo_default_branch(clone)
    if not branch:
        raise RepoBundleError(f"{clone.name}: no default branch to name for the resume")
    # The ref a mirror entry names too: the default branch Home's sync-base sends.
    return {"path": arcname, "ref": f"refs/heads/{branch}", "base_commit": commit}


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


#: Where a repository mirror appears in a session that uses its repository
#: (read-only): the organization's folder, at the same path in every
#: workspace.
MIRROR_ROOT = "/opt/shared"


def mirror_path(folder_id: str) -> str:
    return f"{MIRROR_ROOT}/{folder_id}"


def mirror_shares(org: str | None) -> dict[str, tuple[str, str]]:
    """``{repo name: (folder id, container path)}`` of organization *org*'s
    repository mirrors: its shared folders that say which repository they
    mirror (autonomy.org.shared-folder#2 ``git_mirror``). A mirror is the
    folder's fact, so every workspace of *org* whose repositories include
    the repository gets it, with no row of its own (operator, 2026-11-30)."""
    from tools.graph import ops
    from tools.graph.schemas.shared_folder import (
        SHARED_FOLDER_REVISION, SHARED_FOLDER_SET_ID, git_mirror_repo,
    )

    out = {}
    members = ops.read_set(SHARED_FOLDER_SET_ID, org=org, peers=[],
                           target_revision=SHARED_FOLDER_REVISION)
    for member in sorted(getattr(members, "members", []) or [], key=lambda m: m.key):
        repo = git_mirror_repo(getattr(member, "payload", None))
        if repo and repo not in out:
            out[repo] = (member.key, mirror_path(member.key))
    return out


def workspace_mirrors(workspace) -> dict[str, tuple[str, str]]:
    """The mirrors of *workspace*'s repositories: ``{repo name: (folder id,
    container path)}``, from its organization's mirror folders; the path is
    the workspace's own mount of the folder when it has one, else the
    mirror path."""
    from agents.workspace_manager import _worktree_basename

    names = {_worktree_basename(r.url).removesuffix(".git")
             for r in getattr(workspace, "repos", None) or ()}
    if not names:
        return {}
    shares = mirror_shares(getattr(workspace, "graph_project", None))
    # A workspace that mounts the folder itself (the refresh job's, which
    # writes it) sees it at its own path.
    own = {m.payload.shared_folder: m.payload.container_path
           for m in (getattr(workspace, "mounts", None) or {}).values()
           if getattr(m.payload, "shared_folder", None)}
    return {name: (shares[name][0], own.get(shares[name][0], shares[name][1]))
            for name in sorted(names) if name in shares}


def mirror_entry(folder_id: str, container_path: str, repo: str,
                 host_folders: dict | None) -> dict | None:
    """The launch.json source of *repo* from the host's copy of its mirror,
    or None to ship its bundle (the host holds no version of the folder,
    D5): ``{mirror}`` when the host holds ANY version of the folder (its
    status ``folders``). The guest clones from the share at whatever version
    it is and checks out its HEAD; the startup ``graph worktree sync`` brings
    the session up to Home's base (auto-ojwpp)."""
    if not isinstance((host_folders or {}).get(folder_id), dict):
        return None
    return {"mirror": f"{container_path.rstrip('/')}/{repo}.git"}


def add_base_bundle(tar: tarfile.TarFile, project: str, *, session: str,
                    org: str | None = None, host_folders: dict | None = None,
                    resume: bool = False) -> dict:
    """Bundle every repository of workspace *project* into *tar* for session
    *session*: ``{"repos": [{mount, writable, path, sha256, size, ref,
    base_commit, session_branch, git?}]}``. The guest clones ``path`` at
    ``mount``, at ``base_commit``, onto ``session_branch`` (a writable
    repository; a read-only one stays detached at ``base_commit``). A
    writable one carries ``git``, what a container's worktree setup writes
    into its checkout (the commit policy's config and the commit-msg and
    invalidation hooks, workspace_manager.session_commit_setup), which the
    guest applies (auto-5xjcf).

    A repository its organization mirrors (a shared folder with
    ``git_mirror``, autonomy.org.shared-folder#2) ships no bundle when the host holds any version of the share
    (*host_folders*, its status): its entry is ``{mirror, ...}``, the guest
    clones from the share mounted at its container path and checks out its
    HEAD, and its managed clone is not refreshed from its origin (auto-ge2s4,
    auto-ojwpp). Otherwise the managed clone is refreshed and its bundle
    ships, as before (D5).

    A resume (*resume*) ships no repository: the kept session disk holds
    every checkout, and the guest leaves a mount that holds one as it is
    (fc-guest-agent _clone_repo). Its entry names the managed clone's base
    as it stands, unfetched; a repository with no managed clone here ships
    its bundle as a launch does (auto-73rgq: a resume uploaded 149 MiB)."""
    from agents.workspace_manager import (
        _repo_default_branch, _worktree_basename, commit_repo_slug, ensure_managed_clone,
        github_host, managed_clone_path, session_commit_setup,
    )
    from agents.workspace_settings import get_workspace

    workspace = get_workspace(project, org=org)
    org_slug = getattr(workspace, "graph_project", None)
    shares = workspace_mirrors(workspace) if host_folders else {}
    repos = []
    for repo in workspace.repos:
        name = _worktree_basename(repo.url)
        share = shares.get(name.removesuffix(".git"))
        entry = mirror_entry(share[0], share[1], name.removesuffix(".git"),
                             host_folders) if share else None
        if entry is not None:
            # The host holds a version of the mirror: no bundle, and no
            # fetch from the origin (auto-ge2s4, auto-ojwpp). The entry still
            # carries a bundle entry's path and ref, so the host's worktree
            # routes find it (repo_name, git_refs) and the startup sync
            # targets the branch Home's sync-base sends (auto-ojwpp ruling b);
            # the ref is the managed clone's default branch, read, not fetched.
            branch = _repo_default_branch(managed_clone_path(repo.url))
            if not branch:
                raise RepoBundleError(f"{name}: Home has no managed clone with a default "
                                      f"branch to sync the VM's clone onto")
            entry.update(path=f"{TAR_DIR}/{name}.bundle", ref=f"refs/heads/{branch}")
            logger.info("microvm launch %s: %s cloned from the host's mirror %s at its "
                        "HEAD; no bundle", session, name, entry["mirror"])
        elif resume and managed_clone_path(repo.url).is_dir():
            entry = resume_entry(managed_clone_path(repo.url), f"{TAR_DIR}/{name}.bundle")
            logger.info("microvm launch %s: %s resumes on its kept checkout; no bundle",
                        session, name)
        else:
            clone = ensure_managed_clone(repo.url, org=org_slug)
            entry = bundle_repo(clone, tar, f"{TAR_DIR}/{name}.bundle")
        entry.update(mount=repo.mount, writable=bool(repo.writable),
                     session_branch=f"session/{session}" if repo.writable else None)
        if github_host(getattr(repo, "host", None) or "") and getattr(repo, "repo", None):
            # The guest's origin is the repository's GitHub URL, as a
            # container clone's is, so the session's redirect env refuses a
            # plain git fetch naming fetch-origin there too (auto-8yrrt (e));
            # GitHub by the RepoMount's host and repo, as fetch_origin_repos
            # classifies it.
            entry["origin_url"] = repo.url
        if repo.writable:
            entry["git"] = session_commit_setup(
                repo_slug=commit_repo_slug(repo.url), repo_name=name,
                org=getattr(workspace, "graph_project", None),
                workspace_id=getattr(workspace, "workspace_id", None)
                or getattr(workspace, "id", None), url=repo.url)
        if "size" in entry:
            logger.info("microvm launch %s: %s bundled at %s (%d bytes)",
                        session, name, entry["base_commit"][:12], entry["size"])
        repos.append(entry)
    return {"repos": repos}


def wants_platform(workspace) -> bool:
    """Whether *workspace*'s session gets the platform's files at
    /workspace/repo: no repository of its claims that mount (the container's
    rule, session_launcher's read-only platform snapshot). A VM gets them from
    its host's platform drive (vmlife.platform_drive), named by the create
    request's ``platform``, not in the launch bundle: 52 MiB a launch at the
    relay's 1.7 MiB/s was 30 s of every start (SJC-3, 2026-11-29)."""
    return not any(r.mount == PLATFORM_MOUNT for r in getattr(workspace, "repos", ()))
