"""fetch-origin: the dashboard fetches a session's repository from GitHub into
the managed clone the session's worktree shares on disk (auto-cn88i; design
graph://96a69f45-524, F2).

A session holds no GitHub credential, so its own ``git fetch origin`` cannot
reach GitHub (the launcher points it at a message naming ``fetch-origin``).
The dashboard fetches instead, with the member's token for the repository's
owner (auto-0zlbj), and every ``refs/remotes/origin/*`` it writes is in the
clone the session already reads: GitHub's heads replace the tracking refs and
a head deleted on GitHub is pruned. The token reaches git only through the
subprocess environment, as for push-signed.
"""

from __future__ import annotations

import logging
from pathlib import Path

from agents import workspace_manager as wm
from tools.dashboard.push_signed import Refused, _auth, _git, _NET_TIMEOUT_S, remote_url

logger = logging.getLogger(__name__)

TRACKING = "refs/remotes/origin/"


class FetchError(Exception):
    """GitHub could not be read."""


def _tracking(clone: Path) -> dict[str, str]:
    out = _git(clone, "for-each-ref", "--format=%(objectname) %(refname)", TRACKING)[1]
    return {ref.removeprefix(TRACKING): sha for sha, _, ref in
            (line.partition(" ") for line in out.splitlines()) if ref != TRACKING + "HEAD"}


def fetch_origin(session: str, repo: str, *, org_for=None, token_for=None,
                 worktrees_dir: Path = wm.WORKTREES_DIR) -> dict:
    """Refresh *session*'s *repo* clone's origin tracking refs from GitHub;
    raises Refused (nothing fetched) or FetchError."""
    if org_for is None:
        from tools.dashboard.worktree_monitor import org_for_session as org_for
    if token_for is None:
        from agents.capabilities.github.service import github_token_for_owner as token_for
    from agents.capabilities.github.service import GithubCredentialError

    try:
        worktree = wm._session_worktree_path(session, repo, worktrees_dir=worktrees_dir)
    except wm.WorkspaceError as exc:
        raise Refused(str(exc)) from exc
    clone = wm._find_managed_clone_for_worktree(worktree)
    if clone is None:
        raise Refused(f"managed clone not found for worktree {worktree}")
    try:
        host, slug = wm.parse_repo_url(_git(clone, "config", "--get", "remote.origin.url")[1])
    except wm.WorkspaceError as exc:
        raise Refused(f"origin is not a GitHub repository: {exc}") from exc
    if host != "github.com":
        raise Refused(f"origin is on {host!r}; fetch-origin fetches from github.com only")
    org = org_for(session)
    if not org:
        raise Refused(f"the organization of session {session!r} could not be determined")
    try:
        token = token_for(slug.split("/", 1)[0], org=org)
    except GithubCredentialError as exc:
        raise Refused(str(exc)) from exc

    env, secrets = _auth(host, token)
    # One fetch into the clone at a time: the launch-time fetch takes this lock too.
    with wm._clone_lock(clone):
        before = _tracking(clone)
        rc, _, err = _git(clone, "fetch", "--quiet", "--prune", "--no-write-fetch-head",
                          remote_url(host, slug), f"+refs/heads/*:{TRACKING}*",
                          env=env, timeout=_NET_TIMEOUT_S, secrets=secrets)
        if rc:
            raise FetchError(f"git fetch failed: {err}")
        after = _tracking(clone)
    changed = {
        "new": sorted(b for b in after if b not in before),
        "updated": sorted(b for b in after if b in before and after[b] != before[b]),
        "deleted": sorted(b for b in before if b not in after),
    }
    logger.info("fetch-origin: %s/%s from %s: %d new, %d updated, %d deleted (org %s)",
                session, repo, slug, *(len(v) for v in changed.values()), org)
    return {"fetched": True, "repo": repo, "remote": f"{host}/{slug}",
            "branches": len(after), **changed}
