"""Session-VM checks for the milestone 1 demonstration (bead auto-qkipf items 3
and 5), run by the host service's own code inside its container:

    docker exec -i autonomy-hostsvc python3 -m tools.fleet.hostsvc.acceptance_vm \
        --golden autonomy-developer < startup.sh

3. The workspace's setup script (stdin; the Developer workspace's
   startup_script) runs in a session VM through the guest agent's setup.run,
   as the image's user: it exits 0, the guest has exactly one dockerd, a
   container runs, and the guest agent still answers.
5. A file written in /workspace/output one second before a kill
   (SessionService.kill: the guest's shutdown, then the teardown) is on the
   session disk, with the same content, when a new VM starts on it.

Prints PASS/FAIL lines and exits non-zero on any failure. The VMs and the
session disk are removed at the end.
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import sys
import tempfile
import time
import uuid

from tools.fleet.hostsvc import guest_link, session_api
from tools.fleet.hostsvc.vmlife import DISK_ROOT, Lifecycle

FAILS = []


def ok(msg):
    print(f"PASS {msg}", flush=True)


def bad(msg):
    print(f"FAIL {msg}", flush=True)
    FAILS.append(msg)


def wait_control(links, session, timeout=120):
    end = time.time() + timeout
    while True:
        try:
            return links.control(session)
        except guest_link.GuestRefused:
            if time.time() > end:
                raise
            time.sleep(0.5)


def exec_out(links, session, script, timeout=120) -> tuple[int, str]:
    """A command as root through the guest agent's one-shot exec (port 5005)."""
    sock = links.connector.connect(session, 5005)
    sock.settimeout(timeout)
    sock.sendall(json.dumps({"argv": ["sh", "-c", script]}).encode() + b"\n")
    data = b""
    while True:
        chunk = sock.recv(65536)
        if not chunk:
            break
        data += chunk
    sock.close()
    out, _, code = data.rpartition(b"\n\0FCEXIT ")
    return (int(code.strip() or 255), out.decode(errors="replace"))


def put(links, session, path, data: bytes):
    stream = links.stream(session, "files.put", {"path": path, "mode": 0o755, "size": len(data)})
    try:
        stream.send({"data_b64": base64.b64encode(data).decode()})
        stream.send({"end": True})
        done = stream.recv()
    finally:
        stream.close()
    if not done or not done.get("ok"):
        raise RuntimeError(f"files.put {path}: {done}")


def start(life, session, golden, disk, vcpu, mem):
    return life.start(session=session, golden=golden, vcpu=vcpu, mem_mib=mem,
                      session_gib=8, session_disk_id=disk, scratch_gib=16)


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--golden", required=True)
    p.add_argument("--vcpu", type=int, default=16)
    p.add_argument("--mem-mib", type=int, default=16384)
    a = p.parse_args(argv)
    # The host service's own log lines (the kill's guest shutdown among them).
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="   log: %(name)s: %(message)s")
    startup = sys.stdin.buffer.read()
    life = Lifecycle()
    links = guest_link.GuestLinks(guest_link.VsockConnector(life))
    session, disk = f"acc-vm-{uuid.uuid4().hex[:8]}", str(uuid.uuid4())
    service = session_api.SessionService(life, host_machine_pub="00" * 32,
                                         state_dir=tempfile.mkdtemp(), capacity=None)
    print(f"== session VM {session} from {a.golden} at {a.vcpu} vCPU / {a.mem_mib} MiB", flush=True)
    try:
        rec = start(life, session, a.golden, disk, a.vcpu, a.mem_mib)
        control = wait_control(links, session)
        print(f"   {rec['vmid']}: hello {control.events.get('hello')}", flush=True)

        print("== 3. the workspace's setup script, through setup.run as the image's user", flush=True)
        put(links, session, "/workspace/output/startup.sh", startup)
        seen = control.order.get("setup.exited", 0)
        links.request(session, "setup.run", {"argv": ["/workspace/output/startup.sh"]})
        end = time.time() + 300
        while control.order.get("setup.exited", 0) <= seen and time.time() < end:
            time.sleep(1)
        exited = control.events.get("setup.exited") or {}
        print("   setup log tail:\n" + "\n".join("     " + l for l in (exited.get("log_tail") or "").splitlines()), flush=True)
        (ok if exited.get("code") == 0 else bad)(f"the setup script exited {exited.get('code')}")
        _, n = exec_out(links, session, "cat /proc/[0-9]*/comm 2>/dev/null | grep -cx dockerd")
        (ok if n.strip() == "1" else bad)(f"exactly one dockerd in the guest (found {n.strip()})")
        code, out = exec_out(links, session,
                             "runuser -u $(python3 -c \"import json;print(json.load(open('/etc/autonomy-fc/session-user.json'))['user'])\") "
                             "-- docker run --rm busybox:1.36 echo container-ran", timeout=300)
        (ok if "container-ran" in out else bad)(f"a container runs as the session user (rc={code})")
        code, _ = exec_out(links, session, "true")
        (ok if code == 0 else bad)("the guest agent still answers")

        print("== 5. a file written one second before kill is on the session disk at the next start", flush=True)
        mark = uuid.uuid4().hex
        exec_out(links, session, f"echo {mark} > /workspace/output/before-kill")   # no sync
        time.sleep(1)
        status, body = service.kill(session, guests=links)
        links.forget(session)
        print(f"   kill: {status} {body}", flush=True)
        (ok if status == 200 else bad)("kill answered 200")
        start(life, session, a.golden, disk, a.vcpu, a.mem_mib)
        wait_control(links, session)
        _, got = exec_out(links, session, "cat /workspace/output/before-kill")
        (ok if got.strip() == mark else bad)(f"the file written before kill is there ({got.strip()[:32]!r})")
    finally:
        links.forget(session)
        try:
            life.stop(session)
        except Exception as exc:   # noqa: BLE001 - report and go on cleaning
            print(f"   stop: {exc}", flush=True)
        life.run(["zfs", "destroy", f"{DISK_ROOT}/{disk}"], check=False)
    print(f"== {'ALL PASS' if not FAILS else f'{len(FAILS)} FAILED'}", flush=True)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
