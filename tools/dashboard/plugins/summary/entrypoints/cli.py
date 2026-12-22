"""``graph overview`` — a session's markdown overview, rendered as its summary view.

Mounted while the ``summary`` plugin is enabled. Every verb is one
authenticated call to the dashboard; the session is the bearer's, so a session
can only ever write its own overview.
"""
from __future__ import annotations

import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request


def _api():
    from tools.graph.cli import _bearer, _resolve_crosstalk_token
    base = os.environ.get("GRAPH_API", "https://localhost:8080")
    token = _resolve_crosstalk_token()
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    def call(method: str, path: str, body: dict | None = None) -> dict:
        req = urllib.request.Request(
            base + path, data=None if body is None else json.dumps(body).encode(), method=method,
            headers={"Content-Type": "application/json", **_bearer(token)})
        try:
            return json.loads(urllib.request.urlopen(req, timeout=60, context=ctx).read())
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read()).get("error", "")
            except Exception:  # noqa: BLE001
                detail = ""
            print(f"graph overview: HTTP {exc.code} {detail}", file=sys.stderr)
            raise SystemExit(1)
        except urllib.error.URLError as exc:
            print(f"graph overview: dashboard unreachable: {exc.reason}", file=sys.stderr)
            raise SystemExit(1)
    return call


def cmd_set(args) -> None:
    if args.file and args.file != "-":
        with open(args.file, encoding="utf-8") as fh:
            text = fh.read()
    else:
        if sys.stdin.isatty():
            print("graph overview set: pipe the markdown in, or pass a file", file=sys.stderr)
            raise SystemExit(2)
        text = sys.stdin.read()
    out = _api()("PUT", "/api/summary/overview", {"markdown": text})
    status = out.get("status")
    if status == "stored":
        print(f"overview rev {out.get('rev')} stored; the summary view refreshes shortly")
    elif status == "unchanged":
        print(f"overview unchanged (rev {out.get('rev')})")
    elif status == "coalesced":
        print(f"overview coalesced; stored in {out.get('flush_in_s')}s ({out.get('absorbed')} writes absorbed)")
    else:
        print(json.dumps(out))


def cmd_show(args) -> None:
    out = _api()("GET", "/api/summary/overview")
    ov = out.get("overview")
    if not ov:
        print("no overview yet — write one with: graph overview set FILE")
        return
    if args.json_output:
        print(json.dumps(out, indent=2))
        return
    print(f"# rev {ov.get('rev')} · {ov.get('at')} · render {out.get('state')}\n")
    print(ov.get("markdown", ""))


def cmd_log(args) -> None:
    session = args.session or os.environ.get("AUTONOMY_SESSION") or ""
    if not session:
        print("graph overview log: --session required outside a session", file=sys.stderr)
        raise SystemExit(2)
    out = _api()("GET", f"/api/summary/session/{urllib.parse.quote(session)}/log")
    if args.json_output:
        print(json.dumps(out, indent=2))
        return
    t = out.get("totals") or {}
    print(f"{t.get('generations', 0)} generations · {t.get('keyframes', 0)} keyframes · "
          f"{t.get('deltas', 0)} deltas · {t.get('escalations', 0)} escalated · ${t.get('cost_usd', 0):.4f}")
    for g in out.get("generations", [])[: args.limit]:
        u = g.get("usage") or {}
        print(f"  #{g.get('gen'):<4} {g.get('mode'):<8} {g.get('outcome'):<9} rev {g.get('overview_rev'):<3} "
              f"{(g.get('model') or '-')[:32]:<32} {g.get('latency_ms', 0) / 1000:5.1f}s "
              f"{u.get('input_tokens', 0):>6}→{u.get('output_tokens', 0):<5} ${float(g.get('cost_usd') or 0):.4f}"
              + (f"  ! {g.get('error')[:60]}" if g.get("error") else ""))


def register(sub) -> None:
    p = sub.add_parser("overview", help="Your session's markdown overview → its summary view (summary plugin)")
    p.set_defaults(func=lambda _a: p.print_help())
    s = p.add_subparsers(dest="overview_subcmd")

    q = s.add_parser("set", help="Store a new overview revision (markdown from FILE or stdin)")
    q.add_argument("file", nargs="?", default="-")
    q.set_defaults(func=cmd_set)

    q = s.add_parser("show", help="Your newest overview revision")
    q.add_argument("--json", dest="json_output", action="store_true")
    q.set_defaults(func=cmd_show)

    q = s.add_parser("log", help="Generation log: keyframes, deltas, model, latency, tokens, cost")
    q.add_argument("--session")
    q.add_argument("--limit", type=int, default=30)
    q.add_argument("--json", dest="json_output", action="store_true")
    q.set_defaults(func=cmd_log)
