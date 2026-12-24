"""fetch-origin: the dashboard fetches a session's repository from GitHub into
the managed clone the session's worktree shares on disk (auto-cn88i; design
graph://96a69f45-524, F2).

A session holds no GitHub credential, so its own ``git fetch origin`` cannot
reach GitHub (the launcher points it at a message naming ``fetch-origin``).
The dashboard fetches instead, with the member's token for the repository's
owner (auto-0zlbj), through the launch-time fetch
(``workspace_manager._ensure_managed_clone_locked``): every
``refs/remotes/origin/*`` it writes is in the clone the session already reads,
GitHub's heads replace the tracking refs, a head deleted on GitHub is pruned,
and the local default branch is refreshed as at launch. The token reaches git
only through the subprocess environment (``workspace_manager._token_git_auth``),
as for push-signed. Unlike the launch, an owner with no mapped credential is
refused rather than fetched over the node's SSH key.
"""

from __future__ import annotations

import logging
from pathlib import Path

from agents import workspace_manager as wm
from tools.dashboard.push_signed import Refused, _git, _NET_TIMEOUT_S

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
    url = _git(clone, "config", "--get", "remote.origin.url")[1]
    try:
        host, slug = wm.parse_repo_url(url)
    except wm.WorkspaceError as exc:
        raise Refused(f"origin is not a GitHub repository: {exc}") from exc
    if not wm.github_host(host):
        raise Refused(f"origin is on {host!r}; fetch-origin fetches from github.com only")
    org = org_for(session)
    if not org:
        raise Refused(f"the organization of session {session!r} could not be determined")
    try:
        token, missing = wm.token_or_none(token_for, slug.split("/", 1)[0], org)
    except GithubCredentialError as exc:
        raise Refused(str(exc)) from exc

    with wm._clone_lock(clone):
        try:
            wm._ensure_managed_clone_locked(url, clone, git_timeout=_NET_TIMEOUT_S, limit=_NET_TIMEOUT_S,
                                            auth=wm._token_git_auth(host, token))
        except wm.WorkspaceError as exc:
            if missing is not None and wm.sign_in_wanted(exc):
                raise Refused(str(missing)) from exc
            raise FetchError(str(exc)) from exc
        after = _tracking(clone)
    logger.info("fetch-origin: %s/%s from %s: %d branches (org %s)",
                session, repo, slug, len(after), org)
    return {"fetched": True, "repo": repo, "remote": f"{host}/{slug}", "branches": len(after)}
