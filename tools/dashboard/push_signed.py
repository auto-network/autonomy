"""push-signed: the dashboard pushes a session's branch only when every new
commit carries the organization's registered signature (auto-ng9on; design
graph://96a69f45-524, S2-S4).

One push, from the managed clone the session's worktree shares, over HTTPS
with the member's own token (auto-0zlbj). Every check that can be made locally
is made before any network call: the branch is not protected, a signing key is
registered, and every commit not reachable from the clone's ``origin``
remote-tracking refs verifies (auto-qbowq). That pre-check only refuses early;
it never clears a commit, because the clone is writable by the session, which
can forge any ref in it. What is "already on GitHub" is decided by GitHub's own
answer: every remote head is read with ``ls-remote``, missing objects are
fetched into a private namespace, and every commit of the branch not reachable
from those SHAs (as listed, never as stored refs) must verify. Then the update
must be a fast-forward, or the request must name the remote commit it
replaces, which the push then leases (``--force-with-lease``).

The token reaches git only through the subprocess environment
(``GIT_CONFIG_COUNT``/``KEY``/``VALUE`` setting ``http.<url>.extraHeader``),
never argv, and never a log line or a result; git's own messages are scrubbed
of it before they are returned.
"""

from __future__ import annotations

import base64
import fnmatch
import logging
import os
import subprocess
from pathlib import Path

from agents import workspace_manager as wm
from tools.dashboard import commit_verify

logger = logging.getLogger(__name__)

#: Comma-separated branch-name patterns (fnmatch) refused in addition to the
#: remote's default branch.
PROTECTED_ENV = "AUTONOMY_PUSH_PROTECTED_BRANCHES"
DEFAULT_PROTECTED = "main,master"
_NET_TIMEOUT_S = 300


class Refused(Exception):
    """A check failed; nothing was written to the remote."""

    def __init__(self, *reasons: str):
        super().__init__("; ".join(reasons))
        self.reasons = list(reasons)


class PushError(Exception):
    """The remote could not be read or the push itself failed."""


def remote_url(host: str, slug: str) -> str:
    return f"https://{host}/{slug}.git"


def _git(repo: Path, *args: str, env=None, timeout: int = 60, secrets=(),
         input=None) -> tuple[int, str, str]:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                       timeout=timeout, env=env, input=input)
    out, err = p.stdout, p.stderr
    for s in secrets:
        out, err = out.replace(s, "***"), err.replace(s, "***")
    return p.returncode, out.strip(), err.strip()


def _auth(host: str, token: str) -> tuple[dict, tuple[str, str]]:
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": "2",
           "GIT_CONFIG_KEY_0": f"http.https://{host}/.extraHeader",
           "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
           "GIT_CONFIG_KEY_1": "credential.helper", "GIT_CONFIG_VALUE_1": ""}
    return env, (token, basic)


def _protected(branch: str, default: str | None) -> None:
    if default and branch == default:
        raise Refused(f"{branch!r} is the remote's default branch; pushes to it are refused")
    for pat in filter(None, (p.strip() for p in
                             os.environ.get(PROTECTED_ENV, DEFAULT_PROTECTED).split(","))):
        if fnmatch.fnmatchcase(branch, pat):
            raise Refused(f"{branch!r} is a protected branch (pattern {pat!r}); pushes to it are refused")


def _new_commits(clone: Path, head: str, on_remote: list[str] | None = None) -> list[str]:
    """Commits of *head*, oldest first, not reachable from the *on_remote* SHAs,
    or (the early pre-check only) from the clone's origin remote-tracking refs."""
    if on_remote is None:
        rc, out, err = _git(clone, "rev-list", "--reverse", head, "--not", "--remotes=origin")
    else:
        rc, out, err = _git(clone, "rev-list", "--reverse", "--stdin",
                            input="".join(f"^{sha}\n" for sha in on_remote) + head + "\n")
    if rc:
        raise Refused(f"could not list the branch's commits: {err}")
    return out.split()


def _verify(clone: Path, shas: list[str], org: str, verified: dict) -> None:
    try:
        for r in commit_verify.verify_commits(clone, [s for s in shas if s not in verified], org):
            verified[r["sha"]] = r
    except commit_verify.NoTrustedKey as exc:
        raise Refused(f"{exc}; register the organization's signing key first") from exc
    bad = [verified[s] for s in shas if not verified[s]["ok"]]
    if bad:
        raise Refused(*(f"commit {r['sha'][:12]} "
                        f"{_git(clone, 'log', '-1', '--format=%s', r['sha'])[1]!r}: {r['reason']}"
                        for r in bad))


def push_signed(session: str, repo: str, branch: str, expect: str | None = None, *,
                org_for=None, token_for=None, worktrees_dir: Path = wm.WORKTREES_DIR) -> dict:
    """Push *branch* of *session*'s *repo* worktree; raises Refused or PushError."""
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
    if branch.startswith("-") or _git(clone, "check-ref-format", "--branch", branch)[0]:
        raise Refused(f"{branch!r} is not a valid branch name")
    rc, head, _ = _git(clone, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}")
    if rc:
        raise Refused(f"no local branch {branch!r} in {repo}")
    try:
        host, slug = wm.parse_repo_url(_git(clone, "config", "--get", "remote.origin.url")[1])
    except wm.WorkspaceError as exc:
        raise Refused(f"origin is not a GitHub repository: {exc}") from exc
    if host != "github.com":
        raise Refused(f"origin is on {host!r}; push-signed pushes to github.com only")
    _protected(branch, _git(clone, "symbolic-ref", "--quiet", "--short",
                            "refs/remotes/origin/HEAD")[1].removeprefix("origin/") or None)
    org = org_for(session)
    if not org:
        raise Refused(f"the organization of session {session!r} could not be determined")
    verified: dict = {}
    _verify(clone, _new_commits(clone, head), org, verified)
    try:
        token = token_for(slug.split("/", 1)[0], org=org)
    except GithubCredentialError as exc:
        raise Refused(str(exc)) from exc

    # Network from here on: read every remote head, then (checks passed) one push.
    env, secrets = _auth(host, token)
    url = remote_url(host, slug)
    rc, out, err = _git(clone, "ls-remote", "--symref", url, "HEAD", "refs/heads/*",
                        env=env, timeout=_NET_TIMEOUT_S, secrets=secrets)
    if rc:
        raise PushError(f"could not read the remote: {err}")
    heads, remote_default = {}, None
    for line in out.splitlines():
        left, _, ref = line.partition("\t")
        if left.startswith("ref: ") and ref == "HEAD":
            remote_default = left[5:].removeprefix("refs/heads/")
        elif ref.startswith("refs/heads/"):
            heads[ref] = left
    before = heads.get(f"refs/heads/{branch}")
    _protected(branch, remote_default)

    def present(sha):
        return _git(clone, "cat-file", "-e", f"{sha}^{{commit}}")[0] == 0
    if not all(present(sha) for sha in set(heads.values())):
        # Into a private namespace only to keep the objects; the refs it writes
        # are never read back as evidence.
        rc, _, err = _git(clone, "fetch", "--quiet", "--no-tags", url,
                          "+refs/heads/*:refs/push-signed/heads/*",
                          env=env, timeout=_NET_TIMEOUT_S, secrets=secrets)
        if rc:
            raise PushError(f"could not fetch the remote heads: {err}")
    # A head that moved between the read and the fetch is simply not excluded:
    # its commits are verified like any other.
    shas = _new_commits(clone, head, [sha for sha in set(heads.values()) if present(sha)])
    _verify(clone, shas, org, verified)
    tracking = f"refs/remotes/origin/{branch}"

    fast_forward = before is None or _git(clone, "merge-base", "--is-ancestor", before, head)[0] == 0
    if expect is not None and not (before and len(expect) >= 7 and before.startswith(expect.lower())):
        raise Refused(f"the remote branch is at {before or '(absent)'}, not the expected {expect}")
    if not fast_forward and expect is None:
        raise Refused(f"non-fast-forward: the remote branch is at {before}, which {head[:12]} does not "
                      f"contain; to replace it, name it: push-signed {branch} --expect {before}")
    args = ["push", "--porcelain"]
    if not fast_forward:
        args.append(f"--force-with-lease=refs/heads/{branch}:{before}")
    rc, out, err = _git(clone, *args, url, f"{head}:refs/heads/{branch}",
                        env=env, timeout=_NET_TIMEOUT_S, secrets=secrets)
    if rc:
        raise PushError(f"git push failed: {err or out}")
    _git(clone, "update-ref", tracking, head)
    logger.info("push-signed: %s/%s %s %s -> %s (%d commit(s) verified, org %s)",
                session, repo, branch, (before or "new")[:12], head[:12], len(shas), org)
    return {"pushed": True, "branch": branch, "remote_sha_before": before,
            "remote_sha_after": head, "commits": [verified[s] for s in shas]}
