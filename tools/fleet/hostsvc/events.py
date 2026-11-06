"""The host service's live events (design graph://11b8d0f1-4b0 v8 §10.1
"Live state", §5.1): ``GET /api/events``, server-sent events in the form
``remote_sessions.RemoteEvents`` reads (the event name is the topic, the
data is JSON naming the session ``s``):

* ``vm.state {s, state, reason, boot_id}``: BOOTING when create starts the
  VM, GUEST_READY at the guest's hello, RUNNING at harness.started, STOPPED
  after kill (§5.1);
* ``guest.ready {s, boot_id, guest_pub}``, the guest's hello;
* ``setup.exited {s, code, log_tail}``, ``harness.started {s}``,
  ``harness.exited {s, code}``, as the guest reports them.

A caller receives only the events of the sessions it created (the member's
dashboard that owns them). There is no replay: Home reconciles each of its
sessions through ``GET /api/session/{s}/vm`` on every (re)connect, so a
subscriber that falls behind is dropped rather than buffered without bound.
"""

from __future__ import annotations

import asyncio
import json
import threading

from starlette.requests import Request
from starlette.responses import StreamingResponse
from starlette.routing import Route

from tools.dashboard import remote_api

KEEPALIVE_S = 15.0
#: Events one subscriber may have waiting before it is dropped.
QUEUE_LIMIT = 1024


class _Subscriber:
    def __init__(self, caller: str, loop):
        self.caller = caller
        self.loop = loop
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_LIMIT + 1)
        self.dropped = False

    def offer(self, item) -> None:
        if self.dropped:
            return
        if self.queue.qsize() < QUEUE_LIMIT:
            self.queue.put_nowait(item)
        else:
            # Fallen behind: what is waiting is discarded and the stream
            # ends, so the caller reconnects and reconciles.
            self.dropped = True
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(None)


class EventHub:
    """Publishes host events to the dashboards that own the sessions."""

    def __init__(self, service):
        self.service = service
        self.lock = threading.Lock()
        self.subscribers: set[_Subscriber] = set()

    def subscribe(self, caller: str) -> _Subscriber:
        sub = _Subscriber(caller, asyncio.get_running_loop())
        with self.lock:
            self.subscribers.add(sub)
        return sub

    def unsubscribe(self, sub: _Subscriber) -> None:
        with self.lock:
            self.subscribers.discard(sub)

    def publish(self, session: str, topic: str, body: dict, *, owner: str | None = None) -> None:
        """Send *topic* about *session* to its owner's streams. *owner*: the
        creating machine, when the session's record is already gone."""
        if owner is None:
            record = self.service.session(session)
            owner = record["caller"] if record else None
        if owner is None:
            return
        item = (topic, {"s": session, **body})
        with self.lock:
            targets = [s for s in self.subscribers if s.caller == owner]
        for sub in targets:
            sub.loop.call_soon_threadsafe(sub.offer, item)

    def vm_state(self, session: str, state: str, *, reason=None, boot_id=None,
                 owner: str | None = None) -> None:
        self.publish(session, "vm.state", {"state": state, "reason": reason,
                                           "boot_id": boot_id}, owner=owner)

    def guest_event(self, session: str, name: str, body: dict) -> None:
        """A guest agent's event (guest_link's on_event), as host events."""
        if name == "hello":
            boot_id = body.get("boot_id")
            self.publish(session, "guest.ready", {"boot_id": boot_id,
                                                  "guest_pub": body.get("guest_pub")})
            self.vm_state(session, "GUEST_READY", boot_id=boot_id)
        elif name == "setup.exited":
            self.publish(session, "setup.exited", {"code": body.get("code"),
                                                   "log_tail": body.get("log_tail")})
        elif name == "harness.started":
            self.publish(session, "harness.started", {})
            self.vm_state(session, "RUNNING")
        elif name == "harness.exited":
            self.publish(session, "harness.exited", {"code": body.get("code")})


def _sse(topic: str, data: dict) -> bytes:
    return f"event: {topic}\ndata: {json.dumps(data, sort_keys=True)}\n\n".encode()


def routes(hub: EventHub) -> list[Route]:
    @remote_api.remote("fleet")
    async def events(request: Request):
        caller = request.scope.get(remote_api.SCOPE_KEY)
        sub = hub.subscribe(caller.machine_pub)

        async def stream():
            try:
                yield b": connected\n\n"
                while True:
                    try:
                        item = await asyncio.wait_for(sub.queue.get(), KEEPALIVE_S)
                    except asyncio.TimeoutError:
                        yield b": keepalive\n\n"
                        continue
                    if item is None:
                        return      # fell behind: the caller reconnects and reconciles
                    yield _sse(*item)
            finally:
                hub.unsubscribe(sub)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"cache-control": "no-store"})

    return [Route("/api/events", events, methods=["GET"])]
