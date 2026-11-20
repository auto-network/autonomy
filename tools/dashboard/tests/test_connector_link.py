"""The dashboard's local stream to its connector (graph://9642ab99-bae T8).

The connector half is the real one: ``session_control.DashboardLink`` holding
the stream ``relaykit.local_stream.serve`` accepts on an AF_UNIX socket. The
dashboard half is ``connector_link``. Proven here: requests peers send reach
the dashboard over the one stream, concurrently and in order of nothing but
their own completion; the dashboard's own calls ride the same stream; a
dashboard reload drops only what was in flight, and the next dashboard
reattaches to the SAME running connector; with no dashboard attached the
connector refuses at once.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time

import pytest

from tools.dashboard import connector_link
from tools.dashboard import link_serving_supervisor as sup
from tools.network import session_control
from tools.network.relaykit import local_stream

AUTH = "ctl-auth"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(connector_link, "_handlers", {})
    monkeypatch.setattr(connector_link, "_links", {})


class _Connector:
    """The connector process's end: its listener and its DashboardLink."""

    def __init__(self):
        self.path = os.path.join(tempfile.mkdtemp(), "ls.sock")
        self.link = session_control.DashboardLink()
        self.broker = session_control.InboundBroker("session-control", link=self.link,
                                                    reply_timeout=5.0)
        self.calls: list[dict] = []
        self.server = None

    async def _handler(self, _token, body):
        request = json.loads(body)
        self.calls.append(request)
        if request["args"].get("slow"):
            await asyncio.sleep(request["args"]["slow"])
        return json.dumps({"ok": True, "reply": {"v": 1, "ok": True,
                                                 "result": request["args"]}}).encode()

    async def start(self):
        self.server = await local_stream.serve(
            self.path, AUTH, self._handler, self.link.hold)

    async def attached(self, timeout=2.0):
        deadline = time.monotonic() + timeout
        while self.link.stream is None or self.link.stream.closed.is_set():
            if time.monotonic() > deadline:
                raise AssertionError("no dashboard attached")
            await asyncio.sleep(0.01)
        return self.link.stream

    def submit(self, op, body, **kw):
        return self.broker.submit(op, body, peer_machine_pub="ab" * 32, **kw)


def _endpoint(monkeypatch, connector):
    monkeypatch.setattr(sup, "local_stream_endpoint", lambda scope: (connector.path, AUTH))


def test_peer_requests_reach_the_dashboard_concurrently_and_its_calls_ride_the_same_stream(monkeypatch):
    async def scenario():
        connector = _Connector()
        await connector.start()
        _endpoint(monkeypatch, connector)
        release = asyncio.Event()

        async def answer(item):
            if item["op"] == "slow":
                await release.wait()
            return {"v": 1, "ok": True, "result": {"op": item["op"], "body": item["body"]}}

        connector_link.register("session-control", answer)
        holder = connector_link.Holder(lambda: ["personal"])
        assert await holder.once() == ["personal"]
        stream = await connector.attached()
        try:
            slow = asyncio.create_task(connector.submit("slow", {}))
            await asyncio.sleep(0.05)
            timings = [{} for _ in range(10)]
            fast = await asyncio.wait_for(asyncio.gather(*[
                connector.submit("status", {"n": i}, timing=timings[i]) for i in range(10)]), 2)
            assert [r["result"]["body"]["n"] for r in fast] == list(range(10))
            assert not slow.done()
            # The served wait: written to the stream at once, never parked.
            assert all(t["wait_ms"] is not None and t["wait_ms"] < 50 for t in timings), timings
            # The dashboard's own call on the same stream, while the slow
            # inbound request is still running.
            reply = await connector_link.call(
                "personal", "session-control-request", {"machine_pub": "m", "op": "status"},
                timeout=2)
            assert reply == {"ok": True, "reply": {"v": 1, "ok": True,
                                                   "result": {"machine_pub": "m", "op": "status"}}}
            assert connector.link.stream is stream      # one stream throughout
            release.set()
            assert (await slow)["result"]["op"] == "slow"
        finally:
            await holder.stop()
            connector.server.close()

    asyncio.run(scenario())


def test_a_dashboard_reload_resets_and_reattaches_to_the_same_connector(monkeypatch):
    async def scenario():
        connector = _Connector()
        await connector.start()
        _endpoint(monkeypatch, connector)
        hang = asyncio.Event()

        async def answer(item):
            if item["op"] == "hang":
                await hang.wait()
            return {"v": 1, "ok": True, "result": {"op": item["op"]}}

        connector_link.register("session-control", answer)
        first = connector_link.Holder(lambda: ["personal"])
        await first.once()
        old_stream = await connector.attached()
        server = connector.server
        try:
            in_flight = asyncio.create_task(connector.submit("hang", {}))
            await asyncio.sleep(0.05)
            # The old dashboard shuts down (a reload's incumbent).
            await first.stop()
            lost = await asyncio.wait_for(in_flight, 2)
            assert (lost["ok"], lost["refusal"]) == (False, session_control.DASHBOARD_UNAVAILABLE)
            await asyncio.wait_for(old_stream.closed.wait(), 2)
            # No dashboard attached: refused at once, not held.
            started = time.monotonic()
            refused = await connector.submit("status", {})
            assert refused["refusal"] == session_control.DASHBOARD_UNAVAILABLE
            assert time.monotonic() - started < 0.5
            # The successor dashboard attaches to the same running connector.
            connector_link._links.clear()
            second = connector_link.Holder(lambda: ["personal"])
            assert await second.once() == ["personal"]
            new_stream = await connector.attached()
            assert new_stream is not old_stream and connector.server is server
            assert (await connector.submit("status", {}))["result"] == {"op": "status"}
            assert (await connector_link.call(
                "personal", "session-control-request", {"x": 1}, timeout=2))["ok"] is True
            await second.stop()
        finally:
            connector.server.close()

    asyncio.run(scenario())


def test_a_newly_attached_dashboard_replaces_the_stream_before_it(monkeypatch):
    async def scenario():
        connector = _Connector()
        await connector.start()

        async def echo(_token, body):
            return body

        try:
            first = await local_stream.LocalStream.connect(connector.path, AUTH, echo)
            first_task = asyncio.create_task(first.run())
            held_first = await connector.attached()
            second = await local_stream.LocalStream.connect(connector.path, AUTH, echo)
            second_task = asyncio.create_task(second.run())
            deadline = time.monotonic() + 2
            while connector.link.stream is held_first and time.monotonic() < deadline:
                await asyncio.sleep(0.01)
            assert connector.link.stream is not held_first
            await asyncio.wait_for(first_task, 2)     # the replaced stream ended
            assert first.closed.is_set() and not second.closed.is_set()
            await second.close()
            await asyncio.gather(second_task, return_exceptions=True)
        finally:
            connector.server.close()

    asyncio.run(scenario())


def test_with_no_connector_the_call_is_typed_unavailable(monkeypatch):
    def missing(scope):
        raise sup.TunnelUnavailable("no serving delegate", kind="no-delegate")

    monkeypatch.setattr(sup, "local_stream_endpoint", missing)
    with pytest.raises(connector_link.LinkUnavailable):
        asyncio.run(connector_link.call("personal", "session-control-request", {}, timeout=1))


def test_a_scope_with_no_connector_is_retried_less_often(monkeypatch):
    lookups = []

    def missing(scope):
        lookups.append(scope)
        raise sup.TunnelUnavailable("no serving delegate", kind="no-delegate")

    monkeypatch.setattr(sup, "local_stream_endpoint", missing)

    async def scenario():
        holder = connector_link.Holder(lambda: ["acme"], interval=0.05, max_interval=0.2)
        deadline = asyncio.get_running_loop().time() + 0.6
        passes = 0
        while asyncio.get_running_loop().time() < deadline:
            assert await holder.once() == []
            passes += 1
            await asyncio.sleep(0.01)
        return passes

    passes = asyncio.run(scenario())
    # Waits of 0.05, 0.1, 0.2, 0.2 ... seconds: a handful of lookups across
    # dozens of passes.
    assert passes > 20 and 3 <= len(lookups) <= 6, (passes, lookups)


@pytest.mark.parametrize("capability, answer", [
    ("session-control", "session_control_client"), ("member-message", "member_message_client")])
def test_the_body_of_a_request_answered_in_one_message_is_dropped_not_held(monkeypatch, capability,
                                                                           answer):
    """A chunked request naming an op this dashboard does not serve is
    refused unknown-op by the client's dispatch, which never reads the body:
    what arrived is freed and what still arrives is dropped, on both the
    personal and the organization stream."""
    import importlib

    from tools.network.relaykit.message_session import Chunked, RequestBody

    client = importlib.import_module(f"tools.dashboard.{answer}")
    monkeypatch.setattr(connector_link, "_handlers", {})
    connector_link.register(capability, client.answer)
    chunk = b"y" * 65536

    async def scenario():
        rest = RequestBody()
        for _ in range(10):
            rest._put(chunk, False)
        body = Chunked(json.dumps({"capability": capability, "request": {
            "op": "nope", "body": {}, "peer_machine_pub": "a" * 64,
            "org": "b" * 64, "persona_pub": "c" * 64}}).encode())
        body.rest = rest
        reply = json.loads(await connector_link._answer("scope", "token", body))
        assert reply["ok"] is False and reply["refusal"] == client.UNKNOWN_OP
        assert rest._items.qsize() == 0            # what had queued up is freed
        for _ in range(10):
            rest._put(chunk, False)
        assert rest._items.qsize() == 0            # and what still arrives is dropped

    asyncio.run(scenario())


@pytest.mark.parametrize("envelope, refusal", [
    (b"not json", "request-malformed"),
    (json.dumps({"capability": "nobody-serves-this", "request": {}}).encode(), "not-served")])
def test_the_body_of_a_request_the_stream_refuses_is_dropped_not_held(monkeypatch, envelope,
                                                                      refusal):
    """The stream's own refusals answer before any handler runs; the body
    behind them is freed and what still arrives is dropped, as for a
    handler's one-message reply."""
    from tools.network.relaykit.message_session import Chunked, RequestBody

    monkeypatch.setattr(connector_link, "_handlers", {})
    chunk = b"y" * 65536

    async def scenario():
        rest = RequestBody()
        for _ in range(10):
            rest._put(chunk, False)
        body = Chunked(envelope)
        body.rest = rest
        reply = json.loads(await connector_link._answer("scope", "token", body))
        assert reply["ok"] is False and reply["refusal"] == refusal
        assert rest._items.qsize() == 0
        for _ in range(10):
            rest._put(chunk, False)
        assert rest._items.qsize() == 0

    asyncio.run(scenario())


def test_a_caller_that_gives_up_cancels_its_request_at_the_connector(monkeypatch):
    """auto-rmwim: call() gave up on a create and cancelled its wait, but the
    request behind it (the bundle's upload) ran on at the connector with
    nobody waiting for it. Cancelling the waiter cancels the reply."""
    import contextlib

    cancelled = []

    class Reply:
        async def next(self, timeout):
            await asyncio.Event().wait()           # the far side has not answered

        async def cancel(self):
            cancelled.append(True)

    class Stream:
        async def stream(self, record, body=None):
            return Reply()

    class Link:
        async def ensure(self):
            return Stream()

    monkeypatch.setattr(connector_link, "_link", lambda scope: Link())

    async def give_up():
        task = asyncio.ensure_future(connector_link.stream("o", "op", {}, timeout=60))
        for _ in range(3):                         # let it reach reply.next
            await asyncio.sleep(0)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    asyncio.run(give_up())
    assert cancelled == [True]
