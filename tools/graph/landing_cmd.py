"""``graph landing``: hand a finished change over, and what still stops it.

A request names exact commits. Change one and it is a new request: withdraw
the old one and ask again.
"""

from __future__ import annotations

import sys


def _call(method: str, path: str, body: dict | None = None) -> dict:
    from .cli import _dashboard_json

    return _dashboard_json(method, path, body, timeout=60)


#: How the first line of a request's note starts.
RESTARTS = "What it restarts: "


def _what_it_restarts(shas: list[str]) -> str:
    """The updater's own word on *shas*, oldest first, for the reviewers to
    read before they clear them: on 2026-12-23 a line that recreates every
    service got through two reviews. Like the updater it compares the state
    before with the state after; commits that don't follow one another have no
    such states, so there it is what they could restart at most."""
    import subprocess

    from tools.dashboard.software_update import announcement

    def git(*args: str) -> list[str]:
        return subprocess.run(["git", *args, "--"], capture_output=True, text=True, check=True).stdout.splitlines()

    parents = [git("log", "-1", "--format=%P", sha)[0].split() for sha in shas]
    chain = all(len(found) == 1 for found in parents) and [found[0] for found in parents[1:]] == shas[:-1]
    if chain:
        paths = git("diff", "--name-only", "--no-renames", parents[0][0], shas[-1])
    else:
        paths = [path for sha in shas for path in git("show", "--format=", "--name-only", "--no-renames", sha)]
    return RESTARTS + ("" if chain else "at most: ") + announcement(sorted({path for path in paths if path}))


def _show(item: dict, full: bool = False) -> None:
    print(f"  {item['id']}  {item['state']}  {item['author']}")
    if not full and item["note"].startswith(RESTARTS):
        print(f"    {item['note'].splitlines()[0]}")
    for commit in item["commits"]:
        print(f"      {commit['sha'][:9]} {commit['title'][:90]}")
    if full:
        if item["note"]:
            print("    " + item["note"].replace("\n", "\n    "))
        for review in item["reviews"]:
            print(f"    {'cleared' if review['clear'] else 'NOT cleared'} by {review['by']} {review['at']} {review['note']}")
        for tests in item["tests"]:
            print(f"    {tests['by']} reported {tests['passed']} passed, {tests['failed']} failed {tests['at']}")
    if item.get("seen_as"):
        print(f"    NOT RECOGNISED: {' '.join(sha[:9] for sha in item['seen_as'])} on master have its messages, but are "
              "not the changes it names. If that is it, a reviewer closes it: graph landing landed")
    if item["state"] == "unrecognised":
        print(f"    reached master in another form: {' '.join(sha[:9] for sha in item['landed'])}")
    elif item["landed"]:
        print(f"    landed as {' '.join(sha[:9] for sha in item['landed'])} at {item['ended_at']}")
        for why in item.get("stopped_by") or []:
            print(f"    the program would not have: {why}")
    for why in item["missing"]:
        print(f"    ✗ {why}")
    if item["state"] == "waiting" and not item["missing"]:
        print("    ✓ nothing stops it")
    if item.get("would_land_at"):
        print(f"    the program would have landed it at {item['would_land_at']}")
        for why in item.get("stopped_after") or []:
            print(f"    TOO EARLY, stopped afterwards: {why}")


def cmd_request(args) -> None:
    from agents.capabilities.github.bin.worktree_repo import repo_name

    from .disclosure_cmd import _commits

    commits = [{"sha": sha, "key": key, "title": title[:500]} for sha, key, title in _commits(args.commits)]
    repo = repo_name()
    # The updater's table is about this repository only.
    restarts = _what_it_restarts([commit["sha"] for commit in commits]) if repo == "autonomy" else ""
    note = "\n".join(part for part in (restarts, args.note) if part)
    _show(_call("POST", "/api/landing", {"repo": repo, "commits": commits, "note": note}), True)


def cmd_list(args) -> None:
    out = _call("GET", "/api/landing" + ("" if args.all else "?state=waiting"))
    items = out["requests"]
    for item in items:
        _show(item)
    if not items:
        print("  nothing waits to land")
    said = out["compared"]
    if any(said.values()):
        print(f"""
  Watch mode, by the program's own rules (it doesn't see whether a change still
  applies, or whether the tests pass on the joined result):
    {said['too_early']} it would have landed, and somebody stopped them afterwards
    {said['same']} landed, and it would have landed them too
    {said['refused']} landed, and it would have refused them
    {said['would_now']} still wait, and it would have landed them
  Compared with nothing:
    {said['unrecognised']} reached master in another form
    {said['left']} have waited for more than a day; their work may be on master unseen""")


def cmd_show(args) -> None:
    items = [item for item in _call("GET", "/api/landing")["requests"] if item["id"].startswith(args.id)]
    if len(items) != 1:
        print(f"  ✗ {len(items)} requests start with {args.id}", file=sys.stderr)
        raise SystemExit(1)
    _show(items[0], True)


def cmd_home(args) -> None:
    out = _call("POST", "/api/landing/home", {"reviewers": args.reviewer or []})
    print(f"  {out['machine']} lands code; reviews that count: {', '.join(out['reviewers']) or 'only the operator'}")


def cmd_landed(args) -> None:
    from .disclosure_cmd import _commits

    _show(_call("POST", f"/api/landing/{args.id}/landed", {"landed": [sha for sha, _k, _t in _commits(args.commits)]}), True)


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
    landed = commands.add_parser("landed", help="Reviewers: close one that reached master in a form nobody recognised")
    landed.add_argument("id")
    landed.add_argument("commits", nargs="+", help="the commits it became on master")
    landed.set_defaults(func=cmd_landed)
    for name, help_text, needs in (("hold", "Stop it from landing, and say why", "+"),
                                   ("lift", "Lift the hold you placed", "*"), ("withdraw", "Take your request back", "*")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("id")
        command.add_argument("text", nargs=needs)
        command.set_defaults(func=_act)
