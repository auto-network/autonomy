"""Registry administrator CLI: domain show/reserve, relay grants, deployment.

Relay grants (registry/grants.py) give an organization (or a personal fleet,
which is an organization to the relay) priority: a larger directed-stream
window and, optionally, no shaping of its public links::

    admin --target root@registry.auto.network grant set <org_uuid> --window-mib 16
    admin --target root@registry.auto.network grant list
    admin --target root@registry.auto.network grant remove <org_uuid>

The relay re-reads the table every grants.REFRESH_S; no restart.

``block`` blocks an organization on this network and takes it back
(registry/blocks.py). It is the operator's own act: it needs who and why, and
refuses inside an agent session.

``switch`` turns new organizations off and on again, or pulls the emergency
brake: nobody without a grant is reached from outside, neither their pages nor
their own dashboard (registry/switches.py). The same who and why.

``whose`` finds the organization behind a page's address or a shared link
(registry/whose.py). It asks for the address and takes none on the command
line: a reported address is a stranger's text, and a shell would carry out what
is hidden in it. It reads only, so a session may run it.

``totals`` shows the network's hourly totals and names the one organization
whose signed request may read them (registry/totals.py). ``links retention``
switches the deletion of old links on or off (registry/retention.py).

``links in-log`` reads log text from standard input and says how many share
links it names and which still open (registry/log_links.py)::

    journalctl --no-pager | python -m tools.network.registry.admin links in-log
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import sys
import time

from .domains import reserve_domain

DEFAULT_DB = "/var/lib/autonomy-registry/registry.db"
APP_DIR = "/opt/autonomy-registry"
#: The longest address "whose" takes, in characters.
MAX_ADDRESS = 2000


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", help="administrator SSH target, e.g. root@registry.auto.network")
    parser.add_argument("--db", default=DEFAULT_DB, help="existing database on the registry host")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("deploy", help="run existing deploy.sh; inherits SMOKE_LINK")
    domain = sub.add_parser("domain").add_subparsers(dest="operation", required=True)
    domain.add_parser("show").add_argument("domain")
    reserve = domain.add_parser("reserve")
    reserve.add_argument("domain")
    reserve.add_argument("--org", required=True)
    grant = sub.add_parser("grant", help="relay priority grants").add_subparsers(
        dest="operation", required=True)
    grant.add_parser("list")
    grant_set = grant.add_parser("set")
    grant_set.add_argument("org_uuid")
    grant_set.add_argument("--window-mib", type=float, required=True,
                           help="directed-stream window the relay grants this organization")
    grant_set.add_argument("--rate-mib", type=float,
                           help="machine-to-machine MiB a second over all its machines; "
                                "left out, a stored rate stays (64 for a new grant)")
    grant_set.add_argument("--shaping-exempt", action="store_true",
                           help="also skip link/organization shaping of its public links")
    grant_set.add_argument("--note", default="", help="why, for the record")
    grant.add_parser("remove").add_argument("org_uuid")
    block = sub.add_parser("block", help="block an organization, or take it back").add_subparsers(
        dest="operation", required=True)
    block.add_parser("list")
    block.add_parser("log").add_argument("org_uuid", nargs="?")
    for name in ("set", "remove"):
        act = block.add_parser(name)
        act.add_argument("org_uuid")
        act.add_argument("--by", required=True, help="who decided it, for the record")
        act.add_argument("--why", required=True, help="the reason, for the record; never shown to them")
    switch = sub.add_parser("switch", help="no new organizations; the emergency brake").add_subparsers(
        dest="operation", required=True)
    switch.add_parser("show")
    for name in ("new-organizations", "reached-from-outside"):
        act = switch.add_parser(name)
        act.add_argument("state", choices=("off", "on"))
        act.add_argument("--by", required=True, help="who decided it, for the record")
        act.add_argument("--why", required=True, help="the reason, for the record")
    room = sub.add_parser("room", help="how many visits may be open at once").add_subparsers(
        dest="operation", required=True)
    room.add_parser("show")
    for name in ("set", "default"):
        act = room.add_parser(name)
        if name == "set":
            act.add_argument("visits", type=int)
        act.add_argument("--by", required=True, help="who decided it, for the record")
        act.add_argument("--why", required=True, help="the reason, for the record")
    endings = sub.add_parser("endings", help="under which endings names are given out").add_subparsers(
        dest="operation", required=True)
    endings.add_parser("show")
    for name in ("on", "off"):
        act = endings.add_parser(name)
        act.add_argument("ending", nargs="+", help="home.uni.lat, or uni.lat for all of its words")
        act.add_argument("--by", required=True, help="who decided it, for the record")
        act.add_argument("--why", required=True, help="the reason, for the record")
    sub.add_parser("whose", help="the organization behind a page's address or a link; asks for it")
    links = sub.add_parser("links", help="share links").add_subparsers(
        dest="operation", required=True)
    links.add_parser("in-log", help="links named in the log text on standard input")
    mailbox = sub.add_parser("mailbox", help="encrypted bundles").add_subparsers(
        dest="operation", required=True)
    for parent, days, what in ((links, 30, "links some days after they were revoked or expired"),
                               (mailbox, 90, "bundles some days after they were left")):
        keep = parent.add_parser("retention", help="delete " + what)
        keep.add_argument("switch", choices=("show", "on", "off"))
        keep.add_argument("--days", type=int, default=days)
        keep.add_argument("--deletes", type=int,
                          help="how many switching it on deletes at once; asked for when missing")
    totals = sub.add_parser("totals", help="hourly totals of the network").add_subparsers(
        dest="operation", required=True)
    totals.add_parser("show").add_argument("--hours", type=int, default=24)
    totals.add_parser("operator").add_argument("org_uuid", nargs="?",
                                               help="who may read them; none shows it")
    leave = totals.add_parser("leave-out", help="organizations not counted, such as a test's people")
    leave.add_argument("org_uuid", nargs="?", help="none shows the list")
    leave.add_argument("--again", action="store_true", help="count it again")
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    args = parser.parse_args(argv)
    try:
        if args.target and not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.@:-]*", args.target):
            raise ValueError("invalid SSH target")
        acts = (args.command == "block" and args.operation in ("set", "remove")
                or args.command in ("switch", "room") and args.operation != "show")
        if acts and os.environ.get("AUTONOMY_SESSION"):
            raise ValueError("this is the operator's own act; run it in your own terminal, "
                             "not in an agent session")
        if args.command == "deploy":
            if not args.target:
                raise ValueError("deploy requires --target")
            script = Path(__file__).parent / "deploy" / "deploy.sh"
            return subprocess.run(["bash", str(script), args.target], check=False).returncode
        if args.target:
            remote = [f"{APP_DIR}/venv/bin/python", "-m", "tools.network.registry.admin",
                      "--db", args.db, *_operation_argv(raw_argv)]
            command = f"cd {shlex.quote(APP_DIR)} && exec {shlex.join(remote)}"
            ssh = ["ssh", "-o", "BatchMode=yes", "--", args.target, command]
            if args.command == "whose":
                # Asked for here, handed on as input: never part of a command.
                return subprocess.run(ssh, check=False, text=True,
                                      input=_reported_address() + "\n").returncode
            return subprocess.run(ssh, check=False).returncode
        path = Path(args.db)
        if not path.is_file():
            raise ValueError("registry database does not exist; refusing to create it")
        db_uid = path.stat().st_uid
        if os.geteuid() not in (0, db_uid):
            raise ValueError("on-box administration requires root or the database service account")
        if os.geteuid() == 0 and db_uid != 0:
            # Use the deployed service identity/StateDirectory, not root-owned
            # SQLite sidecars. Starting this transient command requires root.
            # The journal writes a unit's description, which is the whole
            # command unless one is given: no argument belongs in there.
            command = ["systemd-run", "--pipe", "--wait", "--collect",
                       f"--description=registry admin {args.command}",
                       "-p", "User=autonomy-registry", "-p", "DynamicUser=yes",
                       "-p", "StateDirectory=autonomy-registry",
                       f"--working-directory={APP_DIR}", sys.executable,
                       "-m", "tools.network.registry.admin", "--db", str(path),
                       *_operation_argv(raw_argv)]
            return subprocess.run(command, check=False).returncode
        if args.command == "whose":
            from .whose import whose
            result = whose(path, _reported_address(), now=int(time.time()))
        elif args.command == "totals" or args.operation == "retention":
            result = _switches(path, args)
        elif args.command == "links":
            from .log_links import links_in_log
            result = links_in_log(path, sys.stdin, now=int(time.time()))
        elif args.command == "switch":
            result = _switch(path, args)
        elif args.command == "room":
            result = _room(path, args)
        elif args.command == "endings":
            result = _endings(path, args)
        elif args.command == "block":
            result = _block(path, args)
        elif args.command == "grant":
            result = _grant(path, args)
        elif args.operation == "show":
            # A read-only check must not initialize schemas or migrate a DB.
            with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as conn:
                conn.row_factory = sqlite3.Row
                from .domains import validate_managed_domain
                name = validate_managed_domain(args.domain)
                row = conn.execute("SELECT * FROM serve_zones WHERE zone = ?", (name,)).fetchone()
                member = conn.execute("SELECT persona_pub FROM serve_labels WHERE label = ?",
                                      (name.split(".")[0],)).fetchone()
                result = {"domain": name, "available": row is None and member is None,
                          "reservation": dict(row) if row is not None else None,
                          "member_owner": member["persona_pub"] if member is not None else None}
        else:
            from .store import RegistryStore
            store = RegistryStore(str(path))
            try:
                result = reserve_domain(store, args.domain, args.org, now=int(time.time()))
            finally:
                store.close()
        print(json.dumps(result, sort_keys=True))
        return 0
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error) as exc:
        print(f"registry operation failed: {exc}", file=sys.stderr)
        return 1


def _reported_address() -> str:
    """One line from standard input: the address as it was pasted, without
    what follows a "#", which only the visitor's browser needs."""
    asked = sys.stdin.isatty()
    if asked:
        print("Paste the address, then Enter: ", end="", file=sys.stderr, flush=True)
    line = sys.stdin.readline(MAX_ADDRESS + 1)
    if asked:
        # What was pasted behind a line break would reach the shell once this
        # ends. Wait for the rest of the paste, then throw it away.
        import termios
        time.sleep(0.3)
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
    address = line.strip().partition("#")[0]
    if not address or len(line) > MAX_ADDRESS or not address.isprintable() or " " in address:
        raise ValueError("that isn't an address")
    return address


def _operation_argv(argv: list) -> list:
    """*argv* without the global --target/--db options: the operation and
    its arguments, re-run on the registry host."""
    out, skip = [], False
    for item in argv:
        if skip:
            skip = False
            continue
        if item in ("--target", "--db"):
            skip = True
            continue
        if item.startswith(("--target=", "--db=")):
            continue
        out.append(item)
    return out


def _switches(path: Path, args) -> dict:
    from .retention import BUNDLE_DAYS, LINK_DAYS, cutoff
    from .store import RegistryStore
    from .totals import HOUR_S, OPERATOR_ORG
    now = int(time.time())
    store = RegistryStore(str(path))
    try:
        if args.command == "totals":
            if args.operation == "show":
                return {"rows": store.network_totals(since=now - args.hours * HOUR_S, until=now + 1)}
            if args.operation == "leave-out":
                return _leave_out(store, args)
            if args.org_uuid is not None:
                if store.get_org(args.org_uuid) is None:
                    raise ValueError(f"no organization {args.org_uuid} is registered here")
                store.set_network_setting(OPERATOR_ORG, args.org_uuid)
            return {"operator_org": store.network_setting(OPERATOR_ORG)}
        name, count, what = (
            (LINK_DAYS, store.count_dead_links, "link(s)") if args.command == "links"
            else (BUNDLE_DAYS, store.count_old_bundles, "bundle(s)"))
        if args.switch == "off":
            store.set_network_setting(name, None)
        elif args.switch == "on":
            if not 1 <= args.days <= 3650:
                raise ValueError("--days must be 1..3650")
            due = count(before=cutoff(args.days, now))
            if args.deletes != due:
                raise ValueError(f"this deletes {due} {what} at once and for good; "
                                 f"repeat with --deletes {due}")
            store.set_network_setting(name, str(args.days))
        days = store.network_setting(name)
        return {"days": None if days is None else int(days),
                "due_now": count(before=cutoff(int(days or args.days), now))}
    finally:
        store.close()


def _leave_out(store, args) -> dict:
    from .totals import LEFT_OUT, left_out
    listed = left_out(store)
    if args.org_uuid is not None:
        if args.again:
            listed.discard(args.org_uuid)
        elif store.get_org(args.org_uuid) is None:
            raise ValueError("no such organization is registered here")
        else:
            listed.add(args.org_uuid)
        store.set_network_setting(LEFT_OUT, json.dumps(sorted(listed)) if listed else None)
    return {"left_out": sorted(listed)}


def _switch(path: Path, args) -> dict:
    from .store import RegistryStore
    from .switches import SWITCHES, flip
    store = RegistryStore(str(path))
    try:
        if args.operation != "show":
            if not args.by.strip() or not args.why.strip():
                raise ValueError("--by and --why must say something")
            if not flip(store, args.operation, args.state == "off", by_whom=args.by.strip(),
                        reason=args.why.strip(), now=int(time.time())):
                raise ValueError(f"{args.operation} is already {args.state}")
        return {name: "on" if store.network_setting(row) is None else "off"
                for name, row in SWITCHES.items()}
    finally:
        store.close()


def _endings(path: Path, args) -> dict:
    from . import endings
    from .store import RegistryStore
    store = RegistryStore(str(path))
    try:
        if args.operation != "show":
            if not args.by.strip() or not args.why.strip():
                raise ValueError("--by and --why must say something")
            endings.switch(store, args.ending, args.operation == "on", by_whom=args.by.strip(),
                           reason=args.why.strip(), now=int(time.time()))
        return {"names_are_given_under": list(endings.given_out(store))}
    finally:
        store.close()


def _room(path: Path, args) -> dict:
    from . import room
    from .store import RegistryStore
    store = RegistryStore(str(path))
    try:
        if args.operation != "show":
            if not args.by.strip() or not args.why.strip():
                raise ValueError("--by and --why must say something")
            room.choose(store, args.visits if args.operation == "set" else None,
                        by_whom=args.by.strip(), reason=args.why.strip(), now=int(time.time()))
        now = int(time.time())
        rows = store.network_totals(since=now - 24 * 3600, until=now + 1)
        return {"visits_at_once": room.wanted(store), "most_this_machine_takes": room.ceiling(),
                "most_open_in_24_hours": max((r["visits_peak"] for r in rows), default=0)}
    finally:
        store.close()


def _block(path: Path, args) -> dict:
    from .store import RegistryStore
    store = RegistryStore(str(path))
    try:
        if args.operation == "log":
            return {"log": store.org_block_log(args.org_uuid)}
        if args.operation in ("set", "remove"):
            if not args.by.strip() or not args.why.strip():
                raise ValueError("--by and --why must say something")
            if store.get_org(args.org_uuid) is None:
                raise ValueError(f"no organization {args.org_uuid} is registered here")
            setting = args.operation == "set"
            if not store.set_org_block(args.org_uuid, setting, by_whom=args.by.strip(),
                                       reason=args.why.strip(), now=int(time.time())):
                raise ValueError(f"{args.org_uuid} is {'already' if setting else 'not'} blocked")
        return {"blocked": store.org_blocks()}
    finally:
        store.close()


def _grant(path: Path, args) -> dict:
    from .grants import Grant, check_grant, check_rate, slots_for
    from .store import RegistryStore
    if args.operation != "list" and not re.fullmatch(r"[0-9a-f-]{8,64}", args.org_uuid):
        raise ValueError("org_uuid must be the organization's uuid")
    store = RegistryStore(str(path))
    try:
        if args.operation == "set":
            window = int(args.window_mib * 1024 * 1024)
            check_grant(window)
            stored = {row["org_uuid"]: row["rate_bytes"] for row in store.relay_grants()}
            rate = (int(args.rate_mib * 1024 * 1024) if args.rate_mib is not None
                    else stored.get(args.org_uuid, Grant.rate_bytes))
            check_rate(rate)
            store.set_relay_grant(args.org_uuid, window_bytes=window,
                                  window_slots=slots_for(window),
                                  shaping_exempt=args.shaping_exempt, note=args.note,
                                  rate_bytes=rate,
                                  now=int(time.time()))
        elif args.operation == "remove":
            if not store.remove_relay_grant(args.org_uuid):
                raise ValueError(f"no grant for {args.org_uuid}")
        return {"grants": store.relay_grants()}
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
