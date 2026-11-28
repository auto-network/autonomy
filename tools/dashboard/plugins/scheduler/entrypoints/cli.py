"""``graph scheduler`` — the scheduler plugin's command tree.

Mounted by the substrate while the plugin is enabled. Every verb is one
authenticated call to the plugin's routes. Kept import-light.

``enable`` and ``disable`` are the operator's acts in the browser (the
enable row is persona-signed); from a session they print where the
operator does it instead (plan of record §12: "arm from a
session prints the approval link instead of arming").
"""
from __future__ import annotations

import json
import os
import ssl
import sys
import urllib.error
import urllib.request

MARKS = {"succeeded": "✓", "failed": "✗", "refused": "✗", "missed": "⚠", "running": "…"}


def _api():
    from tools.graph.cli import _bearer, _resolve_crosstalk_token
    base = os.environ.get("GRAPH_API", "https://localhost:8080")
    token = _resolve_crosstalk_token()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    def call(method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(
            base + path, data=None if body is None else json.dumps(body).encode(),
            method=method, headers={"Content-Type": "application/json", **_bearer(token)})
        try:
            return json.loads(urllib.request.urlopen(req, timeout=60, context=ctx).read())
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read()).get("error", str(exc))
            except Exception:
                detail = str(exc)
            print(f"scheduler: {detail}", file=sys.stderr)
            sys.exit(1)
        except urllib.error.URLError as exc:
            print(f"scheduler: cannot reach the dashboard: {exc.reason}", file=sys.stderr)
            sys.exit(1)

    return call


def _q(args) -> str:
    org = getattr(args, "org", None)
    return f"?org={org}" if org else ""


def _state(task: dict) -> str:
    if not task.get("enabled"):
        return "disabled"
    return "enabled, change pending" if task.get("pending_change") else "enabled"


def cmd_list(args) -> None:
    data = _api()("GET", "/api/scheduler/overview")
    if args.json_output:
        print(json.dumps(data, indent=2))
        return
    tasks = data.get("tasks") or []
    print(f"Tasks and pipelines ({len(tasks)}):")
    for t in tasks:
        last = t.get("last_run") or {}
        mark = MARKS.get(last.get("status"), " ")
        print(f"  {t['id']:<28} {t['kind']:<9} {_state(t):<24} {t['when']}")
        print(f"  {'':<28} → {t['what']}  [{t['org']}, {t.get('host_label') or 'no host'}]"
              f"  last: {mark} {last.get('status', 'never')}")
        for p in t.get("problems") or []:
            print(f"  {'':<28} ! {p}")
    if args.builtins:
        print(f"\nAlready running elsewhere (read-only; crontab: {data.get('crontab')}):")
        for b in data.get("builtins") or []:
            print(f"  {b['id']:<28} {b['kind']:<9} {b['when']}  — {b['runs_on']}")


def cmd_show(args) -> None:
    data = _api()("GET", f"/api/scheduler/tasks/{args.task}{_q(args)}")
    if args.json_output:
        print(json.dumps(data, indent=2))
        return
    print(f"{data['id']} — {data['title']}  [{data['org']}, {data['kind']}, {_state(data)}]")
    print(f"  when:   {data['when']}")
    print(f"  runs:   {data['what']}")
    print(f"  host:   {data.get('host_label') or '(the enabling machine)'}")
    if data.get("next_run"):
        print(f"  next:   {data['next_run']}")
    for p in data.get("problems") or []:
        print(f"  ! {p}")
    for h in data.get("history") or []:
        print(f"  {h['at']}  {h['act']} by {h['by']} ({h.get('task_sha256', '')[:12]})")
    for r in data.get("runs") or []:
        print(f"  {MARKS.get(r['status'], ' ')} {r['key']}  {r['status']:<9} {r['trigger']}"
              f"  {r.get('reason', '')}")


def cmd_put(args) -> None:
    text = sys.stdin.read() if args.file == "-" else open(args.file).read()
    out = _api()("PUT", f"/api/scheduler/tasks/{args.task}{_q(args)}", json.loads(text))
    print(f"saved {out['id']} in {out['org']} ({out['task_sha256'][:12]})")
    if out.get("pending_change"):
        print("  the enabled definition keeps running until the operator enables this one")
    elif not out.get("enabled"):
        print("  not enabled: the operator enables it on /scheduler")
    for p in out.get("problems") or []:
        print(f"  ! {p}")


def cmd_rm(args) -> None:
    out = _api()("DELETE", f"/api/scheduler/tasks/{args.task}{_q(args)}")
    print(f"removed {out['id']} from {out['org']}")


def cmd_enable(args) -> None:
    print("Enabling a task is the operator's act. Ask them to open "
          f"/scheduler#task={args.task} and press Enable.")


def cmd_disable(args) -> None:
    print("Disabling a task is the operator's act too: the enable row is signed by their "
          f"persona. Ask them to open /scheduler#task={args.task} and press Disable.")


def cmd_runs(args) -> None:
    data = _api()("GET", f"/api/scheduler/tasks/{args.task}/runs{_q(args)}")
    for r in (data.get("runs") or [])[: args.limit]:
        print(f"{MARKS.get(r['status'], ' ')} {r['key']}  {r['status']:<9} {r['trigger']}"
              f"  {r.get('dispatch_run_id') or r.get('job_run') or ''}  {r.get('reason', '')}")


def register(sub) -> None:
    p = sub.add_parser("scheduler",
                       help="Scheduled tasks and pipelines (scheduler plugin)")
    p.set_defaults(func=lambda _a: p.print_help())
    s = p.add_subparsers(dest="scheduler_subcmd")

    q = s.add_parser("list", help="Every task and pipeline, with its state")
    q.add_argument("--builtins", action="store_true",
                   help="Also list the recurring work that runs outside the scheduler")
    q.add_argument("--json", dest="json_output", action="store_true")
    q.set_defaults(func=cmd_list)

    q = s.add_parser("show", help="One task: definition, enable history, runs")
    q.add_argument("task")
    q.add_argument("--org", help="the task's organization, when its id exists in more than one")
    q.add_argument("--json", dest="json_output", action="store_true")
    q.set_defaults(func=cmd_show)

    q = s.add_parser("put", help="Create or update a task from a JSON file (- for stdin)")
    q.add_argument("task")
    q.add_argument("--org", help="the task's organization, when its id exists in more than one")
    q.add_argument("file")
    q.set_defaults(func=cmd_put)

    q = s.add_parser("rm", help="Delete a disabled task")
    q.add_argument("task")
    q.add_argument("--org", help="the task's organization, when its id exists in more than one")
    q.set_defaults(func=cmd_rm)

    q = s.add_parser("enable", help="Print where the operator enables a task")
    q.add_argument("task")
    q.add_argument("--org", help="the task's organization, when its id exists in more than one")
    q.set_defaults(func=cmd_enable)

    q = s.add_parser("disable", help="Print where the operator disables a task")
    q.add_argument("task")
    q.add_argument("--org", help="the task's organization, when its id exists in more than one")
    q.set_defaults(func=cmd_disable)

    q = s.add_parser("runs", help="A task's runs, newest first (seven days kept)")
    q.add_argument("task")
    q.add_argument("--org", help="the task's organization, when its id exists in more than one")
    q.add_argument("--limit", type=int, default=20)
    q.set_defaults(func=cmd_runs)
