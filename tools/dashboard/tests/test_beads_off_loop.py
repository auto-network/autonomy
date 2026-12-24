"""A computer without a task tracker: nothing on the page waits for it.

Seen 2026-12-24 on a new Windows install: looking for the host "dolt" held
the whole dashboard for ten seconds, twice in a person's first minutes; and
on 2026-11-30 a server that took the connection and never spoke held it for
good. With real sockets and a real event loop."""

from __future__ import annotations

import asyncio
import socket
import threading
import time

import pymysql
import pytest

from tools.dashboard.dao import beads


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(beads, "_unreachable", {})
    monkeypatch.setattr(beads, "_dials", {})
    monkeypatch.setattr(beads, "_answered", set())
    monkeypatch.setattr(beads, "_local", threading.local())


def _at(monkeypatch, host, port=3307):
    monkeypatch.setattr(beads, "_conn_params", lambda org: {
        "host": host, "port": port, "user": "u", "password": "p", "database": "d"})


@pytest.fixture(params=["a name nobody knows", "a server that stays silent"])
def nobody(request, monkeypatch):
    """No tracker answers; how often somebody asked for it."""
    asked = []
    if request.param.startswith("a name"):
        def lookup(host, *a, **kw):
            asked.append(host)
            time.sleep(1.5)  # ten seconds on that machine
            raise socket.gaierror(-3, "Temporary failure in name resolution")
        monkeypatch.setattr(socket, "getaddrinfo", lookup)
        _at(monkeypatch, "dolt")
        yield asked
        return
    with socket.create_server(("127.0.0.1", 0)) as server:
        taken = []

        def take():
            while True:
                try:
                    taken.append(server.accept()[0])
                except OSError:
                    return
                asked.append("connected")
        threading.Thread(target=take, daemon=True).start()
        monkeypatch.setattr(beads, "CONNECT_S", 1.0)
        _at(monkeypatch, "127.0.0.1", server.getsockname()[1])
        yield asked
        for sock in taken:
            sock.close()


def _longest_silence(work):
    """The longest time the loop did nothing else while *work* ran on it."""
    async def main():
        silence, last, over = 0.0, time.monotonic(), asyncio.Event()

        async def beat():
            nonlocal silence, last
            while not over.is_set():
                await asyncio.sleep(0.005)
                now = time.monotonic()
                silence, last = max(silence, now - last), now
        beating = asyncio.create_task(beat())
        await asyncio.sleep(0.02)
        said = await work()
        await asyncio.sleep(0.02)
        over.set()
        await beating
        return silence, said
    return asyncio.run(main())


def test_the_loop_is_never_held_and_the_server_is_asked_once(nobody):
    async def pages():
        said = []
        for _ in range(12):  # page routes, one after the other
            said.append(beads.get_bead_counts())
            await asyncio.sleep(0.01)
        await asyncio.sleep(1.6)  # the thread has found out by now
        said.append(beads.get_bead_counts())
        return said
    silence, said = _longest_silence(pages)
    assert said == [{}] * 13
    assert silence < 0.3, silence  # 0.2 for the first who asks, nobody after
    assert len(nobody) == 1


def test_a_thread_waits_for_it_no_longer_than_the_limit(nobody, monkeypatch):
    monkeypatch.setattr(beads, "CONNECT_S", 0.5)
    began = time.monotonic()
    with pytest.raises((OSError, pymysql.err.MySQLError)):
        beads._connect(None)
    assert time.monotonic() - began < 1.2  # the name's lookup counts too


class Tracker:
    """One that answers, after *takes* seconds."""

    def __init__(self, monkeypatch, takes=0.0):
        self.dialled, self.takes = [], takes
        _at(monkeypatch, "tracker")
        monkeypatch.setattr(beads.pymysql, "connect", self.connect)

    def connect(self, **kw):
        self.dialled.append(threading.get_ident())
        time.sleep(self.takes)
        return self

    alive = True

    def ping(self, reconnect=True):
        assert reconnect is False, "dialling again is for _connect"
        if not self.alive:
            raise pymysql.err.OperationalError(2013, "Lost connection")


def test_with_a_tracker_the_first_question_on_the_loop_is_answered(monkeypatch):
    tracker = Tracker(monkeypatch, takes=0.03)

    async def ask():
        return [beads._get_conn(None), beads._get_conn(None)]
    _, said = _longest_silence(ask)
    assert said == [tracker, tracker] and len(tracker.dialled) == 1
    assert tracker.dialled[0] != threading.get_ident()


def test_a_slow_start_of_it_shows_no_empty_board(monkeypatch):
    """The dashboard asks when it starts; whoever comes first finds it."""
    tracker = Tracker(monkeypatch, takes=0.4)
    beads.look_for_tracker()
    time.sleep(0.5)

    async def ask():
        return beads._get_conn(None)
    silence, said = _longest_silence(ask)
    assert said is tracker and silence < 0.1 and len(tracker.dialled) == 1


def test_a_slow_moment_of_a_known_tracker_shows_no_empty_board(monkeypatch):
    """Every organization, and every new start of the tracker, dials anew."""
    tracker = Tracker(monkeypatch)

    async def ask():
        beads._get_conn(None)
        tracker.takes = 0.5
        return beads._get_conn("library")
    _, said = _longest_silence(ask)
    assert said is tracker and len(tracker.dialled) == 2


def test_a_connection_that_lay_for_long_is_tried_first(monkeypatch):
    tracker = Tracker(monkeypatch)
    beads.look_for_tracker()
    dial = next(iter(beads._dials.values()))
    assert dial.done.wait(5)
    dial.made -= 3600
    tracker.alive = False
    assert beads._connect(None) is tracker and len(tracker.dialled) == 2


def test_a_tracker_that_started_anew_is_found_again_on_the_loop(monkeypatch):
    tracker = Tracker(monkeypatch)

    async def ask():
        beads._get_conn(None)
        tracker.alive = False
        beads._get_conn(None)
        tracker.alive = True
        return beads._get_conn(None)
    _, said = _longest_silence(ask)
    assert said is tracker and len(tracker.dialled) == 2


def test_two_who_ask_at_once_get_a_connection_each(monkeypatch):
    class One(Tracker):
        def connect(self, **kw):
            super().connect(**kw)
            return object()
    One(monkeypatch, takes=0.05)
    got = []
    threads = [threading.Thread(target=lambda: got.append(beads._connect(None))) for _ in range(5)]
    [t.start() for t in threads]
    [t.join(5) for t in threads]
    assert len(got) == 5 and len(set(map(id, got))) == 5
    assert beads._dials == {}


@pytest.mark.parametrize("known, limit", [(False, 0.2), (True, 0.5)])
def test_whoever_always_comes_second_waits_no_longer_either(monkeypatch, known, limit):
    """Several threads and the loop dial at once, and the connection the loop
    waited for is another's each time."""
    tracker = Tracker(monkeypatch, takes=0.15)
    monkeypatch.setattr(beads, "LOOP_WAITS_FOR_KNOWN_S", 0.5)
    monkeypatch.setattr(beads.pymysql, "connect", lambda **kw: tracker.connect(**kw) and None)  # taken already
    if known:
        beads._answered.add(("tracker", 3307))

    async def ask():
        with pytest.raises(OSError):
            for _ in range(20):
                beads._connect(None)
            raise AssertionError("it never ended")
    began = time.monotonic()
    silence, _ = _longest_silence(ask)
    assert silence < limit + 0.1 and time.monotonic() - began < limit + 0.5


def test_the_watcher_asks_beside_the_loop():
    from tools.dashboard import server

    asked = []

    def slow():
        asked.append(threading.get_ident())
        time.sleep(0.5)

    class Bus:
        def subscribe(self, **kw):
            return asyncio.Queue()

        async def broadcast(self, *a, **kw):
            pass

    async def nothing(*a):
        pass
    watcher = server._DispatchWatcher(bus=Bus(), data_version_fn=lambda: 1, dolt_head_fn=slow, recompute_fn=nothing,
                                      reconcile_fn=nothing, orphan_fn=nothing)

    async def ticks():
        await watcher.prime()
        await watcher.tick()
    silence, _ = _longest_silence(ticks)
    assert silence < 0.2 and len(asked) == 2 and threading.get_ident() not in asked
