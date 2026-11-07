"""The session relay's sending half (bead auto-6mvel, C5; design
graph://11b8d0f1-4b0 §3.3, §10.5 Contract R, register P2 P8).

Inside a session VM, ``GRAPH_API`` is the guest agent's ``127.0.0.1:8080``,
which forwards each connection unread over vsock port 6000. A guest-made
connection to host port 6000 arrives on that VM's own Unix socket (the jail's
``v.sock_6000``), so the socket it arrives on is the VM, and the VM's record
names its grant: identity is the channel, never anything the guest sends.

For each HTTP request on that connection the host service:

1. refuses a session that is stopped or holds no verifiable grant;
2. keeps only the headers a remote API call carries
   (``remote_api.REQUEST_HEADERS``: content type, accept, range), so the
   guest's Authorization, Cookie and X-Autonomy-* go nowhere;
3. forwards it to the grant's ``dashboard_machine_pub`` as the
   session-control ``api`` op with ``relayed_session {grant_id}`` in the
   envelope, which the member's dashboard accepts (D3, session_relay);
4. streams the reply back as HTTP/1.1 chunked, so long polls work.

With the dashboard unreachable the request is answered at once, 503
``{"refusal": "dashboard-unreachable", "since": ...}``, within a second
(P8): a transport refusal answers immediately, and a reachability probe
bounded at one second (remembered while it succeeds) catches a peer that is
connected but not answering, without bounding a long poll's own wait.

The host's part is transport, not interpretation: the request line and
headers are read with the standard library's HTTP header parser
(``http.client.parse_headers``, P1), the body by its Content-Length or
chunked framing, and nothing else of the request is looked at.
"""

from __future__ import annotations

import asyncio
import http.client
import io
import json
import logging
import os
import time

from tools.dashboard import remote_api
from tools.network import session_grant

logger = logging.getLogger(__name__)

#: The longest wait for the dashboard to show it is there (P8: 1 s).
REACHABLE_TIMEOUT_S = 1.0
#: How long a successful probe stands for the dashboard being reachable.
REACHABLE_TTL_S = 5.0
#: How long the reply record may take: a long poll holds it (``wait=55``,
#: ``graph vault read --wait 300``), so it is bounded only generously.
REPLY_TIMEOUT_S = 900.0

UNREACHABLE = "dashboard-unreachable"
NO_GRANT = "relay-no-grant"
STOPPED = "relay-session-stopped"
#: Refusals that mean the dashboard could not be reached (the transport's
#: own), as opposed to the dashboard's answer.
TRANSPORT_REFUSALS = frozenset({
    "unknown-machine", "connector-call-failed", "handshake-timeout", "reply-timeout",
    "reply-lost", "peer-unreachable", "not-connected",
})


def _transport_refusal(record: dict) -> bool:
    return record.get("at") == "local" or record.get("refusal") in TRANSPORT_REFUSALS


async def default_forward(machine_pub: str, payload: dict, request_body=None):
    """The dashboard's own session-control client: ``(record, rest)``."""
    from tools.dashboard import session_control_client

    return await session_control_client.request_streamed(
        machine_pub, "api", payload, timeout=REPLY_TIMEOUT_S, request_body=request_body)


class Relay:
    """Every session VM's relay listener, and the requests on them."""

    def __init__(self, service, connector, *, forward=default_forward, probe=None):
        self.service = service
        self.connector = connector
        self.forward = forward
        self.probe = probe if probe is not None else self._probe
        self.servers: dict[str, asyncio.AbstractServer] = {}
        self.reachable_at: dict[str, float] = {}
        self.unreachable_since: dict[str, float] = {}

    # ---- listeners ---------------------------------------------------------
    async def open(self, session: str) -> None:
        """Listen on *session*'s VM relay socket (until :meth:`close`)."""
        if session in self.servers:
            return
        path = self.connector.relay_path(session)
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        self.servers[session] = await asyncio.start_unix_server(
            lambda r, w: self._connection(session, r, w), path=path)

    async def close(self, session: str) -> None:
        server = self.servers.pop(session, None)
        if server is not None:
            server.close()
            await server.wait_closed()

    # ---- reachability (P8) ---------------------------------------------------
    async def _probe(self, machine_pub: str) -> bool:
        """Whether the dashboard answers at all: any reply from it, even a
        refusal of the probe itself, shows it is there."""
        payload = {"method": "GET", "path": "/api/relay/reachable", "query": "", "headers": {}}
        try:
            record, rest = await asyncio.wait_for(
                self.forward(machine_pub, payload, None), REACHABLE_TIMEOUT_S)
        except asyncio.TimeoutError:
            return False
        if rest is not None:
            await rest.cancel()
        return not _transport_refusal(record)

    async def _reachable(self, machine_pub: str) -> bool:
        if time.monotonic() - self.reachable_at.get(machine_pub, -1e9) < REACHABLE_TTL_S:
            return True
        try:
            ok = await asyncio.wait_for(self.probe(machine_pub), REACHABLE_TIMEOUT_S)
        except asyncio.TimeoutError:
            ok = False
        if ok:
            self.reachable_at[machine_pub] = time.monotonic()
            self.unreachable_since.pop(machine_pub, None)
        else:
            self.reachable_at.pop(machine_pub, None)
            self.unreachable_since.setdefault(machine_pub, time.time())
        return ok

    # ---- one connection, one or more requests ------------------------------
    async def _connection(self, session: str, reader, writer) -> None:
        try:
            while True:
                request = await _read_request(reader)
                if request is None:
                    break
                keep = await self._request(session, request, writer)
                if not keep:
                    break
        except (asyncio.IncompleteReadError, ConnectionError, ValueError) as exc:
            logger.debug("relay %s: connection ended: %s", session, exc)
        finally:
            writer.close()

    async def _request(self, session: str, request: dict, writer) -> bool:
        keep = request["keep_alive"]
        record = self.service.session(session)
        if record is None:
            await _write_json(writer, 403, {"refusal": NO_GRANT,
                                            "error": "this VM has no session grant here"}, keep)
            return keep
        if record.get("stopped"):
            await _write_json(writer, 409, {"refusal": STOPPED,
                                            "error": f"{session} is stopped"}, keep)
            return keep
        try:
            grant = session_grant.verify(record["grant"],
                                         host_machine_pub=self.service.host_machine_pub,
                                         check_expiry=False)
        except session_grant.GrantRefused as exc:
            await _write_json(writer, 403, {"refusal": exc.code, "error": exc.detail}, keep)
            return keep
        dashboard = grant["dashboard_machine_pub"]
        if not await self._reachable(dashboard):
            await self._unreachable(writer, dashboard, keep)
            return keep
        payload = {
            "method": request["method"], "path": request["path"], "query": request["query"],
            "headers": {k: v for k, v in request["headers"].items()
                        if k.lower() in remote_api.REQUEST_HEADERS},
            "relayed_session": {"grant_id": grant["grant_id"]},
        }
        started = time.monotonic()
        reply, rest = await self.forward(dashboard, payload, request["body"] or None)
        if not reply.get("ok") or rest is None:
            if rest is not None:
                await rest.cancel()
            if _transport_refusal(reply):
                self.reachable_at.pop(dashboard, None)
                self.unreachable_since.setdefault(dashboard, time.time())
                await self._unreachable(writer, dashboard, keep)
            else:
                # The dashboard's own refusal of the relayed call (D3).
                await _write_json(writer, 502 if reply.get("refusal") else 500, {
                    "refusal": reply.get("refusal"), "error": reply.get("detail") or ""}, keep)
            return keep
        result = reply.get("result") or {}
        status = int(result.get("status") or 502)
        head = [f"HTTP/1.1 {status} {http.client.responses.get(status, 'Status')}"]
        for name, value in (result.get("headers") or {}).items():
            if name.lower() in remote_api.RESPONSE_HEADERS:
                head.append(f"{name}: {value}")
        head += ["Transfer-Encoding: chunked",
                 f"Connection: {'keep-alive' if keep else 'close'}", "", ""]
        writer.write("\r\n".join(head).encode("latin-1"))
        try:
            async for piece, _end in rest:
                if piece:
                    writer.write(b"%x\r\n%s\r\n" % (len(piece), piece))
                    await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            await rest.cancel()
            raise
        writer.write(b"0\r\n\r\n")
        await writer.drain()
        logger.info("relay %s %s %s -> %s in %.2fs", session, request["method"], request["path"],
                    status, time.monotonic() - started)
        return keep

    async def _unreachable(self, writer, dashboard: str, keep: bool) -> None:
        since = self.unreachable_since.get(dashboard, time.time())
        await _write_json(writer, 503, {
            "refusal": UNREACHABLE, "error": "the session's dashboard is not answering",
            "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since))}, keep)


async def _read_request(reader) -> dict | None:
    """One HTTP/1.1 request, or None at a clean end of the connection."""
    try:
        head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.IncompleteReadError as exc:
        if not exc.partial.strip():
            return None
        raise
    line, _, rest = head.partition(b"\r\n")
    parts = line.decode("latin-1").split()
    if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
        raise ValueError("not an HTTP/1 request line")
    method, target, version = parts
    headers = http.client.parse_headers(io.BytesIO(rest))
    path, _, query = target.partition("?")
    if not path.startswith("/"):
        raise ValueError("the request target is not a path")
    if "chunked" in (headers.get("transfer-encoding") or "").lower():
        body = bytearray()
        while True:
            size_line = await reader.readuntil(b"\r\n")
            size = int(size_line.split(b";", 1)[0].strip() or b"0", 16)
            if size == 0:
                await reader.readuntil(b"\r\n")     # (no trailers are sent)
                break
            body += await reader.readexactly(size)
            await reader.readexactly(2)
        body = bytes(body)
    else:
        body = await reader.readexactly(int(headers.get("content-length") or 0))
    connection = (headers.get("connection") or "").lower()
    keep_alive = connection != "close" and (version == "HTTP/1.1" or connection == "keep-alive")
    return {"method": method.upper(), "path": path, "query": query,
            "headers": {k.lower(): v for k, v in headers.items()},
            "body": body, "keep_alive": keep_alive}


async def _write_json(writer, status: int, body: dict, keep: bool) -> None:
    data = json.dumps(body).encode()
    writer.write((f"HTTP/1.1 {status} {http.client.responses.get(status, 'Status')}\r\n"
                  "Content-Type: application/json\r\n"
                  f"Content-Length: {len(data)}\r\n"
                  f"Connection: {'keep-alive' if keep else 'close'}\r\n\r\n").encode("latin-1")
                 + data)
    await writer.drain()
