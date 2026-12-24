"""A message comes in pieces. On a slow line a large one takes longer than a
peer may be silent, and is not silence: each piece counts (the operator,
2026-12-24: a time-out only because it is stalled)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from tools.network import fleet_sync_channel as fsc
from tools.network import fleet_sync_scheduler as fss
from tools.network.relaykit.viewer import ViewerChannel


def _channel(pieces, *, every, then_silent=False, pong=None):
    """The real channel's receiving half over a line that brings one piece
    after the other."""
    channel = object.__new__(ViewerChannel)
    left = list(range(pieces))
    channel._records = None

    async def _next(_records):
        if not left:
            await asyncio.sleep(30)
        await asyncio.sleep(every)
        return left.pop(0)
    channel._next = _next
    last = None if then_silent else pieces - 1
    channel._crypto = SimpleNamespace(open_stream_record=lambda n: SimpleNamespace(
        chunk=b"x", message_end=n == last, stream_final=n == last))

    async def ping():
        return pong or asyncio.get_running_loop().create_future()
    channel.ping = ping
    return channel


async def _all(channel):
    return [message async for message, _final in fss.bounded_stream_frames(
        channel, first_allowance_s=0.3, silence_limit_s=0.3)]


@pytest.fixture
def pings(monkeypatch):
    monkeypatch.setattr(fsc, "DIRECT_PING_INTERVAL_S", 0.15)
    monkeypatch.setattr(fsc, "DIRECT_PING_TIMEOUT_S", 0.15)


def test_a_large_message_on_a_slow_line_arrives(monkeypatch):
    monkeypatch.setattr(fsc, "DIRECT_PING_INTERVAL_S", 30)
    assert asyncio.run(_all(_channel(20, every=0.05))) == [b"x" * 20]


def test_a_pong_stuck_behind_the_data_does_not_end_it(pings):
    """The answer to a ping waits its turn behind what is on the line."""
    assert asyncio.run(_all(_channel(20, every=0.05))) == [b"x" * 20]


def test_a_message_that_stops_in_the_middle_is_given_up(monkeypatch):
    monkeypatch.setattr(fsc, "DIRECT_PING_INTERVAL_S", 30)
    with pytest.raises(fss.FleetSyncStreamSilence):
        asyncio.run(asyncio.wait_for(_all(_channel(4, every=0.05, then_silent=True)), 5))


def test_a_dead_peer_in_the_middle_of_a_message_is_found(pings):
    with pytest.raises((fsc.PeerUnresponsive, fss.FleetSyncStreamSilence)):
        asyncio.run(asyncio.wait_for(_all(_channel(4, every=0.05, then_silent=True)), 5))
