"""A visit's place under the limits: free as soon as the visitor is gone, kept
while they are only slow. Real sockets and the real limiter; the computer
behind the address is played here."""

from __future__ import annotations

import asyncio
import socket
import struct

import pytest

from tools.network.registry import stream_ingress as si
from tools.network.registry.abuse import ACTIVE_LIMITS, RelayAbuseLimiter
from tools.network.relaykit.frames import (
    FRAME_CLOSE, FRAME_OPEN,
)
from tools.network.relaykit.stream_wire import (
    CAP_TLS_STREAM, STREAM_INITIAL_CREDIT, build_ctrl_open_ok,
)

HOST = "home.maya12.serve.auto.network"
ORG = "aaaaaaaa-0000-0000-0000-000000000001"


def _hello():
    from tools.network.relaykit.tests.test_stream_wire import _client_hello
    return _client_hello(HOST)


class Computer:
    """The far end of the tunnel: it takes every visit and, like a server
    behind a gateway that waits for more, never ends one by itself."""

    def __init__(self):
        self.org, self.caps, self.raw_streams = ORG, {CAP_TLS_STREAM}, {}
        self.opened, self.ended = [], []

    async def send_frame(self, kind, channel, payload=b""):
        if kind == FRAME_OPEN:
            self.opened.append(channel)
            asyncio.get_running_loop().call_soon(
                self.raw_streams[channel].on_ctrl_raw,
                build_ctrl_open_ok(credit=STREAM_INITIAL_CREDIT))
        elif kind == FRAME_CLOSE:
            self.ended.append(channel)


class Routes:
    def __init__(self, computer):
        self.route = lambda sni: computer
        self.reservation_for = lambda sni: "res"
        self.closed_to_outside = lambda org: False


async def _server(computer, **kw):
    return await si.start_stream_ingress(
        "127.0.0.1", 0, host_routes=Routes(computer), abuse_limiter=RelayAbuseLimiter(), **kw)


async def _visit(server):
    reader, writer = await asyncio.open_connection(*server.sockets[0].getsockname()[:2])
    writer.write(_hello())
    await writer.drain()
    return reader, writer


async def _until(what, seconds=5.0):
    async with asyncio.timeout(seconds):
        while not what():
            await asyncio.sleep(0.01)


def _leave_without_a_goodbye(writer):
    sock = writer.get_extra_info("socket")
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    writer.transport.abort()


def test_seventy_who_leave_without_a_goodbye_shut_nobody_out():
    async def main():
        computer = Computer()
        server = await _server(computer)
        for n in range(1, ACTIVE_LIMITS["source"] + 7):
            _reader, writer = await _visit(server)
            await _until(lambda: len(computer.opened) == n)
            await _until(lambda: computer.raw_streams)
            await asyncio.sleep(0.005)
            _leave_without_a_goodbye(writer)
            await _until(lambda: not computer.raw_streams)
        await _visit(server)
        await _until(lambda: len(computer.opened) == ACTIVE_LIMITS["source"] + 7)
        server.close()
    asyncio.run(main())


def test_who_is_only_slow_and_who_gets_a_long_download_stay():
    async def main():
        computer = Computer()
        server = await _server(computer)
        _r, slow = await _visit(server)                     # says nothing for a while
        await _until(lambda: len(computer.opened) == 1)
        reader, download = await _visit(server)
        await _until(lambda: len(computer.opened) == 2)
        download.write_eof()                                # asked, and only listens from now on
        stream = computer.raw_streams[computer.opened[1]]
        got = b""
        for piece in range(40):
            stream.on_data(b"%03d" % piece * 1000)
            got += await reader.readexactly(3000)
            await asyncio.sleep(0.01)
        assert len(got) == 120_000 and len(computer.raw_streams) == 2 and computer.ended == []
        slow.write(b"still here")
        await slow.drain()
        server.close()
    asyncio.run(main())


def test_the_system_is_asked_to_notice_a_line_that_broke():
    async def main():
        a, b = socket.socketpair(socket.AF_UNIX)
        si._notice_who_vanished(a), si._notice_who_vanished(None)       # never an obstacle
        a.close(), b.close()
        with socket.socket() as sock:
            si._notice_who_vanished(sock)
            assert sock.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)
            assert sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE) == 60
    asyncio.run(main())


@pytest.mark.parametrize("kind", ["hangs", "raises"])
def test_the_goodbye_to_an_old_line_has_a_limit(monkeypatch, kind):
    from tools.network.registry import relay

    monkeypatch.setattr(relay, "CLOSE_TIMEOUT_S", 0.05)

    class Old:
        async def close(self, **_kw):
            if kind == "raises":
                raise RuntimeError("gone")
            await asyncio.sleep(30)
    asyncio.run(asyncio.wait_for(relay._close_within(Old(), 4409), 2))
