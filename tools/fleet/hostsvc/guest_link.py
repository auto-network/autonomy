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
import time
import uuid

from tools.network.idkit.canonical import canonical_json

logger = logging.getLogger(__name__)

MAX_RECORD = 256 * 1024
CONTROL_PORT, STREAM_PORT = 5000, 5001
#: How long the host waits to reach a guest, and for a control op's reply.
CONNECT_TIMEOUT_S = 3.0
OP_TIMEOUT_S = 10.0
#: How long the host waits for a guest's hello on a new control connection
#: (§6.4: each vsock call 10 s; §10.3: waiting for hello is bounded).
HELLO_TIMEOUT_S = OP_TIMEOUT_S
#: The guest's heartbeat period; three missed mark it unresponsive (§10.3, §7).
HEARTBEAT_S = 5.0
MISSED_HEARTBEATS = 3

GUEST_UNREACHABLE = "guest-unreachable"
#: The events a guest sends (contract V); any other name is not kept, so a
#: guest cannot grow the host's memory by inventing names (S2, P6).
EVENTS = ("hello", "heartbeat", "setup.exited", "harness.started", "harness.exited")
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


def _exact(sock, n: int, deadline: float | None = None) -> bytes | None:
    """*n* bytes. With *deadline* (time.monotonic()), every recv waits only
    the time left, so a guest sending a byte at a time cannot hold one record
    past it: socket.timeout then."""
    buf = bytearray()
    while len(buf) < n:
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise socket.timeout("record deadline passed")
            sock.settimeout(left)
        chunk = sock.recv(n - len(buf))
        if not chunk:
            return None
        buf += chunk
    return bytes(buf)


def read(sock, deadline: float | None = None) -> dict | None:
    """One record, or None when the guest closed or broke the framing. With
    *deadline*, the whole record (header and body) by then, else
    socket.timeout."""
    head = _exact(sock, 4, deadline)
    if head is None:
        return None
    (n,) = struct.unpack(">I", head)
    if n > MAX_RECORD:
        return None
    body = _exact(sock, n, deadline)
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

    def relay_path(self, session: str) -> str:
        """Where a guest-made connection to host port 6000 arrives: the VM's
        socket with ``_6000`` (Firecracker's hybrid vsock)."""
        rec = self.life.find(session)
        if rec is None:
            raise GuestRefused(GUEST_UNREACHABLE, f"no VM for {session}")
        return f"{rec['vsock']}_6000"

    def relay_owner(self, session: str) -> int | None:
        """The uid the VM's Firecracker runs as (30000+slot), which must be
        able to connect to its relay socket."""
        rec = self.life.find(session)
        return None if rec is None else rec.get("uid")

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

    def relay_path(self, session: str) -> str:
        """The stand-in's host side of port 6000 (``host_6000.sock``)."""
        return os.path.join(self.dirs[session], "host_6000.sock")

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
    """One VM's control connection: requests by id, events kept by name with
    the order they arrived in (``order``), and each passed to *on_event*."""

    def __init__(self, sock: socket.socket, on_event=None,
                 hello_timeout: float | None = None):
        self.sock = sock
        self.lock = threading.Lock()
        self.waiting: dict[str, list] = {}
        self.events: dict[str, dict] = {}
        self.order: dict[str, int] = {}
        self._n = 0
        self.on_event = on_event
        self.closed = threading.Event()
        #: When anything last arrived from the guest (time.monotonic()).
        self.last_heard = time.monotonic()
        sock.settimeout(HELLO_TIMEOUT_S if hello_timeout is None else hello_timeout)
        try:
            hello = read(sock)
        except OSError:          # socket.timeout included: a silent guest
            hello = None
        if not hello or hello.get("event") != "hello":
            sock.close()
            raise GuestRefused(GUEST_UNREACHABLE, "the guest did not say hello")
        sock.settimeout(None)
        self.last_heard = time.monotonic()
        self._event("hello", hello.get("body") or {})
        threading.Thread(target=self._read, name="guest-control", daemon=True).start()

    def _event(self, name: str, body: dict) -> None:
        self._n += 1
        self.events[name], self.order[name] = body, self._n
        if self.on_event is not None and name != "heartbeat":
            try:
                self.on_event(name, body)
            except Exception:
                logger.warning("guest event %s not delivered", name, exc_info=True)

    def later(self, a: str, b: str) -> bool:
        """Whether event *a* arrived after event *b* (or *b* never did)."""
        return self.order.get(a, 0) > self.order.get(b, 0)

    def _read(self):
        try:
            while True:
                rec = read(self.sock)
                if rec is None:
                    break
                self.last_heard = time.monotonic()
                if "event" in rec:
                    if rec["event"] in EVENTS and isinstance(rec.get("body") or {}, dict):
                        self._event(rec["event"], rec.get("body") or {})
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
    """One port-5001 stream: its first reply, then records until it ends.
    With *timeout*, the first reply and each later :meth:`recv` and
    :meth:`send` given one wait at most that long, else GuestRefused
    ``guest-timeout`` (a silent guest holds no caller); without it they wait
    as long as the guest takes."""

    def __init__(self, sock: socket.socket, op: str, body: dict, timeout: float | None = None):
        self.sock = sock
        self.lock = threading.Lock()
        rid = uuid.uuid4().hex
        try:
            sock.settimeout(timeout)
            sock.sendall(encode({"v": 1, "id": rid, "op": op, "body": body}))
            first = read(sock, None if timeout is None else time.monotonic() + timeout)
        except socket.timeout:
            sock.close()
            raise GuestRefused(GUEST_TIMEOUT, f"{op} not answered in {timeout:.0f}s") from None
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

    def send(self, rec: dict, timeout: float | None = None) -> None:
        with self.lock:
            if timeout is not None:
                self.sock.settimeout(timeout)
            try:
                self.sock.sendall(encode(rec))
            except socket.timeout:
                raise GuestRefused(GUEST_TIMEOUT, f"the guest took no data in {timeout:.0f}s") from None

    def recv(self, timeout: float | None = None) -> dict | None:
        try:
            return read(self.sock, None if timeout is None else time.monotonic() + timeout)
        except socket.timeout:
            raise GuestRefused(GUEST_TIMEOUT, f"no record from the guest in {timeout:.0f}s") from None
        except OSError:
            return None

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


#: How often a watched VM's control connection is tried while it is down.
WATCH_RETRY_S = 1.0


class GuestLinks:
    """Every VM's control connection, opened on first use (or kept open by
    :meth:`watch`), replaced when it breaks (a VM's reboot is a new boot id
    and a new hello). *on_event(session, name, body)* receives each guest
    event but heartbeats."""

    def __init__(self, connector, on_event=None, *, heartbeat_s: float = HEARTBEAT_S):
        self.connector = connector
        self.on_event = on_event
        #: Guards the dictionaries only; never held across guest I/O (§6.4).
        self.lock = threading.Lock()
        #: One lock per session for opening its control connection, so one
        #: silent guest delays only its own session's calls (S1, P6).
        self.opening: dict[str, threading.Lock] = {}
        self.controls: dict[str, Control] = {}
        self.watched: dict[str, threading.Event] = {}
        #: Bumped by forget(): a connection opened before it is not kept.
        self.generation: dict[str, int] = {}
        self.silent_after = heartbeat_s * MISSED_HEARTBEATS

    def control(self, session: str) -> Control:
        with self.lock:
            opening = self.opening.setdefault(session, threading.Lock())
            generation = self.generation.get(session, 0)
        with opening:
            ctl = self.controls.get(session)
            if ctl is None or ctl.closed.is_set():
                handler = None if self.on_event is None else (
                    lambda name, body, _s=session: self.on_event(_s, name, body))
                ctl = Control(self.connector.connect(session, CONTROL_PORT), handler)
                with self.lock:
                    forgotten = self.generation.get(session, 0) != generation
                    if not forgotten:
                        self.controls[session] = ctl
                if forgotten:
                    # forget() ran while this hello was awaited.
                    ctl.sock.close()
                    raise GuestRefused(GUEST_UNREACHABLE, f"{session} was forgotten")
            return ctl

    def silent_since(self, session: str) -> float | None:
        """When an open control connection last heard from its guest, if
        that was three heartbeats ago or more (the guest is unresponsive,
        §10.3); None while it answers, or when no connection is open."""
        ctl = self.peek(session)
        if ctl is None or time.monotonic() - ctl.last_heard < self.silent_after:
            return None
        return ctl.last_heard

    def peek(self, session: str) -> Control | None:
        """The VM's control connection if one is open; never connects."""
        ctl = self.controls.get(session)
        return None if ctl is None or ctl.closed.is_set() else ctl

    def watch(self, session: str) -> None:
        """Keep *session*'s control connection open from now on, so its
        hello and events arrive without a request asking (until
        :meth:`forget`)."""
        with self.lock:
            if session in self.watched:
                return
            stop = self.watched[session] = threading.Event()

        def loop():
            while not stop.is_set():
                try:
                    ctl = self.control(session)
                except GuestRefused:
                    stop.wait(WATCH_RETRY_S)
                    continue
                while not stop.is_set() and not ctl.closed.wait(WATCH_RETRY_S):
                    pass
                # A guest that says hello and closes is not reconnected at
                # once: one connection (and reader thread) per retry period.
                stop.wait(WATCH_RETRY_S)

        threading.Thread(target=loop, name=f"guest-watch-{session}", daemon=True).start()

    def request(self, session: str, op: str, body: dict, timeout: float = OP_TIMEOUT_S) -> dict:
        if self.silent_since(session) is not None:
            # §7 "Guest stops answering": input refused with guest-unreachable.
            raise GuestRefused(GUEST_UNREACHABLE, f"{session}'s guest has missed "
                               f"{MISSED_HEARTBEATS} heartbeats")
        return self.control(session).request(op, body, timeout)

    def stream(self, session: str, op: str, body: dict, timeout: float | None = None) -> Stream:
        return Stream(self.connector.connect(session, STREAM_PORT), op, body, timeout)

    def forget(self, session: str) -> None:
        with self.lock:
            stop = self.watched.pop(session, None)
            ctl = self.controls.pop(session, None)
            self.generation[session] = self.generation.get(session, 0) + 1
        if stop is not None:
            stop.set()
        if ctl is not None:
            try:
                ctl.sock.close()
            except OSError:
                pass
