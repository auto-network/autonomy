"""A microVM session's worktrees, served through its host (E2.3,
graph://aaecb7c9-ab2 task 3; the host's routes are E2.2's).

A VM session's clone lives in its guest, not under ``data/worktrees``, so the
dashboard reads it through the host the session runs on:

* the Worktrees list asks each host once (``GET /api/worktrees`` on the host:
  the status of every clone of this dashboard's sessions there) and shows a
  row per clone, as for a container session's worktree;
* ``sync-base`` refreshes the managed clone as it does for a container
  session, then sends the guest the base commits it lacks through the
  host's ``sync-base`` (a git bundle the guest fetches into its base,
  ``refs/remotes/origin/<branch>``);
* ``merge`` takes the guest's commits (the host's ``bundle``), imports them
  into the managed clone as ``session/<name>``, and runs the existing merge.
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

#: The bound on a guest's bytes read here (a bundle, a diff): the host's own
#: (runtime_api.OUTPUT_MAX_BYTES), as commit_sign_central._vm_tree_bundle
#: reads one; and the time a bundle may take.
TRANSFER_TIMEOUT_S = 30.0
BASE_PREFIX = "refs/remotes/origin/"


class VmWorktreeError(RuntimeError):
    """A VM session's worktree operation could not be done; ``status`` is the
    HTTP status the route answers."""

    def __init__(self, message: str, status: int = 409):
        super().__init__(message)
        self.status = status


def _clone_for(session: str, repo: str) -> Path:
    """The managed clone the session's repository *repo* was bundled from at
    launch (microvm_launch_repo.add_base_bundle): its workspace's repository
    whose basename is *repo*, at its managed clone path."""
    from agents.workspace_manager import _worktree_basename, managed_clone_path
    from agents.workspace_settings import get_workspace
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db

    row = dashboard_db.get_session(session) or {}
    try:
        workspace = get_workspace(row.get("project") or "", org=session_presence.session_org(row))
    except KeyError:
        raise VmWorktreeError(f"{session}'s workspace is unknown", 404) from None
    for spec in workspace.repos:
        if _worktree_basename(spec.url) == repo:
            if not spec.writable:
                # A read-only repository has no worktree in a container: no
                # merge, sync, push or gh write acts on it (security review).
                raise VmWorktreeError(f"{repo} is read-only in {session}'s workspace", 404)
            return managed_clone_path(spec.url)
    raise VmWorktreeError(f"{session} has no repository {repo!r}", 404)


def _target(clone: Path) -> tuple[str | None, str | None]:
    """(branch, head) of the clone's merge target, as a container row's."""
    from agents.workspace_manager import _target_repo_branch_and_head, _worktree_target_repo

    target = _worktree_target_repo(clone)
    return _target_repo_branch_and_head(target) if target is not None else (None, None)


def _row(item: dict):
    """A WorktreeState for one entry of a host's list."""
    from agents.workspace_manager import WorktreeState

    session, repo = item["session"], item["repo"]
    base = str(item.get("base") or "")
    target_branch = base.removeprefix(BASE_PREFIX) or None
    try:
        clone = _clone_for(session, repo)
        _branch, target_head = _target(clone)
    except VmWorktreeError:
        clone, target_head = None, None
    behind = int(item.get("behind") or 0)
    # The container scan's rules (scan_all_worktrees), on what the guest
    # measured with the same git commands (worktree.status): the guest's base
    # is what a container's managed clone is, stale when the merge target
    # has moved past it; pending commits are those whose patches are not on
    # the base, none when they cancel out; a rebase is required only when not
    # stale and the target has a local head; fast-forward needs a named branch, pending commits, no staleness
    # or rebase, and the base an ancestor of the branch (nothing behind).
    stale = bool(target_head) and item.get("base_head") != target_head
    # A clone whose status failed says nothing about its commits.
    unread = str(item.get("error") or "")[:200]
    raw_pending = int(item.get("pending") or 0)
    net_empty = raw_pending > 0 and bool(item.get("net_empty"))
    pending = 0 if net_empty else raw_pending
    # As _worktree_rebase_required: no local target head, no rebase.
    rebase_required = pending > 0 and not stale and bool(target_head) and behind > 0
    git_ff_eligible = (item.get("branch") is not None and raw_pending > 0 and not stale
                       and not rebase_required and behind == 0)
    return WorktreeState(
        session_name=session, repo_name=repo, worktree_path=Path(str(item.get("mount") or "/")),
        managed_clone=clone, branch=item.get("branch"), commits_ahead=pending,
        is_dirty=bool(item.get("dirty")) or bool(unread), unread=unread, ff_eligible=not unread and git_ff_eligible and pending > 0,
        clone_stale=stale, rebase_required=rebase_required, session_live=True,
        target_branch=target_branch, net_empty=net_empty)


def _hosts(session_filter=None) -> dict[tuple, list[str]]:
    """{(host, org): [session]}: this dashboard's live microVM sessions, by
    the host and organization a call reaches them in."""
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db

    out: dict[tuple, list[str]] = {}
    for host in dashboard_db.live_microvm_hosts():
        for name in dashboard_db.live_microvm_sessions(host):
            if session_filter is not None and not session_filter(name):
                continue
            org = session_presence.session_org(dashboard_db.get_session(name) or {})
            out.setdefault((host, org), []).append(name)
    return out


async def host_rows(session_filter=None) -> list[tuple[str, object, list | Exception]]:
    """``[(host, org, rows or the exception it raised)]``: one WorktreeState
    per writable clone of this dashboard's live microVM sessions (those
    *session_filter* accepts), one host call per host and organization: the
    host's GET /api/worktrees answers only for the calling organization's
    sessions, so a call per (host, organization) is the least that covers
    every session. Each answer is bounded as :func:`_read` bounds one."""
    from tools.dashboard import fleet_machines

    groups = await asyncio.to_thread(_hosts, session_filter)

    async def one(host: str, org, names: list[str]) -> list:
        target = await asyncio.to_thread(fleet_machines.host_target, org, host)
        status, raw = await _read(target, "GET", "/api/worktrees", what=host[:12])
        try:
            data = json.loads(raw) if status == 200 else None
        except ValueError:
            data = None
        if not isinstance(data, list):
            raise VmWorktreeError(f"{host[:12]} did not list its clones: {status}", 502)
        wanted = set(names)
        items = [i for i in data if isinstance(i, dict) and i.get("session") in wanted
                 and isinstance(i.get("repo"), str)]
        return await asyncio.to_thread(lambda: [_row(i) for i in items])

    keys = list(groups)
    found = await asyncio.gather(*(one(host, org, groups[(host, org)]) for host, org in keys),
                                 return_exceptions=True)
    for key, result in zip(keys, found):
        if isinstance(result, Exception):
            result.sessions = groups[key]       # whose rows are unknown now
    return [(host, org, result) for (host, org), result in zip(keys, found)]


async def _read(target, method: str, path: str, *, what: str, body=None, headers=None):
    """``(status, bytes)`` of *path* at *target*: at most the host's
    OUTPUT_MAX_BYTES, the call and every piece of its answer within one
    TRANSFER_TIMEOUT_S deadline (security review: as
    commit_sign_central._vm_tree_bundle reads one; the call's own timeout
    bounds only its first record)."""
    from tools.dashboard import remote_api
    from tools.fleet.hostsvc.runtime_api import OUTPUT_MAX_BYTES

    held = {}

    async def whole():
        record, pieces = await remote_api.call(target, method, path, body=body,
                                               headers=headers, timeout=TRANSFER_TIMEOUT_S)
        if not record.get("ok") or pieces is None:
            if pieces is not None:
                await pieces.cancel()
            raise VmWorktreeError(f"{what}'s host did not answer: "
                                  f"{record.get('refusal') or 'no reply'}", 502)
        held["pieces"] = pieces
        data = bytearray()
        async for piece, _end in pieces:
            data += piece
            if len(data) > OUTPUT_MAX_BYTES:
                await pieces.cancel()
                raise VmWorktreeError(f"{what}'s host answered more than {OUTPUT_MAX_BYTES} "
                                      "bytes", 502)
        held.pop("pieces")
        return int((record.get("result") or {}).get("status") or 502), bytes(data)

    try:
        return await asyncio.wait_for(whole(), TRANSFER_TIMEOUT_S)
    except asyncio.TimeoutError:
        if "pieces" in held:
            await held["pieces"].cancel()
        raise VmWorktreeError(f"{what}'s host did not finish answering within "
                              f"{TRANSFER_TIMEOUT_S:g}s", 504) from None


async def _host_call(session: str, host: str, method: str, path: str, *, body=None,
                     headers=None):
    """``(status, bytes)`` of *path* on the session's host, bounded
    (:func:`_read`)."""
    from tools.dashboard import remote_api

    return await _read(await remote_api.host_target(host, session), method, path,
                       what=session, body=body, headers=headers)


def _run(args: list[str], cwd: Path, **more) -> subprocess.CompletedProcess:
    from agents import git_safe, workspace_manager as wm

    try:
        return wm.git_at(args, cwd, **more)
    except git_safe.RefusedCopy as exc:
        raise VmWorktreeError(str(exc)) from exc


def _scratch(tmp: str, clone: Path) -> Path:
    """An empty repository of our own in *tmp* that borrows *clone*'s objects."""
    from agents import git_safe

    try:
        common = git_safe.check(clone, every_object=True)
    except (git_safe.RefusedCopy, OSError) as exc:
        raise VmWorktreeError(str(exc)) from exc
    scratch = Path(tmp) / "scratch.git"
    _own(Path(tmp), "init", "-q", "--bare", str(scratch))
    (scratch / "objects" / "info" / "alternates").write_text(f"{common}/objects\n")
    return scratch


def _own(cwd: Path, *args: str, timeout: int = 120) -> str:
    """Git in a repository this module has made itself."""
    result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise VmWorktreeError((result.stderr or result.stdout).strip() or f"git {args[0]} failed")
    return result.stdout.strip()


def _git(cwd: Path, *args: str, timeout: int = 120) -> str:
    result = _run(list(args), cwd, timeout=timeout)
    if result.returncode != 0:
        raise VmWorktreeError((result.stderr or result.stdout).strip() or f"git {args[0]} failed")
    return result.stdout.strip()


def _base_bundle(clone: Path, branch: str, have: str | None) -> bytes | None:
    """The clone's ``refs/heads/<branch>`` commits after *have* (the guest's
    base) as a git bundle; None when the guest already has them all. The
    guest's account of its base is checked here: it must be an ancestor of
    the target in the managed clone (security review), else refused."""
    ref = f"refs/heads/{branch}"
    tip = _git(clone, "rev-parse", "--verify", f"{ref}^{{commit}}")
    if tip == have:
        return None
    if not have or _run(["merge-base", "--is-ancestor", have, tip], clone).returncode != 0:
        raise VmWorktreeError(f"the VM's base {str(have)[:12]!r} is not an ancestor of {ref}")
    result = _run(["bundle", "create", "-", ref, f"^{have}"], clone, text=False, timeout=600)
    if result.returncode != 0:
        raise VmWorktreeError(result.stderr.decode(errors="replace").strip() or "bundle failed")
    return result.stdout


#: The ref a fetch-origin bundle names its refs map by (the guest agent's
#: git.apply_bundle ORIGIN_REFS, auto-8yrrt).
ORIGIN_REFS = "refs/autonomy/origin-refs"


def _origin_bundle(clone: Path, have: str | None) -> tuple[bytes, int]:
    """The managed clone's refs/remotes/origin/* for the guest's clone:
    ``(bundle, how many refs)``. Built in a scratch repository whose
    alternate is the clone (nothing is written into it): the refs, the
    commits the guest's base *have* lacks, and ORIGIN_REFS naming a JSON
    blob ``{"refs": {ref: sha}}``, which says every ref that exists (a
    bundle omits a ref whose commits the guest already holds, so its heads
    cannot). The blob carries a nonce, so the bundle is never empty."""
    import json
    import secrets

    refs = {}
    for line in _git(clone, "for-each-ref", "--format=%(objectname) %(refname)",
                     "refs/remotes/origin/").splitlines():
        sha, _sp, ref = line.partition(" ")
        if ref != "refs/remotes/origin/HEAD":
            refs[ref] = sha
    with tempfile.TemporaryDirectory(prefix="vm-origin-") as tmp:
        scratch = _scratch(tmp, clone)
        for ref, sha in refs.items():
            _own(scratch, "update-ref", ref, sha)
        blob = subprocess.run(
            ["git", "-C", str(scratch), "hash-object", "-w", "--stdin"], capture_output=True,
            check=True, input=json.dumps({"refs": refs, "nonce": secrets.token_hex(8)}).encode()
        ).stdout.decode().strip()
        _own(scratch, "update-ref", ORIGIN_REFS, blob)
        result = subprocess.run(["git", "-C", str(scratch), "bundle", "create", "-", "--all",
                                 *([f"^{have}"] if have else [])],
                                capture_output=True, timeout=600)
    if result.returncode != 0:
        raise VmWorktreeError(result.stderr.decode(errors="replace").strip() or "bundle failed")
    return result.stdout, len(refs)


async def fetch_origin(session: str, repo: str, host: str) -> dict:
    """fetch-origin for a VM session (auto-8yrrt): the managed clone is
    refreshed from GitHub as for a container (sync_managed_clone_base's
    GitHub branch), then the guest's clone is sent every refreshed
    refs/remotes/origin/* through its host's sync-base, the guest setting
    and pruning its own (git.apply_bundle). ``{branches, pruned}``."""
    import json
    from urllib.parse import quote

    from agents.workspace_manager import WorkspaceError, sync_managed_clone_base
    from tools.dashboard.worktree_monitor import org_for_session

    clone = await asyncio.to_thread(_clone_for, session, repo)
    try:
        await asyncio.to_thread(sync_managed_clone_base, clone, repo,
                                org=org_for_session(session))
    except WorkspaceError as exc:
        raise VmWorktreeError(str(exc)) from None
    path = f"/api/worktrees/{quote(session, safe='')}/{quote(repo, safe='')}"
    status, raw = await _host_call(session, host, "GET", f"{path}/status")
    if status != 200:
        raise VmWorktreeError(f"{session}'s clone status: {raw[:300]!r}", status)
    have = (json.loads(raw) or {}).get("base_head")
    bundle, _count = await asyncio.to_thread(_origin_bundle, clone, have)
    status, raw = await _host_call(session, host, "POST", f"{path}/sync-base", body=bundle,
                                   headers={"content-type": "application/octet-stream"})
    if status != 200:
        raise VmWorktreeError(f"{session}'s clone did not take the refs: {raw[:300]!r}", status)
    answer = json.loads(raw)
    return {"branches": answer["branches"], "pruned": answer["pruned"]}


async def sync_base(session: str, repo: str, host: str) -> None:
    """Refresh the managed clone as for a container session, then send the
    guest's clone the base commits it lacks through the host's sync-base."""
    import json
    from urllib.parse import quote

    from agents.workspace_manager import WorkspaceError, sync_managed_clone_base

    clone = await asyncio.to_thread(_clone_for, session, repo)
    try:
        from tools.dashboard.worktree_monitor import org_for_session

        branch = await asyncio.to_thread(sync_managed_clone_base, clone, repo,
                                         org=org_for_session(session))
    except WorkspaceError as exc:
        raise VmWorktreeError(str(exc)) from None
    path = f"/api/worktrees/{quote(session, safe='')}/{quote(repo, safe='')}"
    status, raw = await _host_call(session, host, "GET", f"{path}/status")
    if status != 200:
        raise VmWorktreeError(f"{session}'s clone status: {raw[:300]!r}", status)
    have = (json.loads(raw) or {}).get("base_head")
    bundle = await asyncio.to_thread(_base_bundle, clone, branch, have)
    if bundle is None:
        return
    status, raw = await _host_call(session, host, "POST", f"{path}/sync-base", body=bundle,
                                   headers={"content-type": "application/octet-stream"})
    if status != 200:
        raise VmWorktreeError(f"{session}'s clone did not take the base: {raw[:300]!r}", status)


def _refusal(raw: bytes) -> str | None:
    try:
        body = json.loads(raw)
    except ValueError:
        return None
    return body.get("refusal") if isinstance(body, dict) else None


async def import_session_branch(session: str, repo: str, host: str) -> tuple[Path, str] | None:
    """Import the guest's commits (the host's bundle of base..its session
    branch) into the managed clone as ``session/<name>``: ``(clone, the
    imported head)``, or None when nothing is ahead of the base. What merge
    and push-signed act on for a VM session (E2.3, E2.4)."""
    from urllib.parse import quote

    clone = await asyncio.to_thread(_clone_for, session, repo)
    status, raw = await _host_call(
        session, host, "GET", f"/api/worktrees/{quote(session, safe='')}/{quote(repo, safe='')}/bundle")
    if status == 409 and _refusal(raw) == "nothing-ahead":
        return None
    if status != 200:
        # Only the guest's own "nothing ahead" means no commits: any other
        # answer is a failed export (a reclaim must keep the disk on it).
        raise VmWorktreeError(f"{session}'s commits could not be read: {raw[:300]!r}", status)

    branch = f"refs/heads/session/{session}"

    def run() -> str:
        # Through a scratch repository whose alternate is the managed clone
        # (as workspace_manager.bundled_tree_diff fetches a guest's bundle):
        # only the session branch, verified a commit there, then reaches the
        # clone (security review).
        with tempfile.TemporaryDirectory(prefix="vm-import-") as tmp:
            scratch = _scratch(tmp, clone)
            bundle = Path(tmp) / "session.bundle"
            bundle.write_bytes(raw)
            _own(scratch, "fetch", "-q", "--no-tags", str(bundle), f"+{branch}:refs/fetched/session")
            sha = _own(scratch, "rev-parse", "--verify", "refs/fetched/session^{commit}")
            _git(clone, "fetch", "-q", "--no-tags", str(scratch), f"+{sha}:{branch}")
            return sha

    return clone, await asyncio.to_thread(run)


async def merge(session: str, repo: str, host: str) -> dict | None:
    """Import the guest's commits into the managed clone as
    ``session/<name>`` (:func:`import_session_branch`), then run the existing
    merge: its result, or None when nothing is ahead."""
    from agents.workspace_manager import WorkspaceError, merge_branch_from_clone

    imported = await import_session_branch(session, repo, host)
    if imported is None:
        return None
    clone, _head = imported
    try:
        return await asyncio.to_thread(merge_branch_from_clone, clone, repo, f"session/{session}")
    except WorkspaceError as exc:
        raise VmWorktreeError(str(exc)) from None


def _gh_repo_slugs(session: str) -> dict[str, dict]:
    """``{repo name: {slug, worktree: None, branch: None}}``: the session's
    workspace repositories whose managed clone's origin is on GitHub."""
    from agents import workspace_manager as wm
    from agents.workspace_settings import get_workspace
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db

    row = dashboard_db.get_session(session) or {}
    try:
        workspace = get_workspace(row.get("project") or "", org=session_presence.session_org(row))
    except KeyError:
        return {}
    out = {}
    for spec in workspace.repos:
        if not spec.writable:
            continue                  # as a container: no worktree, no gh on it
        try:
            gh_host, slug = wm.parse_repo_url(spec.url)
        except wm.WorkspaceError:
            continue
        if wm.github_host(gh_host):
            out[wm._worktree_basename(spec.url)] = {"slug": slug, "worktree": None, "branch": None}
    return out


async def gh_repos(session: str, repo: str, host: str) -> dict[str, dict]:
    """gh_broker's ``{repo name: {slug, worktree, branch}}`` for a VM session
    (E2.4): its workspace's GitHub repositories (:func:`_gh_repo_slugs`), with
    no worktree here (its clone is in its guest); *repo*'s branch is the one
    checked out in the guest, from its host's status."""
    import json
    from urllib.parse import quote

    repos = await asyncio.to_thread(_gh_repo_slugs, session)
    if repo in repos:
        status, raw = await _host_call(
            session, host, "GET", f"/api/worktrees/{quote(session, safe='')}/{quote(repo, safe='')}/status")
        if status != 200:
            raise VmWorktreeError(f"{session}'s branch could not be read: {raw[:300]!r}", status)
        branch = (json.loads(raw) or {}).get("branch")
        if branch is not None and not _branch_name(branch):
            # The guest's word, appended to a gh command line: a branch
            # name or nothing (security review: no option injection).
            raise VmWorktreeError(f"{session}'s branch {branch!r} is not a branch name", 502)
        repos[repo]["branch"] = branch
    return repos


def _branch_name(name) -> bool:
    """Whether *name* is a branch name (git check-ref-format --branch), never
    an option."""
    return (isinstance(name, str) and bool(name) and not name.startswith("-")
            and subprocess.run(["git", "check-ref-format", "--branch", name],
                               capture_output=True).returncode == 0)


async def changes(session: str, repo: str, host: str) -> tuple[int, dict]:
    """The changes route's answer for a VM session (auto-9s1jd): the guest's
    uncommitted changes as E2.2's host diff route gives them (the guest's
    git.diff runs the commands the container's dirty detail runs, in its
    shape, ``{files, patch}``): ``(status, data)``."""
    from urllib.parse import quote

    status, raw = await _host_call(
        session, host, "GET", f"/api/worktrees/{quote(session, safe='')}/{quote(repo, safe='')}/diff")
    data = json.loads(raw)
    if status == 200:
        # As the container's dirty detail gives them: the patch stripped
        # (_worktree_dirty_patch), and every file, an untracked directory
        # included, with is_dir false (get_session_worktree_dirty_detail
        # builds each GitFileChange without it).
        data["patch"] = data["patch"].strip()
        for f in data["files"]:
            f["is_dir"] = False
    return status, data


async def integrated_diff(session: str, repo: str, host: str, *,
                          base_sha: str | None = None, head_sha: str | None = None):
    """The pr-diff route's WorktreeDirtyDetail for a VM session
    (auto-9s1jd): the guest's commits imported into the managed clone as
    session/<name> (:func:`import_session_branch`), then the container's own
    get_session_worktree_integrated_diff run on a temporary linked worktree
    of the clone at that branch, so the base, the range and the git commands
    are the container's. Nothing ahead of the base is an empty diff."""
    from agents import workspace_manager as wm
    from agents.workspace_manager import (
        WorkspaceError, WorktreeDirtyDetail, get_session_worktree_integrated_diff,
    )

    imported = await import_session_branch(session, repo, host)
    if imported is None:
        return WorktreeDirtyDetail(files=[], patch="")
    clone, head = imported

    def run():
        with tempfile.TemporaryDirectory(prefix="vm-pr-diff-") as tmp:
            worktree = Path(tmp) / session / f"{repo}-{session}"
            worktree.parent.mkdir(parents=True)
            wm._add_worktree(clone, worktree, head, detach=True, timeout=120)
            try:
                return get_session_worktree_integrated_diff(
                    session, repo, base_sha=base_sha, head_sha=head_sha,
                    worktrees_dir=Path(tmp))
            finally:
                wm._git_output(["worktree", "remove", "--force", str(worktree)], clone, timeout=120)
                wm._git_output(["worktree", "prune"], clone)

    try:
        return await asyncio.to_thread(run)
    except WorkspaceError as exc:
        raise VmWorktreeError(str(exc), 404) from None
