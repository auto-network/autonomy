"""``graph software publish [commit] [--machine NAME] [--replace]`` (auto-fz19l).

Publish a development build: this session's dashboard pushes COMMIT (default:
the session's HEAD) to dev on GitHub, then tells every dashboard of the fleet
and every host of the organization to update now, or only NAME
(graph://2018893a-478 §3.1). Any agent session may run it, with no approval
(R15). It prints each machine's receipt and exits; it does not wait for the
updates (R14): each machine's update-status shows its phase. A commit that
does not contain dev's tip is refused unless a reviewer uses --replace.
"""

from __future__ import annotations

import os
import subprocess
import sys


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()


def cmd_publish(args) -> None:
    from agents.capabilities.github.bin.worktree_repo import repo_name

    from .cli import _dashboard_json

    session = os.environ.get("AUTONOMY_SESSION")
    if not session:
        print("  ✗ AUTONOMY_SESSION is not set: run it in a session", file=sys.stderr)
        sys.exit(1)
    try:
        repo = repo_name()
        commit = _git("rev-parse", "--verify", f"{args.commit}^{{commit}}")
    except subprocess.CalledProcessError as exc:
        print(f"  ✗ {(exc.stderr or '').strip() or exc}", file=sys.stderr)
        sys.exit(1)
    body = {"commit": commit, "machine": args.machine, "replace": args.replace}
    out = _dashboard_json("POST", f"/api/worktrees/{session}/{repo}/publish", body, timeout=600)
    if out.get("refused") or not out.get("pushed"):
        for reason in out.get("reasons") or [out.get("error") or "not published"]:
            print(f"  ✗ {reason}", file=sys.stderr)
        sys.exit(1)
    print(f"  published {commit[:12]} to {out['branch']} "
          f"({len(out.get('commits') or [])} new commit(s); was {(out.get('remote_sha_before') or 'absent')[:12]})")
    if "publication_marks_read" in out:
        print(f"  Read {out['publication_marks_read']} publication mark(s).")
    untold = []
    for receipt in out.get("notified") or []:
        reply = receipt.get("reply") or {}
        said = ("queued" if reply.get("queued") else "started") if receipt.get("ok") else receipt.get("detail")
        print(f"  {'✓' if receipt.get('ok') else '✗'} {receipt['kind']} {receipt['machine']}: {said}")
        if not receipt.get("ok"):
            untold.append(receipt["machine"])
    # Without --machine some always decline (the one that lands code follows
    # no branch). A machine that was named and not told is a failure.
    if args.machine and (untold or not out.get("notified")):
        print(f"  ✗ published, but {args.machine} was not told to update: run it again", file=sys.stderr)
        sys.exit(1)


def register(subparsers) -> None:
    parser = subparsers.add_parser("software", help="Publish development builds")
    commands = parser.add_subparsers(dest="software_command", required=True)
    publish = commands.add_parser(
        "publish", help="Push a commit to dev and tell the machines to update now")
    publish.add_argument("commit", nargs="?", default="HEAD", help="commit to publish (default: HEAD)")
    publish.add_argument("--machine", help="notify only this machine (a dashboard or a host)")
    publish.add_argument("--replace", action="store_true",
                         help="replace dev's tip (reviewers only)")
    publish.set_defaults(func=cmd_publish)
