"""L2: a machine whose registry access is refused can still tell its peer
why, over the relay (auto-2a69z).

SJC-2, 2026-11-02: its reachability cert was refused by the registry (403),
so it could neither announce nor look Home up, and Home could not discover
it. The reason must reach Home some other way, and the only existing one that
does not go through the registry's reachability endpoints is session-control/1
over the relay. This runs the real registry, the real relay and two real
connectors: B's reachability cert has expired, so the SAME registry refuses
B's announce with 403, and A still reads B's discovery state, refusal
included, over a session-control pair.

What it proves and what it does not: the pair is admitted by the serve cert
(tunnel:serve) and the process delegation (session:control), neither of
which is the reachability cert. It does not prove that every way of being
"signed out" leaves those two in place -- a connector restarted while signed
out has no delegation in memory and cannot answer, which Home reports as
reason unknown.
"""

from __future__ import annotations

import asyncio
import time

from tools.network import fleet_reachability, fleet_roster, fleet_verdict, session_control
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.relaykit.fleet_stream_wire import (
    CAP_FLEET_DIRECTED_STREAM,
    CAP_SESSION_CONTROL,
)
from tools.network.tests.dashboard_double import QueuedBroker
from tools.network.tests.test_fleet_relay_carrier import (
    ORG,
    _free_port,
    _live_registry,
    _register,
    _stop,
)
from tools.network.tests.test_session_control_relay import Runtime, _connector


def test_a_registry_refused_machine_reports_its_refusal_over_the_relay(monkeypatch):
    root = KeyPair.generate()
    port = _free_port()
    with _live_registry(port) as app:
        asyncio.run(_scenario(root, port, monkeypatch, app.state.directed_streams))


async def _scenario(root, port, monkeypatch, relay):
    _register(port, root)
    home, sjc2 = KeyPair.generate(), KeyPair.generate()
    id_home, id_sjc2 = "a1" * 32, "b1" * 32
    roster = (
        fleet_roster.enroll(root, machine_id=id_home, machine_pub=home.public_hex, seq=0),
        fleet_roster.enroll(root, machine_id=id_sjc2, machine_pub=sjc2.public_hex, seq=0),
    )

    # SJC-2 signed out: its reachability cert has expired, and the live
    # registry refuses its announce and lookup.
    now = int(time.time())
    expired = issue_cert(root, sjc2.public_hex, scope=["node:announce", "node:lookup"],
                         org=ORG, subject=Subject("agent", "sjc-2"),
                         not_before=now - 8 * 86400, not_after=now - 86400)
    cache = fleet_reachability.ReachabilityCache(
        binding_getter=lambda: {"registry_url": f"http://127.0.0.1:{port}", "org_uuid": ORG},
        machine_key_getter=lambda: sjc2, cert_getter=lambda: expired,
        roster_getter=lambda: [sjc2.public_hex, home.public_hex],
        advertise_addrs=["ws://sjc2.example:9410"], timeout=5.0)
    await asyncio.to_thread(cache.peers)
    assert cache.discovery_state()["announce"]["http_status"] == 403
    monkeypatch.setattr(fleet_verdict, "_local_discovery_state", cache.discovery_state)

    caps = (CAP_FLEET_DIRECTED_STREAM, CAP_SESSION_CONTROL)
    runtime_home = Runtime(root, home, id_home, roster)
    runtime_sjc2 = Runtime(root, sjc2, id_sjc2, roster)
    broker_home, broker_sjc2 = QueuedBroker(), QueuedBroker()
    a, task_a = await _connector(port, root, home, runtime_home, broker_home, caps=caps)
    b, task_b = await _connector(port, root, sjc2, runtime_sjc2, broker_sjc2, caps=caps)
    try:
        async def sjc2_dashboard():
            # SJC-2's dashboard answering: its own discovery summary, exactly
            # what api_machine_status adds to the machine status.
            item = await broker_sjc2.next(10)
            assert item is not None
            broker_sjc2.reply(item["id"], {"v": 1, "ok": True, "result": {
                "discovery": fleet_verdict.discovery_summary()}})

        answering = asyncio.create_task(sjc2_dashboard())
        reply = await session_control.request(
            a, runtime_home, machine_pub=sjc2.public_hex, op="status", body={}, timeout=10)
        await answering
        assert reply["ok"] is True, reply
        refusal = reply["result"]["discovery"]["refusal"]
        assert refusal["step"] == "announce" and refusal["http_status"] == 403
        assert refusal["detail"].startswith("HTTP 403: ")
        # One session-control pair carried it -- the relay, not the registry.
        assert relay.snapshot()["pairs"] == 1
    finally:
        await _stop(a, task_a)
        await _stop(b, task_b)
