"""``graph folder``: a session's lease and commit on an org-shared folder
(graph://0fba493b-78d v8, components 2 and 3).

    graph folder acquire <folder> [--wait 60]
    graph folder status  <folder>
    graph folder commit  <folder> [--release] [--max-bytes N]   build, hand over; show the cost
    graph folder commit  <folder> --confirm <commit-id>          publish it
    graph folder release <folder> [--discard-uncommitted]
    graph folder resume  <folder> [--org SLUG]   restart a folder suspended here

The session asks its own machine's dashboard; the host holds the lease for
it and renews it. A commit is one pipeline (graph://0fba493b-78d v19): the
host freezes the working copy; desync, here in the session, builds a
candidate delta against the base the host placed in ``<path>-commit``; the
host takes it, rebuilds the new version from it on its own copy and chops
its own delta, whose cost is shown before it is confirmed: ``commit`` stops
there, unless ``--max-bytes`` says the agent accepts that cost. A commit over 100,000,000 bytes then waits for the
operator's approval, and this command waits with it.

``resume`` restarts a folder this machine suspended after repeated failed
updates. It calls the same route as the Shared mounts screen's Resume.
"""

from __future__ import annotations

import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request


class FolderCommandError(RuntimeError):
    def __init__(self, message: str, body: dict | None = None):
        super().__init__(message)
        self.body = body or {}


def _post(folder: str, which: str, body: dict) -> tuple[int, dict]:
    return _request(f"/api/shared-folders/{urllib.parse.quote(folder, safe='')}/{which}", body)


def _request(path: str, body: dict) -> tuple[int, dict]:
    base = os.environ.get("GRAPH_API", "https://localhost:8080").rstrip("/")
    token = os.environ.get("CROSSTALK_TOKEN", "").strip()
    # A microVM session holds no token by design: its dashboard calls go
    # through the guest's relay, where the channel is the identity (the CLI's
    # _resolve_crosstalk_token rule). It sends no Authorization header.
    in_vm = os.environ.get("AUTONOMY_SESSION_BACKEND") == "microvm"
    if not token and not in_vm:
        raise FolderCommandError("graph folder needs this session's CROSSTALK_TOKEN")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        f"{base}{path}", data=json.dumps(body).encode(), headers=headers, method="POST")
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(request, timeout=120, context=context) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read())
        except Exception:
            payload = {}
        raise FolderCommandError(payload.get("message") or payload.get("error") or str(exc),
                                 payload) from None
    except urllib.error.URLError as exc:
        raise FolderCommandError(f"cannot reach dashboard: {exc.reason}") from None


def _mb(n) -> str:
    try:
        return f"{int(n) / 1_000_000:.1f} MB"
    except (TypeError, ValueError):
        return "?"


def _print_lease(body: dict) -> None:
    state = body.get("state", "?")
    line = f"{body.get('folder', '')}: {state}"
    if state == "held":
        line += f" (generation {body.get('base_generation', 0)})"
        if body.get("working_path"):
            line += f"\n  write in: {body['working_path']}\n  read from: {body.get('read_path', '')}"
    if body.get("reason"):
        line += f" — {body['reason']}"
    holder = body.get("holder")
    if holder and state != "held":
        line += f"\n  holder: {holder.get('session')} ({holder.get('expires_in_s', '?')} s left)"
    line += _view_line(body)
    print(line)


def _view_line(body: dict) -> str:
    """For a microVM session whose read-only view is older than the current
    generation: a restart is required to see the newer files."""
    if not body.get("restart_required"):
        return ""
    return (f"\n  restart required: generation {body.get('current_generation')} is available; "
            f"this session sees generation {body.get('mounted_generation')} until it restarts")


def _print_commit(body: dict) -> None:
    state = body.get("state")
    if state == "no_changes":
        print("nothing to commit")
        return
    print(f"commit {body.get('commit_id')}: {state}")
    print(f"  sends {_mb(body.get('commit_bytes'))} "
          f"({body.get('changed_files', 0)} files changed, {body.get('deleted_files', 0)} removed)")
    if body.get("approval_required"):
        print(f"  over the {_mb(body.get('limit_bytes'))} limit: needs the operator's approval")
    if body.get("generation"):
        print(f"  generation {body['generation']}")
    if body.get("reason"):
        print(f"  {body['reason']}")


def _fail(exc: FolderCommandError) -> None:
    print(f"error: {exc}", file=sys.stderr)
    holder = exc.body.get("holder")
    if holder:
        print(f"  held by {holder.get('session')}", file=sys.stderr)
    sys.exit(1)


def cmd_folder_acquire(args):
    try:
        _status, body = _post(args.folder, "lease", {"action": "acquire",
                                                     "wait_seconds": args.wait})
        while body.get("state") in ("claiming", "syncing") and args.wait:
            _status, body = _post(args.folder, "lease", {"action": "status",
                                                         "wait_seconds": args.wait})
    except FolderCommandError as exc:
        _fail(exc)
    _print_lease(body)
    if body.get("state") != "held":
        sys.exit(1)


def cmd_folder_status(args):
    try:
        _status, body = _post(args.folder, "lease", {"action": "status"})
    except FolderCommandError as exc:
        _fail(exc)
    _print_lease(body)
    if body.get("commit"):
        _print_commit(body["commit"])


def cmd_folder_release(args):
    try:
        _status, body = _post(args.folder, "lease", {
            "action": "release", "discard_uncommitted": bool(args.discard_uncommitted)})
    except FolderCommandError as exc:
        _fail(exc)
    print(f"{args.folder}: {body.get('state')}")


def _build_and_hand_over(folder: str, release: bool) -> dict:
    """begin → build the candidate here → prepare. A failed build still
    sends prepare, so the host thaws the copy at once."""
    import tempfile
    from pathlib import Path

    from tools.network.shared_folders import candidate

    _status, begun = _post(folder, "commit", {"action": "begin"})
    if not begun.get("commit_dir") or not begun.get("working_path"):
        raise FolderCommandError("this session has no commit directory for the folder")
    print(f"building the candidate from {begun['working_path']} (copy read-only meanwhile)")
    build_error = None
    with tempfile.TemporaryDirectory(prefix="shared-folder-") as scratch:
        try:
            built = candidate.build(Path(begun["commit_dir"]), Path(begun["working_path"]),
                                    Path(scratch))
        except Exception as exc:     # reported after the host thaws the copy
            build_error = exc
    try:
        _status, body = _post(folder, "commit", {"action": "prepare", "release": release})
    except FolderCommandError as exc:
        if build_error is not None:
            raise FolderCommandError(f"building the candidate failed: {build_error}") from None
        if exc.body.get("error") == "no_candidate" and not built["changed"] and not built["deleted"]:
            return {"ok": True, "state": "no_changes"}
        raise
    return body


#: The host's answers when it lost a commit in flight: its service restarted
#: (an update) between this command's steps (auto-zpbpr).
LOST_COMMIT = ("unknown_commit", "not_begun")
#: How many times a commit lost that way is started again.
RESTARTS = 2


def cmd_folder_commit(args):
    for attempt in range(RESTARTS + 1):
        try:
            return _commit_once(args)
        except FolderCommandError as exc:
            if exc.body.get("error") not in LOST_COMMIT or args.confirm or attempt == RESTARTS:
                if exc.body.get("error") in LOST_COMMIT and args.confirm:
                    print(f"the host lost commit {args.confirm} (its service restarted): run "
                          f"graph folder commit {args.folder} again", file=sys.stderr)
                _fail(exc)
            print("the host service restarted during the commit; starting it again", flush=True)


def _commit_once(args):
    """One commit: build and hand over (or confirm *--confirm*), confirm, and
    wait for an approval. Raises FolderCommandError."""
    if args.confirm:
        commit_id = args.confirm
    else:
        body = _build_and_hand_over(args.folder, bool(args.release))
        _print_commit(body)
        if body.get("state") != "prepared":
            return
        commit_id = body["commit_id"]
        if args.max_bytes is None or int(body["commit_bytes"]) > args.max_bytes:
            print(f"confirm with: graph folder commit {args.folder} --confirm {commit_id}")
            return
    _status, body = _post(args.folder, "commit", {"action": "confirm",
                                                  "commit_id": commit_id, "wait_seconds": 60})
    if body.get("state") == "awaiting_approval":
        # Flushed: with stdout a file or a pipe the line otherwise stays in
        # the buffer for as long as the approval takes.
        print(f"waiting for the operator's approval ({body.get('approval_id')})", flush=True)
    if body.get("state") == "publishing":
        print("publishing: the host is processing the commit", flush=True)
    while body.get("state") in ("awaiting_approval", "publishing"):
        _status, body = _post(args.folder, "commit", {"action": "status",
                                                      "commit_id": commit_id, "wait_seconds": 60})
    _print_commit(body)
    if body.get("state") != "committed":
        sys.exit(1)


def cmd_folder_resume(args):
    org = args.org
    if not org:
        from .client import get_client
        from .workspace_doctor_cmd import _caller_org
        org = _caller_org(get_client())
    if not org:
        print("error: no organization; pass --org SLUG", file=sys.stderr)
        sys.exit(2)
    path = (f"/api/orgs/{urllib.parse.quote(org, safe='')}/shared-folders/"
            f"{urllib.parse.quote(args.folder, safe='')}/resume")
    try:
        _status, body = _request(path, {})
    except FolderCommandError as exc:
        _fail(exc)
    local = body.get("local") or {}
    if body.get("resumed"):
        print(f"{args.folder}: resumed ({local.get('state', '?')})")
    else:
        print(f"{args.folder}: was not suspended ({local.get('state', '?')})")


def register(sub) -> None:
    p = sub.add_parser("folder", help="Lease and commit an org-shared folder (sessions)")
    folder_sub = p.add_subparsers(dest="folder_subcmd", required=True)

    p_acquire = folder_sub.add_parser("acquire", help="Take the folder's lease and a writable copy")
    p_acquire.add_argument("folder")
    p_acquire.add_argument("--wait", type=float, default=60,
                           help="Seconds to wait per request for the copy (default 60; 0 returns at once)")
    p_acquire.set_defaults(func=cmd_folder_acquire)

    p_status = folder_sub.add_parser("status", help="This session's lease and commit")
    p_status.add_argument("folder")
    p_status.set_defaults(func=cmd_folder_status)

    p_commit = folder_sub.add_parser("commit", help="Prepare a commit and show its cost, or confirm one")
    p_commit.add_argument("folder")
    p_commit.add_argument("--release", action="store_true", help="Release the lease once committed")
    p_commit.add_argument("--max-bytes", type=int, default=None,
                          help="Confirm at once if the commit sends at most this many bytes")
    p_commit.add_argument("--confirm", metavar="COMMIT_ID", help="Confirm a prepared commit")
    p_commit.set_defaults(func=cmd_folder_commit)

    p_release = folder_sub.add_parser("release", help="Give up the lease")
    p_release.add_argument("folder")
    p_release.add_argument("--discard-uncommitted", action="store_true",
                           help="Throw away uncommitted changes (refused otherwise)")
    p_release.set_defaults(func=cmd_folder_release)

    p_resume = folder_sub.add_parser(
        "resume", help="Restart a folder this machine suspended after failed updates")
    p_resume.add_argument("folder")
    p_resume.add_argument("--org", help="Organization (default: this session's)")
    p_resume.set_defaults(func=cmd_folder_resume)
