"""The connector executes a delegated pull; it never chooses one (auto-ew9wf).

The dashboard pulls and the connector holds the relay adapter, so the pull is
delegated as an operation. A pull runs for minutes and the control protocol is
one request/reply, so the op returns a job id immediately and the outcome is
polled.
"""

from __future__ import annotations

import asyncio
import types

import pytest

from tools.network import fleet_relay_carrier as carrier

PEER = "ab" * 32
PERSONA = "cd" * 32
SLOT = "ef" * 32


class _Refused(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _runtime(pull):
    scheduler = types.SimpleNamespace(_pull_scope=pull)
    return types.SimpleNamespace(scheduler=scheduler)


@pytest.fixture(autouse=True)
def _clean():
    carrier._RELAY_PULLS.clear()
    yield
    carrier._RELAY_PULLS.clear()


async def _start(runtime, operation_id="op-1"):
    # Slot supplied explicitly here so these tests cover the JOB machinery;
    # resolution from the relay's slot list is covered separately.
    return await carrier.start_relay_pull(
        None, runtime, peer_machine_pub=PEER, persona_pub=PERSONA,
        machine=SLOT, scope="autonomy", operation_id=operation_id,
    )


def test_it_returns_immediately_and_reports_done_after(  ):
    started = asyncio.Event()

    async def pull(machine_pub, addresses, scope, **kw):
        started.set()
        assert kw["relay_slot"] == (PERSONA, SLOT)
        assert list(addresses) == [], "a relay pull dials no direct address"

    async def run():
        reply = await _start(_runtime(pull))
        assert reply == {"ok": True, "operation_id": "op-1", "state": "running"}
        await asyncio.wait_for(started.wait(), 1)
        await carrier._RELAY_PULLS["op-1"]["task"]
        return carrier.relay_pull_status("op-1")

    status = asyncio.run(run())
    assert status["state"] == "done" and status["scope"] == "autonomy"


def test_an_unarmed_process_says_so_rather_than_pretending():
    async def run():
        return await _start(types.SimpleNamespace(scheduler=None))

    reply = asyncio.run(run())
    assert reply["ok"] is False and reply["error_kind"] == "not-armed"


def test_resubmitting_a_live_operation_does_not_start_a_second_pull():
    """One open per operation — the promise auto-ieh3l made auto-fh2nv,
    enforced here too so a caller that lost its reply cannot create a storm."""
    calls = []
    release = asyncio.Event()

    async def pull(machine_pub, addresses, scope, **kw):
        calls.append(scope)
        await release.wait()

    async def run():
        runtime = _runtime(pull)
        first = await _start(runtime)
        second = await _start(runtime)
        release.set()
        await carrier._RELAY_PULLS["op-1"]["task"]
        return first, second

    first, second = asyncio.run(run())
    assert first["state"] == "running" and second.get("duplicate") is True
    assert calls == ["autonomy"], "the second submission started nothing"


def test_a_failure_carries_the_carriers_taxonomy_across_the_socket():
    """The dashboard's controller decides stand-down vs retry vs stop from
    these fields; flattening them here would make that decision impossible on
    the far side."""
    async def pull(machine_pub, addresses, scope, **kw):
        raise _Refused("operation-already-open")

    async def run():
        await _start(_runtime(pull))
        await carrier._RELAY_PULLS["op-1"]["task"]
        return carrier.relay_pull_status("op-1")

    status = asyncio.run(run())
    assert status["state"] == "failed"
    assert status["reason"] == "operation-already-open"
    assert "Refused" in status["error"]


def test_an_unknown_operation_is_unknown_not_failed():
    """Different facts: 'never started' and 'started and failed' want
    different responses from the caller."""
    status = carrier.relay_pull_status("never-existed")
    assert status["ok"] is False
    assert status["error_kind"] == "unknown-operation"


def test_a_finished_job_is_retained_so_a_late_poll_still_learns():
    async def pull(machine_pub, addresses, scope, **kw):
        return None

    async def run():
        await _start(_runtime(pull))
        await carrier._RELAY_PULLS["op-1"]["task"]

    asyncio.run(run())
    assert carrier.relay_pull_status("op-1")["state"] == "done"
    assert carrier.RELAY_PULL_RETENTION_S >= 60, (
        "a poller must not race the reaper"
    )


def test_the_slot_source_is_recorded_not_assumed():
    """Which source answered — the relay's live slot list today, the
    descriptor's locator once that lands — is carried on the job so a reader
    can tell the two apart instead of inferring it from dates."""
    async def pull(machine_pub, addresses, scope, **kw):
        return None

    async def run():
        await _start(_runtime(pull))
        await carrier._RELAY_PULLS["op-1"]["task"]
        return carrier.relay_pull_status("op-1")

    assert asyncio.run(run())["slot_source"] == "caller"


def test_a_peer_outside_the_roster_gets_no_slot():
    """The roster says who is a peer. A slot for a machine it does not carry
    is not a peer's slot, and resolution must refuse rather than dial it."""
    authenticator = types.SimpleNamespace(
        _roster_entries=lambda: (), root_pub="cc" * 32,
    )
    runtime = types.SimpleNamespace(
        scheduler=types.SimpleNamespace(authenticator=authenticator),
    )

    async def run():
        return await carrier.start_relay_pull(
            None, runtime, peer_machine_pub=PEER, scope="autonomy",
            operation_id="op-outside",
        )

    reply = asyncio.run(run())
    assert reply["ok"] is False and reply["error_kind"] == "no-slot"
    assert "not in the active roster" in reply["error"]


# ── one pull per computer and organization at a time ───────────


def _pulls(*, fails: bool = False):
    """A runtime whose pulls run until released, and what was started."""
    started, release = [], asyncio.Event()

    async def pull(machine_pub, addresses, scope, **kw):
        started.append((machine_pub, scope, kw["relay_operation_id"]))
        await release.wait()
        if fails:
            raise ConnectionError("the peer's stream went silent")
    runtime = _runtime(pull)
    runtime.scheduler._org_channels = lambda: {"autonomy": object(), "other": object()}
    return runtime, started, release


async def _ask(runtime, operation_id, *, peer=PEER, scope="autonomy", **kw):
    reply = await carrier.start_relay_pull(
        None, runtime, peer_machine_pub=peer, persona_pub=PERSONA, machine=SLOT,
        scope=scope, operation_id=operation_id, **kw)
    await asyncio.sleep(0)
    return reply


def test_a_pull_that_outlasts_who_asked_is_joined_and_not_started_again():
    """A first copy runs for hours. Whoever asked for it stops waiting after a
    while and asks again, under a new operation id each time."""
    async def run():
        runtime, started, release = _pulls()
        await _ask(runtime, "op-1")
        for later in ("op-2", "op-3"):
            assert await _ask(runtime, later) == {"ok": True, "operation_id": "op-1", "state": "running", "duplicate": True}
        assert started == [(PEER, "autonomy", "op-1")]
        release.set()
        await carrier._RELAY_PULLS["op-1"]["task"]
        assert carrier.relay_pull_status("op-1")["state"] == "done"
        assert (await _ask(runtime, "op-4"))["operation_id"] == "op-4" and len(started) == 2      # the next round
    asyncio.run(run())


def test_another_computer_organization_or_kind_of_job_starts_its_own():
    async def run():
        runtime, started, release = _pulls()
        await _ask(runtime, "op-1")
        await _ask(runtime, "op-2", peer="12" * 32)
        await _ask(runtime, "op-3", scope="other")
        await _ask(runtime, "op-4", org_scope="autonomy")        # the same name as the person's own computers use, over the organization
        assert [op for _p, _s, op in started] == ["op-1", "op-2", "op-3", "op-4"]
        release.set()
    asyncio.run(run())


def test_a_dead_pull_ends_and_leaves_its_place():
    """The pull itself gives up on a peer that says nothing (its stream's
    silence bound); from then on the next one starts."""
    async def run():
        runtime, started, release = _pulls(fails=True)
        await _ask(runtime, "op-1")
        release.set()
        await carrier._RELAY_PULLS["op-1"]["task"]
        assert carrier.relay_pull_status("op-1")["state"] == "failed"
        assert (await _ask(runtime, "op-2"))["operation_id"] == "op-2" and len(started) == 2
    asyncio.run(run())


def test_who_asks_again_waits_for_the_pull_that_runs():
    """The dashboard's half follows the id it was given back, so the running
    pull's end is its own answer."""
    asked, polled = [], []

    def control(org, op, args, timeout=30.0):
        if op == "fleet-relay-pull":
            asked.append(args["operation_id"])
            return {"ok": True, "operation_id": "op-running", "state": "running", "duplicate": True}
        polled.append(args["operation_id"])
        return {"ok": True, "state": "running" if len(polled) < 3 else "done", "slot_source": "caller"}

    delegate = carrier.relay_pull_delegate(control, poll_interval=0.001)
    out = asyncio.run(delegate(peer_machine_pub=PEER, scope="autonomy", operation_id="op-new", org="autonomy", slot=(PERSONA, SLOT)))
    assert out["outcome"] == "ok" and asked == ["op-new"] and set(polled) == {"op-running"}


def test_ones_own_other_computer_asked_twice_gives_one_pull(monkeypatch):
    """Both halves as they are: the dashboard's request without a slot and
    without an organization, answered by the connector. Asked again while the
    first copy runs, both follow that one, and both hear its end."""
    async def resolve(*_args, **_kw):
        return (PERSONA, SLOT), "org-slots"
    monkeypatch.setattr(carrier, "resolve_peer_slot", resolve)

    async def run():
        runtime, started, release = _pulls()
        runtime.scheduler._org_channels = lambda: {"autonomy": object()}
        loop, answers = asyncio.get_running_loop(), []

        def control(_org, op, args, timeout=30.0):
            if op == "fleet-relay-pull-status":
                return carrier.relay_pull_status(args["operation_id"])
            answers.append(asyncio.run_coroutine_threadsafe(
                carrier.start_relay_pull(None, runtime, **args), loop).result(5))
            return answers[-1]

        delegate = carrier.relay_pull_delegate(control, poll_interval=0.01)
        asks = [asyncio.create_task(delegate(peer_machine_pub=PEER, scope="personal", operation_id=op))
                for op in ("op-1", "op-2")]
        while len(answers) < 2:
            await asyncio.sleep(0.01)
        assert sorted(bool(a.get("duplicate")) for a in answers) == [False, True]
        assert len(started) == 1 and not any(a.done() for a in asks)
        release.set()
        assert [a["outcome"] for a in await asyncio.gather(*asks)] == ["ok", "ok"]
        assert len(started) == 1
    asyncio.run(asyncio.wait_for(run(), 20))
