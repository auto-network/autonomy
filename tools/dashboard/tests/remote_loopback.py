"""The peer session in process, for tests of remote operations (T5a).

A remote operation is the caller's route forwarding through ``remote_api``
to the target's same route, dispatched there by ``remote_api.dispatch`` and
streamed back (graph://9642ab99-bae T4, T5a). These tests run both ends for
real and replace only the transport between them: the caller's
``session_control_client.request_streamed`` / ``member_message_client.
request_streamed`` dispatch the payload straight into the target app as the
caller the handshake would have proved, and the target's streamed reply is
handed back as ``(record, pieces)`` exactly as the connectors relay it. The
transport itself is proven in test_remote_api_streamed.py, over a live relay.
"""

from __future__ import annotations

import json

from tools.dashboard import member_message_client as mmc
from tools.dashboard import remote_api
from tools.dashboard import session_control_client as scc

#: The calling machine, as the target's handshake proves it.
CALLER_MACHINE = "ca" * 32


class Pieces:
    """The rest of a streamed reply, as message_session.Reply presents it:
    ``(chunk, end)`` in order, ``cancel()`` to stop the source."""

    def __init__(self, messages):
        self._messages = messages
        self.cancelled = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.cancelled:
            raise StopAsyncIteration
        try:
            return await anext(self._messages), False
        except StopAsyncIteration:
            self.cancelled = True
            return b"", True

    async def cancel(self):
        if not self.cancelled:
            self.cancelled = True
            await self._messages.aclose()


async def as_relayed(reply):
    """A dispatch result as the caller receives it: ``(record, pieces)``."""
    if isinstance(reply, dict):
        return reply, None
    messages = aiter(reply)
    record = json.loads(await anext(messages))
    return record, Pieces(messages)


def install(monkeypatch, app, *, persona: str = "pe" * 32, calls: list | None = None):
    """Make *app* the far machine of every remote call this process makes.
    Fleet calls arrive as CALLER_MACHINE; organization calls as *persona*
    on CALLER_MACHINE in the target's organization. *calls* receives
    ``(kind, where, method, path)`` for each."""

    async def fleet(machine, op, body=None, *, timeout=15.0, request_body=None):
        assert op == "api"
        if calls is not None:
            calls.append(("fleet", machine, body["method"], body["path"]))
        caller = remote_api.RemoteCaller(remote_api.FLEET, machine_pub=CALLER_MACHINE)
        return await as_relayed(await remote_api.dispatch(
            app, body, caller, _chunks(request_body)))

    async def org(target, op, body=None, *, timeout=15.0, request_body=None):
        assert op == "api"
        if calls is not None:
            calls.append(("org", target["machine_pub"], body["method"], body["path"]))
        caller = remote_api.RemoteCaller(remote_api.ORG, machine_pub=CALLER_MACHINE,
                                         persona=persona, org=target["org"])
        return await as_relayed(await remote_api.dispatch(
            app, body, caller, _chunks(request_body)))

    monkeypatch.setattr(scc, "request_streamed", fleet)
    monkeypatch.setattr(mmc, "request_streamed", org)


def _chunks(body):
    """The request body as the target receives it: bounded chunks, as the
    peer session carries them (message_session.body_chunks)."""
    if body is None:
        return None
    from tools.network.relaykit.message_session import body_chunks

    return body_chunks(body)


def refusing(monkeypatch, record: dict):
    """Every remote call is refused with *record* (an unreachable machine,
    a connector that is down)."""

    async def refuse(_where, _op, _body=None, *, timeout=15.0, request_body=None):
        return record, None

    monkeypatch.setattr(scc, "request_streamed", refuse)
    monkeypatch.setattr(mmc, "request_streamed", refuse)


async def http(app, method: str, path: str, *, body=None, headers: dict | None = None):
    """One HTTP request to *app* in process, the way a browser or CLI makes
    it on this machine: ``(status, headers, body bytes)``."""
    from urllib.parse import urlsplit

    import asyncio

    raw = json.dumps(body).encode() if body is not None else b""
    parts = urlsplit(path)
    sent, out = False, {"body": bytearray()}
    finished = asyncio.Event()

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw, "more_body": False}
        await finished.wait()       # the client stays until the response ends
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            out["status"] = message["status"]
            out["headers"] = {k.decode(): v.decode() for k, v in message.get("headers") or []}
        elif message["type"] == "http.response.body":
            out["body"] += message.get("body") or b""
            if not message.get("more_body"):
                finished.set()

    hdrs = [(b"host", b"localhost")] + [
        (k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    if body is not None:
        hdrs.append((b"content-type", b"application/json"))
    await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
               "method": method, "scheme": "https", "path": parts.path,
               "raw_path": parts.path.encode(), "root_path": "",
               "query_string": parts.query.encode(), "headers": hdrs,
               "client": ("127.0.0.1", 1), "server": ("localhost", 443)}, receive, send)
    return out.get("status"), out.get("headers") or {}, bytes(out["body"])


async def streamed_json(status: int, data) -> tuple:
    """A far route's JSON answer as the caller receives it: built by the
    real streamed response (remote_api._StreamedResponse), so a caller that
    still expects a buffered reply fails here as it would in production."""
    from starlette.responses import JSONResponse

    reply = remote_api._StreamedResponse(JSONResponse(data, status_code=status),
                                         {"type": "http"}, None)
    refused = await reply.start()
    return await as_relayed(refused if refused is not None else reply)
