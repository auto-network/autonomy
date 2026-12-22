"""``graph host-release``: the audited vault values released to host files.

One line per ``autonomy.host.release`` row with its status on this machine,
from the running dashboard (the only process that knows). Operator authority.
Adding or removing a row is ``graph set add`` / ``graph set remove``.
"""

from __future__ import annotations

import json
import time


def cmd_host_release(args) -> None:
    from .cli import _dashboard_json

    rows = _dashboard_json("GET", "/api/host-releases")["releases"]
    if args.json_output:
        print(json.dumps(rows, indent=2))
        return
    if not rows:
        print("  no autonomy.host.release rows")
        return
    for row in rows:
        at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(row["at"])) if row["at"] else "-"
        print(f"  {row['status']:<15} {row['path']}  <- {row['vault_key']}")
        print(f"  {'':<15} file {'present' if row['present'] else 'absent'} · "
              f"last release {at}{' · ' + row['detail'] if row['detail'] else ''} · {row['purpose']}")


def register(subparsers) -> None:
    parser = subparsers.add_parser(
        "host-release", help="Audited vault values released to host files, with each one's status")
    parser.add_argument("--json", dest="json_output", action="store_true")
    parser.set_defaults(func=cmd_host_release)
