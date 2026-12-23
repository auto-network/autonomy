"""``graph landing``: hand a finished change over, and what still stops it.

A request names exact commits. Change one and it is a new request: withdraw
the old one and ask again.
"""

from __future__ import annotations

import sys


def _call(method: str, path: str, body: dict | None = None) -> dict:
    from .cli import _dashboard_json

    return _dashboard_json(method, path, body, timeout=60)


def _show(item: dict, full: bool = False) -> None:
    print(f"  {item['id']}  {item['state']}  {item['author']}")
    for commit in item["commits"]:
        print(f"      {commit['sha'][:9]} {commit['title'][:90]}")
    if full:
        if item["note"]:
            print(f"    {item['note']}")
        for review in item["reviews"]:
            print(f"    {'cleared' if review['clear'] else 'NOT cleared'} by {review['by']} {review['at']} {review['note']}")
        for tests in item["tests"]:
            print(f"    {tests['by']} reported {tests['passed']} passed, {tests['failed']} failed {tests['at']}")
    if item["landed"]:
        print(f"    landed as {' '.join(sha[:9] for sha in item['landed'])} at {item['ended_at']}")
    for why in item["missing"]:
        print(f"    ✗ {why}")
    if item["state"] == "waiting" and not item["missing"]:
        print("    ✓ nothing stops it")


def cmd_request(args) -> None:
    from agents.capabilities.github.bin.worktree_repo import repo_name

    from .disclosure_cmd import _commits

    commits = [{"sha": sha, "key": key, "title": title[:500]} for sha, key, title in _commits(args.commits)]
    _show(_call("POST", "/api/landing", {"repo": repo_name(), "commits": commits, "note": args.note or ""}), True)


def cmd_list(args) -> None:
    items = _call("GET", "/api/landing" + ("" if args.all else "?state=waiting"))["requests"]
    for item in items:
        _show(item)
    if not items:
        print("  nothing waits to land")


def cmd_show(args) -> None:
    items = [item for item in _call("GET", "/api/landing")["requests"] if item["id"].startswith(args.id)]
    if len(items) != 1:
        print(f"  ✗ {len(items)} requests start with {args.id}", file=sys.stderr)
        raise SystemExit(1)
    _show(items[0], True)


def cmd_home(args) -> None:
    out = _call("POST", "/api/landing/home", {"reviewers": args.reviewer or []})
    print(f"  {out['machine']} lands code; reviews that count: {', '.join(out['reviewers']) or 'only the operator'}")


def _act(args, **body) -> None:
    text = " ".join([*(getattr(args, "text", None) or []), *(getattr(args, "after", None) or [])])
    _show(_call("POST", f"/api/landing/{args.id}/{args.landing_command}", {**body, "text": text}), True)


def _review(args) -> None:
    clear = args.cleared is not None
    args.after = args.cleared if clear else args.refused
    if not clear and not (args.text or args.after):
        raise SystemExit("Say what is wrong: graph landing review ID --not-clear \"...\"")
    _act(args, clear=clear)


def register(subparsers) -> None:
    parser = subparsers.add_parser("landing", help="Hand finished code over, review it, hold it")
    commands = parser.add_subparsers(dest="landing_command", required=True)
    asked = commands.add_parser("request", help="Hand commits over for landing")
    asked.add_argument("commits", nargs="+", help="commit ids, oldest first, or A..B")
    asked.add_argument("--note", help="what the reviewer should know")
    asked.set_defaults(func=cmd_request)
    listed = commands.add_parser("list", help="What waits, and what still stops it")
    listed.add_argument("--all", action="store_true", help="also what landed or was withdrawn")
    listed.set_defaults(func=cmd_list)
    shown = commands.add_parser("show", help="One request in full")
    shown.add_argument("id")
    shown.set_defaults(func=cmd_show)
    kept = commands.add_parser("home", help="Operator's authority: this machine lands code, and whose review counts")
    kept.add_argument("--reviewer", action="append", metavar="NAME@MACHINE", help="repeat; replaces the list")
    kept.set_defaults(func=cmd_home)
    review = commands.add_parser("review", help="Say whether you clear it (never your own)")
    review.add_argument("id")
    answer = review.add_mutually_exclusive_group(required=True)
    # Each takes the words after it: argparse gives a list of words that stands
    # behind an option to nobody, and refuses the command.
    answer.add_argument("--clear", nargs="*", dest="cleared", metavar="TEXT", help="and what you checked")
    answer.add_argument("--not-clear", nargs="*", dest="refused", metavar="TEXT", help="and what is wrong")
    review.add_argument("text", nargs="*", help="what you checked, or what is wrong")
    review.set_defaults(func=_review)
    tested = commands.add_parser("tested", help="Report a test run")
    tested.add_argument("id")
    tested.add_argument("--passed", type=int, required=True)
    tested.add_argument("--failed", type=int, default=0)
    tested.add_argument("text", nargs="*", help="which tests (before --passed, or as --note)")
    tested.add_argument("--note", nargs="+", dest="after", metavar="TEXT", help="which tests")
    tested.set_defaults(func=lambda args: _act(args, passed=args.passed, failed=args.failed))
    for name, help_text, needs in (("hold", "Stop it from landing, and say why", "+"),
                                   ("lift", "Lift the hold you placed", "*"), ("withdraw", "Take your request back", "*")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("id")
        command.add_argument("text", nargs=needs)
        command.set_defaults(func=_act)
