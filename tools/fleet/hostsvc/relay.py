"""The session relay's sending half (bead auto-6mvel, C5; design
graph://11b8d0f1-4b0 §3.3, §10.5 Contract R, register P2 P8).

Inside a session VM, ``GRAPH_API`` is the guest agent's ``127.0.0.1:8080``,
which forwards each connection unread over vsock port 6000. A guest-made
connection to host port 6000 arrives on that VM's own Unix socket (the jail's
``v.sock_6000``), so the socket it arrives on is the VM, and the VM's record
names its grant: identity is the channel, never anything the guest sends.

For each HTTP request on that connection the host service:

1. refuses a session whose grant was revoked, that is stopped, or that
   holds no verifiable grant;
2. keeps only the headers a remote API call carries
   (``remote_api.REQUEST_HEADERS``: content type, accept, range), so the
   guest's Authorization, Cookie and X-Autonomy-* go nowhere;
3. forwards it, in the session's organization's scope, to the member the
   grant names at the dashboard it names (its serving key there) as the
   ``api`` op with ``relayed_session {grant_id}`` in the envelope, which the
   member's dashboard accepts only from this host (auto-yhsbs.5,
   session_relay);
4. streams the reply back as HTTP/1.1 chunked, so long polls work.

With the dashboard unreachable the transport refuses at once, and the VM
gets 503 ``{"refusal": "dashboard-unreachable", "since": ...}`` (§3.3, P8);
a long poll's own wait is not bounded.

The host's part is transport, not interpretation. The whole request, its
line, headers and body framing (Content-Length or chunked), is read by an
established HTTP/1.1 parser, h11 (register P1), and the reply written
through it; nothing of the request is parsed here. The body is streamed to
the dashboard as it arrives, never held whole (§10.1 large bodies), and
what a guest can make the host hold is bounded (§6.4, P6): at most
:data:`MAX_CONNECTIONS` connections per VM, a request head of at most
:data:`MAX_HEAD` bytes (plus one read), and :data:`IDLE_S` seconds of silence while a
request is awaited or read. The path reaches the dashboard percent-decoded,
as a local request's ``scope["path"]`` does.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import logging
import os
import time
from urllib.parse import unquote

import h11

from tools.dashboard import remote_api
from tools.network import session_grant
from tools.fleet.hostsvc.session_api import GRANT_REVOKED, RecordUnreadable

logger = logging.getLogger(__name__)

UNREACHABLE = "dashboard-unreachable"
#: The transport's refusal while this host's own tunnel is not up, and how
#: long a call waits for it (no byte of the call sent meanwhile).
TUNNEL_DOWN = "own-tunnel-down"
TUNNEL_WAIT_S = 30.0
#: The dashboard answered, but its organization link has not (re)admitted
#: this host yet: what a relayed call meets for the seconds a dashboard takes
#: to reload (Home, 2026-12-01: ~20 s of "the peer was not admitted by this
#: organization's hello" right after a merge). The refusal is decided at
#: admission, before any handler, so the call waits for it as for
#: TUNNEL_DOWN; past the wait the VM gets 503 with this refusal and a reason a
#: reader can act on, not 502 and the link's internal wording.
NOT_ADMITTING = "dashboard-not-admitting"
ADMISSION_REFUSALS = frozenset({
    "member-message-unarmed",            # the dashboard process is not armed yet
    "member-message-no-org-channel",     # it holds no channel for the organization yet
    "member-message-not-org-admitted",   # this link was not admitted by the org hello
    "member-message-not-a-member",       # this host is not (yet) admitted on it
})
NO_GRANT = "relay-no-grant"
STOPPED = "relay-session-stopped"

#: Connections one VM may hold open at once: the dashboard's own bound on
#: calls in flight through its connector (session_control's InboundBroker,
#: 64), so one VM cannot hold more than its dashboard would take.
MAX_CONNECTIONS = 64
#: The largest request head (line and headers): asyncio's stream limit,
#: what the relay accepted before.
MAX_HEAD = 64 * 1024
#: Silence while a request is awaited or its body read, before the
#: connection is closed: a fleet call's default deadline (§6.4, 30 s).
IDLE_S = 30.0
#: Bytes read from the socket at once: well under MAX_HEAD, since h11
#: measures only a head still incomplete (so a head is refused within one
#: read of MAX_HEAD).
READ_CHUNK = 16 * 1024


def _transport_refusal(record: dict) -> bool:
    """Whether a refusal says the dashboard could not be reached, as the
    remote view classifies session-control failures (its ``unreachable``
    and ``timeout`` states), rather than being the dashboard's answer."""
    from tools.dashboard import remote_view

    return remote_view.refusal_state(record.get("refusal"), record.get("detail")) in (
        "unreachable", "timeout")


#: The forward's refusal when no organization channel reaches the session's
#: dashboard: a transport refusal (remote_view's "unreachable"), so the VM
#: gets its 503 dashboard-unreachable at once (§3.3, P8).
NO_CHANNEL = "connector-refused-request"


async def no_channel(grant: dict, payload: dict, request_body=None):
    """The forward of a host service that serves no organization channel:
    every relayed call is refused as unreachable. There is no personal-fleet
    path to a dashboard (auto-yhsbs.5)."""
    from tools.network import session_control as sc

    return sc.refusal(NO_CHANNEL, "this host has no channel to the session's organization",
                      at="local"), None


class Relay:
    """Every session VM's relay listener, and the requests on them."""

    def __init__(self, service, connector, *, forward=no_channel):
        #: ``forward(grant, payload, request_body) -> (record, rest)``: the
        #: call to the grant's member's dashboard in its organization's
        #: scope (org_serving.HostOrgServing.forward when served).
        self.service = service
        self.connector = connector
        self.forward = forward
        self.servers: dict[str, asyncio.AbstractServer] = {}
        #: The socket each listener was bound to: (path, inode).
        self.bound: dict[str, tuple[str, int]] = {}
        #: Open connections per session.
        self.connections: dict[str, int] = {}
        #: Since when each dashboard's transport has refused (for "since").
        self.unreachable_since: dict[str, float] = {}

    # ---- listeners ---------------------------------------------------------
    def _current(self, session: str) -> bool:
        """Whether *session*'s listener still owns the socket its VM's
        jail has: a VM re-created without a kill has a new jail."""
        path, inode = self.bound.get(session, ("", -1))
        try:
            return os.stat(path).st_ino == inode \
                and path == self.connector.relay_path(session)
        except Exception:          # no VM, or no socket: not current
            return False

    async def open(self, session: str) -> None:
        """Listen on *session*'s VM relay socket (until :meth:`close`),
        connectable by the VM's Firecracker process (its jail's uid)."""
        if session in self.servers:
            if self._current(session):
                return
            await self.close(session)
        path = self.connector.relay_path(session)
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        self.servers[session] = await asyncio.start_unix_server(
            lambda r, w: self._connection(session, r, w), path=path)
        owner = getattr(self.connector, "relay_owner", lambda s: None)(session)
        if owner is not None:
            # Firecracker, jailed as uid 30000+slot, connects to it (I10).
            os.chown(path, owner, owner)
            os.chmod(path, 0o600)
        self.bound[session] = (path, os.stat(path).st_ino)

    async def close(self, session: str) -> None:
        server = self.servers.pop(session, None)
        self.bound.pop(session, None)
        if server is not None:
            server.close()
            await server.wait_closed()

    def close_soon(self, session: str) -> None:
        """:meth:`close` from a thread (a guest event's handler): on the
        loop the listener runs on."""
        server = self.servers.get(session)
        if server is None:
            return
        loop = server.get_loop()
        if loop.is_closed():
            self.servers.pop(session, None)
            self.bound.pop(session, None)
            return
        asyncio.run_coroutine_threadsafe(self.close(session), loop)

    # ---- one connection, one or more requests ------------------------------
    async def _connection(self, session: str, reader, writer) -> None:
        if self.connections.get(session, 0) >= MAX_CONNECTIONS:
            logger.warning("relay %s: %d connections open; one more refused", session,
                           MAX_CONNECTIONS)
            writer.close()
            return
        self.connections[session] = self.connections.get(session, 0) + 1
        conn = h11.Connection(h11.SERVER, max_incomplete_event_size=MAX_HEAD)
        try:
            while True:
                event = await _next_event(conn, reader)
                if not isinstance(event, h11.Request):
                    break                   # the guest closed (ConnectionClosed)
                keep = await self._request(session, conn, event, reader, writer)
                if not keep or conn.our_state is not h11.DONE \
                        or conn.their_state is not h11.DONE:
                    break
                conn.start_next_cycle()
        except h11.RemoteProtocolError as exc:
            logger.debug("relay %s: not HTTP/1.1: %s", session, exc)
            # As h11's own server example does: a 4xx while one can be sent.
            if conn.our_state in (h11.IDLE, h11.SEND_RESPONSE):
                status = exc.error_status_hint
                try:
                    await _write_json(conn, writer, status, {
                        "refusal": "bad-request", "error": str(exc)[:300]})
                except (ConnectionError, h11.LocalProtocolError):
                    pass
        except (asyncio.TimeoutError, ConnectionError, h11.LocalProtocolError) as exc:
            logger.debug("relay %s: connection ended: %s", session, exc)
        finally:
            self.connections[session] -= 1
            writer.close()

    async def _request(self, session: str, conn, request, reader, writer) -> bool:
        """Answer one request; whether the connection may carry another."""
        headers = {name.decode("latin-1").lower(): value.decode("latin-1")
                   for name, value in request.headers}
        keep = (headers.get("connection") or "").lower() != "close"
        try:
            record = self.service.session(session)
        except RecordUnreadable as exc:
            await _write_json(conn, writer, 500, {"refusal": "session-record-unreadable", "error": str(exc)})
            return keep
        refusal = None
        if record is None:
            refusal = 403, {"refusal": NO_GRANT, "error": "this VM has no session grant here"}
        elif self.service.is_revoked(record["grant"]):
            # The mid-run re-check point (graph://11b8d0f1-4b0 §10.2, §6.5):
            # every relayed call is checked against the host's revocations.
            refusal = 403, {"refusal": GRANT_REVOKED, "error": f"{session}'s grant was revoked"}
        elif record.get("stopped"):
            refusal = 409, {"refusal": STOPPED, "error": f"{session} is stopped"}
        else:
            try:
                grant = session_grant.verify(record["grant"],
                                             host_machine_pub=self.service.host_for(record["grant"]),
                                             check_expiry=False)
            except session_grant.GrantRefused as exc:
                refusal = 403, {"refusal": exc.code, "error": exc.detail}
        if refusal is not None:
            await _write_json(conn, writer, *refusal)
            return keep
        target = request.target.decode("latin-1")
        path, _, query = target.partition("?")
        dashboard = grant["dashboard_machine_pub"]
        payload = {
            # Percent-decoded, as a local request's scope["path"] is.
            "method": request.method.decode("latin-1").upper(), "path": unquote(path),
            "query": query,
            "headers": {k: v for k, v in headers.items() if k in remote_api.REQUEST_HEADERS},
            "relayed_session": {"grant_id": grant["grant_id"]},
        }
        started = time.monotonic()
        body = _Tracked(await _body(conn, reader))
        reply, rest = await self.forward(grant, payload, body.iterator())
        pause = 0.25
        # This host's own tunnel not up yet (it just started, as after an
        # update's replace): a local, passing state, and nothing of the call
        # was sent, so the call waits for the tunnel rather than being
        # refused (auto-2j2lf; SJC-4 2026-11-30 08:45:20, up 0.13 s later).
        # A dashboard that does not answer is still refused at once (P8).
        # A dashboard that has not re-admitted this host after a reload is
        # waited for the same way: it refused before any handler ran.
        while (not reply.get("ok") and not body.started
               and (reply.get("refusal") == TUNNEL_DOWN
                    or reply.get("refusal") in ADMISSION_REFUSALS)
               and time.monotonic() - started + pause <= TUNNEL_WAIT_S):
            if rest is not None:
                await rest.cancel()
            await asyncio.sleep(pause)
            pause = min(pause * 2, 2.0)
            reply, rest = await self.forward(grant, payload, body.iterator())
        if not reply.get("ok") or rest is None:
            if rest is not None:
                await rest.cancel()
            if _transport_refusal(reply):
                self.unreachable_since.setdefault(dashboard, time.time())
                await self._unreachable(conn, writer, dashboard)
            elif reply.get("refusal") in ADMISSION_REFUSALS:
                await _write_json(conn, writer, 503, {
                    "refusal": NOT_ADMITTING,
                    "error": ("the session's dashboard is up but has not admitted this host "
                              "on its organization link — usually because it is restarting; "
                              f"retry shortly (waited {time.monotonic() - started:.0f} s)"),
                    "cause": reply.get("refusal"), "detail": reply.get("detail") or ""})
            else:
                # The dashboard's own refusal of the relayed call (D3).
                await _write_json(conn, writer, 502 if reply.get("refusal") else 500, {
                    "refusal": reply.get("refusal"), "error": reply.get("detail") or ""})
            return keep
        self.unreachable_since.pop(dashboard, None)
        result = reply.get("result") or {}
        status = int(result.get("status") or 502)
        out = [(name, str(value)) for name, value in (result.get("headers") or {}).items()
               if name.lower() in remote_api.RESPONSE_HEADERS]
        if not keep:
            out.append(("connection", "close"))
        # No length is known: h11 frames it chunked (HTTP/1.1) or by close.
        writer.write(conn.send(h11.Response(status_code=status, headers=out,
                                            reason=http.client.responses.get(status, ""))))
        try:
            async for piece, _end in rest:
                if piece:
                    writer.write(conn.send(h11.Data(data=piece)))
                    await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            await rest.cancel()
            raise
        writer.write(conn.send(h11.EndOfMessage()))
        await writer.drain()
        logger.info("relay %s %s %s -> %s in %.2fs", session, payload["method"], payload["path"],
                    status, time.monotonic() - started)
        return keep

    async def _unreachable(self, conn, writer, dashboard: str) -> None:
        since = self.unreachable_since.get(dashboard, time.time())
        await _write_json(conn, writer, 503, {
            "refusal": UNREACHABLE, "error": "the session's dashboard is not answering",
            "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(since))})


class _Tracked:
    """A request body that says whether any of it was taken: a call is
    retried only while none was."""

    def __init__(self, body):
        self.body, self.started = body, False

    def iterator(self):
        if self.body is None:
            return None

        async def pieces():
            self.started = True
            async for piece in self.body:
                yield piece
        return pieces()


async def _next_event(conn, reader):
    """h11's next event, reading from the guest as it needs (each read
    bounded by :data:`IDLE_S`)."""
    while True:
        event = conn.next_event()
        if event is not h11.NEED_DATA:
            return event
        data = await asyncio.wait_for(reader.read(READ_CHUNK), IDLE_S)
        conn.receive_data(data)          # b"" is the guest's end of stream


async def _body(conn, reader):
    """The request's body as an async iterator of its bytes, streamed as
    they arrive; None when it has none."""
    first = await _next_event(conn, reader)
    if isinstance(first, h11.EndOfMessage):
        return None
    if not isinstance(first, h11.Data):
        raise h11.RemoteProtocolError("the request body ended early")

    async def pieces():
        event = first
        while not isinstance(event, h11.EndOfMessage):
            if not isinstance(event, h11.Data):
                raise h11.RemoteProtocolError("the request body ended early")
            if event.data:
                yield bytes(event.data)
            event = await _next_event(conn, reader)

    return pieces()


async def _write_json(conn, writer, status: int, body: dict) -> None:
    """A JSON reply through h11. A request whose body is still unread
    leaves the connection to close (h11 will not start another cycle)."""
    data = json.dumps(body).encode()
    writer.write(conn.send(h11.Response(
        status_code=status, reason=http.client.responses.get(status, ""),
        headers=[("content-type", "application/json"), ("content-length", str(len(data)))])))
    writer.write(conn.send(h11.Data(data=data)))
    writer.write(conn.send(h11.EndOfMessage()))
    await writer.drain()
