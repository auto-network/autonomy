"""The local stream between a dashboard and its connector (graph://9642ab99-bae T8).

A connector end listening on a real AF_UNIX socket and a dashboard end that
connects to it with the hello: concurrency and ordering in both directions,
chunked replies interleaved with small requests, cancel, the id-half rule,
the hello, and what a closed stream does to the replies still awaited.
"""

from __future__ import annotations

import asyncio
import os
import tempfile

import pytest

from tools.network.relaykit import local_stream, message_session
from tools.network.relaykit.local_stream import (
    MAX_FRAME_BYTES,
    LocalStream,
    LocalStreamRefused,
)

AUTH = "s3cret-from-the-ctl-descriptor"


class _Chunks:
    """A chunked reply: *count* messages, each naming its index."""

    def __init__(self, tag: bytes, count: int, delay: float = 0.0, live: bool = False):
        self.tag, self.count, self.delay, self.live = tag, count, delay, live
        self.closed = asyncio.Event()

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        try:
            for i in range(self.count):
                if self.delay:
                    await asyncio.sleep(self.delay)
                yield self.tag + b":%d" % i
            if self.live:
                await asyncio.Event().wait()
        finally:
            self.closed.set()


async def _pair(handler_a, handler_b, *, cap=local_stream.MAX_IN_FLIGHT):
    """(dashboard end, connector end, tasks): *handler_a* answers the
    connector's requests, *handler_b* the dashboard's."""
    path = os.path.join(tempfile.mkdtemp(), "ls.sock")
    held: asyncio.Queue = asyncio.Queue()

    async def on_stream(stream):
        stream.serving._cap = cap
        await held.put(stream)
        await stream.run()

    server = await local_stream.serve(path, AUTH, handler_b, on_stream)
    a = await LocalStream.connect(path, AUTH, handler_a, name="dashboard")
    b = await asyncio.wait_for(held.get(), 2)
    tasks = [asyncio.create_task(a.run())]
    a._server = server
    return a, b, tasks


async def _stop(a, b, tasks):
    await a.close()
    await b.close()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    a._server.close()


def test_a_slow_request_does_not_delay_fast_ones_in_either_direction():
    async def scenario():
        release = asyncio.Event()

        async def handler(_token, body):
            if body == b"slow":
                await release.wait()
            return b"re:" + body

        a, b, tasks = await _pair(handler, handler)
        try:
            slow_ab = asyncio.create_task(a.request(b"slow", 5))
            slow_ba = asyncio.create_task(b.request(b"slow", 5))
            await asyncio.sleep(0.05)
            fast = await asyncio.wait_for(asyncio.gather(
                *[a.request(b"a%d" % i, 2) for i in range(10)],
                *[b.request(b"b%d" % i, 2) for i in range(10)]), 2)
            assert fast == [b"re:a%d" % i for i in range(10)] + [b"re:b%d" % i for i in range(10)]
            assert not slow_ab.done() and not slow_ba.done()
            release.set()
            assert await slow_ab == b"re:slow" and await slow_ba == b"re:slow"
        finally:
            await _stop(a, b, tasks)

    asyncio.run(scenario())


def test_chunked_replies_interleave_and_each_arrives_in_order():
    async def scenario():
        async def handler(_token, body):
            if body.startswith(b"big"):
                return _Chunks(body, 200, delay=0.001)
            return b"small:" + body

        a, b, tasks = await _pair(handler, handler)
        try:
            big = [await a.stream(b"big%d" % n) for n in range(3)]
            reverse = await b.stream(b"bigR")
            smalls = await asyncio.wait_for(asyncio.gather(
                *[a.request(b"%d" % i, 2) for i in range(20)]), 2)
            assert smalls == [b"small:%d" % i for i in range(20)]
            # Every small request finished while the chunked replies were
            # still going.
            assert not any(r.ended for r in big)

            async def collect(reply):
                return [chunk async for chunk, _end in reply]

            got = await asyncio.wait_for(asyncio.gather(*map(collect, big + [reverse])), 5)
            for name, chunks in zip([b"big0", b"big1", b"big2", b"bigR"], got):
                assert chunks == [name + b":%d" % i for i in range(200)]
        finally:
            await _stop(a, b, tasks)

    asyncio.run(scenario())


def test_cancel_stops_a_live_reply_and_frees_its_state():
    async def scenario():
        live = _Chunks(b"ev", 3, live=True)

        async def handler(_token, body):
            return live if body == b"live" else b"ok"

        a, b, tasks = await _pair(handler, handler)
        try:
            reply = await a.stream(b"live")
            assert [await reply.next(2) for _ in range(3)] == [
                (b"ev:0", False), (b"ev:1", False), (b"ev:2", False)]
            await reply.cancel()
            await asyncio.wait_for(live.closed.wait(), 2)
            for _ in range(50):
                if not b.serving.in_flight:
                    break
                await asyncio.sleep(0.01)
            assert b.serving.in_flight == {} and a.router.pending == {}
            # The stream still serves after the cancel.
            assert await a.request(b"x", 2) == b"ok"
        finally:
            await _stop(a, b, tasks)

    asyncio.run(scenario())


def test_replies_still_awaited_fail_typed_when_the_other_side_closes():
    async def scenario():
        async def never(_token, _body):
            await asyncio.Event().wait()

        a, b, tasks = await _pair(never, never)
        try:
            pending = asyncio.create_task(a.request(b"x", 5))
            await asyncio.sleep(0.05)
            await b.close()
            with pytest.raises(message_session.MessageSessionError) as raised:
                await asyncio.wait_for(pending, 2)
            assert raised.value.refusal == message_session.REPLY_LOST
            await asyncio.wait_for(tasks[0], 2)        # a.run() returns on EOF
            assert a.closed.is_set()
            with pytest.raises(message_session.MessageSessionError) as raised:
                await a.request(b"y", 1)
            assert raised.value.refusal == message_session.CLOSED_AT_SEND
        finally:
            await _stop(a, b, tasks)

    asyncio.run(scenario())


def test_requests_beyond_the_cap_are_refused_typed():
    async def scenario():
        release = asyncio.Event()

        async def handler(_token, _body):
            await release.wait()
            return b"done"

        a, b, tasks = await _pair(handler, handler, cap=2)
        try:
            held = [asyncio.create_task(a.request(b"h", 5)) for _ in range(2)]
            await asyncio.sleep(0.05)
            refused = await a.request(b"third", 2)
            assert b'"refusal": "channel-requests-at-cap"' in refused
            release.set()
            assert await asyncio.gather(*held) == [b"done", b"done"]
        finally:
            await _stop(a, b, tasks)

    asyncio.run(scenario())


def test_requests_cancelled_as_soon_as_they_are_sent_leave_their_places_free():
    """A request and its cancel read in one go cancel the request's task
    before its first step; the place it took is free again all the same."""
    async def scenario():
        async def handler(_token, body):
            await asyncio.sleep(0)
            return b"done"

        a, b, tasks = await _pair(handler, handler)
        try:
            for _ in range(2 * local_stream.MAX_IN_FLIGHT):
                await (await b.stream(b"left at once")).cancel()
            # One request read after them all, answered or refused, then a
            # moment for the cancelled tasks to end.
            await b.request(b"read last", 5)
            async with asyncio.timeout(5):
                while a.serving.in_flight:
                    await asyncio.sleep(0.01)
            assert await b.request(b"next", 5) == b"done"
        finally:
            await _stop(a, b, tasks)

    asyncio.run(scenario())


def test_an_oversized_frame_is_refused_before_it_is_written():
    async def scenario():
        async def handler(_token, body):
            return body

        a, b, tasks = await _pair(handler, handler)
        try:
            with pytest.raises(message_session.MessageSessionError):
                await a.request(b"x" * (MAX_FRAME_BYTES + 1), 2)
            assert await a.request(b"fine", 2) == b"fine"
        finally:
            await _stop(a, b, tasks)

    asyncio.run(scenario())


def test_the_hello_with_the_wrong_secret_is_refused():
    async def scenario():
        async def handler(_token, body):
            return body

        path = os.path.join(tempfile.mkdtemp(), "ls.sock")
        attached = []

        async def on_stream(stream):
            attached.append(stream)

        server = await local_stream.serve(path, AUTH, handler, on_stream)
        try:
            assert oct(os.stat(path).st_mode & 0o777) == "0o600"
            with pytest.raises(LocalStreamRefused):
                await LocalStream.connect(path, "not-the-secret", handler)
            assert attached == []
        finally:
            server.close()

    asyncio.run(scenario())


def test_each_side_draws_ids_from_its_own_half():
    async def scenario():
        async def echo(_token, body):
            return body

        a, b, tasks = await _pair(echo, echo)
        try:
            assert a.id_half is message_session.ID_HALF_LOW
            assert b.id_half is message_session.ID_HALF_HIGH
            ra = await a.stream(b"x")
            rb = await b.stream(b"y")
            assert ra.request_id[0] & 0x80 == 0 and rb.request_id[0] & 0x80 == 0x80
            assert await ra.next(2) == (b"x", True) and await rb.next(2) == (b"y", True)
            # An id from the other side's half is that side's request, never
            # a reply, whatever this side has pending.
            from tools.network.relaykit.connector import tag_message

            assert message_session.is_reply(tag_message(ra.request_id, b""), False)
            assert not message_session.is_reply(tag_message(rb.request_id, b""), False)
        finally:
            await _stop(a, b, tasks)

    asyncio.run(scenario())


# ── request bodies as chunks on the request's id ────────────────────────────


def test_a_10_mb_request_body_arrives_byte_exact_beside_small_requests():
    import hashlib

    body = os.urandom(10 * 1024 * 1024 + 3)
    progress = []

    async def handler(_token, message):
        rest = getattr(message, "rest", None)
        if rest is None:
            return b"small:" + message
        assert message == b"upload"            # the request record, as bytes
        digest, size = hashlib.sha256(), 0
        async for chunk in rest:
            assert len(chunk) <= message_session.BODY_CHUNK_BYTES
            digest.update(chunk)
            size += len(chunk)
            progress.append(size)
        return f"{size}:{digest.hexdigest()}".encode()

    async def scenario():
        a, b, tasks = await _pair(handler, handler)
        try:
            upload = await a.stream(b"upload", body)
            # Small requests answer while the body is still arriving.
            smalls = await asyncio.wait_for(asyncio.gather(
                *[a.request(b"%d" % i, 5) for i in range(5)]), 5)
            assert smalls == [b"small:%d" % i for i in range(5)]
            reply, final = await asyncio.wait_for(upload.next(30), 30)
            assert final and reply == f"{len(body)}:{hashlib.sha256(body).hexdigest()}".encode()
            assert b.serving.incoming == {} and b.serving.in_flight == {}
        finally:
            await _stop(a, b, tasks)

    asyncio.run(scenario())


def test_cancel_mid_body_frees_both_sides():
    async def scenario():
        got_some, stopped = asyncio.Event(), asyncio.Event()

        async def handler(_token, message):
            try:
                async for _chunk in message.rest:
                    got_some.set()
            except asyncio.CancelledError:
                stopped.set()
                raise
            return b"done"

        async def endless():
            while True:
                yield b"x" * 65536
                await asyncio.sleep(0.001)

        a, b, tasks = await _pair(handler, handler)
        try:
            upload = await a.stream(b"upload", endless())
            await asyncio.wait_for(got_some.wait(), 5)
            await upload.cancel()
            await asyncio.wait_for(stopped.wait(), 5)        # the far handler stopped
            for _ in range(100):
                if not b.serving.incoming and not b.serving.in_flight:
                    break
                await asyncio.sleep(0.01)
            assert b.serving.incoming == {} and b.serving.in_flight == {}
            assert a.router.pending == {}
            assert upload._sending.done()                    # this side stopped sending

        finally:
            await _stop(a, b, tasks)

    asyncio.run(scenario())


def test_a_late_chunk_after_an_early_reply_is_not_a_new_request():
    """The far side may answer before the body has all arrived (a refused
    upload): the chunks still on their way belong to that request."""
    calls = []

    async def handler(_token, message):
        calls.append(bytes(message))
        return b"refused early"

    async def scenario():
        a, b, tasks = await _pair(handler, handler)
        try:
            upload = await a.stream(b"upload", b"y" * (1024 * 1024))
            assert await upload.next(5) == (b"refused early", True)
            await asyncio.wait_for(upload._sending, 5)
            for _ in range(100):
                if not b.serving.incoming:
                    break
                await asyncio.sleep(0.01)
            assert calls == [b"upload"] and b.serving.incoming == {}
        finally:
            await _stop(a, b, tasks)

    asyncio.run(scenario())


def test_a_body_arriving_for_a_refused_request_is_dropped_not_held():
    """A request the loop refused (at the cap) keeps its id so the chunks
    still arriving are not new requests, but holds none of them: a sender
    cannot fill memory with a body nobody reads."""
    import json

    from tools.network.relaykit.connector import (
        REFUSAL_REQUESTS_AT_CAP,
        split_request_id,
        tag_message,
    )

    async def scenario():
        sent, calls, hold = [], [], asyncio.Event()

        async def send_message(message, end):
            sent.append(message)

        async def handler(_token, message):
            calls.append(bytes(message))
            await hold.wait()
            return b"answered"

        serving = message_session.TaggedRequests(send_message, handler, token="t", cap=1)
        held, refused = b"\x00" * 7 + b"\x01", b"\x00" * 7 + b"\x02"
        await serving.accept(tag_message(held, b"hold"))             # takes the one slot
        await serving.accept(tag_message(refused, b"upload"), final=False)
        record = json.loads(split_request_id(sent[-1])[1])
        assert record["refusal"] == REFUSAL_REQUESTS_AT_CAP
        for _ in range(100):
            await serving.accept(tag_message(refused, b"y" * 65536), final=False)
        assert serving.incoming[refused]._items.qsize() == 0
        await serving.accept(tag_message(refused, b""), final=True)
        # The held request's handler runs on its own task; this fake carrier
        # never yields, so wait for it, bounded (it no longer rides the extra
        # hops a shielded refusal send used to add, auto-s12yf).
        for _ in range(100):
            if calls:
                break
            await asyncio.sleep(0)
        assert refused not in serving.incoming and calls == [b"hold"]
        hold.set()
        for _ in range(100):
            if not serving.in_flight:
                break
            await asyncio.sleep(0.01)
        assert not serving.in_flight

    asyncio.run(scenario())
