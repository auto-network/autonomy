"""auto-yhsbs.3: a ledger member with no FleetRuntimeCredential arms an
organization's channel and connector from its own keys and certificates, and
the host service answers its routes over it (decision note graph://d8214670-eb6
§10 "Channel", "Calls"; scenario Q1).

A real registry subprocess; an organization whose ledger admits two members
by key-bound invite and claim: "Home" (a member's dashboard) and the host
(the host role, ``host:serve``), each with its own seed (identity.py) and no
personal root, roster or fleet runtime; the registry adopts a checkpoint of
that fold. Each side is armed by org_serving.HostOrgServing from what a join
leaves on disk (a LedgerStore and org.json). Home's request to the host is
the ``api`` op over member-message/1, the org hello proving each side to the
other inside the relay pair."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import time

import pytest

from tools.fleet.hostsvc import identity, join, org_serving, session_api
from tools.fleet.hostsvc.guest_link import UnixDirConnector
from tools.fleet.hostsvc.tests.test_session_api import FakeLife, FakeMeasures
from tools.network import member_message, org_serving_certs, session_control
from tools.network.idkit.verify import verify_chain

pytest.importorskip("httpx")


def _harness():
    from tools.dashboard.tests.membership_sim import _harness as h

    return h


def _install(orgs_dir, sim, record: dict) -> None:
    """What a join leaves on the host's disk (join.record): the verified
    ledger in a LedgerStore and the organization's record."""
    from tools.network.ledger import LedgerStore

    genesis = record["genesis_id"]
    os.makedirs(join.org_dir(genesis, str(orgs_dir)), exist_ok=True)
    with LedgerStore(join.ledger_path(genesis, str(orgs_dir))) as store:
        for event in sorted(sim.ledger.events(),
                            key=lambda e: (e.type != "genesis", e.hlc.ts, e.hlc.count)):
            store.append(event)
    with open(os.path.join(join.org_dir(genesis, str(orgs_dir)), join.RECORD_FILE), "w") as fh:
        json.dump(record, fh)


def _organization(tmp_path, *, admitted_after_checkpoint=False):
    """The registry, the organization, and both members' disks. With
    *admitted_after_checkpoint*, one more member is admitted after the
    registry's checkpoint and no checkpoint follows: the registry lags the
    fold, as on SJC-3 after a relay join (auto-ec87p)."""
    h = _harness()
    registry = h.Registry(tmp_path)
    try:
        org = h.Org.found(org=registry.org, roles={
            "host": h.RoleSpec(scope_set=("host:serve",), requires="self")})
        genesis = org.sim.genesis_id
        home_id = identity.ensure(str(tmp_path / "home" / "identity"))
        host_id = identity.ensure(str(tmp_path / "host" / "identity"))
        for role, who in (("owner", home_id), ("host", host_id)):
            persona = who.persona(genesis)
            org.claim(org.invite(role, invite_key=persona), persona, persona)
        registry.register(org.sim.root)
        checkpoint = registry.commit_checkpoint(org.sim, seq=0)
        if admitted_after_checkpoint:
            late = identity.ensure(str(tmp_path / "late" / "identity")).persona(genesis)
            org.claim(org.invite("owner", invite_key=late), late, late)
        for name, who in (("home", home_id), ("host", host_id)):
            mine = who.for_org(genesis)
            _install(tmp_path / name / "orgs", org.sim, {
                "org": registry.org, "genesis_id": genesis, "registry_url": registry.http,
                "persona_pub": mine.persona_pub, "serving_pub": mine.serving_pub,
                "machine_id": mine.machine_id, "checkpoint": checkpoint})
        yield registry, genesis, home_id, host_id, tmp_path
    finally:
        registry.stop()


@pytest.fixture
def organization(tmp_path):
    yield from _organization(tmp_path)


@pytest.fixture
def lagging_registry(tmp_path):
    yield from _organization(tmp_path, admitted_after_checkpoint=True)


def _host_app(host_id, genesis, tmp_path):
    return session_api.build(
        FakeLife(), host_machine_pub=lambda: {host_id.serving(genesis).public_hex},
        host_key_for=lambda org: host_id.serving(org).public_hex if org == genesis else None,
        connector=UnixDirConnector({}), state_dir=str(tmp_path / "state"),
        measures=FakeMeasures())


async def _connected(serving, timeout=20):
    deadline = time.monotonic() + timeout
    for org in serving.served.values():
        await asyncio.wait_for(org.connector.connected.wait(), deadline - time.monotonic())


def test_a_member_without_a_fleet_runtime_is_served_status_over_the_org_channel(organization):
    """Q1 and .3's acceptance: Home asks the host for GET /api/machine/status
    as the api op over member-message/1; the org hello admits each side to
    the other; the host's route answers the organization caller."""
    registry, genesis, home_id, host_id, tmp_path = organization
    host = org_serving.HostOrgServing(_host_app(host_id, genesis, tmp_path), host_id,
                                      orgs_dir=str(tmp_path / "host" / "orgs"))
    from starlette.applications import Starlette

    home = org_serving.HostOrgServing(Starlette(), home_id,
                                      orgs_dir=str(tmp_path / "home" / "orgs"))

    async def scenario():
        await host.start()
        await home.start()
        try:
            await _connected(host)
            await _connected(home)
            assert set(host.runtime.channels) == {genesis}
            reply = await session_control.request(
                home.served[genesis].connector, home.runtime,
                machine_pub=host_id.serving(genesis).public_hex, op="api",
                body={"method": "GET", "path": "/api/machine/status", "query": "", "headers": {}},
                scope=member_message.OrgScope(genesis),
                persona_pub=host_id.persona(genesis).public_hex, timeout=15)
            assert reply.get("ok") is True, getattr(reply, "record", reply)
            record = reply.record if isinstance(reply, session_control.StreamedReply) else reply
            body = b""
            if isinstance(reply, session_control.StreamedReply):
                async for chunk, _end in reply.rest:
                    body += chunk
            assert record["result"]["status"] == 200
            status = json.loads(body)
            assert status["machine_pub"] == host_id.serving(genesis).public_hex
            assert "machine_types" in status["firecracker"]
            # Neither side holds a personal root, roster or fleet runtime: a
            # personal hello is refused by the org-only runtime.
            with pytest.raises(Exception, match="organization members only"):
                host.runtime.scheduler.authenticator.accept_client(b"{}", session="s")
            return True
        finally:
            await home.stop()
            await host.stop()

    assert asyncio.run(scenario())


def test_the_hosts_certificates_verify_and_are_renewed_before_they_lapse(organization):
    registry, genesis, _home_id, host_id, tmp_path = organization
    launched = []

    class Connector:
        def __init__(self, *args, **kwargs):
            self.args, self.kwargs = args, kwargs
            self.connected = asyncio.Event()
            launched.append(self)

        async def run(self):
            await asyncio.Event().wait()

    host = org_serving.HostOrgServing(_host_app(host_id, genesis, tmp_path), host_id,
                                      orgs_dir=str(tmp_path / "host" / "orgs"),
                                      connector_factory=Connector)

    async def scenario():
        await host.start()
        org = host.served[genesis]
        persona = host_id.persona(genesis).public_hex
        sync = verify_chain(org.fleet_sync, persona, org=genesis,
                            required_scope=org_serving_certs.FLEET_SYNC_SCOPE)
        assert sync.leaf_pub == host_id.serving(genesis).public_hex
        delegate, tunnel = org.tunnel_serve
        serve = verify_chain(tunnel, persona, org=registry.org,
                             required_scope=org_serving_certs.TUNNEL_SERVE_SCOPE)
        assert serve.leaf_pub == delegate.public_hex
        # The connector runs on the organization's relay, member-message only.
        (first,) = launched
        assert first.args[1] == registry.org and first.kwargs["caps"] == ("member-message/1",)
        assert first.kwargs["machine_key"].public_hex == host_id.serving(genesis).public_hex
        assert await host.renew_due() == []                  # fresh: nothing due
        later = int(time.time()) + 15 * 86_400               # inside the renewal window
        assert await host.renew_due(now=later) == [genesis]
        assert len(launched) == 2 and org.fleet_sync.not_after > later
        assert org.tunnel_serve[0].public_hex != delegate.public_hex  # a fresh delegate
        await host.stop()

    asyncio.run(scenario())


def test_serve_binds_no_listener(organization, monkeypatch):
    """hostsvc serve adds no listener or port: it serves over the relay."""
    from tools.fleet.hostsvc import __main__ as hostsvc_main

    _registry, genesis, _home_id, host_id, tmp_path = organization
    listened = []
    real_listen = socket.socket.listen
    monkeypatch.setattr(socket.socket, "listen",
                        lambda self, *a: (listened.append(self.family), real_listen(self, *a))[1])

    stop_holder = {}

    class Connector:
        def __init__(self, *args, **kwargs):
            self.connected = asyncio.Event()

        async def run(self):
            stop_holder["stop"].set()          # serving reached its connector: stop
            await asyncio.Event().wait()

    async def scenario():
        stop = stop_holder["stop"] = asyncio.Event()
        return await hostsvc_main.serve_organizations(
            FakeLife(), host_id, orgs_dir=str(tmp_path / "host" / "orgs"),
            connector_factory=Connector, stop=stop, measures=FakeMeasures(),
            state_dir=str(tmp_path / "serve-state"))

    assert asyncio.run(scenario()) == 0
    assert [f for f in listened if f in (socket.AF_INET, socket.AF_INET6)] == []


def test_an_unjoined_organizations_request_is_refused_before_any_route(tmp_path):
    from starlette.applications import Starlette

    link = org_serving.AppLink(Starlette(), lambda: {"aa" * 32})
    reply = asyncio.run(link.call("member-message", {
        "org": "bb" * 32, "op": "api", "persona_pub": "cc" * 32,
        "peer_machine_pub": "dd" * 32, "body": {"method": "GET", "path": "/api/machine/status"}},
        10))
    assert reply["refusal"] == "unknown-organization"


def test_the_relays_refusal_of_an_unregistered_serving_key_is_named_in_the_log(
        organization, caplog):
    """The relay refuses a serving key outside the organization's registered
    set once that set is non-empty (registry/relay.py). Observed: another key
    is registered for the organization, the host dials, the relay refuses it,
    and the host logs the refusal once, naming its key and the remedy."""
    from tools.network.idkit import KeyPair
    from tools.network.registry.store import RegistryStore

    registry, genesis, _home_id, host_id, tmp_path = organization
    store = RegistryStore(str(registry._db))
    try:
        store.register_serving_machine_key(registry.org, KeyPair.generate().public_hex,
                                           now=int(time.time()))
    finally:
        close = getattr(store, "close", None)
        if close is not None:
            close()
    host = org_serving.HostOrgServing(_host_app(host_id, genesis, tmp_path), host_id,
                                      orgs_dir=str(tmp_path / "host" / "orgs"))

    async def scenario():
        await host.start()
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                host.log_refusals()
                if host.served[genesis].refusal_logged:
                    break
                await asyncio.sleep(0.2)
            host.log_refusals()
            return host.served[genesis].connector.connected.is_set()
        finally:
            await host.stop()

    assert asyncio.run(scenario()) is False
    lines = [r.getMessage() for r in caplog.records
             if "serving-key-not-registered" in r.getMessage()]
    assert len(lines) == 1, [r.getMessage() for r in caplog.records][-10:]
    assert host_id.serving(genesis).public_hex in lines[0] and registry.org in lines[0]


def test_a_rider_that_cannot_be_built_refuses_the_tunnel_visibly(organization, monkeypatch,
                                                                 caplog):
    """No fallback from the v3 checkpoint proof (trace item 3 on 686718476,
    validator on ea927c55e): with the registry's state unreadable no v2 (or
    v3) tunnel hello is ever built, the connector does not connect, and the
    host's log names the membership-proof failure with its cause."""
    from tools.network.relaykit import connector as relay_connector

    _registry, genesis, _home_id, host_id, tmp_path = organization
    built = []
    for name in ("build_tunnel_hello_v2", "build_tunnel_hello_v3"):
        real = getattr(relay_connector, name)
        monkeypatch.setattr(relay_connector, name,
                            lambda *a, _n=name, _r=real, **k: (built.append(_n), _r(*a, **k))[1])

    def unreadable(_url, _org):
        raise OSError("registry membership endpoint unreachable")

    host = org_serving.HostOrgServing(_host_app(host_id, genesis, tmp_path), host_id,
                                      orgs_dir=str(tmp_path / "host" / "orgs"),
                                      registry_state_for=unreadable)

    def refused(org):
        last = org.connector._tunnel_state.get("last_disconnect") or {}
        return "membership proof" in str(last.get("error"))

    async def scenario():
        await host.start()
        try:
            org = host.served[genesis]
            deadline = time.monotonic() + 15
            while not refused(org):                # the refusal being recorded
                assert time.monotonic() < deadline, org.connector._tunnel_state
                await asyncio.sleep(0.05)
            return org.connector.connected.is_set(), org.connector._tunnel_state
        finally:
            await host.stop()

    connected, state = asyncio.run(scenario())
    assert connected is False and built == []          # nothing went out in its place
    assert "membership proof" in str((state.get("last_disconnect") or {}).get("error"))
    named = [r.getMessage() for r in caplog.records
             if "membership-proof-unavailable" in r.getMessage()]
    assert named and "registry membership endpoint unreachable" in named[0]


def _rider_refusal(organization, caplog, registry_state_for=None):
    """Start the host's serving with *registry_state_for* (the registry's own
    answer when None) until the connector records its membership-proof
    refusal; the host's log lines from that attempt."""
    _registry, genesis, _home_id, host_id, tmp_path = organization
    host = org_serving.HostOrgServing(
        _host_app(host_id, genesis, tmp_path), host_id,
        orgs_dir=str(tmp_path / "host" / "orgs"),
        **({"registry_state_for": registry_state_for} if registry_state_for else {}))

    async def scenario():
        await host.start()
        try:
            org = host.served[genesis]
            deadline = time.monotonic() + 15
            while "membership proof" not in str(
                    (org.connector._tunnel_state.get("last_disconnect") or {}).get("error")):
                assert time.monotonic() < deadline, org.connector._tunnel_state
                await asyncio.sleep(0.05)
            return org.connector.connected.is_set()
        finally:
            await host.stop()

    connected = asyncio.run(scenario())
    return connected, [r.getMessage() for r in caplog.records]


def test_a_registry_checkpoint_older_than_the_fold_is_reported_as_behind_not_contested(
        lagging_registry, caplog):
    """SJC-3, 2026-11-20 (auto-ec87p): a member admitted after the registry's
    checkpoint, and no checkpoint since. The registry's root is this host's
    own fold at the checkpoint's ledger head, so the registry is behind, not
    forged: the tunnel still waits (no proof is possible), the log says so
    with the registry's seq, and nothing names a contested chain or a forger."""
    registry = lagging_registry[0]
    assert registry.membership_state()["seq"] == 0
    connected, lines = _rider_refusal(lagging_registry, caplog)
    assert connected is False
    assert any("registry checkpoint behind this node's fold (seq 0 at head" in line
               for line in lines), lines[-10:]
    assert not any("contested" in line or "forger" in line for line in lines)


def test_a_registry_root_that_the_fold_at_its_own_head_contradicts_is_still_contested(
        organization, caplog):
    """The forged case is unchanged: a members_root that differs from this
    host's fold at the registry's own ledger head is refused as contested,
    with the forger recovery, and never reported as a lag."""
    registry = organization[0]
    real = registry.membership_state()
    forged = dict(real, members_root="ee" * 32)
    connected, lines = _rider_refusal(organization, caplog,
                                      registry_state_for=lambda _url, _org: forged)
    assert connected is False
    assert any("membership chain contested" in line and "remove the forger" in line
               for line in lines), lines[-10:]
    assert not any("behind this node's fold" in line for line in lines)


def test_a_proof_accepted_after_refusals_is_logged_once_with_its_seq(organization, caplog):
    """SJC-3, 2026-11-20 (auto-e1s5u): membership-proof-unavailable repeated
    every ~2 s while the registry lagged, then stopped with no line saying the
    proof was accepted, or at which seq. Refused hellos, then an accepted one:
    one 'membership proved at seq 0' line, after the refusals."""
    import logging

    caplog.set_level(logging.INFO, logger=org_serving.__name__)
    registry, genesis, _home_id, host_id, tmp_path = organization
    real = registry.membership_state()
    asked = []

    def lagging_then_current(url, org):
        asked.append(1)
        return dict(real, members_root="ee" * 32) if len(asked) <= 2 else real

    host = org_serving.HostOrgServing(_host_app(host_id, genesis, tmp_path), host_id,
                                      orgs_dir=str(tmp_path / "host" / "orgs"),
                                      registry_state_for=lagging_then_current)

    def proved_lines():
        return [r.getMessage() for r in caplog.records if "membership proved" in r.getMessage()]

    async def scenario():
        await host.start()
        try:
            deadline = time.monotonic() + 30
            while not proved_lines():
                assert time.monotonic() < deadline, [r.getMessage() for r in caplog.records][-5:]
                await asyncio.sleep(0.05)
        finally:
            await host.stop()

    asyncio.run(scenario())
    lines = [r.getMessage() for r in caplog.records]
    proved = proved_lines()
    assert len(proved) == 1 and "seq 0" in proved[0] and registry.org in proved[0], proved
    refused = [i for i, line in enumerate(lines) if "membership-proof-unavailable" in line]
    assert len(refused) >= 2 and refused[-1] < lines.index(proved[0])


def test_a_rekeyed_member_is_a_member_by_its_current_key_only():
    """A grant carries the member's current key (the one its hello proves):
    after member.rekey that key is admitted and the one it rotated away
    from is not. fold.members is keyed by the original claim's persona id.
    Review of the cutover, 2026-11-20."""
    from tools.network.idkit import KeyPair
    from tools.network.ledger.tests.conftest import Sim

    sim = Sim()
    sim.role_define(sim.root, "member", ["link:publish"])
    old, new = KeyPair.generate(), KeyPair.generate()
    sim.claim(sim.invite(sim.root, "member", invite_key=old), old, old)
    sim.rekey(old, old, old, new)
    state = sim.fold()
    assert org_serving.is_current_member(state, new.public_hex) is True
    assert org_serving.is_current_member(state, old.public_hex) is False
