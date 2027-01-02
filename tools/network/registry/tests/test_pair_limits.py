"""One organization cannot take the relay from the others: places, and speed.

The broker is driven as in test_directed_stream; the last test runs the real
relay with real sockets, one organization pushing as hard as it can while
another synchronizes and steers a session."""

from __future__ import annotations

import asyncio
import contextlib
import os
import time

import pytest

from tools.network.idkit import KeyPair
from tools.network.registry import directed_stream as ds
from tools.network.registry.grants import DEFAULT_GRANT, PLACES, Grant, Places
from tools.network.registry.pair_rate import PairRate
from tools.network.registry.relay import TunnelHub
from tools.network.registry.tests.test_directed_stream import (
    CAP, FRAME, MACHINE_A, MACHINE_B, MACHINE_C, args, opened, settle, tunnel,
)
from tools.network.registry.tests.test_directed_stream_e2e import (
    PERSONA, Machine, _free_port, _live_registry, _register,
)
from tools.network.relaykit.frames import FRAME_DATA
from tools.network.relaykit.fleet_stream_wire import (
    CAP_MEMBER_MESSAGE, CAP_SESSION_CONTROL, FLEET_STREAM_MAX_MESSAGE, build_fleet_credit,
    build_fleet_open_ok, PAIR_CAPS_FOR_CAPABILITY,
)

MIB = 1024 * 1024
BOTH = (CAP, CAP_SESSION_CONTROL)


def _op(n: int) -> str:
    return f"{n:032x}"


def _broker(hub, *, granted=(), **kw):
    grant = Grant(8 * MIB, 512)
    return ds.DirectedStreamBroker(
        hub, open_deadline=30,
        grants=lambda org: grant if org in granted else DEFAULT_GRANT, **kw)


def _two(hub, org):
    return tunnel(hub, MACHINE_A, org=org, caps=BOTH), tunnel(hub, MACHINE_B, org=org, caps=BOTH)


async def _fill(broker, a, b, start, count, capability=CAP):
    for n in range(start, start + count):
        await broker.open(a, args(b.machine, _op(n)), capability=capability)


# -- places -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_an_organization_holds_its_share_whatever_machine_asks():
    hub = TunnelHub()
    broker = _broker(hub, places={CAP: Places(per_org=3, reserved=0)})
    a, b = _two(hub, "org-a")
    c = tunnel(hub, MACHINE_C, org="org-a", caps=BOTH)
    await _fill(broker, a, b, 0, 2)
    await _fill(broker, b, c, 2, 1)
    with pytest.raises(ds.DirectedStreamError, match="^organization-pair-cap$"):
        await broker.open(c, args(a.machine, _op(9)))
    # Another organization, and another kind of pair, are not touched by it.
    await _fill(broker, *_two(hub, "org-b"), 10, 3)
    await _fill(broker, a, b, 20, 1, CAP_SESSION_CONTROL)
    # A place given back is a place again.
    pair = next(p for p in broker._pairs.values() if p.source.tunnel is a)
    pair.source.on_close()
    await settle()
    await _fill(broker, a, b, 30, 1)
    await broker.close_all()


@pytest.mark.asyncio
async def test_a_crowd_leaves_the_kept_places_to_those_with_a_grant():
    hub = TunnelHub()
    broker = _broker(hub, granted={"org-g"}, pairs_per_process=8,
                     places={CAP: Places(per_org=2, reserved=2)})
    for n in range(3):
        await _fill(broker, *_two(hub, f"org-{n}"), 10 * n, 2)
    stranger = _two(hub, "org-late")
    with pytest.raises(ds.DirectedStreamError, match="^pair-cap-process$"):
        await broker.open(stranger[0], args(MACHINE_B, _op(90)))
    granted = _two(hub, "org-g")
    await _fill(broker, *granted, 100, 2)
    with pytest.raises(ds.DirectedStreamError, match="^pair-cap-process$"):
        await broker.open(granted[0], args(MACHINE_B, _op(109)))
    await broker.close_all()


def test_the_places_carry_four_machines_and_bound_what_strangers_make_us_hold():
    each_way_between_four = 4 * 3
    held = 0
    for capability, places in PLACES.items():
        _tunnel, process = PAIR_CAPS_FOR_CAPABILITY[capability]
        assert places.per_org >= each_way_between_four
        held += (process - places.reserved) * 2 * places.window_bytes
    assert held <= 304 * MIB


# -- speed --------------------------------------------------------------------


def _rate(clock):
    unit = 1000         # in thousands of bytes, so that a burst holds a frame
    rate = PairRate(org_rate=100 * unit, burst=1000 * unit,
                    kept=200 * unit, clock=clock)

    class _InThousands:
        _orgs = property(lambda self: rate._orgs)

        def wait_for(self, org, grant, size, *, sync):
            return rate.wait_for(org, grant, size * unit, sync=sync)

        def spend(self, org, grant, size):
            rate.spend(org, grant, size * unit)

    return _InThousands()


def test_each_has_its_own_rate_whatever_the_others_send():
    now = [0.0]
    rate, paid = _rate(lambda: now[0]), Grant(MIB, 256, rate_bytes=500_000)

    def carried(orgs, grant, seconds):
        done = dict.fromkeys(orgs, 0)
        end = now[0] + seconds
        while now[0] < end:
            for org in orgs:
                while rate.wait_for(org, grant, 10, sync=False) == 0:
                    rate.spend(org, grant, 10)
                    done[org] += 10
            now[0] += 0.1
        return done

    carried(["a", "b", "c"], DEFAULT_GRANT, 30)                 # use up the bursts
    alone = carried(["a"], DEFAULT_GRANT, 30)["a"]
    assert 2900 <= alone <= 3300
    many = ["a", *(f"org-{n}" for n in range(30))]
    carried(many, DEFAULT_GRANT, 30)                            # all without a burst left
    together = carried(many, DEFAULT_GRANT, 30)
    assert all(2900 <= done <= 3300 for done in together.values())      # thirty others slow nobody
    carried(["p"], paid, 5)
    assert 14_500 <= carried(["p"], paid, 30)["p"] <= 15_500    # as its grant says


def test_as_it_is_delivered_ten_free_ones_each_have_their_full_speed():
    now, orgs = [0.0], [f"org-{n}" for n in range(10)]
    rate = PairRate(clock=lambda: now[0])
    for org in orgs:
        rate.spend(org, DEFAULT_GRANT, 256 * MIB)               # the bursts are gone
    now[0] = 10.0
    for org in orgs:
        assert rate.wait_for(org, DEFAULT_GRANT, 80 * MIB, sync=False) == 0
        rate.spend(org, DEFAULT_GRANT, 80 * MIB)                # ten seconds at 8 MiB
        assert rate.wait_for(org, DEFAULT_GRANT, MIB, sync=False) > 0


def test_a_burst_that_could_never_carry_a_frame_is_refused():
    with pytest.raises(ValueError):
        PairRate(burst=MIB, kept=MIB)


def test_synchronization_leaves_the_rest_to_steering_and_coming_back_gains_nothing():
    now = [0.0]
    rate = _rate(lambda: now[0])
    while rate.wait_for("a", DEFAULT_GRANT, 100, sync=True) == 0:
        rate.spend("a", DEFAULT_GRANT, 100)
    assert rate.wait_for("a", DEFAULT_GRANT, 100, sync=True) > 0
    assert rate.wait_for("a", DEFAULT_GRANT, 100, sync=False) == 0
    # Many others come; this one is still owing, so it is not forgotten.
    for n in range(3000):
        rate.wait_for(f"org-{n}", DEFAULT_GRANT, 1, sync=False)
    assert len(rate._orgs) <= 1100
    assert rate.wait_for("a", DEFAULT_GRANT, 100, sync=True) > 0


@pytest.mark.asyncio
async def test_slowed_data_waits_and_steering_and_controls_go_ahead():
    hub = TunnelHub()
    now = [0.0]
    broker = _broker(hub, rate=PairRate(
        org_rate=FRAME, burst=4 * FRAME, kept=2 * FRAME, clock=lambda: now[0]))
    a, b = _two(hub, "org-a")
    sync = await opened(broker, a, b)
    steer = broker.pair((await broker.open(
        a, args(b.machine, _op(5)), capability=CAP_SESSION_CONTROL))["pair_id"])
    for leg in steer.legs:
        leg.on_ctrl_raw(ds_open_ok(leg))
    await settle(6)
    for _ in range(4):
        sync.source.on_data(b"s" * FRAME)
    await settle(12)
    to_b = lambda pair: b.ws.of(FRAME_DATA, pair.destination.channel_id)
    assert len(to_b(sync)) == 2                 # down to what is kept for the others
    steer.source.on_data(b"k" * 100)
    await settle(6)
    assert [f.payload for f in to_b(steer)] == [b"k" * 100]
    assert not sync.done and sync.destination.queued_bytes == 2 * FRAME
    now[0] += 10                                 # time passes: the rest follows, in order
    broker._wake(b)
    await settle(12)
    assert len(to_b(sync)) == 4 and not sync.done
    await broker.close_all()


def ds_open_ok(leg):
    return build_fleet_open_ok(nonce=leg.nonce, bytes_=4 * FRAME, slots=4)


def test_ten_at_full_speed_each_get_their_part():
    """Ten organizations send as fast as they may; nobody is left behind,
    though each has a sender of its own and they don't queue."""
    async def run():
        hub = TunnelHub()
        broker = _broker(hub, rate=PairRate(
            org_rate=20 * FRAME, burst=2 * FRAME, kept=0))
        pairs, tasks = [], []
        for n in range(10):
            a, b = _two(hub, f"org-{n}")
            pair = await opened(broker, a, b)
            pairs.append((pair, b))

            async def push(pair=pair, b=b):
                done = 0
                while True:
                    while pair.source.send_window.can_send(FRAME):
                        pair.source.on_data(b"s" * FRAME)
                    await asyncio.sleep(0.002)
                    arrived = len(b.ws.of(FRAME_DATA))
                    if arrived > done:
                        pair.destination.on_ctrl_raw(build_fleet_credit(
                            bytes_=(arrived - done) * FRAME, slots=arrived - done))
                        done = arrived
            tasks.append(asyncio.create_task(push()))
        await asyncio.sleep(3)
        for task in tasks:
            assert not task.done()
            task.cancel()
        carried = [len(b.ws.of(FRAME_DATA)) for _pair, b in pairs]
        await broker.close_all()
        return carried

    carried = asyncio.run(run())
    print(f"\n[ten at full speed] {carried}")
    assert min(carried) >= sum(carried) / 10 / 2


@pytest.mark.asyncio
async def test_a_wait_ends_by_itself():
    hub = TunnelHub()
    broker = _broker(hub, rate=PairRate(org_rate=20 * FRAME,
                                        burst=FRAME, kept=0))
    a, b = _two(hub, "org-a")
    pair = await opened(broker, a, b)
    for _ in range(4):
        pair.source.on_data(b"s" * FRAME)
    started = time.monotonic()
    while len(b.ws.of(FRAME_DATA)) < 4 and time.monotonic() - started < 5:
        await asyncio.sleep(0.01)
    assert 0.1 <= time.monotonic() - started < 2      # three frames at twenty a second
    await broker.close_all()


# -- the smaller window -------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("capability, granted, window", [
    (CAP, False, 512), (CAP_SESSION_CONTROL, False, 256), (CAP_MEMBER_MESSAGE, False, 256),
    (CAP_SESSION_CONTROL, True, 8 * 1024),
])
async def test_each_kind_of_pair_has_its_window(capability, granted, window):
    hub = TunnelHub()
    broker = _broker(hub, granted={"org-a"} if granted else ())
    caps = (capability, ds.CAP_FLEET_GRANTS)
    a, b = (tunnel(hub, machine, org="org-a", caps=caps) for machine in (MACHINE_A, MACHINE_B))
    pair = broker.pair((await broker.open(a, args(b.machine), capability=capability))["pair_id"])
    for leg in pair.legs:
        leg.on_ctrl_raw(build_fleet_open_ok(nonce=leg.nonce, bytes_=16 * MIB, slots=1024))
    await settle(6)
    assert {leg.send_window.bytes for leg in pair.legs} == {window * 1024}
    await broker.close_all()


def test_the_largest_message_arrives_whole_through_the_window():
    """A message as large as the window, with its framing larger, both ways at
    once: it goes in pieces and arrives byte for byte."""
    async def run(port):
        root, org = KeyPair.generate(), "77777777-7777-4777-8777-777777777773"
        _register(port, root, org)
        a, b = [await Machine(root, port, org=org).start() for _ in range(2)]
        try:
            left = await a.connector.fleet_streams.open(PERSONA, b.slot)
            right = await asyncio.wait_for(b.connector.fleet_streams.accepted.get(), 5)
            assert left.send_window.bytes == right.send_window.bytes == 512 * 1024
            out, back = ([os.urandom(FLEET_STREAM_MAX_MESSAGE) for _ in range(4)] for _ in "ab")

            async def send(end, messages):
                for message in messages:
                    await end.send(message)

            async def receive(end):
                return [await asyncio.wait_for(end.recv(), 10) for _ in range(4)]

            _s, _s2, got, returned = await asyncio.gather(
                send(left, out), send(right, back), receive(right), receive(left))
            assert got == out and returned == back
        finally:
            await a.stop()
            await b.stop()

    port = _free_port()
    with _live_registry(port):
        asyncio.run(run(port))


# -- the real relay -----------------------------------------------------------


def test_one_pushes_and_the_other_goes_on():
    port = _free_port()
    with _live_registry(port) as app:
        broker = app.state.directed_streams
        broker.rate = PairRate(org_rate=4 * MIB, burst=MIB, kept=MIB // 4)
        loud, quiet = asyncio.run(_push(port))
    print(f"\n[pair limits] loud {loud:.1f} MiB/s, quiet {quiet}")
    assert loud <= 4 * 1.3                      # it is held to its rate
    assert loud >= 4 * 0.6                      # and gets it: slowed, not cut
    assert quiet["echoes"] >= 20 and quiet["slowest"] < 1.0


async def _push(port):
    root, other = KeyPair.generate(), KeyPair.generate()
    orgs = ("77777777-7777-4777-8777-777777777771", "77777777-7777-4777-8777-777777777772")
    _register(port, root, orgs[0])
    _register(port, other, orgs[1])
    machines = [await Machine(key, port, org=org).start()
                for key, org in ((root, orgs[0]), (root, orgs[0]), (other, orgs[1]), (other, orgs[1]))]
    tasks = []
    try:
        async def pair(a, b):
            left = await a.connector.fleet_streams.open(PERSONA, b.slot)
            return left, await asyncio.wait_for(b.connector.fleet_streams.accepted.get(), 5)

        received = 0
        # The largest message there is.
        block = os.urandom(FLEET_STREAM_MAX_MESSAGE)

        async def push(end):
            while True:
                await end.send(block)

        async def drain(end):
            nonlocal received
            while True:
                size = len(await end.recv())    # first, or four of these lose counts
                received += size

        for _ in range(4):
            left, right = await pair(machines[0], machines[1])
            tasks += [asyncio.create_task(push(left)), asyncio.create_task(drain(right))]
        left, right = await pair(machines[2], machines[3])

        async def echo():
            while True:
                await right.send(await right.recv())

        tasks.append(asyncio.create_task(echo()))
        await asyncio.sleep(0.7)                # the burst is over
        received, started, times = 0, time.monotonic(), []
        while time.monotonic() - started < 4:
            sent = time.monotonic()
            await left.send(b"key" * 100)
            assert await asyncio.wait_for(left.recv(), 5) == b"key" * 100
            times.append(time.monotonic() - sent)
            await asyncio.sleep(0.02)
        loud = received / (time.monotonic() - started) / MIB
        assert not [t for t in tasks if t.done()]
        return loud, {"echoes": len(times), "slowest": round(max(times), 3)}
    finally:
        for task in tasks:
            task.cancel()
        with contextlib.suppress(Exception):
            await asyncio.gather(*tasks, return_exceptions=True)
        for machine in machines:
            await machine.stop()
