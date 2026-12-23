"""Session worktree status, synchronization, merge, and host maintenance.

``host-prune`` is a manual host escape hatch. Dashboard lifecycle cleanup calls
the workspace-manager functions directly; no session or daemon shells out to
this CLI verb.
"""

from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from agents.workspace_manager import (
    WORKTREES_DIR,
    CleanupResult,
    cleanup_session_worktrees,
    prune_orphan_worktrees,
)


class WorktreeCommandError(RuntimeError):
    """A user-facing worktree command failure."""


@dataclass(frozen=True)
class WorktreeTarget:
    root: Path
    session_name: str
    repo_name: str
    row: dict


def _api_request(method: str, path: str) -> object:
    """Call the authenticated dashboard API from a session container."""
    base = os.environ.get("GRAPH_API", "https://localhost:8080").rstrip("/")
    from tools.graph.cli import _bearer, _in_vm_session

    # A microVM session holds no token: its calls go through the guest's
    # relay, where the channel is the identity (as _resolve_crosstalk_token;
    # _bearer then sends no header).
    token = os.environ.get("CROSSTALK_TOKEN", "").strip()
    if not token and not _in_vm_session():
        raise WorktreeCommandError(
            "worktree status/sync/merge require this session's CROSSTALK_TOKEN"
        )
    request = urllib.request.Request(
        f"{base}{path}",
        data=b"{}" if method != "GET" else None,
        headers={
            **_bearer(token),
            "Content-Type": "application/json",
        },
        method=method,
    )
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(request, timeout=600, context=context) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        try:
            body = json.loads(exc.read())
        except Exception:
            body = {}
        message = body.get("message") or body.get("error") or str(exc)
        raise WorktreeCommandError(message) from None
    except urllib.error.URLError as exc:
        raise WorktreeCommandError(f"cannot reach dashboard: {exc.reason}") from None
    return json.loads(raw) if raw else None


def _git(path: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), *args],
            check=True,
            text=True,
            capture_output=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "git command failed").strip()
        raise WorktreeCommandError(detail) from None
    return result.stdout.strip()


def _resolve_target(path_value: str | None) -> WorktreeTarget:
    """Resolve a dashboard row from a local path's Git worktree identity."""
    requested = Path(path_value or ".").expanduser().resolve()
    root = Path(_git(requested, "rev-parse", "--show-toplevel")).resolve()
    branch = _git(root, "branch", "--show-current")
    common_raw = Path(_git(root, "rev-parse", "--git-common-dir"))
    common = (root / common_raw).resolve() if not common_raw.is_absolute() else common_raw.resolve()

    session_name = os.environ.get("AUTONOMY_SESSION", "").strip()
    if not session_name and branch.startswith("session/"):
        session_name = branch.removeprefix("session/")
    if not session_name:
        raise WorktreeCommandError(
            "cannot determine the session for this worktree; AUTONOMY_SESSION is unset"
        )

    rows = _api_request("GET", "/api/worktrees")
    if not isinstance(rows, list):
        raise WorktreeCommandError("dashboard returned an invalid worktree list")
    candidates = [row for row in rows if row.get("session_name") == session_name]
    if not candidates:
        raise WorktreeCommandError(f"dashboard has no worktree for session {session_name}")

    matching: list[dict] = []
    for row in candidates:
        clone_value = row.get("managed_clone")
        if not clone_value:
            continue
        clone = Path(str(clone_value)).resolve()
        if common in (clone, clone / ".git"):
            matching.append(row)
    if not matching:
        matching = [row for row in candidates if row.get("branch") == branch]
    if len(matching) != 1:
        repos = ", ".join(sorted(str(row.get("repo_name")) for row in candidates))
        raise WorktreeCommandError(
            f"{requested} does not identify exactly one session worktree; candidates: {repos}"
        )
    row = matching[0]
    return WorktreeTarget(root, session_name, str(row["repo_name"]), row)


def _target_path(target: WorktreeTarget, suffix: str) -> str:
    session = urllib.parse.quote(target.session_name, safe="")
    repo = urllib.parse.quote(target.repo_name, safe="")
    return f"/api/worktrees/{session}/{repo}/{suffix}"


def _refresh(target: WorktreeTarget) -> dict:
    row = _api_request("POST", _target_path(target, "refresh"))
    if not isinstance(row, dict):
        raise WorktreeCommandError("dashboard returned an invalid worktree state")
    return row


def _readiness(row: dict) -> str:
    if row.get("clone_stale"):
        return "needs base sync"
    if "commits_behind" in row:
        if row["commits_behind"]:
            return "needs rebase" if row.get("commits_ahead") else "needs fast-forward (no rebase needed)"
        if row.get("is_dirty"):
            return "uncommitted changes; commit or stash before merging"
        return "ready" if row.get("commits_ahead") else "nothing to merge"
    if row.get("rebase_required"):
        return "needs rebase"
    if row.get("ff_eligible"):
        return "ready"
    if not row.get("commits_ahead") and not row.get("is_dirty"):
        return "nothing to merge"
    if row.get("is_dirty") and not row.get("commits_ahead"):
        return "uncommitted changes only"
    return "not fast-forward eligible"


def _local_target(row: dict) -> str:
    """The ref this checkout compares and rebases against: the dashboard's
    target branch; in a microVM session origin's copy of it, the base the
    host's sync-base moves in the guest's clone (auto-zh47m, auto-smc8m)."""
    from tools.graph.cli import _in_vm_session

    branch = str(row.get("target_branch") or "").strip()
    if not branch:
        raise WorktreeCommandError("dashboard did not report a target branch")
    return f"refs/remotes/origin/{branch}" if _in_vm_session() else branch


def _checkout_state(target: WorktreeTarget, row: dict) -> dict:
    """Measure the files this CLI operates on, not a cached dashboard verdict."""
    branch = _local_target(row)
    head = _git(target.root, "rev-parse", "HEAD")
    base = _git(target.root, "rev-parse", branch)
    ahead, behind = map(int, _git(
        target.root, "rev-list", "--left-right", "--count", f"HEAD...{branch}",
    ).split())
    dirty = _git(target.root, "status", "--porcelain")
    return dict(row, checkout_commit=head, base_commit=base,
                commits_ahead=ahead, commits_behind=behind,
                is_dirty=bool(dirty),
                dirty_count=len(dirty.splitlines()))


def _print_status(target: WorktreeTarget, row: dict) -> None:
    dirty = f"dirty ({row.get('dirty_count', 0)} paths)" if row.get("is_dirty") else "clean"
    print(f"Worktree: {target.root}")
    print(f"Session:  {target.session_name}")
    print(f"Repo:     {target.repo_name}")
    print(f"Branch:   {row.get('branch') or '?'} -> {row.get('target_branch') or '?'}")
    print(f"Files:    {dirty}")
    print(f"Checkout: {row['checkout_commit']} (your checked-out code)")
    print(f"Target:   {row['base_commit']} (local {row['target_branch']})")
    print(f"Distance: {row['commits_ahead']} commit(s) ahead, {row['commits_behind']} behind local {row['target_branch']}")
    stale = row.get("clone_stale")
    if stale is True:
        print("Host base: STALE — local target does not match the host; latest host commits are not all available here.")
    elif stale is False:
        print("Host base: synchronized with the host at this check.")
    else:
        print("Host base: UNKNOWN — host freshness was not reported.")
    if row["commits_behind"]:
        print(f"Current:  NO — your checkout is missing {row['commits_behind']} local target commit(s).")
    elif stale is not False:
        print("Current:  NOT CONFIRMED against the host; checkout contains all commits from the local target.")
    else:
        print("Current:  YES — checkout contains all target commits reported by the host.")
    print(f"Merge:    {_readiness(row)}")


def _sync_and_rebase(target: WorktreeTarget) -> dict:
    before = _git(target.root, "rev-parse", "HEAD")
    response = _api_request("POST", _target_path(target, "sync-base"))
    if not isinstance(response, dict) or not isinstance(response.get("state"), dict):
        raise WorktreeCommandError("dashboard returned an invalid sync result")
    row = response["state"]
    rebased = False
    fast_forwarded = False
    target_branch = _local_target(row)

    # The dashboard's rebase_required flag correctly stays false when this
    # branch has no commits of its own and is merely behind the local target.
    # That is still actionable sync work: update the checkout with a true
    # fast-forward instead of reporting the distance and leaving it behind.
    ahead, behind = map(int, _git(
        target.root, "rev-list", "--left-right", "--count",
        f"HEAD...{target_branch}",
    ).split())
    if behind and not ahead:
        if _git(target.root, "status", "--porcelain"):
            raise WorktreeCommandError(
                "base advanced, but this worktree is dirty; commit or stash before fast-forwarding"
            )
        _git(target.root, "merge", "--ff-only", target_branch)
        fast_forwarded = True
        row = _refresh(target)
    elif row.get("rebase_required"):
        if _git(target.root, "status", "--porcelain"):
            raise WorktreeCommandError(
                "base advanced, but this worktree is dirty; commit or stash before rebasing"
            )
        _git(target.root, "rebase", target_branch)
        rebased = True
        row = _refresh(target)
    row["sync_before"] = before
    row["sync_rebased"] = rebased
    row["sync_fast_forwarded"] = fast_forwarded
    return row


def _run_session_command(args, action) -> None:
    try:
        action(_resolve_target(getattr(args, "path", None)))
    except WorktreeCommandError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1) from None


def cmd_worktree_status(args) -> None:
    def _action(target: WorktreeTarget) -> None:
        _print_status(target, _checkout_state(target, _refresh(target)))

    _run_session_command(args, _action)


def cmd_worktree_sync(args) -> None:
    def _action(target: WorktreeTarget) -> None:
        row = _checkout_state(target, _sync_and_rebase(target))
        if row["commits_behind"]:
            print("Local sync INCOMPLETE — checkout was not updated to the local target.")
        elif row["sync_before"] != row["checkout_commit"]:
            print("Sync COMPLETE — your checked-out code was updated.")
        else:
            print("Sync COMPLETE — your checkout was already current; no commit update was needed.")
        if row.get("clone_stale") is not False:
            print("Host confirmation INCOMPLETE — local target is not confirmed current with the host.")
        print(f"Fast-forward: {'performed' if row['sync_fast_forwarded'] else 'not needed'}")
        print(f"Rebase:   {'performed' if row['sync_rebased'] else 'not performed'}")
        _print_status(target, row)

    _run_session_command(args, _action)


def cmd_worktree_merge(args) -> None:
    def _action(target: WorktreeTarget) -> None:
        row = _sync_and_rebase(target)
        if row.get("is_dirty"):
            raise WorktreeCommandError(
                "worktree is dirty; commit or stash before merging the branch"
            )
        if not row.get("commits_ahead"):
            print("Nothing to merge; this branch is already on the target.")
            return
        if not row.get("ff_eligible"):
            raise WorktreeCommandError(f"worktree is {_readiness(row)}")
        result = _api_request("POST", _target_path(target, "merge"))
        if not isinstance(result, dict) or not result.get("ok"):
            raise WorktreeCommandError("dashboard returned an invalid merge result")
        commit = result.get("commit") or ""
        message = result.get("message") or "merged"
        print(f"Merged {target.session_name}/{target.repo_name} at {commit}: {message}")

    _run_session_command(args, _action)


def _get_live_session_names() -> list[str] | None:
    """Query dashboard.db for live tmux session names.

    Returns ``None`` if the DB is unavailable (missing file, import error).
    Cleanup callers must distinguish that from a known-empty live set.
    """
    try:
        from tools.dashboard.dao.dashboard_db import get_live_sessions
        return [r["tmux_name"] for r in get_live_sessions()]
    except Exception:  # pragma: no cover — DB not provisioned in most CLI runs
        return None


def _print_result(name: str, result: CleanupResult) -> None:
    if result.removed:
        print(f"  {name}: removed {len(result.removed)}")
        for path in result.removed:
            print(f"    - {path}")
    for path, reason in result.preserved:
        print(f"  {name}: PRESERVED  {path}  ({reason})")
    for path, err in result.errors:
        print(f"  {name}: ERROR      {path}  ({err})", file=sys.stderr)


def cmd_worktree_list(args) -> None:
    """List session worktrees under ``data/worktrees/``."""
    worktrees_dir = Path(args.worktrees_dir) if args.worktrees_dir else WORKTREES_DIR
    if not worktrees_dir.exists():
        print(f"No worktrees dir at {worktrees_dir}")
        return
    live_names = _get_live_session_names()
    live = set(live_names or [])
    entries = sorted(p for p in worktrees_dir.iterdir() if p.is_dir())
    if not entries:
        print(f"(empty) {worktrees_dir}")
        return
    print(f"Worktrees under {worktrees_dir}:")
    for entry in entries:
        if live_names is None:
            status = "unknown"
        else:
            status = "LIVE  " if entry.name in live else "orphan"
        repos = sorted(
            p.name for p in entry.iterdir() if p.is_dir()
        ) if entry.is_dir() else []
        print(f"  [{status}] {entry.name}  repos={len(repos)}  {repos}")


def _refuse_in_a_session(verb: str, why: str) -> None:
    session_env = next(
        (
            name
            for name in ("AUTONOMY_SESSION", "GRAPH_SESSION")
            if os.environ.get(name, "").strip()
        ),
        None,
    )
    bd_actor = os.environ.get("BD_ACTOR", "").strip()
    if not session_env and ":" in bd_actor:
        session_env = bd_actor.split(":", 1)[1]
    if session_env or os.environ.get("CROSSTALK_TOKEN", "").strip():
        print(f"ERROR: graph worktree {verb} cannot run inside a session; {why}.", file=sys.stderr)
        raise SystemExit(2)


def cmd_worktree_kept(args) -> None:
    """What cleanup kept of removed worktrees, and getting it back."""
    _refuse_in_a_session("kept", "it can hold secrets of other sessions, so only the operator reads it")
    from agents import kept_work

    if args.unpack:
        try:
            for line in kept_work.unpack(args.session or "", Path(args.unpack).absolute()):
                print(line)
        except (kept_work.CannotKeep, OSError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            raise SystemExit(1) from None
        return
    rows = kept_work.listing(args.session or "")
    for row in rows:
        what = f"files, {row['bytes']} bytes" if "archive" in row else f"commits, {row['ref'].rsplit('-', 1)[1]}"
        print(f"{row['stamp']}  {row['session']}  {row['repo']}  {what}")
    print(f"{len(rows)} kept, each for {kept_work.KEEP_DAYS} days. To get a session's back: "
          "graph worktree kept SESSION --unpack NEW-FOLDER" if rows else "Nothing is kept.")


def cmd_worktree_host_prune(args) -> None:
    """Prune worktrees that don't belong to any live session.

    With ``--session NAME``, only clean that session's worktrees.
    With ``--force``, also clean worktrees that have uncommitted changes
    or local commits (otherwise those are preserved with a warning).
    """
    _refuse_in_a_session("host-prune", "session worktree cleanup is owned by the host lifecycle")

    worktrees_dir = Path(args.worktrees_dir) if args.worktrees_dir else WORKTREES_DIR
    force = bool(args.force)

    if args.session:
        live_names = _get_live_session_names()
        if live_names is None:
            print(
                "ERROR: cannot verify that the target session has ended; "
                "dashboard.db is unavailable",
                file=sys.stderr,
            )
            raise SystemExit(2)
        live = set(live_names)
        if args.session in live:
            print(
                f"ERROR: refusing to prune live session {args.session}",
                file=sys.stderr,
            )
            raise SystemExit(2)
        result = cleanup_session_worktrees(
            args.session, force=force, worktrees_dir=worktrees_dir,
        )
        _print_result(args.session, result)
        if result.errors:
            sys.exit(1)
        return

    live = _get_live_session_names()
    if live is None and not args.force_all:
        print(
            "ERROR: cannot determine live sessions (dashboard.db unavailable).\n"
            "Pass --force-all to prune ALL worktrees regardless of liveness, "
            "or --session NAME to target one.",
            file=sys.stderr,
        )
        sys.exit(2)

    live_names = (live or []) if not args.force_all else []
    results = prune_orphan_worktrees(
        live_names, force=force, worktrees_dir=worktrees_dir,
    )
    if not results:
        print("No orphan worktrees found.")
        return
    total_removed = 0
    total_preserved = 0
    total_errors = 0
    for name, result in results.items():
        _print_result(name, result)
        total_removed += len(result.removed)
        total_preserved += len(result.preserved)
        total_errors += len(result.errors)
    print(
        f"\nSummary: {total_removed} removed, {total_preserved} preserved, "
        f"{total_errors} errors across {len(results)} session(s)."
    )
    if total_errors:
        sys.exit(1)


def cmd_worktree_default(args) -> None:
    """Default handler for ``graph worktree`` with no action — list."""
    cmd_worktree_list(args)
