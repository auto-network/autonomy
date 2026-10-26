"""Run one command inside a test node's guest, with environment variables.

Runs on the SJC Firecracker host as root, started by tools/fleet/acceptance/run
over SSH. It reads one JSON request from stdin, {"idx", "argv", "env",
"timeout"}, and forwards argv and env to the guest's fc-guest-agent over the
VM's vsock socket (the protocol bin/fc-exec speaks, plus the agent's "env"
field). Secrets travel only in env, from the runner's stdin through SSH and
vsock into the guest process: never in an argv, a file, or a log on the host.
Output is streamed back; the exit code is the command's (255: agent
unreachable).
"""
import json
import socket
import sys

SENTINEL = b"\n\0FCEXIT "


def main():
    req = json.loads(sys.stdin.readline())
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(5)
    try:
        s.connect(f"/srv/jailer/firecracker/vm{int(req['idx'])}/root/v.sock")
        s.sendall(b"CONNECT 5000\n")
        hello = b""
        while not hello.endswith(b"\n"):
            b = s.recv(1)
            if not b:
                raise ConnectionError("vsock closed")
            hello += b
        if not hello.startswith(b"OK "):
            raise ConnectionError(hello.decode(errors="replace").strip())
    except (OSError, ConnectionError) as e:
        print(f"hostrelay: vm{req['idx']} agent unreachable: {e}", file=sys.stderr)
        return 255
    s.settimeout(req.get("timeout") or 900)
    s.sendall(json.dumps({"argv": req["argv"], "env": req.get("env") or {}}).encode() + b"\n")
    out, buf = sys.stdout.buffer, b""
    while True:
        chunk = s.recv(65536)
        if not chunk:
            out.write(buf)
            print("hostrelay: connection ended without an exit code", file=sys.stderr)
            return 255
        buf += chunk
        i = buf.find(SENTINEL)
        if i >= 0:
            if buf.endswith(b"\n"):
                out.write(buf[:i])
                out.flush()
                return int(buf[i + len(SENTINEL):].strip())
            continue
        keep = len(SENTINEL) + 8
        if len(buf) > keep:
            out.write(buf[:-keep])
            out.flush()
            buf = buf[-keep:]


sys.exit(main())
