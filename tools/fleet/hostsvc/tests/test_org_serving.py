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


#: The organization id the join record carries (join.record: verified.stable_id).
STABLE_ID = "5ab1e1d0-0000-4000-8000-000000000001"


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


def _organization(tmp_path, *, admitted_after_checkpoint=False, second_host=False):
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
        joined = [("owner", "home", home_id), ("host", "host", host_id)]
        if second_host:
            joined.append(("host", "host2", identity.ensure(str(tmp_path / "host2" / "identity"))))
        for role, _name, who in joined:
            persona = who.persona(genesis)
            org.claim(org.invite(role, invite_key=persona), persona, persona)
        registry.register(org.sim.root)
        checkpoint = registry.commit_checkpoint(org.sim, seq=0)
        if admitted_after_checkpoint:
            late = identity.ensure(str(tmp_path / "late" / "identity")).persona(genesis)
            org.claim(org.invite("owner", invite_key=late), late, late)
        for _role, name, who in joined:
            mine = who.for_org(genesis)
            _install(tmp_path / name / "orgs", org.sim, {
                "org": registry.org, "genesis_id": genesis, "registry_url": registry.http,
                "root_pub": org.sim.root.public_hex,
                # The genesis's organization id, as verify_bootstrap reports it.
                "stable_id": STABLE_ID,
                "persona_pub": mine.persona_pub, "serving_pub": mine.serving_pub,
                "machine_id": mine.machine_id, "checkpoint": checkpoint})
        if second_host:
            yield registry, genesis, home_id, host_id, tmp_path, org, joined[2][2]
        else:
            yield registry, genesis, home_id, host_id, tmp_path
    finally:
        registry.stop()


@pytest.fixture
def organization(tmp_path):
    yield from _organization(tmp_path)


@pytest.fixture
def two_hosts(tmp_path):
    yield from _organization(tmp_path, second_host=True)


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
        # The connector runs on the organization's relay.
        (first,) = launched
        assert first.args[1] == registry.org
        assert first.kwargs["machine_key"].public_hex == host_id.serving(genesis).public_hex
        assert await host.renew_due() == []                  # fresh: nothing due
        later = int(time.time()) + 15 * 86_400               # inside the renewal window
        assert await host.renew_due(now=later) == [genesis]
        assert len(launched) == 2 and org.fleet_sync.not_after > later
        assert org.tunnel_serve[0].public_hex != delegate.public_hex  # a fresh delegate
        await host.stop()

    asyncio.run(scenario())


def _fleet_dirs(tmp_path):
    return {"orgs_dir": str(tmp_path / "fleet" / "orgs"),
            "transfer_root": str(tmp_path / "transfer" / "objects"),
            "folders_root": str(tmp_path / "folders")}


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
            state_dir=str(tmp_path / "serve-state"),
            fleet_dirs=_fleet_dirs(tmp_path))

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


class _DashboardLink(org_serving.AppLink):
    """Home answering as a dashboard does: each request through
    remote_api.org_op (the caller's kind read from Home's own fold, so a
    host is the host caller), into an app holding the dashboard's
    host-ledger route."""

    def __init__(self, app, joined_orgs):
        from tools.dashboard import remote_api

        super().__init__(app, joined_orgs)
        self.op = remote_api.org_op(app)

    async def call(self, capability, item, timeout, timing=None, request_body=None):
        from tools.network import session_control as sc

        reply = await self.op(item.get("body") or {}, {
            "org": item.get("org"), "persona_pub": item.get("persona_pub"),
            "peer_machine_pub": item.get("peer_machine_pub")}, request_body)
        if isinstance(reply, dict):
            return reply
        pieces = reply.__aiter__()
        record = json.loads(await pieces.__anext__())
        return sc.StreamedReply(record, org_serving._Rest(reply, pieces))


def test_both_hosts_prove_at_the_new_checkpoint_after_a_member_is_admitted_without_rejoining(
        two_hosts, monkeypatch, caplog):
    """auto-jydk0: two hosts joined; a third member is admitted on Home and
    the registry checkpoints it (seq 1). The checkpoint's ledger head is an
    event neither host holds; each pulls Home's ledger over the member channel
    (Home's GET /api/org/host-ledger, served to hosts only), verifies it as
    its join did, and proves at seq 1, with no rejoin and no restart."""
    import logging

    from starlette.applications import Starlette

    from tools.dashboard import host_ledger_routes, member_message_client
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    caplog.set_level(logging.INFO, logger=org_serving.__name__)
    registry, genesis, home_id, host_id, tmp_path, org, host2_id = two_hosts
    slug = "hosted"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "dashboard-orgs"))
    (tmp_path / "dashboard-orgs").mkdir()
    monkeypatch.setattr(member_message_client, "slug_of",
                        lambda g: slug if g == genesis else None)

    def to_home(events):
        """Home's two copies: the dashboard's org ledger, and the disk its
        own serving proves from."""
        ordered = sorted(events, key=lambda e: (e.type != "genesis", e.hlc.ts, e.hlc.count))
        for path in (org_ledger_db_path(slug),
                     join.ledger_path(genesis, str(tmp_path / "home" / "orgs"))):
            with LedgerStore(path) as store:
                known = {e.event_id for e in store.events()}
                store.append_bundle([e for e in ordered if e.event_id not in known])

    to_home(org.sim.ledger.events())
    hosts = [org_serving.HostOrgServing(_host_app(who, genesis, tmp_path / name), who,
                                        orgs_dir=str(tmp_path / name / "orgs"))
             for name, who in (("host", host_id), ("host2", host2_id))]
    home = org_serving.HostOrgServing(Starlette(), home_id,
                                      orgs_dir=str(tmp_path / "home" / "orgs"))
    home.link = _DashboardLink(Starlette(routes=host_ledger_routes.ROUTES),
                               lambda: set(home.served))

    def late_claim_held(serving):
        with LedgerStore(join.ledger_path(genesis, str(serving.orgs_dir))) as store:
            return late.public_hex in {e.payload.get("persona_pub") for e in store.events()
                            if e.type == "member.claim"}

    async def scenario():
        for serving in (home, *hosts):
            await serving.start()
        try:
            for serving in (home, *hosts):
                await _connected(serving)
            assert [h.served[genesis].proof_seq for h in hosts] == [0, 0]
            org.claim(org.invite("owner", invite_key=late), late, late)
            to_home(org.sim.ledger.events())
            registry.commit_checkpoint(org.sim, seq=1)
            deadline = time.monotonic() + 30
            while [h.served[genesis].proof_seq for h in hosts] != [1, 1]:
                assert time.monotonic() < deadline, (
                    [h.served[genesis].proof_seq for h in hosts],
                    [r.getMessage() for r in caplog.records][-6:])
                await asyncio.sleep(0.05)
            # Home adopts the new checkpoint (as a dashboard does at its
            # sign-on) and calls each host proving under it: a host's org hello
            # must hold the record it proved at (LedgerSource.offer).
            assert home.served[genesis].source.offer(registry.membership_state())
            statuses = []
            for who in (host_id, host2_id):
                reply = await session_control.request(
                    home.served[genesis].connector, home.runtime,
                    machine_pub=who.serving(genesis).public_hex, op="api",
                    body={"method": "GET", "path": "/api/machine/status", "query": "",
                          "headers": {}},
                    scope=member_message.OrgScope(genesis),
                    persona_pub=who.persona(genesis).public_hex, timeout=15)
                record = reply.record if isinstance(reply, session_control.StreamedReply) else reply
                if isinstance(reply, session_control.StreamedReply):
                    async for _chunk, _end in reply.rest:
                        pass
                statuses.append((record.get("result") or {}).get("status") or record.get("refusal"))
            return [late_claim_held(h) for h in hosts], [
                h.served[genesis].connector.connected.is_set() for h in hosts], statuses
        finally:
            for serving in (*hosts, home):
                await serving.stop()

    late = identity.ensure(str(tmp_path / "late" / "identity")).persona(genesis)
    held, connected, statuses = asyncio.run(scenario())
    assert held == [True, True] and connected == [True, True]
    assert statuses == [200, 200], statuses
    assert len([r for r in caplog.records if "ledger pulled" in r.getMessage()]) == 2


def test_a_pulled_ledger_that_does_not_verify_is_refused_and_nothing_is_stored(organization):
    """auto-jydk0, the join's verification on the pull (install.verify_bootstrap
    against the facts the join pinned in org.json): a ledger with one event
    altered in transit is refused before anything reaches the host's ledger;
    the untouched ledger is appended."""
    from tools.network.ledger import LedgerStore

    _registry, genesis, _home_id, host_id, tmp_path = organization
    orgs = str(tmp_path / "host" / "orgs")
    record = join.joined(orgs)[0]
    with LedgerStore(join.ledger_path(genesis, orgs)) as store:
        events = list(store.events())
    persona = host_id.persona(genesis).public_hex
    mine = [e for e in events if e.type == "member.claim" and e.payload.get("persona_pub") == persona]
    held = [e for e in events if e not in mine]
    # A copy of the host's ledger without its own claim, which the pull returns.
    fresh = tmp_path / "fresh.db"
    with LedgerStore(str(fresh)) as store:
        store.append_bundle(held)
    pulled = org_serving.LedgerSource(genesis, str(fresh))
    wires = [e.to_json().decode("utf-8") for e in events]
    claim = mine[0].to_json().decode("utf-8")
    tampered = [w if w != claim else w.replace('"profile":{', '"profile":{"x":1,', 1)
                for w in wires]
    assert tampered != wires

    try:
        org_serving.append_verified(pulled, record, persona, tampered)
        raise AssertionError("a tampered event was accepted")
    except org_serving.LedgerPullRefused:
        pass
    with LedgerStore(str(fresh)) as store:
        assert {e.event_id for e in store.events()} == {e.event_id for e in held}

    assert org_serving.append_verified(pulled, record, persona, wires) == 1
    assert pulled.holds(mine[0].event_id)


class _JoinLink:
    """The host's join link, in process: the join channel's 'bootstrap' op
    answered by the real claim_service over Home's ledger, as link_serving
    answers it, with the organization's registry binding."""

    def __init__(self, slug, binding):
        self.slug, self.binding, self.ops = slug, binding, []

    def __call__(self, invitation):
        self.invitation = invitation
        return self

    def request(self, payload):
        from tools.dashboard import claim_service

        self.ops.append(payload["op"])
        assert payload["op"] == "bootstrap", payload
        reply = claim_service.bootstrap(
            self.slug, self.invitation.invite_ref, payload["persona_pub"],
            after=payload["after"], proof=payload.get("proof"))
        if reply.get("status") == "ok":
            reply = {**reply, "binding": dict(self.binding)}
        return {"v": 1, **reply}


def _host_link(organization, monkeypatch):
    """Home's dashboard ledger (the org:join link serves from it), the host's
    kept join link, and a recorder of what the host dialled."""
    from tools.network.invitation import Invitation, encode_invitation
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    registry, genesis, _home_id, host_id, tmp_path = organization[:5]
    slug = "hosted"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "dashboard-orgs"))
    (tmp_path / "dashboard-orgs").mkdir(exist_ok=True)
    orgs = str(tmp_path / "host" / "orgs")
    record = join.joined(orgs)[0]
    with LedgerStore(join.ledger_path(genesis, orgs)) as store:
        persona = host_id.persona(genesis).public_hex
        invite_ref = next(e.payload["invite_ref"] for e in store.events()
                          if e.type == "member.claim" and e.payload["persona_pub"] == persona)
    join.write_link(genesis, encode_invitation(Invitation(
        org=record["org"], invite_ref=invite_ref, channel_token="12" * 16,
        channel_pub="9a" * 32, claim_token=None)), orgs)

    def to_home(events):
        ordered = sorted(events, key=lambda e: (e.type != "genesis", e.hlc.ts, e.hlc.count))
        with LedgerStore(org_ledger_db_path(slug)) as store:
            known = {e.event_id for e in store.events()}
            store.append_bundle([e for e in ordered if e.event_id not in known])

    link = _JoinLink(slug, {"org_uuid": record["org"], "root_pub": record["root_pub"],
                            "registry_url": record["registry_url"]})
    return link, to_home, orgs


def test_a_host_restarted_across_a_checkpoint_catches_up_over_its_join_link(two_hosts,
                                                                           monkeypatch):
    """auto-jydk0, the disconnected host (observed: SJC-3 closed 4417 at
    17:59:39Z and refused at every hello since; and every hostsvc restart
    after an admission). The host is stopped, a member is admitted and
    checkpointed (seq 1), and the host starts again: no tunnel to pull
    through, so its hello catches up over its kept join link (the join's
    bootstrap, verified), then proves at seq 1. No rejoin."""
    from tools.network.ledger import LedgerStore

    registry, genesis, _home_id, host_id, tmp_path, org, _host2 = two_hosts
    link, to_home, orgs = _host_link(two_hosts, monkeypatch)
    to_home(org.sim.ledger.events())
    late = identity.ensure(str(tmp_path / "late" / "identity")).persona(genesis)

    def serving():
        return org_serving.HostOrgServing(_host_app(host_id, genesis, tmp_path), host_id,
                                          orgs_dir=orgs, link_transport_for=link)

    async def run(host, until):
        await host.start()
        try:
            deadline = time.monotonic() + 30
            while not until(host.served[genesis]):
                assert time.monotonic() < deadline, host.served[genesis].connector._tunnel_state
                await asyncio.sleep(0.05)
        finally:
            await host.stop()

    asyncio.run(run(serving(), lambda o: o.connector.connected.is_set()))   # before
    org.claim(org.invite("owner", invite_key=late), late, late)
    to_home(org.sim.ledger.events())
    registry.commit_checkpoint(org.sim, seq=1)
    asyncio.run(run(serving(), lambda o: o.proof_seq == 1 and o.connector.connected.is_set()))

    assert link.ops and set(link.ops) == {"bootstrap"}
    with LedgerStore(join.ledger_path(genesis, orgs)) as store:
        assert late.public_hex in {e.payload.get("persona_pub") for e in store.events()
                                   if e.type == "member.claim"}


@pytest.mark.parametrize("gone", ["deactivated", "expired"])
def test_a_join_link_that_is_gone_is_refused_once_with_the_rejoin_named(
        two_hosts, monkeypatch, caplog, gone):
    """The catch-up's limit: a join link lives until its invitation's expiry
    (or its deactivation). Then the hello is refused with that reason and the
    remedy, and the link is not dialled again on the next hellos."""
    from tools.init import join as node_join

    registry, genesis, _home_id, host_id, tmp_path, org, _host2 = two_hosts
    link, _to_home, orgs = _host_link(two_hosts, monkeypatch)
    dialled = []

    def dead_link(invitation):
        dialled.append(invitation.invite_ref)
        # What the relay sends a dial to a revoked link (registry/relay.py
        # _link_refusal: CLOSE_LINK_REVOKED).
        raise node_join.ChannelFailed("connect", "ConnectionClosedError", 4423)

    if gone == "expired":
        monkeypatch.setattr(org_serving.HostOrgServing, "_invite_expiry",
                            staticmethod(lambda _org, _ref: int(time.time() * 1000) - 1))
    late = identity.ensure(str(tmp_path / "late" / "identity")).persona(genesis)
    org.claim(org.invite("owner", invite_key=late), late, late)
    registry.commit_checkpoint(org.sim, seq=1)
    host = org_serving.HostOrgServing(_host_app(host_id, genesis, tmp_path), host_id,
                                      orgs_dir=orgs, link_transport_for=dead_link)

    def refusals():
        return [r.getMessage() for r in caplog.records
                if "membership-proof-unavailable" in r.getMessage()]

    async def scenario():
        await host.start()
        try:
            deadline = time.monotonic() + 30
            while len(refusals()) < 3:                     # three hellos refused
                assert time.monotonic() < deadline, refusals()
                await asyncio.sleep(0.05)
        finally:
            await host.stop()

    asyncio.run(scenario())
    assert dialled == ([] if gone == "expired" else [dialled[0]])
    named = [r.getMessage() for r in caplog.records if "join-link-catch-up-refused" in r.getMessage()]
    assert len(named) == 1, named
    assert "invitation's expiry" in named[0] and "rejoin" in named[0]
    assert ("expired at" in named[0]) == (gone == "expired")



def test_a_transient_link_failure_is_retried_and_never_kept_as_gone(two_hosts, monkeypatch,
                                                                   caplog):
    """jydk0 trace (4): only the link's gone answers (expired, revoked) are
    terminal. A timeout is not: each hello dials the link again, and no
    'rejoin' refusal is recorded."""
    from tools.init import join as node_join

    registry, genesis, _home_id, host_id, tmp_path, org, _host2 = two_hosts
    _link, _to_home, orgs = _host_link(two_hosts, monkeypatch)
    dialled = []

    def flaky_link(invitation):
        dialled.append(1)
        raise node_join.ChannelFailed("recv", "TimeoutError")

    late = identity.ensure(str(tmp_path / "late" / "identity")).persona(genesis)
    org.claim(org.invite("owner", invite_key=late), late, late)
    registry.commit_checkpoint(org.sim, seq=1)
    host = org_serving.HostOrgServing(_host_app(host_id, genesis, tmp_path), host_id,
                                      orgs_dir=orgs, link_transport_for=flaky_link)

    async def scenario():
        await host.start()
        try:
            deadline = time.monotonic() + 30
            while len(dialled) < 3:
                assert time.monotonic() < deadline, dialled
                await asyncio.sleep(0.05)
            return host.served[genesis].link_refusal
        finally:
            await host.stop()

    assert asyncio.run(scenario()) is None
    assert not [r for r in caplog.records if "join-link-catch-up-refused" in r.getMessage()]


def test_an_unreadable_link_or_expiry_raises_and_only_a_missing_link_is_absent(organization):
    """jydk0 trace (1)-(3): a link file that is not there is absent; one that
    cannot be read, or that names no invitation, raises; so does an
    invitation expiry the host's own ledger cannot give."""
    _registry, genesis, _home_id, _host_id, tmp_path = organization
    orgs = str(tmp_path / "host" / "orgs")
    assert join.read_link(genesis, orgs) is None                   # absent
    path = os.path.join(join.org_dir(genesis, orgs), join.LINK_FILE)
    with open(path, "w") as fh:
        fh.write("{not json")
    with pytest.raises(ValueError):
        join.read_link(genesis, orgs)
    with open(path, "w") as fh:
        json.dump({"invitation": 7}, fh)
    with pytest.raises(ValueError):
        join.read_link(genesis, orgs)
    served = org_serving.ServedOrg(record={"org": "o", "genesis_id": genesis},
                                   source=org_serving.LedgerSource(
                                       genesis, join.ledger_path(genesis, orgs)))
    with pytest.raises(Exception):
        org_serving.HostOrgServing._invite_expiry(served, "ff" * 32)


def test_a_malformed_kept_invitation_raises_each_time_and_is_never_kept_as_gone(organization):
    """jydk0 trace (2): a malformed invitation in the link file is an error
    that raises on every attempt, not a permanent 'gone' state."""
    from tools.network.invitation import InvitationError

    _registry, genesis, _home_id, host_id, tmp_path = organization
    orgs = str(tmp_path / "host" / "orgs")
    with open(os.path.join(join.org_dir(genesis, orgs), join.LINK_FILE), "w") as fh:
        json.dump({"invitation": "not-a-code"}, fh)
    host = org_serving.HostOrgServing(_host_app(host_id, genesis, tmp_path), host_id,
                                      orgs_dir=orgs, link_transport_for=lambda inv: None)
    host.load()
    org = host.served[genesis]
    for _attempt in range(2):
        with pytest.raises(InvitationError):
            asyncio.run(host.catch_up_over_link(org))
    assert org.link_refusal is None


def test_a_link_viewer_offered_to_a_host_is_refused_as_not_served_with_why(organization):
    """auto-nskts interim (SJC-3, 17:53:57Z, twice): the relay offers an
    organization's link viewers to host tunnels too, and the host closed them
    4503 'channel authorization unavailable', whose meaning tells the viewer
    to restart the connector. A host serves no links: the channel is refused
    4505 (not served, a failover code) saying so."""
    from tools.network.relaykit import connector as connector_module
    from tools.network.relaykit.close_codes import decode_close_payload

    _registry, genesis, _home_id, host_id, tmp_path = organization
    host = org_serving.HostOrgServing(_host_app(host_id, genesis, tmp_path), host_id,
                                      orgs_dir=str(tmp_path / "host" / "orgs"))
    host.load()
    org = host.served[genesis]
    host.arm(org)
    connector = host.connector_for(org)
    sent = []

    async def send_frame(kind, channel_id, data=b""):
        sent.append((kind, channel_id, data))

    asyncio.run(connector._serve_channel(b"\x01", "ab" * 16, asyncio.Queue(), send_frame,
                                         lambda channel_id: None))
    [(_kind, _channel, payload)] = [f for f in sent if f[0] == connector_module.FRAME_CLOSE]
    code, reason = decode_close_payload(payload)
    assert code == 4505 and "serves no links" in reason, (code, reason)


# ---- removal close-out (auto-2zwax; operator D5, graph://ab78ce59-8f5 task 1) -----

def _ledger_wires_of(org):
    return [e.to_json().decode("utf-8") for e in org.sim.ledger.events()]


def test_a_verified_ledger_removing_this_host_is_stored_and_reported(two_hosts):
    """The removal is verified as a join's ledger is (signed, the pinned
    genesis, root and registry), stored, and reported as HostRemoved; the
    other host, still a member, appends it as any event."""
    _registry, genesis, _home_id, host_id, tmp_path, org, host2_id = two_hosts
    removal = org.remove_member(host_id.persona(genesis))
    wires = _ledger_wires_of(org)
    orgs = str(tmp_path / "host" / "orgs")
    source = org_serving.LedgerSource(genesis, join.ledger_path(genesis, orgs))
    with pytest.raises(org_serving.HostRemoved):
        org_serving.append_verified(source, join.joined(orgs)[0],
                                    host_id.persona(genesis).public_hex, wires)
    assert source.holds(removal)
    orgs2 = str(tmp_path / "host2" / "orgs")
    source2 = org_serving.LedgerSource(genesis, join.ledger_path(genesis, orgs2))
    assert org_serving.append_verified(source2, join.joined(orgs2)[0],
                                       host2_id.persona(genesis).public_hex, wires) == 1
    assert source2.holds(removal)


def test_a_stale_ledger_showing_a_removal_since_undone_does_not_close_out(two_hosts):
    """The removal is decided from the fold of the host's MERGED ledger: a
    host removed and then re-admitted, to which a peer serves the ledger only
    up to the removal, stays a member, and is not closed out."""
    _registry, genesis, _home_id, host_id, tmp_path, org, _host2 = two_hosts
    persona = host_id.persona(genesis)
    removal = org.remove_member(persona)
    stale = _ledger_wires_of(org)                         # up to the removal
    org.claim(org.invite("host", invite_key=persona), persona, persona)   # re-admitted
    orgs = str(tmp_path / "host" / "orgs")
    source = org_serving.LedgerSource(genesis, join.ledger_path(genesis, orgs))
    record = join.joined(orgs)[0]
    assert org_serving.append_verified(source, record, persona.public_hex,
                                       _ledger_wires_of(org)) == 3
    # A peer now serves the stale ledger: the host's own store says member.
    assert org_serving.append_verified(source, record, persona.public_hex, stale) == 0
    assert source.holds(removal)


def test_a_claim_lost_to_a_concurrent_invite_revocation_is_not_a_removal(two_hosts):
    """Close-out is explicit removal only: a host whose claim died to an
    invite revoked concurrently with it (no revoke of the claim itself) is
    refused as not admitted, nothing stored, and not closed out."""
    _registry, genesis, _home_id, host_id, tmp_path, org, _host2 = two_hosts
    persona = host_id.persona(genesis)
    claim = org.sim.ledger.get(next(
        e.event_id for e in org.sim.ledger.events()
        if e.type == "member.claim" and e.payload.get("persona_pub") == persona.public_hex))
    race = org.sim.revoke_event(org.sim.root, claim.payload["invite_ref"],
                                parents=list(claim.parents))
    state = org.fold()
    # Claimed once and no member now, yet not a removal: no revoke targets
    # the claim (FoldState.claim_revoked, the explicit-removal predicate).
    assert persona.public_hex not in state.members
    assert persona.public_hex in state.claimed_personas
    assert state.claim_revoked(persona.public_hex) is False
    orgs = str(tmp_path / "host" / "orgs")
    source = org_serving.LedgerSource(genesis, join.ledger_path(genesis, orgs))
    with pytest.raises(org_serving.LedgerPullRefused, match="does not admit"):
        org_serving.append_verified(source, join.joined(orgs)[0], persona.public_hex,
                                    _ledger_wires_of(org))
    assert not source.holds(race)


def test_a_readmission_that_lapsed_without_a_revoke_is_not_a_removal(two_hosts):
    """Removed (claim A revoked), re-admitted with claim B, then B lost to an
    invite revoked concurrently with it: A's old revoke does not make this a
    removal; it is refused as not admitted, and not closed out."""
    _registry, genesis, _home_id, host_id, tmp_path, org, _host2 = two_hosts
    persona = host_id.persona(genesis)
    org.remove_member(persona)
    readmission = org.claim(org.invite("host", invite_key=persona), persona, persona)
    claim_b = org.sim.ledger.get(readmission)
    race = org.sim.revoke_event(org.sim.root, claim_b.payload["invite_ref"],
                                parents=list(claim_b.parents))
    state = org.fold()
    assert persona.public_hex not in state.members and not state.claim_revoked(persona.public_hex)
    orgs = str(tmp_path / "host" / "orgs")
    source = org_serving.LedgerSource(genesis, join.ledger_path(genesis, orgs))
    with pytest.raises(org_serving.LedgerPullRefused, match="does not admit"):
        org_serving.append_verified(source, join.joined(orgs)[0], persona.public_hex,
                                    _ledger_wires_of(org))
    assert not source.holds(race)


OTHER = "genesis-" + "cd" * 28


def _vm_session(service, life, name, genesis):
    service.save_session(name, {"grant": {"org": genesis, "session": name}, "caller": "dash",
                                "phase": "started", "created_at": 1})
    life.vms[name] = {"session": name, "vmid": f"fcs-{len(life.vms)}"}


def test_close_out_stops_serving_the_removed_organization_and_kills_only_its_vms(tmp_path):
    from tools.fleet.hostsvc.tests.test_session_api import FakeLife as Life

    life = Life()
    app = session_api.build(life, host_machine_pub=lambda: set(), connector=UnixDirConnector({}),
                            state_dir=str(tmp_path / "state"), measures=FakeMeasures())
    service = app.state.service
    removed, kept = "genesis-" + "ab" * 28, OTHER
    _vm_session(service, life, "auto-a1", removed)
    _vm_session(service, life, "auto-a2", removed)
    _vm_session(service, life, "auto-b1", kept)
    published = []
    real = app.state.hub.vm_state
    app.state.hub.vm_state = lambda s, state, **kw: (published.append((s, state, kw.get("reason"))),
                                                     real(s, state, **kw))
    forgotten = []
    app.state.guests.forget = forgotten.append
    serving = org_serving.HostOrgServing(app, None, orgs_dir=str(tmp_path / "orgs"))

    async def go():
        tasks = {g: asyncio.create_task(asyncio.sleep(3600)) for g in (removed, kept)}
        for g in (removed, kept):
            serving.served[g] = org_serving.ServedOrg(record={"org": f"uuid-{g[-4:]}",
                                                              "genesis_id": g},
                                                      source=None, task=tasks[g])
        await serving.close_out(removed)
        await asyncio.sleep(0)
        state = (tasks[removed].cancelled(), tasks[kept].done())
        tasks[kept].cancel()
        return state

    removed_halted, kept_done = asyncio.run(go())
    assert set(serving.served) == {kept} and removed_halted and not kept_done
    assert sorted(life.stops) == ["auto-a1", "auto-a2"]
    for name in ("auto-a1", "auto-a2"):
        record = service.session(name)
        assert record["stopped"]["status"] == "killed"
        assert record["stopped_reason"] == "stopped"
    assert not service.session("auto-b1").get("stopped") and "auto-b1" in life.vms
    # The kill route's whole stop: watch forgotten, STOPPED published.
    assert sorted(forgotten) == ["auto-a1", "auto-a2"]
    assert sorted(published) == [("auto-a1", "STOPPED", "stopped"),
                                 ("auto-a2", "STOPPED", "stopped")]


def test_a_pull_that_finds_this_host_removed_closes_the_organization_out(two_hosts, monkeypatch):
    """The trigger: pull_ledger's verified events show this host removed; the
    events are stored and the organization closed out (in its own task, as
    the pull runs in the connector the close-out halts)."""
    from tools.network import fleet_relay_carrier
    from tools.network.relaykit.fleet_stream_wire import CAP_MEMBER_MESSAGE

    _registry, genesis, home_id, host_id, tmp_path, org, _host2 = two_hosts
    removal = org.remove_member(host_id.persona(genesis))
    wires = _ledger_wires_of(org)
    app = _host_app(host_id, genesis, tmp_path)
    serving = org_serving.HostOrgServing(app, host_id, orgs_dir=str(tmp_path / "host" / "orgs"))
    serving.load()
    served = serving.served[genesis]
    serving.arm(served)
    served.connector = object()

    async def slots(_connector, timeout=None):
        return [{"persona_pub": home_id.persona(genesis).public_hex, "machine": "m",
                 "caps": [CAP_MEMBER_MESSAGE]}]

    async def ledger_wires(_org, _persona, _machine, _deadline):
        return wires

    monkeypatch.setattr(fleet_relay_carrier, "list_org_slots", slots)
    monkeypatch.setattr(serving, "_ledger_wires", ledger_wires)

    async def go():
        with pytest.raises(org_serving.HostRemoved):
            await serving.pull_ledger(served)
        await asyncio.gather(*serving._closing)

    asyncio.run(go())
    assert genesis not in serving.served and served.source.holds(removal)


# ---- delivery of the removal by the removing dashboard (auto-lndht) -------

from tools.network.ledger import Event  # noqa: E402


def _call(serving, genesis, home_id, method, events=None):
    """/api/host/ledger on the host's app, as the organization's member (its
    dashboard) calls it over the api op: ``(status, body)``."""
    import json

    from tools.dashboard import remote_api

    raw = json.dumps({"events": events}).encode() if events is not None else b""

    async def one():
        yield raw

    async def go():
        caller = remote_api.RemoteCaller(remote_api.ORG, machine_pub=home_id.serving(genesis).public_hex,
                                         persona=home_id.persona(genesis).public_hex, org=genesis)
        headers = {"content-type": "application/json"} if events is not None else {}
        reply = await remote_api.dispatch(serving.app, {"method": method, "path": "/api/host/ledger",
                                                        "query": "", "headers": headers},
                                          caller, one() if events is not None else None)
        messages = [m async for m in reply]
        status = json.loads(messages[0])["result"]["status"]
        await asyncio.gather(*serving._closing)
        return status, json.loads(b"".join(messages[1:]))

    return asyncio.run(go())


def _deliver(serving, genesis, home_id, events):
    return _call(serving, genesis, home_id, "POST", events)


def _serving_host(host_id, genesis, tmp_path, which="host"):
    app = _host_app(host_id, genesis, tmp_path)
    serving = org_serving.HostOrgServing(app, host_id, orgs_dir=str(tmp_path / which / "orgs"))
    app.state.serving = serving
    serving.load()
    serving.arm(serving.served[genesis])
    return serving


def _held(source):
    store = source.open_ledger()
    try:
        return {e.event_id for e in store.events()}, list(store.heads())
    finally:
        store.close()


def _wire(org, event_id):
    return org.sim.ledger.get(event_id).to_json().decode("utf-8")


def _missing(org, held):
    return [w for w in _ledger_wires_of(org) if Event.from_json(w.encode()).event_id not in held]


def _claim_of(org, persona):
    return next(e.event_id for e in org.sim.ledger.events()
                if e.type == "member.claim" and e.payload.get("persona_pub") == persona.public_hex)


def test_the_host_answers_its_ledger_heads(two_hosts):
    _registry, genesis, home_id, host_id, tmp_path, org, _host2 = two_hosts
    serving = _serving_host(host_id, genesis, tmp_path)
    _ids, heads = _held(serving.served[genesis].source)
    assert _call(serving, genesis, home_id, "GET") == (200, {"heads": heads})


def test_a_delivered_removal_is_kept_and_closes_the_organization_out(two_hosts):
    _registry, genesis, home_id, host_id, tmp_path, org, _host2 = two_hosts
    serving = _serving_host(host_id, genesis, tmp_path)
    source = serving.served[genesis].source
    held, _heads = _held(source)
    removal = org.remove_member(host_id.persona(genesis))
    assert _deliver(serving, genesis, home_id, _missing(org, held)) == (200, {"removed": True})
    assert source.holds(removal) and genesis not in serving.served


def test_a_delivery_whose_ancestry_the_host_cannot_place_is_refused(two_hosts):
    """A delivery missing a deeper ancestor of the removal (here the first of
    two events the host lacks) does not extend the host's ledger: it is
    refused whole, nothing stored, nothing closed out; a complete delivery
    then closes out."""
    from tools.network.idkit import KeyPair

    _registry, genesis, home_id, host_id, tmp_path, org, _host2 = two_hosts
    serving = _serving_host(host_id, genesis, tmp_path)
    source = serving.served[genesis].source
    held, _heads = _held(source)
    first = org.invite("host", invite_key=KeyPair.from_private_hex("65" * 32))
    second = org.invite("host", invite_key=KeyPair.from_private_hex("64" * 32))
    removal = org.remove_member(host_id.persona(genesis))
    status, body = _deliver(serving, genesis, home_id, [_wire(org, second), _wire(org, removal)])
    assert status == 400 and body["refusal"] == "ledger-refused", body
    assert "do not verify" in body["error"]
    assert not source.holds(second) and not source.holds(removal) and genesis in serving.served
    assert _deliver(serving, genesis, home_id, [_wire(org, first), _wire(org, second),
                                                _wire(org, removal)]) == (200, {"removed": True})
    assert source.holds(removal) and genesis not in serving.served


def test_a_delivery_without_a_revoke_of_this_hosts_claim_is_refused(two_hosts):
    from tools.network.idkit import KeyPair

    _registry, genesis, home_id, host_id, tmp_path, org, host2_id = two_hosts
    serving = _serving_host(host_id, genesis, tmp_path)
    source = serving.served[genesis].source
    invite = org.invite("host", invite_key=KeyPair.from_private_hex("65" * 32))
    other = org.remove_member(host2_id.persona(genesis))       # another host's removal
    for events in ([_wire(org, invite)], [_wire(org, invite), _wire(org, other)]):
        status, body = _deliver(serving, genesis, home_id, events)
        assert status == 400 and body["refusal"] == "ledger-refused", body
        assert "no single revoke of this host's claim" in body["error"]
    assert not source.holds(invite) and genesis in serving.served


def test_events_outside_the_revokes_ancestry_are_refused(two_hosts):
    from tools.network.idkit import KeyPair

    _registry, genesis, home_id, host_id, tmp_path, org, _host2 = two_hosts
    serving = _serving_host(host_id, genesis, tmp_path)
    source = serving.served[genesis].source
    held, _heads = _held(source)
    removal = org.remove_member(host_id.persona(genesis))
    later = org.invite("host", invite_key=KeyPair.from_private_hex("65" * 32))   # not an ancestor
    status, body = _deliver(serving, genesis, home_id, _missing(org, held))
    assert status == 400 and "outside the revoke's ancestry" in body["error"], body
    assert not source.holds(removal) and not source.holds(later) and genesis in serving.served


def test_a_tampered_delivery_is_refused_and_nothing_stored(two_hosts):
    from tools.network.idkit import KeyPair

    _registry, genesis, home_id, host_id, tmp_path, org, _host2 = two_hosts
    serving = _serving_host(host_id, genesis, tmp_path)
    source = serving.served[genesis].source
    held, _heads = _held(source)
    invite = org.invite("host", invite_key=KeyPair.from_private_hex("65" * 32))
    removal = org.remove_member(host_id.persona(genesis))
    wires = _missing(org, held)
    token = Event.from_json(_wire(org, invite).encode()).payload["invite_pub"]
    forged = [w.replace(token, "66" * 32) if Event.from_json(w.encode()).event_id == invite else w
              for w in wires]
    assert forged != wires
    status, body = _deliver(serving, genesis, home_id, forged)
    assert status == 400 and body["refusal"] == "ledger-refused", body
    assert not source.holds(invite) and not source.holds(removal) and genesis in serving.served


def test_a_revoke_without_the_authority_to_remove_is_not_stored(two_hosts):
    """Another host signs a revoke of this host's claim: a well-formed
    delivery, but the merged fold marks the revoke invalid, so the delivery
    is refused whole and nothing closes out."""
    _registry, genesis, home_id, host_id, tmp_path, org, host2_id = two_hosts
    serving = _serving_host(host_id, genesis, tmp_path)
    source = serving.served[genesis].source
    held, _heads = _held(source)
    bogus = org.sim.revoke_event(host2_id.persona(genesis), _claim_of(org, host_id.persona(genesis)),
                                 parents=list(org.sim.ledger.heads()))
    missing = _missing(org, held)
    status, body = _deliver(serving, genesis, home_id, missing)
    assert status == 400 and body["refusal"] == "ledger-refused", body
    assert f"the delivered event {bogus[:12]} is not valid" in body["error"]
    assert not any(source.holds(Event.from_json(w.encode()).event_id) for w in missing)
    assert genesis in serving.served


def test_a_delivery_for_an_organization_this_host_does_not_serve_is_refused(two_hosts):
    _registry, genesis, home_id, host_id, tmp_path, org, _host2 = two_hosts
    serving = _serving_host(host_id, genesis, tmp_path)
    serving.served.pop(genesis)
    status, body = _deliver(serving, genesis, home_id, [])
    assert status == 404 and body["refusal"] == "unknown-organization", body
def test_close_out_destroys_the_folder_content_after_the_vms_are_stopped(tmp_path):
    """auto-od8ch: the organization's folder content goes last, once its VMs
    (which attach its folder images and clones) are stopped."""
    from tools.fleet.hostsvc.tests.test_session_api import FakeLife as Life

    life = Life()
    app = session_api.build(life, host_machine_pub=lambda: set(), connector=UnixDirConnector({}),
                            state_dir=str(tmp_path / "state"), measures=FakeMeasures())
    removed = "genesis-" + "ab" * 28
    _vm_session(app.state.service, life, "auto-a1", removed)
    serving = org_serving.HostOrgServing(app, None, orgs_dir=str(tmp_path / "orgs"))
    destroyed = []

    class Fleet:
        async def destroy_org(self, genesis):
            destroyed.append((genesis, list(life.stops)))

    serving.fleet = Fleet()

    async def go():
        serving.served[removed] = org_serving.ServedOrg(
            record={"org": "uuid-x", "genesis_id": removed}, source=None,
            task=asyncio.create_task(asyncio.sleep(3600)))
        await serving.close_out(removed)

    asyncio.run(go())
    assert destroyed == [(removed, ["auto-a1"])]


def test_close_out_destroys_the_folder_content_even_when_a_vm_did_not_stop(tmp_path, caplog):
    """auto-od8ch (Pass B 2e1f, S8): a VM whose stop failed is reported, and
    the destroy runs all the same (what that VM still holds refuses its own
    zfs destroy, reported as an undone step)."""
    import logging

    from tools.fleet.hostsvc.tests.test_session_api import FakeLife as Life

    life = Life()
    app = session_api.build(life, host_machine_pub=lambda: set(), connector=UnixDirConnector({}),
                            state_dir=str(tmp_path / "state"), measures=FakeMeasures())
    removed = "genesis-" + "ab" * 28
    _vm_session(app.state.service, life, "auto-a1", removed)
    life.incomplete_stops = 1
    serving = org_serving.HostOrgServing(app, None, orgs_dir=str(tmp_path / "orgs"))
    destroyed = []

    class Fleet:
        async def destroy_org(self, genesis):
            destroyed.append(genesis)

    serving.fleet = Fleet()

    async def go():
        serving.served[removed] = org_serving.ServedOrg(
            record={"org": "uuid-x", "genesis_id": removed}, source=None,
            task=asyncio.create_task(asyncio.sleep(3600)))
        await serving.close_out(removed)

    with caplog.at_level(logging.WARNING):
        asyncio.run(go())
    assert life.stops == ["auto-a1"] and destroyed == [removed]
    assert "1 VM(s) of organization" in caplog.text and "auto-a1" in caplog.text


def test_close_out_still_destroys_when_a_vm_stop_raises(tmp_path, monkeypatch):
    """auto-od8ch: a stop that raises is reported as one that did not stop;
    the destroy still runs (S8)."""
    from tools.fleet.hostsvc.tests.test_session_api import FakeLife as Life

    life = Life()
    app = session_api.build(life, host_machine_pub=lambda: set(), connector=UnixDirConnector({}),
                            state_dir=str(tmp_path / "state"), measures=FakeMeasures())
    removed = "genesis-" + "ab" * 28
    _vm_session(app.state.service, life, "auto-a1", removed)
    monkeypatch.setattr(session_api, "stop_session",
                        lambda *a, **kw: (_ for _ in ()).throw(OSError("guest link gone")))
    serving = org_serving.HostOrgServing(app, None, orgs_dir=str(tmp_path / "orgs"))
    destroyed = []

    class Fleet:
        async def destroy_org(self, genesis):
            destroyed.append(genesis)

    serving.fleet = Fleet()

    async def go():
        serving.served[removed] = org_serving.ServedOrg(
            record={"org": "uuid-x", "genesis_id": removed}, source=None,
            task=asyncio.create_task(asyncio.sleep(3600)))
        await serving.close_out(removed)

    asyncio.run(go())
    assert destroyed == [removed] and removed not in serving.served
