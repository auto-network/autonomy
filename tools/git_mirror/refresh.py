#!/usr/bin/env python3
"""Refresh the bare base-branch mirrors a workspace keeps in its shared
folders (auto-7hn16; graph://5c028ad6-074 §6.5-6.6). Run as a job's argv
(``graph job run``), with the mounts, environment and token a session of the
workspace gets, never by hand:

    python3 /workspace/repo/tools/git_mirror/refresh.py --workspace <workspace>

For each repository mirror of the organization (a shared folder whose row
says ``git_mirror: {repo}``, autonomy.org.shared-folder#2) that the
workspace mounts, so the job can write it:

1. the dashboard fetches the managed clone from GitHub with its own
   credentials (POST /api/worktrees/<this job>/<repo>/fetch-origin, the
   route `fetch-origin` uses);
2. the job takes the folder's lease (the route `graph folder acquire` uses)
   and opens its working path;
3. in ``<working path>/<repo>.git``, created bare on the first run with
   ``transfer.unpackLimit=1`` and ``gc.auto=0``, it fetches
   the managed clone's integration base (workspace_manager.managed_clone_path,
   _repo_integration_base_ref; the clone bind-mounted at its own path, as in
   a session) into ``refs/heads/<base>``;
4. it commits the folder version (as `graph folder commit` does, released
   once committed) and appends the bytes and seconds to its run row
   (POST /api/jobs/note).

It never runs gc or repack: each fetch keeps its pack, so a daily version
sends only that day's objects.

Cron, on Home, as the operator (once the definition
``<workspace>:git-mirror`` is signed), daily at 04:17:

    17 4 * * *  cd /path/to/autonomy && graph job run <workspace>:git-mirror --org <org> >> data/logs/git-mirror.log 2>&1
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.graph import folder_cmd  # noqa: E402

MOUNT_SET_ID = "autonomy.workspace.mount"
MOUNT_REVISION = 5
FOLDER_SET_ID = "autonomy.org.shared-folder"
FOLDER_REVISION = 2
WORKSPACE_SET_ID = "autonomy.workspace"
#: The mirror's settings: each fetch keeps its pack, nothing collects it.
MIRROR_CONFIG = (("transfer.unpackLimit", "1"), ("gc.auto", "0"))


def git(*args: str, cwd=None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


# ---- what the workspace declares ---------------------------------------------

def mirror_mounts(workspace: str, read_set=None) -> list[tuple[str, str]]:
    """``(folder id, repo)`` of each repository mirror *workspace* mounts: a
    shared folder its organization says mirrors a repository (the folder
    row's ``git_mirror``), mounted by one of the workspace's mount rows.
    *read_set(set_id, revision)* returns a set's members."""
    if read_set is None:
        from tools.graph.client import get_client
        read_set = lambda set_id, revision: get_client().read_set(
            set_id, org=None, target_revision=revision).members

    def payload_of(member):
        p = member.payload
        return p if isinstance(p, dict) else p.model_dump()

    mounted = {payload_of(m).get("shared_folder") for m in read_set(MOUNT_SET_ID, MOUNT_REVISION)
               if str(m.key).split(":", 1)[0] == workspace}
    out = []
    for member in sorted(read_set(FOLDER_SET_ID, FOLDER_REVISION), key=lambda m: str(m.key)):
        mirror = payload_of(member).get("git_mirror") or None
        if mirror and member.key in mounted:
            out.append((member.key, mirror["repo"]))
    return out


def workspace_repos(workspace: str, get_workspace=None) -> dict[str, str]:
    """``{repo name: clone URL}`` of *workspace*'s repositories, as the
    workspace layer reads them (agents.workspace_settings.get_workspace); a
    repository is named as fetch-origin names it (its worktree basename)."""
    from agents.workspace_manager import _worktree_basename

    if get_workspace is None:
        from agents.workspace_settings import get_workspace
    out = {}
    for repo in get_workspace(workspace).repos:
        out[_worktree_basename(repo.url).removesuffix(".git")] = repo.url
    return out


# ---- git ------------------------------------------------------------------------

def managed_clone(url: str) -> Path:
    """The managed clone of *url* (workspace_manager.managed_clone_path),
    bind-mounted at its own path in the job's container as in a session's."""
    from agents.workspace_manager import managed_clone_path

    return managed_clone_path(url)


def base_ref(clone: Path) -> tuple[str, str]:
    """``(the full ref of the clone's integration base, its branch name)``,
    as a worktree's base is chosen (workspace_manager's
    _repo_integration_base_ref and _repo_default_branch)."""
    from agents.workspace_manager import _repo_default_branch, _repo_integration_base_ref

    branch = _repo_default_branch(clone)
    if not branch:
        raise RuntimeError(f"{clone} has no integration branch")
    full = git("-C", str(clone), "rev-parse", "--symbolic-full-name",
               _repo_integration_base_ref(clone))
    return full, branch


def fetch_into_mirror(mirror: Path, clone: Path, base: str, source: str | None = None) -> None:
    """Fetch the clone's integration base (*source*, a full ref; default
    refs/heads/<base>) into the bare mirror's refs/heads/<base> (created on
    first use); fetch only, never gc or repack."""
    if not (mirror / "HEAD").exists():
        git("init", "--bare", "-q", str(mirror))
    for key, value in MIRROR_CONFIG:
        git("-C", str(mirror), "config", key, value)
    git("-C", str(mirror), "fetch", "--no-tags", "-q", str(clone),
        f"+{source or f'refs/heads/{base}'}:refs/heads/{base}")
    git("-C", str(mirror), "symbolic-ref", "HEAD", f"refs/heads/{base}")


# ---- the dashboard ----------------------------------------------------------------

class Dashboard:
    """The routes the job calls, as `graph folder` and `fetch-origin` call them."""

    def __init__(self, session: str):
        self.session = session

    def fetch_origin(self, repo: str) -> dict:
        return folder_cmd._request(f"/api/worktrees/{self.session}/{repo}/fetch-origin", {})[1]

    def acquire(self, folder: str) -> dict:
        body = folder_cmd._post(folder, "lease", {"action": "acquire", "wait_seconds": 60})[1]
        while body.get("state") in ("claiming", "syncing"):
            body = folder_cmd._post(folder, "lease", {"action": "status", "wait_seconds": 60})[1]
        return body

    def commit(self, folder: str) -> dict:
        body = folder_cmd._build_and_hand_over(folder, True)
        if body.get("state") != "prepared":
            return body
        body = folder_cmd._post(folder, "commit", {"action": "confirm",
                                                   "commit_id": body["commit_id"],
                                                   "wait_seconds": 60})[1]
        while body.get("state") == "awaiting_approval":
            body = folder_cmd._post(folder, "commit", {"action": "status",
                                                       "commit_id": body["commit_id"],
                                                       "wait_seconds": 60})[1]
        return body

    def note(self, text: str) -> None:
        folder_cmd._request("/api/jobs/note", {"note": text})


def refresh(folder: str, repo: str, url: str, dash, clock=time.monotonic) -> str:
    """One mirror: refresh the managed clone, lease, fetch, commit, record."""
    started = clock()
    dash.fetch_origin(repo)
    lease = dash.acquire(folder)
    if lease.get("state") != "held" or not lease.get("working_path"):
        raise RuntimeError(f"{folder}: no lease ({lease.get('state')}: {lease.get('reason')})")
    clone = managed_clone(url)
    source, base = base_ref(clone)
    fetch_started = clock()
    fetch_into_mirror(Path(lease["working_path"]) / f"{repo}.git", clone, base, source)
    fetched = clock()
    committed = dash.commit(folder)
    done = clock()
    if committed.get("state") not in ("committed", "no_changes"):
        raise RuntimeError(f"{folder}: commit {committed.get('state')}: {committed.get('reason')}")
    note = (f"git-mirror {repo} ({base}) -> {folder}: fetch {fetched - fetch_started:.1f}s, "
            f"commit {int(committed.get('commit_bytes') or 0)} bytes in {done - fetched:.1f}s, "
            f"{committed.get('state')}"
            + (f" generation {committed['generation']}" if committed.get("generation") else "")
            + f", total {done - started:.1f}s")
    dash.note(note)
    return note


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--workspace", required=True, help="the workspace whose mirrors to refresh")
    args = ap.parse_args(argv)
    session = os.environ.get("AUTONOMY_SESSION", "")
    dash = Dashboard(session)
    urls = workspace_repos(args.workspace)
    for folder, repo in mirror_mounts(args.workspace):
        if repo not in urls:
            raise RuntimeError(f"{args.workspace} has no repository {repo}")
        print(refresh(folder, repo, urls[repo], dash), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
