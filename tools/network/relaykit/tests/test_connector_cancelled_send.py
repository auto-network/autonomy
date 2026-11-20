"""auto-s12yf, the serving side: the connector seals a reply's records one at
a time, each awaiting the socket. A reply task cancelled while a sealed
record waited on a backed-up socket (its request was cancelled) spent that
record's sequence number without sending it, and the peer's next record
failed "record out of sequence". One rule for both senders
(channel.send_committed): a message is committed once its sender holds the
lock; a reply cancelled while waiting for the lock sends nothing.

Through the real serve_established_channel with real ChannelCrypto on both
ends; the socket is a fake that backs up.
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
from tools.network.relaykit.connector import serve_established_channel, tag_cancel, tag_message
from tools.network.relaykit.frames import VIEWER_KIND_RECORD, split_viewer_message
from tools.network.relaykit.message_session import new_request_id


class _Pair:
    """The peer (client) and the served channel's socket."""

    def __init__(self, free: int):
        self.keys = (os.urandom(32), os.urandom(32), os.urandom(32))
        c2s, s2c, transcript = self.keys
        self.client = ChannelCrypto(c2s, s2c, transcript, DIR_C2S, DIR_S2C)
        self.server = ChannelCrypto(s2c, c2s, transcript, DIR_S2C, DIR_C2S)
        self.inbound: asyncio.Queue = asyncio.Queue()
        self.sent: list[bytes] = []
        self.free = free
        self.released = asyncio.Event()

    def request(self, message: bytes) -> None:
        for record in self.client.iter_seal_message(message):
            self.inbound.put_nowait(record)

    async def recv(self):
        return await self.inbound.get()

    async def send(self, record):
        if self.free <= 0:
            await self.released.wait()
        self.free -= 1
        kind, payload = split_viewer_message(record)      # the viewer socket's kind byte
        assert kind == VIEWER_KIND_RECORD
        self.sent.append(bytes(payload))

    def opened(self) -> bytes:
        """Every record the peer received, opened in order from the first
        by a fresh receiving end (raises RecordError on a gap), as one byte
        string."""
        c2s, s2c, transcript = self.keys
        peer = ChannelCrypto(c2s, s2c, transcript, DIR_C2S, DIR_S2C)
        return b"".join(peer.open_stream_record(r).chunk for r in self.sent)


async def _until(predicate):
    for _ in range(2000):
        if predicate():
            return
        await asyncio.sleep(0)
    raise AssertionError("condition not reached")


def test_a_reply_cancelled_mid_send_does_not_desequence_the_pair():
    async def run():
        pair = _Pair(free=1)
        big, small = new_request_id(False), new_request_id(False)
        calls = []

        async def handler(_token, body):
            calls.append(bytes(body))
            return b"z" * (3 * SEND_CHUNK_SIZE) if body == b"big" else b"ok"

        served = asyncio.create_task(serve_established_channel(
            pair.server, token="t", recv=pair.recv, send=pair.send, handler=handler))
        pair.request(tag_message(big, b"big"))
        await _until(lambda: len(pair.sent) == 1)        # its first record is out ...
        # ... and the peer cancels it. The loop handles records in order, so
        # once the next request's handler runs, the cancel has been applied
        # to the reply blocked on the backed-up socket.
        pair.request(tag_cancel(big))
        pair.request(tag_message(small, b"small"))
        await _until(lambda: b"small" in calls)
        pair.released.set()
        await _until(lambda: b"ok" in pair.opened() if pair.sent else False)
        pair.inbound.put_nowait(None)
        await asyncio.wait_for(served, 5)
        pair.opened()                                     # every record opens in order
    asyncio.run(run())


def test_a_reply_cancelled_before_it_holds_the_lock_sends_nothing():
    async def run():
        pair = _Pair(free=1)
        big, waiting = new_request_id(False), new_request_id(False)

        async def handler(_token, body):
            return b"z" * (2 * SEND_CHUNK_SIZE) if body == b"big" else b"ABANDONED"

        served = asyncio.create_task(serve_established_channel(
            pair.server, token="t", recv=pair.recv, send=pair.send, handler=handler))
        pair.request(tag_message(big, b"big"))
        await _until(lambda: len(pair.sent) == 1)
        pair.request(tag_message(waiting, b"waiting"))   # its reply waits for the lock
        await _until(pair.inbound.empty)
        pair.request(tag_cancel(waiting))
        await _until(pair.inbound.empty)                  # the loop has read the cancel
        pair.released.set()
        await _until(lambda: len(pair.sent) >= 2)         # the big reply's last record
        pair.inbound.put_nowait(None)
        await asyncio.wait_for(served, 5)
        assert b"ABANDONED" not in pair.opened()
    asyncio.run(run())
