"""push-signed: the dashboard pushes a session's branch to origin with the
credential mapped to origin's owner (auto-ng9on; design graph://96a69f45-524,
S2-S4; audit decisions graph://456d4e38-4a4, auto-q79n2).

One push, from the managed clone the session's worktree shares, over HTTPS
with the member's own token (auto-0zlbj), after every check is made locally.
The commits being pushed are the branch's commits not on origin's tracking
refs: ``git rev-list <branch> --not --remotes=origin``. The workspace's commit
policy decides the rest: a policy that forbids pushing is refused; when its
signature_requirement requires GPG, every one of those commits must carry the
organization's registered signature (auto-qbowq), else the push is refused
naming each failing commit. The remote's default branch, read from the clone's
``refs/remotes/origin/HEAD``, is refused. The update must be a fast-forward of
``origin/<branch>`` unless the policy is fast-forward only; otherwise the push
replaces the branch with ``--force-with-lease`` against the commit the clone's
``refs/remotes/origin/<branch>`` records, so a remote that moved since is
refused. Under ``force_with_lease_approval`` (the Anchore profiles) the
approval for that replace is the commit signature -- every new commit must
verify, as for any push; push-signed opens no approval dialog (operator
decision 2026-10-31, graph://96a69f45-524).

The token reaches git only through the subprocess environment
(``GIT_CONFIG_COUNT``/``KEY``/``VALUE`` setting ``http.<url>.extraHeader``),
never argv, and never a log line or a result; git's own messages are scrubbed
of it before they are returned.
"""

from __future__ import annotations

import base64
import logging
import os
import re
import subprocess
from pathlib import Path

from agents import workspace_manager as wm
from tools.dashboard import commit_verify

logger = logging.getLogger(__name__)

_NET_TIMEOUT_S = 300


class Refused(Exception):
    """A check failed; nothing was written to the remote."""

    def __init__(self, *reasons: str):
        super().__init__("; ".join(reasons))
        self.reasons = list(reasons)


class PushError(Exception):
    """The remote could not be read or the push itself failed."""


def remote_url(slug: str) -> str:
    return f"https://github.com/{slug}.git"


def _git(repo: Path, *args: str, env=None, timeout: int = 60, secrets=()) -> tuple[int, str, str]:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                       timeout=timeout, env=env)
    out, err = p.stdout, p.stderr
    for s in secrets:
        out, err = out.replace(s, "***"), err.replace(s, "***")
    return p.returncode, out.strip(), err.strip()


def _auth(token: str) -> tuple[dict, tuple[str, str]]:
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": "2",
           "GIT_CONFIG_KEY_0": "http.https://github.com/.extraHeader",
           "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
           "GIT_CONFIG_KEY_1": "credential.helper", "GIT_CONFIG_VALUE_1": ""}
    return env, (token, basic)


def _new_commits(clone: Path, head: str) -> list[str]:
    """Commits of *head* not on any of origin's tracking refs, oldest first."""
    rc, out, err = _git(clone, "rev-list", "--reverse", head, "--not", "--remotes=origin")
    if rc:
        raise Refused(f"could not list the branch's commits: {err}")
    return out.split()


def _workspace_policy(session: str, slug: str, org: str) -> dict:
    """The resolved commit policy of *session*'s workspace for *slug*."""
    from tools.dashboard.dao import dashboard_db
    from tools.graph.commit_policy import resolve_commit_policy

    workspace = ((dashboard_db.get_session(session) or {}).get("project") or "").strip()
    return resolve_commit_policy(workspace_id=workspace or None, repo_slug=slug, org=org).payload


def _verify(clone: Path, shas: list[str], org: str) -> list[dict]:
    try:
        results = commit_verify.verify_commits(clone, shas, org)
    except commit_verify.NoTrustedKey as exc:
        raise Refused(f"{exc}; register the organization's signing key first") from exc
    bad = [r for r in results if not r["ok"]]
    if bad:
        raise Refused(*(f"commit {r['sha'][:12]} "
                        f"{_git(clone, 'log', '-1', '--format=%s', r['sha'])[1]!r}: {r['reason']}"
                        for r in bad))
    return results


def _managed_clone(session: str, repo: str, worktrees_dir: Path) -> Path:
    """The managed clone *session*'s *repo* worktree shares."""
    try:
        worktree = wm._session_worktree_path(session, repo, worktrees_dir=worktrees_dir)
    except wm.WorkspaceError as exc:
        raise Refused(str(exc)) from exc
    clone = wm._find_managed_clone_for_worktree(worktree)
    if clone is None:
        raise Refused(f"managed clone not found for worktree {worktree}")
    return clone


def _github_origin(clone: Path, branch: str) -> str:
    """The GitHub slug of *clone*'s origin; refuses an origin off github.com
    and *branch* when it is the remote's default branch."""
    try:
        host, slug = wm.parse_repo_url(_git(clone, "config", "--get", "remote.origin.url")[1])
    except wm.WorkspaceError as exc:
        raise Refused(f"origin is not a GitHub repository: {exc}") from exc
    if not wm.github_host(host):
        raise Refused(f"origin is on {host!r}; push-signed pushes to github.com only")
    default = _git(clone, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")[1]
    if not default:
        raise Refused("the clone has no refs/remotes/origin/HEAD, so the remote's default branch "
                      "is unknown; pushes are refused until it is set")
    if branch == default.removeprefix("origin/"):
        raise Refused(f"{branch!r} is the remote's default branch; pushes to it are refused")
    return slug


def push_signed(session: str, repo: str, branch: str, *,
                org_for=None, token_for=None, policy_for=_workspace_policy,
                worktrees_dir: Path = wm.WORKTREES_DIR, clone: Path | None = None,
                head: str | None = None) -> dict:
    """Push *branch* of *session*'s *repo* worktree; raises Refused or PushError.
    *clone* is the managed clone to push from when the session has no
    worktree here: a microVM session's, its commits imported into it
    (microvm_worktrees.import_session_branch, auto-elc3o), and *head* the
    commit that import wrote, which the branch must still be at."""
    if org_for is None:
        from tools.dashboard.worktree_monitor import org_for_session as org_for
    if token_for is None:
        from agents.capabilities.github.service import github_token_for_owner as token_for
    from agents.capabilities.github.service import GithubCredentialError
    from tools.graph.commit_policy import _requires_gpg

    if clone is None:
        clone = _managed_clone(session, repo, worktrees_dir)
    if branch.startswith("-") or _git(clone, "check-ref-format", "--branch", branch)[0]:
        raise Refused(f"{branch!r} is not a valid branch name")
    rc, head_ref, _ = _git(clone, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}")
    if rc:
        raise Refused(f"no local branch {branch!r} in {repo}")
    if head is not None and head_ref != head:
        raise Refused(f"{branch!r} moved since the session's commits were imported "
                      f"({head_ref[:12]}, not {head[:12]}); push again")
    head = head_ref
    slug = _github_origin(clone, branch)
    org = org_for(session)
    if not org:
        raise Refused(f"the organization of session {session!r} could not be determined")
    policy = policy_for(session, slug, org)
    profile = policy["profile"]
    if policy["push_requirement"] == "forbidden":
        raise Refused(f"the workspace's commit policy ({profile}) forbids pushing")
    shas = _new_commits(clone, head)
    verified = []
    if _requires_gpg(policy["signature_requirement"]):
        verified = _verify(clone, shas, org)

    rc, before, _ = _git(clone, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{branch}")
    before = before if rc == 0 else None
    fast_forward = before is None or _git(clone, "merge-base", "--is-ancestor", before, head)[0] == 0
    if not fast_forward and policy["ref_update_permissions"] == "fast_forward_only":
        raise Refused(f"non-fast-forward: the remote branch is at {before}, which {head[:12]} does not "
                      f"contain; the workspace's commit policy ({profile}) allows fast-forward "
                      f"updates only")
    try:
        token = token_for(slug.split("/", 1)[0], org=org)
    except GithubCredentialError as exc:
        raise Refused(str(exc)) from exc

    # The one network call: the push.
    env, secrets = _auth(token)
    args = ["push", "--porcelain"]
    if not fast_forward:
        args.append(f"--force-with-lease=refs/heads/{branch}:{before}")
    rc, out, err = _git(clone, *args, remote_url(slug), f"{head}:refs/heads/{branch}",
                        env=env, timeout=None, secrets=secrets)
    if rc:
        raise PushError(f"git push failed: {err or out}")
    _git(clone, "update-ref", f"refs/remotes/origin/{branch}", head)
    logger.info("push-signed: %s/%s %s %s -> %s (%d commit(s), %d verified, org %s)",
                session, repo, branch, (before or "new")[:12], head[:12], len(shas),
                len(verified), org)
    return {"pushed": True, "branch": branch, "remote_sha_before": before,
            "remote_sha_after": head, "commits": verified or [{"sha": s} for s in shas]}


#: The branch a development build is published to: the channel the
#: operator's dev machines follow (graph://2018893a-478 §3.1-3.2), and the
#: one repository it is published to, the one they build from.
PUBLISH_BRANCH = "dev"
PUBLISH_REPO = "auto-network/autonomy"
_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")


def publish_origin(session: str, repo: str, *, worktrees_dir: Path = wm.WORKTREES_DIR,
                   clone: Path | None = None) -> str:
    """The GitHub slug *session*'s *repo* would publish to; Refused unless it
    is :data:`PUBLISH_REPO` (security review, auto-fz19l)."""
    if clone is None:
        clone = _managed_clone(session, repo, worktrees_dir)
    slug = _github_origin(clone, PUBLISH_BRANCH)
    if slug != PUBLISH_REPO:
        raise Refused(f"development builds are published to {PUBLISH_REPO} only, not {slug}")
    return slug


def publish(session: str, repo: str, commit: str, *,
            org_for=None, token_for=None, policy_for=_workspace_policy,
            worktrees_dir: Path = wm.WORKTREES_DIR, clone: Path | None = None) -> dict:
    """Push *commit* of *session*'s *repo* to ``refs/heads/dev`` on GitHub
    (``graph software publish``, auto-fz19l); raises Refused or PushError.

    Allowed only to :data:`PUBLISH_REPO`, for a full commit id on the
    session's own branch, and when the workspace's commit policy lists dev
    in ``deploy_branches`` (R15), whatever its push_requirement. dev moves to
    *commit* even when it does not descend from dev's tip (R15: successive
    publishes from different agents need not share a line): the push leases
    the tip GitHub reports just before it, so a publish that lands in between
    is refused, not overwritten unseen. The commits pushed are *commit*'s
    not on origin's tracking refs; a signature policy is checked as for
    push_signed. *clone* as for push_signed (a microVM session's)."""
    if org_for is None:
        from tools.dashboard.worktree_monitor import org_for_session as org_for
    if token_for is None:
        from agents.capabilities.github.service import github_token_for_owner as token_for
    from agents.capabilities.github.service import GithubCredentialError
    from tools.graph.commit_policy import _requires_gpg

    branch = PUBLISH_BRANCH
    if clone is None:
        clone = _managed_clone(session, repo, worktrees_dir)
    slug = publish_origin(session, repo, clone=clone)
    # The session's own work only: a full sha (no ref expression), contained
    # in its own session branch.
    if not _FULL_SHA.fullmatch(commit or ""):
        raise Refused(f"{commit!r} is not a full 40-hex commit id")
    if _git(clone, "cat-file", "-e", f"{commit}^{{commit}}")[0]:
        raise Refused(f"no commit {commit} in {repo}")
    own = f"refs/heads/session/{session}"
    if _git(clone, "merge-base", "--is-ancestor", commit, own)[0]:
        raise Refused(f"{commit[:12]} is not on this session's branch (session/{session})")
    sha = commit
    org = org_for(session)
    if not org:
        raise Refused(f"the organization of session {session!r} could not be determined")
    policy = policy_for(session, slug, org)
    if branch not in (policy.get("deploy_branches") or []):
        raise Refused(f"the workspace's commit policy ({policy['profile']}) does not permit "
                      f"publishing to {branch!r}")
    shas = _new_commits(clone, sha)
    if _requires_gpg(policy["signature_requirement"]):
        _verify(clone, shas, org)
    try:
        token = token_for(slug.split("/", 1)[0], org=org)
    except GithubCredentialError as exc:
        raise Refused(str(exc)) from exc

    env, secrets = _auth(token)
    url = remote_url(slug)
    rc, out, err = _git(clone, "ls-remote", url, f"refs/heads/{branch}",
                        env=env, timeout=_NET_TIMEOUT_S, secrets=secrets)
    if rc:
        raise PushError(f"could not read {branch!r} on the remote: {err or out}")
    before = out.split()[0] if out else None
    rc, out, err = _git(clone, "push", "--porcelain",
                        f"--force-with-lease=refs/heads/{branch}:{before or ''}",
                        url, f"{sha}:refs/heads/{branch}",
                        env=env, timeout=None, secrets=secrets)
    if rc:
        raise PushError(f"git push failed: {err or out}")
    _git(clone, "update-ref", f"refs/remotes/origin/{branch}", sha)
    logger.info("publish: %s/%s %s %s -> %s (%d new commit(s), org %s)",
                session, repo, branch, (before or "new")[:12], sha[:12], len(shas), org)
    return {"pushed": True, "branch": branch, "remote_sha_before": before,
            "remote_sha_after": sha, "new_commits": len(shas)}
