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
import logging
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)

#: How long one host may take to list its clones before the sweep goes on
#: without them.
LIST_TIMEOUT_S = 20.0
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
        is_dirty=bool(item.get("dirty")), ff_eligible=git_ff_eligible and pending > 0,
        clone_stale=stale, rebase_required=rebase_required, session_live=True,
        target_branch=target_branch, net_empty=net_empty)


def _hosts(session_filter=None) -> dict[tuple, list[str]]:
    """{(host, org): [session]}: this dashboard's live microVM sessions on
    other machines, by the host and organization a call reaches them in."""
    from tools.dashboard import session_presence, tmux_route
    from tools.dashboard.dao import dashboard_db

    out: dict[tuple, list[str]] = {}
    for host in dashboard_db.live_microvm_hosts():
        for name in dashboard_db.live_microvm_sessions(host):
            if session_filter is not None and not session_filter(name):
                continue
            if tmux_route.runtime_host(name) is None:
                continue                   # run by this machine itself
            org = session_presence.session_org(dashboard_db.get_session(name) or {})
            out.setdefault((host, org), []).append(name)
    return out


async def rows(session_filter=None) -> list:
    """One WorktreeState per writable clone of this dashboard's live microVM
    sessions (those *session_filter* accepts), one host call per host and
    organization. A host that does not answer contributes none, logged."""
    from tools.dashboard import fleet_machines, remote_api

    groups = await asyncio.to_thread(_hosts, session_filter)

    async def one(host: str, org, names: list[str]) -> list:
        target = await asyncio.to_thread(fleet_machines.host_target, org, host)
        try:
            status, data, record = await remote_api.call_json(
                target, "GET", "/api/worktrees", timeout=LIST_TIMEOUT_S)
        except Exception:  # noqa: BLE001 - one host's failure leaves the others
            logger.warning("microvm worktrees: %s did not list", host[:12], exc_info=True)
            return []
        if status != 200 or not isinstance(data, list):
            logger.warning("microvm worktrees: %s answered %s %s", host[:12], status,
                           record.get("refusal") if status is None else data)
            return []
        wanted = set(names)
        items = [i for i in data if isinstance(i, dict) and i.get("session") in wanted
                 and isinstance(i.get("repo"), str) and not i.get("error")]
        return await asyncio.to_thread(lambda: [_row(i) for i in items])

    found = await asyncio.gather(*(one(host, org, names)
                                   for (host, org), names in groups.items()))
    return [row for group in found for row in group]


async def _host_call(session: str, host: str, method: str, path: str, *, body=None,
                     headers=None):
    """``(status, bytes)`` of *path* on the session's host."""
    from tools.dashboard import remote_api

    target = await remote_api.host_target(host, session)
    record, pieces = await remote_api.call(target, method, path, body=body, headers=headers)
    if not record.get("ok") or pieces is None:
        if pieces is not None:
            await pieces.cancel()
        raise VmWorktreeError(f"{session}'s host did not answer: "
                              f"{record.get('refusal') or 'no reply'}", 502)
    data = bytearray()
    async for piece, _end in pieces:
        data += piece
    return int((record.get("result") or {}).get("status") or 502), bytes(data)


def _git(cwd: Path, *args: str, timeout: int = 120) -> str:
    result = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                            timeout=timeout)
    if result.returncode != 0:
        raise VmWorktreeError((result.stderr or result.stdout).strip() or f"git {args[0]} failed")
    return result.stdout.strip()


def _base_bundle(clone: Path, branch: str, have: str | None) -> bytes | None:
    """The clone's ``refs/heads/<branch>`` commits after *have* (the guest's
    base) as a git bundle; None when the guest already has them all."""
    ref = f"refs/heads/{branch}"
    tip = _git(clone, "rev-parse", "--verify", f"{ref}^{{commit}}")
    if tip == have:
        return None
    known = bool(have) and subprocess.run(
        ["git", "-C", str(clone), "cat-file", "-e", f"{have}^{{commit}}"],
        capture_output=True).returncode == 0
    result = subprocess.run(["git", "-C", str(clone), "bundle", "create", "-", ref]
                            + ([f"^{have}"] if known else []),
                            capture_output=True, timeout=600)
    if result.returncode != 0:
        raise VmWorktreeError(result.stderr.decode(errors="replace").strip() or "bundle failed")
    return result.stdout


async def sync_base(session: str, repo: str, host: str) -> None:
    """Refresh the managed clone as for a container session, then send the
    guest's clone the base commits it lacks through the host's sync-base."""
    import json
    from urllib.parse import quote

    from agents.workspace_manager import WorkspaceError, sync_managed_clone_base

    clone = await asyncio.to_thread(_clone_for, session, repo)
    try:
        branch = await asyncio.to_thread(sync_managed_clone_base, clone, repo)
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


async def import_session_branch(session: str, repo: str, host: str) -> tuple[Path, str] | None:
    """Import the guest's commits (the host's bundle of base..its session
    branch) into the managed clone as ``session/<name>``: ``(clone, the
    imported head)``, or None when nothing is ahead of the base. What merge
    and push-signed act on for a VM session (E2.3, E2.4)."""
    from urllib.parse import quote

    clone = await asyncio.to_thread(_clone_for, session, repo)
    status, raw = await _host_call(
        session, host, "GET", f"/api/worktrees/{quote(session, safe='')}/{quote(repo, safe='')}/bundle")
    if status == 409:
        return None
    if status != 200:
        raise VmWorktreeError(f"{session}'s commits could not be read: {raw[:300]!r}", status)

    def run() -> str:
        with tempfile.NamedTemporaryFile(suffix=".bundle") as f:
            f.write(raw)
            f.flush()
            # The bundle names the guest's session branch, its one head.
            heads = [line.split(" ", 1) for line in
                     _git(clone, "bundle", "list-heads", f.name).splitlines() if " " in line]
            if len(heads) != 1:
                raise VmWorktreeError(f"{session}'s bundle names {len(heads)} heads, not one")
            sha, ref = heads[0]
            _git(clone, "fetch", "-q", f.name, f"+{ref}:refs/heads/session/{session}")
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
        try:
            origin = _git(wm.managed_clone_path(spec.url), "config", "--get", "remote.origin.url")
            gh_host, slug = wm.parse_repo_url(origin)
        except (VmWorktreeError, wm.WorkspaceError, OSError):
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
        if status == 200:
            repos[repo]["branch"] = (json.loads(raw) or {}).get("branch")
    return repos
