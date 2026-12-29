"""What one visit makes a computer hold stays small, and the page's own
requests fit in."""
from __future__ import annotations

import asyncio
import contextlib

import pytest

from tools.network.idkit import KeyPair
from tools.network.relaykit import channel, connector, ice_signaling
from tools.network.relaykit.channel import ChannelCrypto, RecordError
from tools.network.relaykit.connector import VIEWER_MAX_MESSAGE_BYTES as MOST

ORG, TOKEN = "org", "ab" * 16


class Handler:
    """Answers with the length of what it got, once it may."""

    def __init__(self):
        self.may, self.got = asyncio.Event(), []
        self.may.set()

    def for_channel(self, _token):
        async def answer(_token, message):
            self.got.append(len(message))
            await self.may.wait()
            return b"%d" % len(message)
        return answer


@contextlib.asynccontextmanager
async def visit(handler):
    key, wire, out = KeyPair.generate(), connector._VisitQueue(), asyncio.Queue()
    task = asyncio.create_task(connector.serve_link_channel(
        key, org=ORG, token=TOKEN, recv=wire.get, send=out.put, handler=handler))
    private, hello = channel.build_client_hello()
    wire.put_nowait(hello)
    eph, transcript = channel.verify_link_server_hello(
        (await out.get())[1:], link_pub=key.public_hex, org=ORG, token=TOKEN,
        client_eph=channel.parse_client_hello(hello))
    try:
        yield ChannelCrypto.client(private, eph, transcript), wire, out, task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def ended(task):
    with pytest.raises(RecordError):
        await asyncio.wait_for(task, 5)


async def send(crypto, wire, message):
    """As fast as the computer reads."""
    for record in crypto.iter_seal_message(message):
        wire.put_nowait(record)
        await asyncio.sleep(0)
        while wire.qsize():
            await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_what_a_page_sends_fits_and_more_ends_the_visit():
    assert MOST >= 4 * ice_signaling.MAX_ATTEMPT_SIGNAL_BYTES
    handler = Handler()
    async with visit(handler) as (crypto, wire, out, task):
        await send(crypto, wire, b"x" * MOST)
        await asyncio.wait_for(out.get(), 5)
        await send(crypto, wire, b"y")                  # the next one starts from nothing
        await asyncio.wait_for(out.get(), 5)
        assert handler.got == [MOST, 1] and not task.done()
        for record in crypto.iter_seal_message(b"x" * (MOST + 1)):
            wire.put_nowait(record)
            await asyncio.sleep(0)
        await ended(task)
    assert handler.got == [MOST, 1]


@pytest.mark.asyncio
async def test_a_message_that_never_ends_ends_the_visit():
    async with visit(Handler()) as (crypto, wire, _out, task):
        sent = 0
        while not task.done() and sent < 4 * MOST:
            wire.put_nowait(crypto._seal_record(0, b"x" * channel.SEND_CHUNK_SIZE))
            sent += channel.SEND_CHUNK_SIZE
            await asyncio.sleep(0.001)
        await ended(task)
        assert sent < 2 * MOST


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [1, channel.SEND_CHUNK_SIZE])
async def test_what_waits_behind_a_slow_answer_is_bounded(size):
    handler = Handler()
    handler.may.clear()
    async with visit(handler) as (crypto, wire, _out, task):
        for record in crypto.iter_seal_message(b"slow"):
            wire.put_nowait(record)
        while not handler.got:
            await asyncio.sleep(0)
        records = 2 * MOST // (size + wire.RECORD_COST)
        for _ in range(records):
            wire.put_nowait(crypto._seal_record(channel._FLAG_MSG_END, b"x" * size))
        assert wire.qsize() == 1                        # what waited is let go
        handler.may.set()
        await ended(task)
    assert handler.got == [4]


@pytest.mark.asyncio
async def test_a_request_begun_in_parts_ends_the_visit():
    async with visit(Handler()) as (crypto, wire, _out, task):
        wire.put_nowait(crypto._seal_record(
            channel._FLAG_MSG_END, connector.REQUEST_ID_PREFIX + b"\0" * connector.REQUEST_ID_LEN))
        await ended(task)
