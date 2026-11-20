"""The host service's entry point (milestone 1: one process in a root container).

    python3 -m tools.fleet.hostsvc serve      container main: network rules, report VMs found, stay up
    python3 -m tools.fleet.hostsvc start --session S --golden G --session-disk-id UUID
                                         [--vcpu N] [--mem-mib M] [--session-gib G] [--scratch-gib G]
    python3 -m tools.fleet.hostsvc stop --session S
    python3 -m tools.fleet.hostsvc list
    python3 -m tools.fleet.hostsvc golden --image-ref REF [--name N] [--builder B] < recipe
                                         build a workspace's session golden inside a builder VM
    python3 -m tools.fleet.hostsvc identity --org <genesis id>
                                         the host's identity in that organization (the key an
                                         administrator invites, and its serving key); the seed
                                         is made on first use (identity.py)
    python3 -m tools.fleet.hostsvc join --invitation <code> [--registry <url>]
                                         claim an administrator's key-bound invite to the host
                                         role with that identity, and record the organization
                                         (join.py)

start/stop/list print one JSON object; a refusal prints {"ok": false, "refusal", "detail"}
and exits 1. The session API (work breakdown C1) calls the same Lifecycle.
"""
import argparse
import json
import signal
import subprocess
import sys
import time

from tools.fleet.hostsvc.vmlife import HostError, Lifecycle


def _print(obj):
    print(json.dumps(obj, sort_keys=True), flush=True)


def serve(life: Lifecycle) -> int:
    # The host's own identity, made at first start (auto-yhsbs, A4).
    from tools.fleet.hostsvc import identity

    try:
        host = identity.ensure()
    except identity.IdentityError as e:
        print(f"hostsvc: identity {e.code}: {e.detail}", flush=True)
        return 1
    print(f"hostsvc: identity machine_id={host.machine_id}", flush=True)
    r = subprocess.run(["fc-net-up"], capture_output=True, text=True)
    print(f"hostsvc: fc-net-up rc={r.returncode} {r.stdout.strip()} {r.stderr.strip()}", flush=True)
    if r.returncode != 0:
        return 1
    for v in life.status():
        print(f"hostsvc: found {v['vmid']} session={v['session']} running={v['running']} "
              f"pid={v['firecracker_pid']}", flush=True)
    stop = []
    signal.signal(signal.SIGTERM, lambda *_: stop.append(1))
    signal.signal(signal.SIGINT, lambda *_: stop.append(1))
    print("hostsvc: ready", flush=True)
    while not stop:
        time.sleep(1)
    # VMs are deliberately left running: they are not ours to stop on an update.
    print("hostsvc: exiting; VMs keep running", flush=True)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="hostsvc")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve")
    s = sub.add_parser("start")
    s.add_argument("--session", required=True)
    s.add_argument("--golden", required=True)
    s.add_argument("--session-disk-id", required=True)
    s.add_argument("--vcpu", type=int, default=16)
    s.add_argument("--mem-mib", type=int, default=16384)
    s.add_argument("--session-gib", type=int, default=16)
    s.add_argument("--scratch-gib", type=int, default=64)
    t = sub.add_parser("stop")
    t.add_argument("--session", required=True)
    sub.add_parser("list")
    g = sub.add_parser("golden", help="build a workspace's session golden in a VM; the recipe on stdin")
    g.add_argument("--image-ref", required=True, help="the workspace's image reference, e.g. autonomy/autonomy-developer")
    g.add_argument("--name", help="the golden's name (default: the reference's last path component)")
    g.add_argument("--builder", help="the session builder golden (default: the newest)")
    i = sub.add_parser("identity")
    i.add_argument("--org", required=True, help="the organization's 64-hex genesis id")
    j = sub.add_parser("join")
    j.add_argument("--invitation", required=True,
                   help="the invitation code the administrator's invite screen shows")
    j.add_argument("--registry", help="the registry whose relay carries the join channel "
                                     "(default: AUTONOMY_NETWORK_REGISTRY_URL)")
    a = p.parse_args(argv)
    if a.cmd == "join":
        from tools.fleet.hostsvc import join

        rc, out = join.run(a.invitation, registry=a.registry)
        _print(out)
        return rc
    if a.cmd == "identity":
        from tools.fleet.hostsvc import identity

        try:
            _print({"ok": True, **identity.ensure().for_org(a.org).as_dict()})
        except identity.IdentityError as e:
            _print({"ok": False, "refusal": e.code, "detail": e.detail})
            return 1
        return 0
    life = Lifecycle()
    try:
        if a.cmd == "serve":
            return serve(life)
        if a.cmd == "start":
            _print({"ok": True, **life.start(
                session=a.session, golden=a.golden, vcpu=a.vcpu, mem_mib=a.mem_mib,
                session_gib=a.session_gib, session_disk_id=a.session_disk_id,
                scratch_gib=a.scratch_gib)})
        elif a.cmd == "stop":
            _print({"ok": True, **life.stop(a.session)})
        elif a.cmd == "list":
            _print({"ok": True, "vms": life.status()})
        elif a.cmd == "golden":
            from tools.fleet.hostsvc import golden_build
            recipe = sys.stdin.buffer.read()
            try:
                _print({"ok": True, **golden_build.build(
                    life, recipe, a.image_ref, name=a.name, builder=a.builder,
                    say=lambda m: print(f"hostsvc: {m}", file=sys.stderr, flush=True))})
            except golden_build.BuildFailed as e:
                if e.log_tail:
                    print(f"hostsvc: the build's last lines:\n{e.log_tail}", file=sys.stderr, flush=True)
                _print({"ok": False, "refusal": "golden-build-failed", "detail": e.detail})
                return 1
    except HostError as e:
        _print({"ok": False, "refusal": e.code, "detail": e.detail})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
