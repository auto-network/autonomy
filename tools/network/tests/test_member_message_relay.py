"""member-message/1 end to end on a real relay with two real ORGANIZATION
connectors (graph://bace7454-c77, bead auto-qrmlg.9 part 2), served by the
one peer session in its organization scope (graph://9642ab99-bae T3): the
pair is brokered under its own capability, the ORG hello inside it proves
which member on which machine is asking, the request the destination's
broker receives names the organization, persona and machine the hello
proved, and every failure is a typed refusal, never a hang."""

from __future__ import annotations

import asyncio
import time

import pytest

from tools.network import fleet_roster, member_message, session_control
from tools.network.fleet_sync_channel import FleetAuthenticator
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.relaykit import connector as relay_connector
from tools.network.relaykit.connector import TunnelConnector
from tools.network.relaykit.fleet_stream_wire import (
    CAP_FLEET_DIRECTED_STREAM,
    CAP_MEMBER_MESSAGE,
)
from tools.network.fleet_org_channel import AdmittedPeer
from tools.network.tests.test_fleet_org_channel import ORG as GENESIS, Node
from tools.network.tests.test_fleet_relay_carrier import (
    ORG,
    _free_port,
    _live_registry,
    _register,
    _stop,
)
from tools.network.tests.dashboard_double import QueuedBroker


class Runtime:
    """What connector_runtime exposes on an organization connector: an armed
    scheduler with the personal fleet authenticator (what serve_fleet_transport
    admits a PERSONAL hello with) and the org hello lookup by genesis."""

    def __init__(self, node: Node, root, roster, *, genesis: str = GENESIS):
        self.node = node
        self.scheduler = type("S", (), {})()
        self.scheduler.authenticator = FleetAuthenticator(
            node.machine, root_pub=root.public_hex, roster_entries=lambda: roster)
        self.scheduler._org_channel_for_genesis = (
            lambda org: node.auth if org == genesis else None)


async def _connector(port, root, node: Node, runtime, broker, *, caps):
    serve_key = KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(root, serve_key.public_hex, scope=("tunnel:serve",), org=ORG,
                      subject=Subject("persona", node.persona.public_hex),
                      not_before=now - 100, not_after=now + 30 * 86400)
    connector = TunnelConnector(
        f"ws://127.0.0.1:{port}", ORG, serve_key, cert, machine_key=node.machine,
        caps=caps,
        member_message_offer=session_control.session_control_offer_handler(
            runtime, broker, scope=member_message.ORG_SERVING),
        min_backoff=0.05, max_backoff=0.2,
    )
    task = asyncio.create_task(connector.run())
    await asyncio.wait_for(connector.connected.wait(), 10)
    return connector, task


def _request(connector, runtime, *, genesis, persona_pub, machine, **kwargs):
    """A member request, on the shared peer session in the org's scope."""
    return session_control.request(
        connector, runtime, machine_pub=machine, scope=member_message.OrgScope(genesis),
        persona_pub=persona_pub, **kwargs)


async def _fresh_connections():
    """Close every idle peer connection, so the next request runs a new
    hello rather than reusing the admitted one."""
    await session_control.close_idle(period=-1)


async def _answer(broker):
    """The destination dashboard's pump, reduced to: echo who the pair proved."""
    item = await broker.next(10)
    assert item is not None
    broker.reply(item["id"], {"v": 1, "ok": True, "result": {
        "op": item["op"], "body": item["body"], "org": item["org"],
        "persona": item["persona_pub"], "machine": item["peer_machine_pub"]}})


def test_member_message_request_reply_over_the_relay():
    root = KeyPair.generate()
    port = _free_port()
    with _live_registry(port) as app:
        asyncio.run(_scenario(root, port, app.state.directed_streams))


async def _scenario(root, port, relay_broker):
    _register(port, root)
    alice, bob = KeyPair.generate(), KeyPair.generate()
    members = [alice.public_hex, bob.public_hex]
    node_a, node_b = Node(alice, members), Node(bob, members)
    roster = (
        fleet_roster.enroll(root, machine_pub=node_a.machine.public_hex, seq=0),
        fleet_roster.enroll(root, machine_pub=node_b.machine.public_hex, seq=0),
    )
    caps = (CAP_FLEET_DIRECTED_STREAM, CAP_MEMBER_MESSAGE)
    runtime_a, runtime_b = Runtime(node_a, root, roster), Runtime(node_b, root, roster)
    broker_a, broker_b = QueuedBroker(), QueuedBroker()
    a, task_a = await _connector(port, root, node_a, runtime_a, broker_a, caps=caps)
    b, task_b = await _connector(port, root, node_b, runtime_b, broker_b, caps=caps)
    to_b = dict(genesis=GENESIS, persona_pub=bob.public_hex, machine=node_b.machine.public_hex)
    try:
        assert a.member_streams is not None and b.member_streams is not None

        # One request, one reply. The reply names what the ORG HELLO proved:
        # the organization, Alice's persona and her serving machine, never a
        # claim from the body. The relay counted a member-message pair.
        answering = asyncio.create_task(_answer(broker_b))
        started = time.monotonic()
        reply = await _request(
            a, runtime_a, op="send", body={"sealed": "..."}, timeout=5, **to_b)
        elapsed = time.monotonic() - started
        await answering
        assert reply["ok"] is True, reply
        assert reply["result"] == {
            "op": "send", "body": {"sealed": "..."}, "org": GENESIS,
            "persona": alice.public_hex, "machine": node_a.machine.public_hex}
        assert elapsed < 3.0
        # One peer connection per (member's machine, organization): it stays
        # open after the reply, and the next request rides it.
        assert relay_broker.snapshot()["pairs"] == 1

        # The same op the dashboard calls on its local stream, end to end,
        # on the same connection.
        answering = asyncio.create_task(_answer(broker_b))
        ctl = await session_control.handle_dashboard(a, runtime_a, "session-control-request", {
            "genesis": GENESIS, "persona_pub": bob.public_hex,
            "machine_pub": node_b.machine.public_hex,
            "op": "send", "body": {"n": 2}, "timeout": 5})
        await answering
        assert ctl["ok"] is True and ctl["reply"]["result"]["body"] == {"n": 2}
        assert ctl["reply"]["result"]["persona"] == alice.public_hex
        assert relay_broker.snapshot()["pairs"] == 1

        # A member whose machine is not serving is the relay's own refusal.
        reply = await _request(
            a, runtime_a, op="send", body={}, timeout=5,
            genesis=GENESIS, persona_pub=bob.public_hex, machine="cc" * 32)
        assert reply["ok"] is False and reply["at"] == "local"
        assert "absent" in reply["refusal"], reply

        # An organization this process holds no org hello for: decided here.
        reply = await _request(
            a, runtime_a, op="send", body={}, timeout=5,
            genesis="genesis-" + "ff" * 28, persona_pub=bob.public_hex,
            machine=node_b.machine.public_hex)
        assert (reply["refusal"], reply["at"]) == (member_message.NO_ORG_CHANNEL, "local")

        # Alice's removal folds into Bob's node's ledger. Membership is
        # checked only at the hello (operator ruling, 2026-11-23): her
        # request on the connection admitted before the removal is still
        # served, and the connection stays open. Her NEXT hello is refused.
        node_b.ledger.discard(alice.public_hex)
        answering = asyncio.create_task(_answer(broker_b))
        reply = await _request(
            a, runtime_a, op="send", body={"n": 3}, timeout=5, **to_b)
        await answering
        assert reply["ok"] is True, reply
        assert reply["result"]["persona"] == alice.public_hex
        assert relay_broker.snapshot()["pairs"] == 1
        await _fresh_connections()
        reply = await _request(
            a, runtime_a, op="send", body={}, timeout=5, **to_b)
        assert (reply["ok"], reply["refusal"], reply["at"]) == (
            False, member_message.ORG_HELLO_REFUSED, "peer"), reply
        node_b.ledger = set(members)

        # Bob's node holds no ledger for the organization: it cannot tell
        # whether Alice is a member, and cannot-tell never admits her. The
        # org hello is refused, naming why; the broker receives nothing.
        node_b.ledger = None
        reply = await _request(
            a, runtime_a, op="send", body={}, timeout=5, **to_b)
        assert (reply["ok"], reply["refusal"], reply["at"]) == (
            False, member_message.ORG_HELLO_REFUSED, "peer"), reply
        assert "holds no ledger" in reply["detail"], reply
        assert await broker_b.next(0.1) is None
        node_b.ledger = set(members)

        # The requester states, not implies, that it reached the member it
        # addressed: Bob's machine proving Bob's persona under Carol's name
        # is refused here before any request is sent.
        carol = KeyPair.generate().public_hex
        reply = await _request(
            a, runtime_a, op="send", body={}, timeout=5,
            genesis=GENESIS, persona_pub=carol, machine=node_b.machine.public_hex)
        assert reply["ok"] is False and reply["at"] == "local"
        assert reply["refusal"] in (member_message.WRONG_MEMBER, "destination-slot-absent"), reply

        # A destination holding no org channel for the organization refuses
        # by name in place of its hello.
        await _fresh_connections()
        runtime_b.scheduler._org_channel_for_genesis = lambda org: None
        reply = await _request(
            a, runtime_a, op="send", body={}, timeout=5, **to_b)
        assert (reply["ok"], reply["refusal"], reply["at"]) == (
            False, member_message.ORG_HELLO_REFUSED, "peer"), reply
        assert "no organization scope" in reply["detail"]
        runtime_b.scheduler._org_channel_for_genesis = (
            lambda org: node_b.auth if org == GENESIS else None)

        # An unarmed destination refuses before any hello.
        await _fresh_connections()
        armed = runtime_b.scheduler
        runtime_b.scheduler = None
        reply = await _request(
            a, runtime_a, op="send", body={}, timeout=5, **to_b)
        assert (reply["ok"], reply["refusal"], reply["at"]) == (
            False, member_message.UNARMED, "peer"), reply
        runtime_b.scheduler = armed

        # A request the dashboard never answers is a typed timeout at the
        # peer, and the requester learns it rather than hanging.
        await _fresh_connections()
        broker_b._reply_timeout = 0.3
        reply = await _request(
            a, runtime_a, op="send", body={}, timeout=5, **to_b)
        assert (reply["ok"], reply["refusal"], reply["at"]) == (
            False, session_control.DASHBOARD_UNAVAILABLE, "peer"), reply
        while await broker_b.next(0.05) is not None:
            pass
    finally:
        await _stop(a, task_a)
        await _stop(b, task_b)


def test_a_connector_without_the_capability_is_refused_by_name():
    """A tunnel whose relay did not negotiate member-message/1 (a relay that
    predates it) has no adapter: a typed local refusal, no pair."""
    alice = KeyPair.generate()
    node = Node(alice, [alice.public_hex])
    runtime = Runtime(node, KeyPair.generate(), ())
    connector = type("C", (), {"member_streams": None})()
    reply = asyncio.run(_request(
        connector, runtime, genesis=GENESIS, persona_pub=alice.public_hex,
        machine="aa" * 32, op="send", body={}))
    assert (reply["refusal"], reply["at"]) == (member_message.NOT_NEGOTIATED, "local")


def test_a_down_tunnel_is_named_as_down_and_not_as_an_unnegotiated_relay():
    """auto-bgab4 (Home, 2026-11-20 17:51Z): the picker said 'the relay did not
    negotiate member-message/1' while the host's tunnel was up with it; the
    caller's OWN org tunnel was down (it refused itself without a membership
    proof). A down tunnel is named as down, with why; an up tunnel whose ack
    lacked the capability keeps the not-negotiated refusal."""
    alice = KeyPair.generate()
    node = Node(alice, [alice.public_hex])
    runtime = Runtime(node, KeyPair.generate(), ())

    def connector(up):
        connected = asyncio.Event()
        if up:
            connected.set()
        state = {"last_disconnect": {"error": "ConnectionError: refusing organization "
                                              "tunnel without membership proof"}}
        return type("C", (), {"member_streams": None, "connected": connected,
                              "tunnel_state": state})()

    async def ask(up):
        return await _request(connector(up), runtime, genesis=GENESIS,
                              persona_pub=alice.public_hex, machine="aa" * 32, op="send",
                              body={})

    down = asyncio.run(ask(False))
    assert (down["refusal"], down["at"]) == (session_control.TUNNEL_DOWN, "local"), down
    assert "tunnel is down" in down["detail"] and "without membership proof" in down["detail"]
    up = asyncio.run(ask(True))
    assert (up["refusal"], up["at"]) == (member_message.NOT_NEGOTIATED, "local"), up


def test_the_dashboards_op_refuses_a_malformed_organization_request():
    async def scenario():
        connector, runtime = object(), object()
        malformed = await session_control.handle_dashboard(
            connector, runtime, "session-control-request",
            {"genesis": GENESIS, "machine_pub": "aa" * 32, "op": "send"})
        assert malformed["reply"]["refusal"] == "ctl-request-malformed"
        for gone in ("member-message-request", "member-message-next", "member-message-reply"):
            assert (await session_control.handle_dashboard(connector, runtime, gone, {}))["ok"] is False
    asyncio.run(scenario())


def test_an_org_callers_identity_comes_only_from_the_org_hello():
    """What the dashboard receives as WHO is the scope's admission of the
    hello: a personal-roster hello is not an org admission, and nothing in
    the request body is consulted."""
    alice = KeyPair.generate()
    node = Node(alice, [alice.public_hex])
    runtime = Runtime(node, KeyPair.generate(), ())
    scope = member_message.ORG_SERVING
    with pytest.raises(member_message.MemberMessageError) as raised:
        scope.admit(runtime, node.machine.public_hex, {})
    assert raised.value.refusal == member_message.NOT_ORG_ADMITTED
    node.auth._admitted[node.machine.public_hex] = AdmittedPeer(node.machine.public_hex, alice.public_hex)
    proved = scope.admit(runtime, node.machine.public_hex, {"admitted_org": GENESIS})
    assert proved == {"org": GENESIS, "persona_pub": alice.public_hex}
