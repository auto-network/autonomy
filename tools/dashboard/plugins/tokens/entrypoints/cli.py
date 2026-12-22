"""``graph tokens`` — the operator's token spend, fleet-wide.

Mounted by the substrate while the plugin is enabled. One authenticated call
to ``/api/tokens/summary``; the routes serve only a caller with global
authority (a host session, the operator), so an organization session is
refused. Kept import-light: this module loads on every ``graph`` invocation
once enabled.
"""
from __future__ import annotations

import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request


def _get(path: str, params: dict) -> dict:
    from tools.graph.cli import _bearer, _resolve_crosstalk_token
    base = os.environ.get("GRAPH_API", "https://localhost:8080")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v})
    req = urllib.request.Request(
        f"{base}{path}?{query}",
        headers=_bearer(_resolve_crosstalk_token()))
    try:
        return json.loads(urllib.request.urlopen(req, timeout=60, context=ctx).read())
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read()).get("error", str(exc))
        except Exception:
            detail = str(exc)
        print(f"tokens: {detail}", file=sys.stderr)
        sys.exit(1)
    except urllib.error.URLError as exc:
        print(f"tokens: cannot reach dashboard: {exc.reason}", file=sys.stderr)
        sys.exit(1)


def _n(value) -> str:
    value = int(value or 0)
    for unit, size in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if value >= size:
            return f"{value / size:.1f}{unit}"
    return str(value)


def _alias(accounts: dict, key) -> str:
    if not key:
        return "unattributed"
    return (accounts.get(key) or {}).get("alias") or key[:8]


def cmd_tokens(args) -> int:
    data = _get("/api/tokens/summary", {"range": args.range, "account": args.account,
                                        "session": args.session})
    if args.json:
        print(json.dumps(data, indent=2))
        return 0
    accounts = data.get("accounts") or {}
    t = data["totals"]
    print(f"{data['range']}: {_n(t.get('output_tokens'))} output, "
          f"{_n(t.get('input_tokens'))} input, {_n(t.get('cache_creation_tokens'))} cache "
          f"write, {_n(t.get('cache_read_tokens'))} cache read; {t.get('calls', 0)} calls "
          f"in {t.get('sessions', 0)} sessions")
    for m in data.get("machines") or ():
        h = m.get("health") or {}
        last = h.get("last_call_at")
        seen = f"last call {int((time.time() - last) / 60)}m ago" if last else "no calls yet"
        state = seen if m.get("reachable") else f"unreachable ({m.get('error')})"
        print(f"  machine {m['label']}: {state}")
    print("\n  ACCOUNT              OUTPUT    CACHE READ  CALLS  WEEKLY")
    for row in data.get("by_account") or ():
        reading = (accounts.get(row["key"]) or {}).get("reading") or {}
        weekly = reading.get("weekly_used_percent")
        print(f"  {_alias(accounts, row['key']):18s} {_n(row['output_tokens']):>8s} "
              f"{_n(row['cache_read_tokens']):>12s} {row['calls']:6d}  "
              f"{'' if weekly is None else f'{weekly:.0f}%'}")
    print("\n  WHAT FOR                            RUNS   CALLS")
    for row in (data.get("plan") or {}).get("by_use") or ():
        share = "" if row.get("share") is None else f"about {100 * row['share']:.0f}% of plan use"
        print(f"  {row['use'] or 'not recorded':34s} {row['runs']:6d} {row['calls']:7d}  {share}")
    for row in (data.get("api") or {}).get("by_use") or ():
        unknown = f" ({row['cost_unknown']} calls without a price)" if row.get("cost_unknown") else ""
        print(f"  {row['use'] or 'not recorded':34s} {row['runs']:6d} {row['calls']:7d}  "
              f"${row['cost_usd']:.4f} paid per call{unknown}")
    for row in (data.get("local") or {}).get("by_use") or ():
        print(f"  {row['use'] or 'not recorded':34s} {row['runs']:6d} {row['calls']:7d}  "
              f"{row['duration_ms'] / 60000:.0f} min on your own machine")
    if data.get("openrouter"):
        from tools.dashboard.openrouter_usage import words
        print(f"\n  {words(data['openrouter'])}")
    print("\n  SESSION                    MACHINE  ACCOUNT        OUTPUT  CALLS")
    for s in (data.get("sessions") or ())[:args.limit]:
        account = ",".join(_alias(accounts, a) for a in s.get("accounts") or ()) or "unattributed"
        print(f"  {s['tmux_name']:26s} {s['machine'][:8]:8s} {account[:14]:14s} "
              f"{_n(s['output_tokens']):>6s} {s['calls']:6d}")
    for limit in data.get("limits") or ():
        when = time.strftime("%m-%d %H:%M", time.gmtime(limit["at"]))
        print(f"  ! {when}Z {limit['tmux_name']} on {_alias(accounts, limit['account'])}: "
              f"{limit['detail'][:60]}")
    return 0


def register(sub) -> None:
    p = sub.add_parser("tokens", help="Token spend across the fleet, by account and session")
    p.add_argument("--range", default="30d", choices=["today", "48h", "7d", "30d", "90d"])
    p.add_argument("--account", help="one account id, or 'unattributed'")
    p.add_argument("--session", help="one session's tmux name")
    p.add_argument("--limit", type=int, default=15, help="sessions to list")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_tokens)
