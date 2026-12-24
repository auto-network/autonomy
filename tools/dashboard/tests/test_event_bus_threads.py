"""An event that comes from a thread reaches its subscribers at once, once,
and in order.

Seen 2026-12-24: from a thread the bus filled queues that belong to the event
loop. That didn't wake the loop, so a page heard of a save 2.7 s late, when
the loop woke for something else."""

from __future__ import annotations

import asyncio
import threading
import time

from tools.dashboard.event_bus import EventBus


def _events(got):
    return [(data["n"], seq) for topic, data, seq in got if topic == "x"]


def test_a_sleeping_loop_is_woken():
    async def main():
        bus = EventBus()
        queue, sent = bus.subscribe(), []
        asyncio.get_running_loop().call_later(5, lambda: None)  # nothing else wakes it

        def save():
            time.sleep(0.2)
            sent.append(time.monotonic())
            bus.broadcast_sync("x", {"n": 1}, dedup=False)
        threading.Thread(target=save).start()
        await queue.get()
        return time.monotonic() - sent[0]
    assert asyncio.run(main()) < 0.05


def test_a_hundred_from_four_threads_and_the_loop_come_once_and_in_order():
    async def main():
        bus = EventBus()
        queues, got = [bus.subscribe() for _ in range(3)], []

        def saves(thread):
            for n in range(25):
                bus.broadcast_sync("x", {"n": (thread, n)}, dedup=False)
        threads = [threading.Thread(target=saves, args=(t,)) for t in range(4)]
        [t.start() for t in threads]
        for n in range(25):
            await bus.broadcast("x", {"n": ("loop", n)}, dedup=False)
            await asyncio.sleep(0)
        await asyncio.to_thread(lambda: [t.join(5) for t in threads])
        for queue in queues:
            got.append(_events([await asyncio.wait_for(queue.get(), 2) for _ in range(125)]))
            assert queue.empty()
        return got
    got = asyncio.run(main())
    for events in got:
        assert [seq for _, seq in events] == list(range(1, 126))
        assert len({n for n, _ in events}) == 125
        for who in (0, 1, 2, 3, "loop"):  # and each one's own in its order
            assert [n for (w, n), _ in events if w == who] == list(range(25))


def test_on_the_loop_it_is_there_at_once():
    async def main():
        bus = EventBus()
        queue = bus.subscribe()
        bus.broadcast_sync("x", {"n": 1})
        return _events([queue.get_nowait()])
    assert asyncio.run(main()) == [(1, 1)]


def test_whoever_comes_while_threads_send_misses_none_and_gets_none_twice():
    async def main():
        bus, go = EventBus(), True

        def send():
            n = 0
            while go:
                n += 1
                bus.broadcast_sync("x", {"n": n}, dedup=False)
        sending = threading.Thread(target=send)
        sending.start()
        seen = []
        for _ in range(30):
            queue = bus.subscribe()
            got = [await asyncio.wait_for(queue.get(), 2) for _ in range(20)]
            bus.unsubscribe(queue)
            seen.append([data["n"] for _, data, _ in got])
        go = False
        await asyncio.to_thread(sending.join)
        return seen
    for numbers in asyncio.run(main()):
        assert numbers == list(range(numbers[0], numbers[0] + 20))


def test_a_subscriber_whose_loop_is_gone_breaks_no_save():
    bus, kept = EventBus(), []

    async def leave():
        kept.append(bus.subscribe())
        waiting = asyncio.ensure_future(kept[0].get())
        await asyncio.sleep(0)
        kept.append(waiting)
    loop = asyncio.new_event_loop()
    loop.run_until_complete(leave())
    loop.close()

    async def main():
        queue = bus.subscribe()
        await asyncio.to_thread(bus.broadcast_sync, "x", {"n": 1})
        return _events([await asyncio.wait_for(queue.get(), 1)])
    assert asyncio.run(main()) == [(1, 1)]
    assert bus._outbox == {}
