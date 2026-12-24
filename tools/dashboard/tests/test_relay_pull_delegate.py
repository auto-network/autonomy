"""The dashboard's half of the relay fallback (auto-ew9wf).

It does not dial: fleet_relay_connect needs the adapter in the CONNECTOR
process. It sends an operation and polls, keeping the controller on this side
— this machine still has exactly one opener per peer.

Written after the delegate imported cleanly, built cleanly, and would have
raised NameError the first time a peer's direct addresses failed, because
asyncio was not imported in the module. "It imports" and "it runs" are
different claims, so these drive it.
"""

from __future__ import annotations

import asyncio

import pytest

from tools.dashboard import fleet_enrollment_routes as fer
from tools.dashboard import link_serving_supervisor as sup

PEER = "ab" * 32


@pytest.fixture(autouse=True)
def opted_in(monkeypatch):
    """These drive the personal relay fallback, which runs only for a person
    who opted in to registering (auto-m2op1, test_registration_choice)."""
    from tools.dashboard import registration_choice

    monkeypatch.setattr(registration_choice, "registry_enabled", lambda: True)


@pytest.fixture
def control(monkeypatch):
    """Stand in for the connector's control socket, recording the exchange."""
    state = {"calls": [], "start": None, "statuses": []}

    def fake_control(org, op, args, timeout=30.0):
        state["calls"].append((op, args))
        if op == "fleet-relay-pull":
            return state["start"] or {
                "ok": True, "operation_id": args["operation_id"],
                "state": "running",
            }
        return state["statuses"].pop(0)

    monkeypatch.setattr(sup, "control", fake_control)
    return state


def _run(delegate):
    return asyncio.run(delegate(
        peer_machine_pub=PEER, scope="autonomy", operation_id="op-1",
    ))


def test_a_completed_pull_reports_relay_and_its_slot_source(control):
    control["statuses"] = [{"ok": True, "state": "done", "scope": "autonomy",
                            "slot_source": "org-slots"}]
    out = _run(fer._relay_pull_delegate(poll_interval=0.01))
    assert out == {"outcome": "ok", "channel": "relay",
                   "slot_source": "org-slots"}
    assert [op for op, _ in control["calls"]] == [
        "fleet-relay-pull", "fleet-relay-pull-status",
    ]


def test_the_dashboard_sends_no_slot_and_lets_the_connector_resolve(control):
    """It knows a peer by durable roster key; which slot that peer serves
    under is the relay's answer, and the relay connection is over there."""
    control["statuses"] = [{"ok": True, "state": "done", "scope": "autonomy"}]
    _run(fer._relay_pull_delegate(poll_interval=0.01))
    _, args = control["calls"][0]
    assert args["peer_machine_pub"] == PEER
    assert "persona_pub" not in args and "machine" not in args


def test_the_connector_takes_a_pull_from_the_persons_own_other_computer(monkeypatch):
    """The request as it is sent, answered by the connector's real code: the
    person's own computers have no organization channel between them, so a
    request that names one, even "personal", is refused before it begins."""
    from tools.network import fleet_relay_carrier as carrier

    pulled = []

    class Scheduler:
        def _org_channels(self):
            return {"tool-library": object()}

        async def _pull_scope(self, peer, addresses, scope, **kwargs):
            pulled.append((peer, scope, kwargs["org_channel"]))

    async def resolve(*args, **kwargs):
        return ("cd" * 32, "ef" * 32), "org-slots"

    monkeypatch.setattr(carrier, "resolve_peer_slot", resolve)
    monkeypatch.setattr(carrier, "_RELAY_PULLS", {})
    runtime = type("Runtime", (), {"scheduler": Scheduler()})()

    async def scenario():
        loop = asyncio.get_running_loop()

        def connector(org, op, args, timeout=30.0):
            if op == "fleet-relay-pull-status":
                return carrier.relay_pull_status(args["operation_id"])
            return asyncio.run_coroutine_threadsafe(
                carrier.start_relay_pull(object(), runtime, **args), loop).result(5)

        monkeypatch.setattr(sup, "control", connector)
        return await fer._relay_pull_delegate(poll_interval=0.01)(
            peer_machine_pub=PEER, scope="personal", operation_id="op-own")

    assert asyncio.run(scenario())["outcome"] == "ok"
    assert pulled == [(PEER, "personal", None)]


def test_it_polls_until_the_pull_finishes(control):
    control["statuses"] = [
        {"ok": True, "state": "running"},
        {"ok": True, "state": "running"},
        {"ok": True, "state": "done", "scope": "autonomy"},
    ]
    _run(fer._relay_pull_delegate(poll_interval=0.01))
    polls = [op for op, _ in control["calls"] if op == "fleet-relay-pull-status"]
    assert len(polls) == 3


def test_a_failure_carries_the_carriers_fields_for_the_controller(control):
    """reason/pair_id/code decide stand-down vs retry vs stop upstream, so the
    delegate must raise with them attached rather than flatten them."""
    control["statuses"] = [{
        "ok": True, "state": "failed", "error": "closed",
        "reason": None, "pair_id": "pair-9", "code": 6,
    }]
    with pytest.raises(Exception) as caught:
        _run(fer._relay_pull_delegate(poll_interval=0.01))
    assert caught.value.pair_id == "pair-9"
    assert caught.value.code == 6


def test_a_refusal_to_start_is_raised_not_returned(control):
    control["start"] = {"ok": False, "error": "not-armed"}
    with pytest.raises(Exception, match="refused"):
        _run(fer._relay_pull_delegate(poll_interval=0.01))


def test_an_unknown_operation_is_not_retried_under_the_same_id(control):
    """The connector restarted mid-pull, or retention expired. Distinct from
    failure: the controller mints a fresh id rather than re-polling a job
    nobody remembers."""
    control["statuses"] = [{"ok": False, "error_kind": "unknown-operation"}]
    with pytest.raises(Exception, match="not known to the connector"):
        _run(fer._relay_pull_delegate(poll_interval=0.01))


def test_it_gives_up_at_the_deadline_rather_than_polling_forever(control):
    control["statuses"] = [{"ok": True, "state": "running"}] * 50
    with pytest.raises(Exception, match="made no progress"):
        _run(fer._relay_pull_delegate(poll_interval=0.01, deadline=0.02))


class _Connector:
    """The connector's real half with a pull the test moves by hand."""

    def __init__(self, monkeypatch, *, every=0.0, frames=0, stands=0.0):
        from tools.network import fleet_relay_carrier as carrier

        self.carrier, self.pulls, self.unanswered = carrier, [], 0

        async def pull(peer, addresses, scope, *, on_progress=lambda received: None, **_kw):
            self.pulls.append((peer, scope))
            for n in range(frames):
                await asyncio.sleep(every)
                on_progress((n + 1) * 1000)
            await asyncio.sleep(stands)

        async def resolve(*_args, **_kw):
            return ("cd" * 32, "ef" * 32), "org-slots"

        monkeypatch.setattr(carrier, "resolve_peer_slot", resolve)
        monkeypatch.setattr(carrier, "_RELAY_PULLS", {})
        self.runtime = type("R", (), {"scheduler": type("S", (), {"_pull_scope": staticmethod(pull)})()})()

    def drive(self, monkeypatch, scenario):
        async def run():
            loop = asyncio.get_running_loop()

            def control(org, op, args, timeout=30.0):
                if op == "fleet-relay-pull-status":
                    if self.unanswered:
                        self.unanswered -= 1
                        raise TimeoutError("busy")
                    return self.carrier.relay_pull_status(args["operation_id"])
                return asyncio.run_coroutine_threadsafe(
                    self.carrier.start_relay_pull(object(), self.runtime, **args), loop).result(5)

            monkeypatch.setattr(sup, "control", control)
            return await scenario()
        return asyncio.run(run())


def _ask(delegate, operation_id="op-1", peer=PEER):
    return delegate(peer_machine_pub=peer, scope="personal", operation_id=operation_id)


def test_a_copy_that_moves_is_not_given_up_however_long_it_takes(monkeypatch):
    """The operator, 2026-12-24: a time-out only because it is stalled, never
    because it is fully running and making progress."""
    connector = _Connector(monkeypatch, every=0.05, frames=20)
    out = connector.drive(monkeypatch, lambda: _ask(
        fer._relay_pull_delegate(poll_interval=0.01, deadline=0.3)))
    assert out["outcome"] == "ok" and connector.pulls == [(PEER, "personal")]


def test_a_copy_that_stands_still_is_given_up(monkeypatch):
    connector = _Connector(monkeypatch, every=0.05, frames=4, stands=30)
    with pytest.raises(Exception, match="stood still"):
        connector.drive(monkeypatch, lambda: _ask(
            fer._relay_pull_delegate(poll_interval=0.01, deadline=0.3)))


def test_a_long_copy_is_left_running_and_looked_in_on(monkeypatch):
    connector = _Connector(monkeypatch, every=0.05, frames=20)

    async def scenario():
        delegate = fer._relay_pull_delegate(poll_interval=0.01, follow_for=0.2)
        out = await _ask(delegate)
        assert (out["outcome"], out["operation_id"]) == ("running", "op-1")
        assert await delegate.running("personal", "op-1")
        await connector.carrier._RELAY_PULLS["op-1"]["task"]
        assert not await delegate.running("personal", "op-1")
        assert not await delegate.running("personal", "never-was")
    connector.drive(monkeypatch, scenario)


def test_a_busy_connector_that_answers_late_ends_nothing(monkeypatch):
    connector = _Connector(monkeypatch, every=0.05, frames=6)
    connector.unanswered = 3
    out = connector.drive(monkeypatch, lambda: _ask(fer._relay_pull_delegate(poll_interval=0.01)))
    assert out["outcome"] == "ok"


def test_who_asks_after_a_standstill_gets_a_new_pull_not_the_dead_one(monkeypatch):
    connector = _Connector(monkeypatch, stands=30)

    async def scenario():
        delegate = fer._relay_pull_delegate(poll_interval=0.01, follow_for=0.05)
        assert (await _ask(delegate))["operation_id"] == "op-1"
        assert (await _ask(delegate, "op-2"))["operation_id"] == "op-1"          # it is joined while it moves
        monkeypatch.setattr(connector.carrier, "PULL_STALLED_S", 0.01)
        assert (await _ask(delegate, "op-3"))["operation_id"] == "op-3"
        first = connector.carrier._RELAY_PULLS["op-1"]
        assert first["state"] == "failed" and len(connector.pulls) == 2
        connector.carrier._RELAY_PULLS["op-3"]["task"].cancel()
    connector.drive(monkeypatch, scenario)
