"""``graph disclosure scan|check|lift COMMITS`` -- the check for private information.

``scan`` asks the scanner to judge commits; whoever lands code runs it when a
change arrives. ``check`` says whether every commit has a clear verdict and
exits 1 when one has not; it is asked before anything becomes public by a way
that does not ask by itself (the push of GitHub ``master``).

COMMITS are commit ids, or one range ``A..B``, in the repository you are in.
A verdict belongs to the change, not the commit id, so it holds after a
cherry-pick.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def _fail(message: str) -> None:
    print(f"  ✗ {message}", file=sys.stderr)
    raise SystemExit(2)


def _commits(names: list[str]) -> list[tuple[str, str, str]]:
    """``(sha, key, subject)`` of each, oldest first for a range."""
    from tools.disclosure.scan_key import scan_key

    def git(*args: str) -> str:
        return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout.strip()

    try:
        shas = []
        for name in names:
            if name.startswith("-"):
                _fail(f"not a commit: {name}")
            shas += (git("rev-list", "--reverse", name, "--").split() if ".." in name
                     else [git("rev-parse", "--verify", f"{name}^{{commit}}")])
        return [(sha, scan_key(Path.cwd(), sha), git("log", "-1", "--format=%s", sha, "--")) for sha in shas]
    except subprocess.CalledProcessError as exc:
        _fail((exc.stderr or b"").decode() if isinstance(exc.stderr, bytes) else (exc.stderr or str(exc)).strip())


def _verdicts(commits: list[tuple[str, str, str]]) -> dict[str, dict]:
    return _answer(commits)["verdicts"]


def _answer(commits: list[tuple[str, str, str]]) -> dict:
    """``{verdicts, waiting}`` of *commits* (api_disclosure_verdicts)."""
    from .cli import _dashboard_json

    out = _dashboard_json("POST", "/api/disclosure/verdicts", {"keys": [key for _s, key, _t in commits]}, timeout=60)
    if not isinstance(out.get("verdicts"), dict):
        _fail(out.get("error") or "the verdicts could not be read")
    return out


def cmd_scan(args) -> None:
    from agents.capabilities.github.bin.worktree_repo import repo_name

    from .cli import _dashboard_json

    from tools.disclosure.batches import batches

    session = os.environ.get("AUTONOMY_SESSION") or _fail("AUTONOMY_SESSION is not set: run it in a session")
    commits = _commits(args.commits)
    answer = _answer(commits)
    known, waiting = answer["verdicts"], set(answer.get("waiting") or [])
    # One that waits for its second reader and isn't in the queue: that job was lost.
    todo = [(sha, key) for sha, key, _title in commits if key not in waiting and (
        key not in known or known[key].get("again") or known[key].get("waits_for_second"))]
    queued = sum(key in waiting for _sha, key, _title in commits)
    for batch in batches(Path.cwd(), todo):
        out = _dashboard_json("POST", "/api/librarians/jobs", {"job_type": "disclosure_scan", "payload": {
            "session": args.author or session, "clone_session": session, "repo": repo_name(),
            "commits": [{"sha": sha, "key": key} for sha, key in batch]}}, timeout=60)
        if not out.get("job_id"):
            _fail(out.get("error") or "the scan was not queued")
    again = sum(bool(known.get(key, {}).get("again")) for _sha, key in todo)
    print(f"  {len(todo)} commit(s) queued for the check, {len(commits) - len(todo) - queued} already judged"
          + (f", {queued} already waiting for it" if queued else "")
          + (f"; {again} of those queued were judged by older rules" if again else ""))


def cmd_check(args) -> None:
    commits, stopped = _commits(args.commits), 0
    if not commits:
        _fail("no commits there")
    known = _verdicts(commits)
    for sha, key, title in commits:
        verdict = known.get(key)
        older = bool(verdict and verdict.get("again"))
        waits = bool(verdict and verdict.get("waits_for_second"))
        lifted = (verdict or {}).get("lifted")
        if verdict and (verdict.get("verdict") == "clear" or lifted) and not older and not waits:
            print(f"  ✓ {sha[:12]} {title}" + (f" (a false alarm, says {lifted['by']}: {lifted['why']})" if lifted else ""))
            continue
        stopped += 1
        print(f"  ✗ {sha[:12]} {title}: {'not judged yet' if not verdict else 'stopped' if verdict.get('verdict') != 'clear' else 'cleared, but by older rules' if older else 'not judged yet by its second reader'}")
        for finding in (verdict or {}).get("findings") or []:
            print(f"      {finding['severity']} {finding['category']} at {finding['location']}: {finding['summary']}")
        if older:
            print("      The rules have changed since: graph disclosure scan has it judged once more.")
    print(f"  {len(commits) - stopped} of {len(commits)} clear" + ("" if not stopped else ": do not publish"))
    raise SystemExit(1 if stopped else 0)


def cmd_lift(args) -> None:
    from .cli import _dashboard_json

    [(sha, key, title)] = _commits([args.commit])[:1] or _fail("no commit there")
    out = _dashboard_json("POST", "/api/disclosure/lift", {"key": key, "why": args.why}, timeout=30)
    if not out.get("lifted"):
        _fail(out.get("error") or "it was not lifted")
    print(f"  ✓ {sha[:12]} {title}: lifted by {out['by']}")
    known = _verdicts([(sha, key, title)]).get(key) or {}
    if known.get("waits_for_second"):
        print("  It adds to a document, so a second reader reads it before it is clear:")
        cmd_scan(argparse.Namespace(commits=[sha], author=known.get("session")))


def cmd_mark(args) -> None:
    from .cli import _dashboard_json

    [(sha, key, _title)] = _commits([args.commit])[:1] or _fail("no commit there")
    blobs = []
    if args.marked:
        try:
            raw = subprocess.run(
                ["git", "diff-tree", "--root", "-m", "-r", "--raw", "--no-renames",
                 "--no-commit-id", "--no-abbrev", "-z", sha, "--"],
                capture_output=True, check=True,
            ).stdout.split(b"\0")
            # With rename detection off, each record has metadata and one path.
            for meta in raw[:-1:2]:
                _old_mode, mode, _old_blob, blob, _status = meta.split()
                if mode.startswith((b"100", b"120")):
                    blobs.append(blob.decode("ascii"))
        except (ValueError, OSError, subprocess.SubprocessError):
            _fail("Git could not list the file versions for this change.")
    result = _dashboard_json("POST", "/api/disclosure/mark", {
        "key": key, "marked": args.marked, "blobs": sorted(set(blobs)),
    }, timeout=30)
    if result.get("marked") is not args.marked:
        _fail(result.get("error") or "The publication mark could not be saved.")
    print("Publication mark saved." if args.marked else "Publication mark cleared.")


def register(subparsers) -> None:
    parser = subparsers.add_parser("disclosure", help="Check commits for private information before they are public")
    commands = parser.add_subparsers(dest="disclosure_command", required=True)
    for name, marked, help_text in (
        ("mark", True, "Mark a change and its file versions private"),
        ("unmark", False, "Clear a private publication mark"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("commit")
        command.set_defaults(func=cmd_mark, marked=marked)
    scan = commands.add_parser("scan", help="Queue the check for commits that have no verdict under today's rules",
                               description="Queue the check for commits that have no verdict yet, or that were "
                                           "judged by older rules than today's. It takes a "
                                           "minute or two and tells the author what it finds.")
    scan.add_argument("commits", nargs="+", help="commit ids, or A..B")
    scan.add_argument("--author", help="the session that wrote them; it is told what was found (default: this one)")
    scan.set_defaults(func=cmd_scan)
    check = commands.add_parser("check", help="Exit 0 only when every commit has a clear verdict",
                                description="Exit 0 only when every commit has a clear verdict, 1 when one is "
                                            "stopped or not judged yet, 2 when it could not be asked.")
    check.add_argument("commits", nargs="+", help="commit ids, or A..B")
    check.set_defaults(func=cmd_check)
    lift = commands.add_parser("lift", help="Say, as a reviewer, that what the check stopped is a false alarm",
                               description="Say, as a reviewer of landings or as the operator, that what stopped one "
                                           "commit is a false alarm. Read the whole file first and name the place: "
                                           "your name and your sentence stay with it. A document still needs its "
                                           "second reader, who is asked then. A key or a password is never lifted.")
    lift.add_argument("commit")
    lift.add_argument("why", help="one sentence; it is kept and copied, so say the class, never the thing: "
                                 "\"the name in line 14 is made up\", not which name")
    lift.set_defaults(func=cmd_lift)
