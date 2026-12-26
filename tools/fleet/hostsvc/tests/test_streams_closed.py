"""Whoever leaves a followed stream gives the line to the guest back, also
when every worker thread is busy at that moment."""

from __future__ import annotations

import asyncio
import socket
import threading
import time

from starlette.responses import StreamingResponse

from tools.fleet.hostsvc.guest_link import Stream, encode
from tools.fleet.hostsvc.runtime_api import _relay_stream

VIEWERS = 200


def _followed(guests: list) -> Stream:
    """A real stream whose guest answered, said one thing and then nothing."""
    ours, guest = socket.socketpair()
    guests.append(guest)
    guest.sendall(encode({"ok": True}) + encode({"line": "hello"}))
    return Stream(ours, "transcript.follow", {})


async def _watch_and_leave(stream) -> None:
    seen = asyncio.Event()

    async def send(message):
        if message.get("body"):
            seen.set()

    async def receive():
        await seen.wait()
        return {"type": "http.disconnect"}

    response = StreamingResponse(_relay_stream(stream, lambda rec: b"x"))
    await response({"type": "http", "asgi": {"spec_version": "2.3"}}, receive, send)


def _readers() -> int:
    return sum(t.name == "guest-stream" for t in threading.enumerate())


def test_two_hundred_viewers_leave_at_once_and_no_line_stays_open():
    before, guests = _readers(), []

    async def main():
        release = threading.Event()
        streams = [_followed(guests) for _ in range(VIEWERS)]
        for _ in range(64):
            asyncio.get_running_loop().run_in_executor(None, release.wait, 20)
        try:
            await asyncio.gather(*(_watch_and_leave(s) for s in streams))
            assert [s.sock.fileno() for s in streams] == [-1] * VIEWERS
        finally:
            release.set()

    try:
        asyncio.run(main())
        until = time.monotonic() + 10
        while _readers() > before and time.monotonic() < until:
            time.sleep(0.02)
        assert _readers() == before
    finally:
        for guest in guests:
            guest.close()
