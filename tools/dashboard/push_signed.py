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
refused. Under ``force_with_lease_approval`` (the enterprise profiles) the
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
from typing import Iterable

from agents import git_safe, workspace_manager as wm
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


def _git(repo: Path, *args: str, env=None, timeout: int = 60, secrets=(), **more) -> tuple[int, str, str]:
    try:
        p = wm.git_at(list(args), repo, timeout=timeout, env=env, **more)
    except git_safe.RefusedCopy as exc:
        raise Refused(str(exc)) from exc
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


#: What a push can do to a branch.
_OPERATIONS = ("create_new_ref", "fast_forward_existing_ref", "force_update_existing_ref")


def _on_github(clone: Path, url: str, env: dict, secrets) -> tuple[str | None, dict[str, str]]:
    """``(default branch, {ref: commit})`` as GitHub names them now. What the
    copy says about them isn't asked."""
    rc, out, err = _git(clone, "ls-remote", "--symref", url, "HEAD", "refs/heads/*", env=env,
                        timeout=_NET_TIMEOUT_S, secrets=secrets)
    if rc:
        raise PushError(f"GitHub could not be asked what it has, so nothing was pushed: {err or out}")
    default, heads = None, {}
    for line in out.splitlines():
        what, _, ref = line.partition("\t")
        if what.startswith("ref: ") and ref == "HEAD":
            default = what[len("ref: "):].removeprefix("refs/heads/")
        elif ref.startswith("refs/heads/"):
            heads[ref] = what
    return default, heads


def _outgoing_revisions(clone: Path, head: str, there: Iterable[str]) -> str:
    """Use GitHub's heads that are present in the clone as exclusions."""
    listed = _git(clone, "cat-file", "--batch-check=%(objectname) %(objecttype)",
                  input="".join(f"{sha}\n" for sha in sorted(set(there))))[1]
    known = [f"^{line.split()[0]}" for line in listed.splitlines() if line.endswith(" commit")]
    return "".join(f"{word}\n" for word in [head, *known])


def _new_commits(clone: Path, revisions: str) -> list[str]:
    rc, out, err = _git(clone, "rev-list", "--reverse", "--stdin", whole=True, input=revisions)
    if rc:
        raise Refused(f"could not list the branch's commits: {err}")
    return out.split()


def _check_publish_marks(clone: Path, head: str, shas: list[str], revisions: str,
                         read_marks, replace: bool, replace_by: str | None) -> int:
    from tools.disclosure.scan_key import EMPTY_DIFF, scan_key

    try:
        state = read_marks()
        marks, reviewers = state["marks"], state["reviewers"]
    except Exception:
        raise Refused("Publication marks could not be read. Nothing was published.") from None

    protected_patches = {key.partition(".")[0] for key in marks} - {EMPTY_DIFF}
    protected_blobs = {blob for blobs in marks.values() for blob in blobs}
    try:
        if marks:
            with git_safe.lent(clone) as place:
                for sha in dict.fromkeys([*shas, head]):
                    key = scan_key(Path(place), sha)
                    if key in marks or key.partition(".")[0] in protected_patches:
                        raise Refused("A reviewer marked a change in this history private.")
        if protected_blobs:
            rc, out, _ = _git(clone, "rev-list", "--objects", "--no-object-names", "--stdin",
                              whole=True, input=revisions)
            if rc:
                raise Refused("Git could not verify the file versions in this push.")
            if protected_blobs.intersection(out.split()):
                raise Refused("A reviewer marked a file version in this history private.")
    except (subprocess.SubprocessError, OSError, git_safe.RefusedCopy):
        raise Refused("Git could not verify this history against publication marks.") from None

    if replace and replace_by not in reviewers:
        raise Refused("Only a reviewer can publish with --replace.")
    return len(marks)


def _have_an_address(clone: Path, shas: list[str], org: str) -> None:
    """A commit made before anybody said under which address (agents/commit_author.py)
    stays here: what is pushed keeps its address for good."""
    from agents import commit_author
    for first in range(0, len(shas), 200):
        rc, out, err = _git(clone, "log", "--no-walk=unsorted", "--format=%H%n%ae%n%ce", *shas[first:first + 200])
        if rc:
            raise Refused(f"could not read who the commits are by: {err}")
        lines = out.splitlines()
        for sha, *whose in zip(lines[::3], lines[1::3], lines[2::3]):
            if any(map(commit_author.is_none, whose)):
                raise Refused(f"commit {sha[:12]} has no mail address yet, only one that ends in {commit_author.NO_ADDRESS}, and a "
                              f"pushed commit keeps it for good. Ask the person which name and address their commits for {org} "
                              f"shall carry; it is kept as autonomy.commit.identity, key {org}, in their own settings. Then give "
                              "the commits that author before pushing again")


def _workspace_policy(session: str, slug: str, org: str) -> dict:
    """The resolved commit policy of *session*'s workspace for *slug*."""
    from tools.dashboard.dao import dashboard_db
    from tools.graph.commit_policy import resolve_commit_policy

    workspace = ((dashboard_db.get_session(session) or {}).get("project") or "").strip()
    return resolve_commit_policy(workspace_id=workspace or None, repo_slug=slug, org=org).payload


def _verify(clone: Path, shas: list[str], org: str) -> list[dict]:
    try:
        with git_safe.lent(clone) as place:
            results = commit_verify.verify_commits(place, shas, org)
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


def _github_origin(clone: Path) -> str:
    """The GitHub slug of *clone*'s origin; refuses an origin off github.com."""
    try:
        host, slug = wm.parse_repo_url(wm.recorded_address(clone) or "")
    except wm.WorkspaceError as exc:
        raise Refused(f"origin is not a GitHub repository: {exc}") from exc
    if not wm.github_host(host):
        raise Refused(f"origin is on {host!r}; push-signed pushes to github.com only")
    return slug


def _intent_errors(policy: dict, slug: str, ref: str, operation: str) -> list[str]:
    """What validate_commit_policy refuses for this concrete ref update
    (graph://79214feb-c28: every push validates its RefUpdateIntent
    immediately before touching the provider): the errors the intent adds to
    the policy's static ones, which push-signed has never acted on."""
    from tools.graph.commit_policy import (RefUpdateIntent, WorkspaceCapabilityContext,
                                           validate_commit_policy)

    static = validate_commit_policy(policy, raise_on_error=False)
    intent = RefUpdateIntent(provider="github", repo_slug=slug, ref=ref, operation=operation)
    found = validate_commit_policy(
        policy, context=WorkspaceCapabilityContext(ref_update_intent=intent), raise_on_error=False)
    return [e for e in found if e not in static]


#: The audited vault entry, in the session's organization, whose token pushes
#: a deploy ref (``dev``): Contents and Workflows write on that one
#: repository. Every other push and fetch keeps the owner's mapped token.
DEPLOY_CREDENTIAL = "github.dev-publish"


def _deploy_token(owner: str, *, org: str) -> str:
    from agents.capabilities.github.service import github_token_from_entry
    return github_token_from_entry(f"{org}:{DEPLOY_CREDENTIAL}", owner=owner, org=org)


def push_signed(session: str, repo: str, branch: str, *,
                org_for=None, token_for=None, deploy_token_for=_deploy_token,
                policy_for=_workspace_policy,
                worktrees_dir: Path = wm.WORKTREES_DIR, clone: Path | None = None,
                head: str | None = None, target: str | None = None,
                commit: str | None = None, _publishing: bool = False, replace: bool = False,
                replace_by: str | None = None, read_marks=None) -> dict:
    """Push *branch* of *session*'s *repo* worktree; raises Refused or PushError.
    *clone* is the managed clone to push from when the session has no
    worktree here: a microVM session's, its commits imported into it
    (microvm_worktrees.import_session_branch, auto-elc3o), and *head* the
    commit that import wrote, which the branch must still be at.

    *target* is the remote branch to update (default: *branch*), and *commit*
    the commit to push there (default: *branch*'s tip), a full id contained in
    *branch* (``graph software publish``, auto-fz19l). A target the commit
    policy lists in ``deploy_refs`` is leased on the tip the remote reports
    just before the push. It moves to a commit that does not descend from it
    only with *replace*, whatever ref_update_permissions says (R15)."""
    if org_for is None:
        from tools.dashboard.worktree_monitor import org_for_session as org_for
    if token_for is None:
        from agents.capabilities.github.service import github_token_for_owner as token_for
    from agents.capabilities.github.service import GithubCredentialError
    from tools.graph.commit_policy import _requires_gpg, is_deploy_ref

    target = branch if target is None else target
    if clone is None:
        clone = _managed_clone(session, repo, worktrees_dir)
    for name in {branch, target}:
        if name.startswith("-") or _git(clone, "check-ref-format", "--branch", name)[0]:
            raise Refused(f"{name!r} is not a valid branch name")
    rc, head_ref, _ = _git(clone, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}")
    if rc:
        raise Refused(f"no local branch {branch!r} in {repo}")
    if head is not None and head_ref != head:
        raise Refused(f"{branch!r} moved since the session's commits were imported "
                      f"({head_ref[:12]}, not {head[:12]}); push again")
    head = head_ref
    if commit is not None:
        # A full id only (no ref expression), contained in *branch*.
        if not _FULL_SHA.fullmatch(commit):
            raise Refused(f"{commit!r} is not a full 40-hex commit id")
        if _git(clone, "cat-file", "-e", f"{commit}^{{commit}}")[0]:
            raise Refused(f"no commit {commit} in {repo}")
        if _git(clone, "merge-base", "--is-ancestor", commit, head)[0]:
            raise Refused(f"{commit[:12]} is not on {branch}")
        head = commit
    slug = _github_origin(clone)
    if slug.casefold() == PUBLISH_REPO:
        slug = PUBLISH_REPO
    org = org_for(session)
    if not org:
        raise Refused(f"the organization of session {session!r} could not be determined")
    policy = policy_for(session, slug, org)
    profile = policy["profile"]
    ref = f"refs/heads/{target}"
    public_repo = slug == PUBLISH_REPO
    deploy = is_deploy_ref(policy, slug, ref)
    if (deploy or (public_repo and target == PUBLISH_BRANCH)) and not (_publishing and commit is not None):
        # A deploy ref is reachable only through publish(), with its checks
        # (the slug pin, a full sha on the session's own branch): never by
        # naming it as a branch (security re-review, auto-fz19l).
        raise Refused(f"{target!r} is a branch machines build from; publish to it with "
                      f"`graph software publish`, not push-signed")
    if _publishing and not deploy:
        raise Refused(f"the workspace's commit policy forbids pushing {ref} on {slug}")
    url = remote_url(slug)
    # What the policy forbids in every case is refused before any credential.
    forbidden = [_intent_errors(policy, slug, ref, operation) for operation in _OPERATIONS]
    if all(forbidden):
        raise Refused(*forbidden[0])
    try:
        token = (deploy_token_for if deploy else token_for)(slug.split("/", 1)[0], org=org)
    except GithubCredentialError as exc:
        raise Refused(str(exc)) from exc
    env, secrets = _auth(token)
    # GitHub's own word on what it has: another machine may have pushed since
    # this clone last saw it, and a session can write the clone's refs.
    default, heads = _on_github(clone, url, env, secrets)
    if not heads:
        raise Refused("this repository has no branch on GitHub yet, and the first one pushed would become "
                      "its default branch; make that one on GitHub first")
    if not default:
        raise Refused("GitHub names no default branch, so it can't be told apart; pushes are refused")
    if target == default:
        raise Refused(f"{target!r} is the remote's default branch; pushes to it are refused")
    before = heads.get(ref)
    if before and not deploy and _git(clone, "cat-file", "-e", f"{before}^{{commit}}")[0]:
        raise Refused(f"{target!r} is at {before[:12]} on GitHub, which this copy doesn't have yet; "
                      "run `fetch-origin` first")
    fast_forward = before is None or _git(clone, "merge-base", "--is-ancestor", before, head)[0] == 0
    # The concrete ref update, validated before anything is written.
    operation = ("create_new_ref" if before is None else
                 "fast_forward_existing_ref" if fast_forward else "force_update_existing_ref")
    refused = _intent_errors(policy, slug, ref, operation)
    if refused:
        raise Refused(*refused)
    if deploy and not fast_forward and not replace:
        # What machines build from is replaced only when the caller says so.
        if _git(clone, "cat-file", "-e", f"{before}^{{commit}}")[0]:
            raise Refused(f"{target} is at {before[:12]} on GitHub, which this copy does not have yet; "
                          "run fetch-origin first, then publish a commit that contains it")
        raise Refused(f"{target} has moved on to {before[:12]}, which {head[:12]} does not contain; "
                      f"rebase onto it, or have a reviewer publish with --replace")
    revisions = _outgoing_revisions(clone, head, heads.values())
    shas = _new_commits(clone, revisions)
    marks_read = {}
    if public_repo:
        from tools.disclosure.publish_marks import local_reader

        marks_read["publication_marks_read"] = _check_publish_marks(
            clone, head, shas, revisions, read_marks or local_reader, replace, replace_by,
        )
    _have_an_address(clone, shas, org)
    if public_repo and _disclosure_gate_on():
        from tools.disclosure import verdicts

        with git_safe.lent(clone) as place:
            unclear = verdicts.unclear(Path(place), repo, shas, DISCLOSURE_ORG, session)
        if unclear:
            raise Refused(*unclear)
    verified = []
    if _requires_gpg(policy["signature_requirement"]):
        verified = _verify(clone, shas, org)
    if not fast_forward and not deploy and policy["ref_update_permissions"] == "fast_forward_only":
        raise Refused(f"non-fast-forward: the remote branch is at {before}, which {head[:12]} does not "
                      f"contain; the workspace's commit policy ({profile}) allows fast-forward "
                      f"updates only")
    # The one write: the push.
    args = ["push", "--porcelain"]
    if not fast_forward or deploy:
        args.append(f"--force-with-lease={ref}:{before or ''}")
    rc, out, err = _git(clone, *args, url, f"{head}:{ref}", env=env, timeout=None, secrets=secrets,
                        whole=True)
    if rc:
        raise PushError(f"git push failed: {err or out}")
    _git(clone, "update-ref", f"refs/remotes/origin/{target}", head)
    logger.info("push-signed: %s/%s %s %s -> %s (%d commit(s), %d verified, org %s)",
                session, repo, target, (before or "new")[:12], head[:12], len(shas),
                len(verified), org)
    return {"pushed": True, "branch": target, "remote_sha_before": before,
            "remote_sha_after": head, "commits": verified or [{"sha": s} for s in shas], **marks_read}


#: The branch a development build is published to: the channel the
#: operator's dev machines follow (graph://2018893a-478 §3.1-3.2), and the
#: one repository it is published to, the one they build from.
PUBLISH_BRANCH = "dev"
PUBLISH_REPO = "auto-network/autonomy"
#: The organization whose scans judge what goes to PUBLISH_REPO.
DISCLOSURE_ORG = "autonomy"
#: On: every commit a push makes public there needs a clear verdict of the
#: disclosure scan (tools/disclosure/verdicts.py). Off until the scan runs.
DISCLOSURE_GATE_FLAG = "disclosure.publish_gate"


def _disclosure_gate_on() -> bool:
    from tools.dashboard import feature_flags

    return feature_flags.is_enabled(DISCLOSURE_GATE_FLAG)
_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")


def publish_origin(session: str, repo: str, *, worktrees_dir: Path = wm.WORKTREES_DIR,
                   clone: Path | None = None) -> str:
    """The GitHub slug *session*'s *repo* would publish to; Refused unless it
    is :data:`PUBLISH_REPO` (security review, auto-fz19l)."""
    if clone is None:
        clone = _managed_clone(session, repo, worktrees_dir)
    slug = _github_origin(clone)
    if slug.casefold() != PUBLISH_REPO:
        raise Refused(f"development builds are published to {PUBLISH_REPO} only, not {slug}")
    return PUBLISH_REPO


def publish(session: str, repo: str, commit: str, *, clone: Path | None = None,
            head: str | None = None, replace: bool = False, **kw) -> dict:
    """``graph software publish`` (auto-fz19l): push *commit*, a full id on
    the session's own branch, to dev on :data:`PUBLISH_REPO`, through
    push_signed's one push transaction; the commit policy permits it by
    listing that ref in ``deploy_refs`` (R15). A commit that does not contain
    dev's tip is refused unless *replace*. Raises Refused or PushError."""
    worktrees_dir = kw.get("worktrees_dir", wm.WORKTREES_DIR)
    if clone is None:
        clone = _managed_clone(session, repo, worktrees_dir)
    publish_origin(session, repo, clone=clone)
    return push_signed(session, repo, f"session/{session}", clone=clone, head=head,
                       target=PUBLISH_BRANCH, commit=commit, _publishing=True, replace=replace, **kw)
