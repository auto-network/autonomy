"""The host service's entry point (milestone 1: one process in a root container).

    python3 -m tools.fleet.hostsvc serve      container main: network rules, report VMs found, stay up
    python3 -m tools.fleet.hostsvc start --session S --golden G --session-disk-id UUID
                                         [--vcpu N] [--mem-mib M] [--session-gib G] [--scratch-gib G]
    python3 -m tools.fleet.hostsvc stop --session S
    python3 -m tools.fleet.hostsvc list
    python3 -m tools.fleet.hostsvc stray      artifacts no state file accounts for

start/stop/list print one JSON object; a refusal prints {"ok": false, "refusal", "detail"}
and exits 1. The session API (work breakdown C1) calls the same Lifecycle.
"""
import argparse
import json
import signal
import subprocess
import sys
import time

from tools.fleet.hostsvc.vmlife import KERNEL_DEFAULT, HostError, Lifecycle


def _print(obj):
    print(json.dumps(obj, sort_keys=True), flush=True)


def serve(life: Lifecycle) -> int:
    r = subprocess.run(["fc-net-up"], capture_output=True, text=True)
    print(f"hostsvc: fc-net-up rc={r.returncode} {r.stdout.strip()} {r.stderr.strip()}", flush=True)
    if r.returncode != 0:
        return 1
    for v in life.status():
        print(f"hostsvc: found {v['vmid']} session={v['session']} running={v['running']} "
              f"pid={v['firecracker_pid']}", flush=True)
    for s in life.stray():
        print(f"hostsvc: stray {s}", flush=True)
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
    s.add_argument("--kernel", default=KERNEL_DEFAULT)
    t = sub.add_parser("stop")
    t.add_argument("--session", required=True)
    sub.add_parser("list")
    sub.add_parser("stray")
    a = p.parse_args(argv)
    life = Lifecycle()
    try:
        if a.cmd == "serve":
            return serve(life)
        if a.cmd == "start":
            _print({"ok": True, **life.start(
                session=a.session, golden=a.golden, vcpu=a.vcpu, mem_mib=a.mem_mib,
                session_gib=a.session_gib, session_disk_id=a.session_disk_id,
                scratch_gib=a.scratch_gib, kernel=a.kernel)})
        elif a.cmd == "stop":
            _print({"ok": True, **life.stop(a.session)})
        elif a.cmd == "list":
            _print({"ok": True, "vms": life.status()})
        elif a.cmd == "stray":
            _print({"ok": True, "stray": life.stray()})
    except HostError as e:
        _print({"ok": False, "refusal": e.code, "detail": e.detail})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
