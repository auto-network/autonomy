"""``graph use``: how often each kind of unattended work starts, and stopping
one that runs too fast (auto-mxvol; agents/use_gate.py)."""
from __future__ import annotations

import sys


def cmd_use(args) -> None:
    from tools.graph.client import HttpClient, get_client
    client = get_client()
    if not isinstance(client, HttpClient):
        print("Error: graph use needs the dashboard API", file=sys.stderr)
        sys.exit(1)
    try:
        if args.use_subcmd != "list":
            client.use_set(args.use, args.use_subcmd, args.org)
            print(f"{args.use} is stopped. Nothing new starts; work already running finishes."
                  if args.use_subcmd == "stop" else f"{args.use} runs again.")
            return
        rows = client.uses().get("uses") or []
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(2)
    if not rows:
        print("No unattended work has started on this machine yet.")
    for r in rows:
        state = f"stopped: {r['reason']}" if r["stopped"] else "running"
        print(f"{r['org']:<14} {r['use']:<34} {r['last_hour']:>4}/{r['per_hour']} this hour  "
              f"{r['last_day']:>4}/{r['per_day']} today  {state}")


def register(sub) -> None:
    parser = sub.add_parser(
        "use", help="How often each kind of unattended work starts; stop one that runs too fast")
    use_sub = parser.add_subparsers(dest="use_subcmd", required=True)
    use_sub.add_parser("list", help="Counts, limits and stops on this machine (operator)").set_defaults(func=cmd_use)
    for name, text in (("stop", "Stop new starts of <use>"),
                       ("resume", "Let <use> run again (operator)")):
        p = use_sub.add_parser(name, help=text)
        p.add_argument("use", help="The use, such as summary.question-review")
        p.add_argument("--org", help="Its organization, when several have it (operator)")
        p.set_defaults(func=cmd_use)
