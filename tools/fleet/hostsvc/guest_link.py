"""The host service's side of Contract V (design graph://11b8d0f1-4b0 §3.2,
§10.3): the connection to each session VM's guest agent.

* Port 5000, control: one connection per VM, opened on first use and kept.
  The guest speaks first (``hello {boot_id, agent_version, guest_pub}``);
  requests ``{v, id, op, body}`` are answered by id; events (heartbeat,
  harness.started, ...) are kept as the latest of each name for C3's event
  stream.
* Port 5001, streams: one connection per stream (term.attach,
  transcript.follow, files.get/put), its first record the request.

Framing is the guest's: a 4-byte big-endian length, then JSON; senders encode
with canonical JSON, receivers decode with ``json.loads``; a record over 256
KiB, or one that does not parse, closes the connection (P1: the length cap
and the JSON parser are all the host reads from a guest).

The transport is the VM's vsock Unix socket in its jail, reached with
Firecracker's ``CONNECT <port>`` handshake (:class:`VsockConnector`); tests use
the guest agent's own Unix-socket stand-in (:class:`UnixDirConnector`).
"""

from __future__ import annotations

import json
import logging
import os
import socket
import struct
import threading
import uuid

from tools.network.idkit.canonical import canonical_json

logger = logging.getLogger(__name__)

MAX_RECORD = 256 * 1024
CONTROL_PORT, STREAM_PORT = 5000, 5001
#: How long the host waits to reach a guest, and for a control op's reply.
CONNECT_TIMEOUT_S = 3.0
OP_TIMEOUT_S = 10.0

GUEST_UNREACHABLE = "guest-unreachable"
GUEST_TIMEOUT = "guest-timeout"


class GuestRefused(Exception):
    """The guest refused an op, or could not be reached: ``code`` is typed."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def encode(rec: dict) -> bytes:
    body = canonical_json(rec)
    if len(body) > MAX_RECORD:
        raise ValueError("record exceeds 256 KiB")
    return struct.pack(">I", len(body)) + body


def _exact(sock, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def read(sock) -> dict | None:
    """One record, or None when the guest closed or broke the framing."""
    head = _exact(sock, 4)
    if head is None:
        return None
    (n,) = struct.unpack(">I", head)
    if n > MAX_RECORD:
        return None
    body = _exact(sock, n)
    if body is None:
        return None
    try:
        rec = json.loads(body)
    except ValueError:
        return None
    return rec if isinstance(rec, dict) else None


class VsockConnector:
    """A port on a VM, through Firecracker's hybrid vsock: the VM's Unix
    socket (its jail's ``v.sock``, from the skeleton's record) and
    ``CONNECT <port>``, answered ``OK <n>``."""

    def __init__(self, life):
        self.life = life

    def connect(self, session: str, port: int) -> socket.socket:
        rec = self.life.find(session)
        if rec is None:
            raise GuestRefused(GUEST_UNREACHABLE, f"no VM for {session}")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(CONNECT_TIMEOUT_S)
        try:
            sock.connect(rec["vsock"])
            sock.sendall(f"CONNECT {port}\n".encode())
            line = b""
            while not line.endswith(b"\n"):
                b = sock.recv(1)
                if not b or len(line) > 64:
                    raise ConnectionError("vsock handshake ended")
                line += b
            if not line.startswith(b"OK "):
                raise ConnectionError(line.decode(errors="replace").strip())
        except (OSError, ConnectionError) as exc:
            sock.close()
            raise GuestRefused(GUEST_UNREACHABLE, f"{session} port {port}: {exc}") from None
        sock.settimeout(None)
        return sock


class UnixDirConnector:
    """The guest agent's test stand-in for vsock: port P is ``<dir>/P.sock``
    (``FC_GUEST_VSOCK_DIR``). *dirs* maps a session to its directory."""

    def __init__(self, dirs: dict[str, str]):
        self.dirs = dirs

    def connect(self, session: str, port: int) -> socket.socket:
        where = self.dirs.get(session)
        if where is None:
            raise GuestRefused(GUEST_UNREACHABLE, f"no VM for {session}")
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(CONNECT_TIMEOUT_S)
        try:
            sock.connect(os.path.join(where, f"{port}.sock"))
        except OSError as exc:
            sock.close()
            raise GuestRefused(GUEST_UNREACHABLE, f"{session} port {port}: {exc}") from None
        sock.settimeout(None)
        return sock


class Control:
    """One VM's control connection: requests by id, events kept by name."""

    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.lock = threading.Lock()
        self.waiting: dict[str, list] = {}
        self.events: dict[str, dict] = {}
        self.closed = threading.Event()
        hello = read(sock)
        if not hello or hello.get("event") != "hello":
            sock.close()
            raise GuestRefused(GUEST_UNREACHABLE, "the guest did not say hello")
        self.events["hello"] = hello.get("body") or {}
        threading.Thread(target=self._read, name="guest-control", daemon=True).start()

    def _read(self):
        try:
            while True:
                rec = read(self.sock)
                if rec is None:
                    break
                if "event" in rec:
                    self.events[str(rec["event"])] = rec.get("body") or {}
                    continue
                slot = self.waiting.get(str(rec.get("id")))
                if slot is not None:
                    slot.append(rec)
                    slot[0].set()
        except OSError:
            pass
        finally:
            self.closed.set()
            for slot in list(self.waiting.values()):
                slot[0].set()
            try:
                self.sock.close()
            except OSError:
                pass

    def request(self, op: str, body: dict, timeout: float = OP_TIMEOUT_S) -> dict:
        rid = uuid.uuid4().hex
        slot = [threading.Event()]
        self.waiting[rid] = slot
        try:
            with self.lock:
                self.sock.sendall(encode({"v": 1, "id": rid, "op": op, "body": body}))
            if not slot[0].wait(timeout):
                raise GuestRefused(GUEST_TIMEOUT, f"{op} not answered in {timeout:.0f}s")
        except OSError as exc:
            raise GuestRefused(GUEST_UNREACHABLE, f"{op}: {exc}") from None
        finally:
            self.waiting.pop(rid, None)
        if len(slot) < 2:
            raise GuestRefused(GUEST_UNREACHABLE, f"{op}: the guest went away")
        reply = slot[1]
        if not reply.get("ok"):
            raise GuestRefused(str(reply.get("refusal") or "guest-refused"),
                               str(reply.get("detail") or ""))
        return reply.get("result") or {}


class Stream:
    """One port-5001 stream: its first reply, then records until it ends."""

    def __init__(self, sock: socket.socket, op: str, body: dict):
        self.sock = sock
        self.lock = threading.Lock()
        rid = uuid.uuid4().hex
        try:
            sock.sendall(encode({"v": 1, "id": rid, "op": op, "body": body}))
            first = read(sock)
        except OSError as exc:
            sock.close()
            raise GuestRefused(GUEST_UNREACHABLE, f"{op}: {exc}") from None
        if first is None:
            sock.close()
            raise GuestRefused(GUEST_UNREACHABLE, f"{op}: the guest closed the stream")
        if not first.get("ok"):
            sock.close()
            raise GuestRefused(str(first.get("refusal") or "guest-refused"),
                               str(first.get("detail") or ""))
        self.result = first.get("result") or {}

    def send(self, rec: dict) -> None:
        with self.lock:
            self.sock.sendall(encode(rec))

    def recv(self) -> dict | None:
        try:
            return read(self.sock)
        except OSError:
            return None

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


class GuestLinks:
    """Every VM's control connection, opened on first use, replaced when it
    breaks (a VM's reboot is a new boot id and a new hello)."""

    def __init__(self, connector):
        self.connector = connector
        self.lock = threading.Lock()
        self.controls: dict[str, Control] = {}

    def control(self, session: str) -> Control:
        with self.lock:
            ctl = self.controls.get(session)
            if ctl is None or ctl.closed.is_set():
                ctl = Control(self.connector.connect(session, CONTROL_PORT))
                self.controls[session] = ctl
            return ctl

    def request(self, session: str, op: str, body: dict, timeout: float = OP_TIMEOUT_S) -> dict:
        return self.control(session).request(op, body, timeout)

    def stream(self, session: str, op: str, body: dict) -> Stream:
        return Stream(self.connector.connect(session, STREAM_PORT), op, body)

    def forget(self, session: str) -> None:
        with self.lock:
            ctl = self.controls.pop(session, None)
        if ctl is not None:
            try:
                ctl.sock.close()
            except OSError:
                pass
