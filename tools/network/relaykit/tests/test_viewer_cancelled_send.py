"""auto-s12yf (SJC-3, 2026-11-20 18:40:50Z): a member-message pair from Home
ended on the host with "record out of sequence" (channel.py open_stream_record)
while several api ops were in flight on it, and Home's calls to SJC-3 went
unanswered until a new pair was made.

The mechanism reproduced here: a sender whose message is cancelled part way
through sending (a caller's timeout while the socket is backed up behind a
large body on the same pair) must not leave the peer expecting a record that
never comes. Every record the peer receives must open in order.
"""

from __future__ import annotations

import asyncio
import os

from tools.network.relaykit.channel import (
    DIR_C2S,
    DIR_S2C,
    SEND_CHUNK_SIZE,
    ChannelCrypto,
)
from tools.network.relaykit.viewer import ViewerChannel


class _BackedUpSocket:
    """A websocket whose send blocks after *free* records (backpressure)
    until released; what was sent is what the peer receives."""

    def __init__(self, free: int):
        self.free, self.sent = free, []
        self.released = asyncio.Event()

    async def send(self, record):
        if self.free <= 0:
            await self.released.wait()
        self.free -= 1
        self.sent.append(bytes(record))


def test_a_message_cancelled_mid_send_does_not_desequence_the_pair():
    async def run():
        c2s, s2c, transcript = os.urandom(32), os.urandom(32), os.urandom(32)
        client = ChannelCrypto(c2s, s2c, transcript, DIR_C2S, DIR_S2C)
        server = ChannelCrypto(s2c, c2s, transcript, DIR_S2C, DIR_C2S)
        ws = _BackedUpSocket(free=1)
        channel = ViewerChannel(ws, client)

        big = asyncio.create_task(channel.send_message(b"x" * (3 * SEND_CHUNK_SIZE)))
        while not ws.sent:                        # its first record is out ...
            await asyncio.sleep(0)
        big.cancel()                              # ... and the caller gives up
        try:
            await big
        except asyncio.CancelledError:
            pass
        ws.released.set()
        await channel.send_message(b'{"op": "api"}')

        for record in ws.sent:                    # the peer opens what arrived
            server.open_stream_record(record)
    asyncio.run(run())


def test_a_message_cancelled_before_it_holds_the_lock_sends_nothing():
    """The other half: a caller that gives up while another message holds
    the lock has sent nothing, and nothing of it is sent later."""
    async def run():
        c2s, s2c, transcript = os.urandom(32), os.urandom(32), os.urandom(32)
        client = ChannelCrypto(c2s, s2c, transcript, DIR_C2S, DIR_S2C)
        server = ChannelCrypto(s2c, c2s, transcript, DIR_S2C, DIR_C2S)
        ws = _BackedUpSocket(free=1)
        channel = ViewerChannel(ws, client)

        first = asyncio.create_task(channel.send_message(b"y" * (2 * SEND_CHUNK_SIZE)))
        while not ws.sent:
            await asyncio.sleep(0)
        waiting = asyncio.create_task(channel.send_message(b'{"abandoned": true}'))
        await asyncio.sleep(0)
        waiting.cancel()                          # gives up before holding the lock
        try:
            await waiting
        except asyncio.CancelledError:
            pass
        ws.released.set()
        await first
        opened = [server.open_stream_record(record) for record in ws.sent]
        assert len(ws.sent) == 2 and opened[-1].message_end
        assert b"abandoned" not in b"".join(o.chunk for o in opened)
    asyncio.run(run())
