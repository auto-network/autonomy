"""Shared-folder objects over the fleet-sync channel (tools/network/fleet_transfer).

End to end over a real FleetDirectServer: a co-member's machine, admitted
by the org hello, pulls an object of its organization through the same
listener fleet sync serves on, is refused another organization's object,
asks for "head, given my manifest", and the dialing helper finds the
holder through the scheduler's own org peer candidates.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
from pathlib import Path

import pytest

from tools.network import fleet_transfer as ft
from tools.network.fleet_sync.tests.test_org_channel_routing import (
    ORG,
    OTHER_ORG,
    Member,
)
from tools.network.fleet_sync_channel import Admission, fleet_direct_connect
from tools.network.idkit import KeyPair
from tools.network.relaykit.direct import new_session_id
from tools.network.swarmkit.fetch import ChannelLink
from tools.network.swarmkit.fountain_file import (
    FileFetchError,
    Unavailable,
    ask,
    fetch_object,
)

SIZE = 3 * (8 << 20) + 12345     # four 8 MiB segments, the last one short


def _file(path: Path, size: int = SIZE) -> tuple[str, bytes]:
    data = os.urandom(size)
    path.write_bytes(data)
    return str(path), data


@pytest.fixture
def pair(tmp_path, monkeypatch):
    """A serves (its own FleetTransfer behind the scheduler); B pulls."""
    pa, pb = KeyPair.generate(), KeyPair.generate()
    members = [pa.public_hex, pb.public_hex]
    a = Member(tmp_path, "a", pa, members)
    b = Member(tmp_path, "b", pb, members)
    served = ft.FleetTransfer(root=str(tmp_path / "a-transfer"))
    pulled = ft.FleetTransfer(root=str(tmp_path / "b-transfer"))

    async def serve(message, *, peer_pub, admitted_org):
        return await served.serve(message, peer_pub=peer_pub,
                                  admitted_org=admitted_org)

    monkeypatch.setattr(ft, "serve", serve)
    monkeypatch.setattr(ft, "transfer", pulled)
    return a, b, served, pulled


def _dial(addr, b, a):
    async def dial():
        channel = await fleet_direct_connect(
            addr, authenticator=b.channel,
            expected_machine_pub=a.machine.public_hex, session=new_session_id(),
        )
        return [("a", ChannelLink(channel, ft.path_kind(addr)))]
    return dial


def test_co_member_pulls_its_orgs_object_and_not_another_orgs(tmp_path, pair):
    a, b, served, _ = pair
    mine, data = _file(tmp_path / "delta")
    theirs, _ = _file(tmp_path / "other", 1 << 20)

    async def run():
        name = await served.seed(mine, org=ORG)
        other = await served.seed(theirs, org=OTHER_ORG)
        server = a.scheduler()
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        try:
            seen = []
            report = await fetch_object(
                name, str(tmp_path / "got"), _dial(addr, b, a),
                progress=lambda p: seen.append(dict(p.sources)),
            )
            with pytest.raises(FileFetchError):
                await fetch_object(other, str(tmp_path / "nope"),
                                   _dial(addr, b, a), retries=0)
            return name, report, seen
        finally:
            await server.stop()

    name, report, seen = asyncio.run(run())
    assert name == hashlib.sha256(data).hexdigest()
    assert (tmp_path / "got").read_bytes() == data
    assert report.segments == 4
    assert seen[-1]["a"]["path"] == "lan"          # loopback counts as LAN
    assert not (tmp_path / "nope").exists()


def test_personal_roster_machine_may_fetch_any_org(tmp_path, pair):
    _, _, served, _ = pair
    path, _ = _file(tmp_path / "x", 1 << 20)
    name = asyncio.run(served.seed(path, org=OTHER_ORG))
    request = (b'{"object":"%s","op":"fountain.file","v":1}' % name.encode())
    assert b'"ok":true' in asyncio.run(
        served.serve(request, peer_pub="p", admitted_org=None))
    assert b'"ok":false' in asyncio.run(
        served.serve(request, peer_pub="p", admitted_org=ORG))


def test_follow_admission_gets_no_shared_folders(tmp_path, pair):
    a, _, served, _ = pair
    path, _ = _file(tmp_path / "x", 1 << 20)
    name = asyncio.run(served.seed(path, org=ORG))
    scheduler = a.scheduler()
    request = (b'{"object":"%s","op":"fountain.file","v":1}' % name.encode())
    reply = asyncio.run(scheduler._handle(
        "t" * 32, request, "", admission=Admission(kind="follow", org=ORG)))
    assert b'"ok":false' in reply


def test_host_admission_is_served_its_orgs_shared_folder_objects(tmp_path, pair):
    """A host service keeps the organization's folder copies with this same
    transfer (graph://f7dc2e42-622 part A): its admission is served, confined
    to its organization like any other."""
    from tools.network.fleet_sync.projection import Projection

    a, _, served, _ = pair
    path, _ = _file(tmp_path / "x", 1 << 20)
    mine = asyncio.run(served.seed(path, org=ORG))
    other_path, _ = _file(tmp_path / "y", 1 << 20)
    theirs = asyncio.run(served.seed(other_path, org=OTHER_ORG))
    scheduler = a.scheduler()
    scheduler._projection_for = lambda follow, org, peer: Projection.HOST

    def ask_for(name):
        request = (b'{"object":"%s","op":"fountain.file","v":1}' % name.encode())
        return asyncio.run(scheduler._handle(
            "t" * 32, request, "host-machine", authorize=lambda _pub: None,
            admission=Admission(kind="org", org=ORG)))

    assert b'"ok":true' in ask_for(mine)
    assert b'"ok":false' in ask_for(theirs)


def test_folder_transfer_asks_the_orgs_hosts_as_holders_and_sync_does_not(tmp_path, pair):
    """After a microVM session's commit the new delta is on its host first,
    so folder transfer lists the organization's hosts among the machines it
    asks. They are never organization-sync peers."""
    a, b, _, _ = pair
    client = b.scheduler(org_peers=lambda: {"alpha": {a.machine.public_hex: ["ws://127.0.0.1:1"]}})
    # The relay lists the organization's serving machines; one of them is a
    # host by the ledger.
    client._org_relay_slots = lambda: {"alpha": [
        {"persona_pub": "host-persona", "machine": "host-machine"}]}
    channel = client._org_channels()["alpha"]
    known = channel.is_member
    channel.is_member = lambda persona: True if persona == "host-persona" else known(persona)
    client._is_host = lambda genesis, persona: persona == "host-persona"
    machines = {m for m, _auth, _addrs, _ch in ft._machines("alpha", client)}
    assert machines == {a.machine.public_hex, "host-machine"}
    host = [row for row in ft._machines("alpha", client) if row[0] == "host-machine"][0]
    assert host[2] == () and host[3] is not None       # no direct address: the relay slot
    assert "host-machine" not in client._org_peer_candidates(client._org_channels()).get("alpha", {})


def test_ask_is_answered_for_the_admitted_org_and_seeded(tmp_path, pair):
    a, b, served, _ = pair
    built, data = _file(tmp_path / "built", 1 << 20)
    calls = []

    async def answer(org, query, peer):
        calls.append((org, query.get("base"), peer))
        if query.get("base") != "m1":
            raise Unavailable("no-base")
        return built

    served.set_answer(answer, link=False)

    async def run():
        server = a.scheduler()
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        try:
            links = await _dial(addr, b, a)()
            # The query's own org is ignored for an org-admitted asker.
            got = await ask(links, {"org": OTHER_ORG, "base": "m1"})
            nope = await ask(links, {"base": "m0"})
            for _, link in links:
                await link.close()
            return got, nope
        finally:
            await server.stop()

    got, nope = asyncio.run(run())
    assert got == {"a": {"object": hashlib.sha256(data).hexdigest(),
                         "size": len(data)}}
    assert nope == {"a": {"error": "no-base"}}
    assert calls[0][0] == ORG and calls[0][2] == b.machine.public_hex
    assert served.registry.attrs(got["a"]["object"]) == {"org": ORG}


def test_connector_forwards_ask_to_the_dashboard(tmp_path, monkeypatch):
    from tools.network import session_control

    connector = ft.FleetTransfer(root=str(tmp_path / "shared"))
    dashboard = ft.FleetTransfer(root=str(tmp_path / "shared"))
    built, data = _file(tmp_path / "built", 1 << 20)

    async def answer(org, query, peer):
        return built

    dashboard.set_answer(answer, link=False)

    async def call(capability, item, timeout, *a, **k):
        assert capability == ft.ASK_CAPABILITY
        return await ft.answer_locally(dashboard, item["org"], item["query"],
                                       item["peer_machine_pub"])

    monkeypatch.setattr(session_control.dashboard, "call", call)
    reply = asyncio.run(connector._ask_here({"base": "m"}, peer_pub="p",
                                            admitted_org=ORG))
    assert reply["ok"] is True
    # The dashboard seeded it; the connector serves it from the shared records.
    assert connector.registry.holds(reply["object"])


def test_on_idle_fires_once_nobody_pulls(tmp_path):
    transfer = ft.FleetTransfer(root=str(tmp_path / "t"))
    path, _ = _file(tmp_path / "x", 1 << 20)
    fired = []

    async def run():
        name = await transfer.seed(path, org=ORG, on_idle=fired.append,
                                   idle_after=0.3)
        await asyncio.sleep(0.15)
        transfer.registry.note_served(name)        # someone pulls: idle resets
        started = time.time()
        while not fired and time.time() - started < 3:
            await asyncio.sleep(0.05)
        return name, time.time() - started

    name, waited = asyncio.run(run())
    assert fired == [name]
    assert waited >= 0.25
    assert transfer.registry.holds(name)            # on_idle decides; not unseeded


def test_holder_links_dial_the_org_peer_candidates(tmp_path, pair):
    a, b, served, pulled = pair
    path, data = _file(tmp_path / "delta", 1 << 20)

    async def run():
        name = await served.seed(path, org=ORG)
        server = a.scheduler()
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        client = b.scheduler(
            org_peers=lambda: {"alpha": {a.machine.public_hex: [addr]}})
        try:
            report = await ft.fetch(name, str(tmp_path / "got"), org="alpha",
                                    scheduler=client)
            return name, report
        finally:
            await server.stop()

    name, report = asyncio.run(run())
    assert (tmp_path / "got").read_bytes() == data
    # The puller now holds it (complete holder) for the same organization.
    assert pulled.registry.holds(name)
    assert pulled.registry.attrs(name) == {"org": ORG}


# ── relay fallback (design v14) ──────────────────────────────────────────

import dataclasses

from tools.network import fleet_relay_carrier as frc
from tools.network import fleet_sync_scheduler as fss


def _relay_through(monkeypatch, addr, *, calls):
    """fleet_relay_connect stand-in: a real fleet channel to *addr*, the
    relay arguments recorded. The relay carries the channel and nothing
    else, so the bytes on it are the direct channel's."""

    async def connect(connector, persona_pub, machine, *, authenticator,
                      expected_machine_pub, claimed_machine_pub,
                      operation_id, timeout):
        calls.append({"persona": persona_pub, "machine": machine,
                      "operation_id": operation_id,
                      "expected": expected_machine_pub})
        return await fleet_direct_connect(
            addr, authenticator=authenticator,
            expected_machine_pub=expected_machine_pub,
            session=new_session_id(), timeout=timeout)

    monkeypatch.setattr(frc, "fleet_relay_connect", connect)


def test_open_peer_channel_direct_failures_and_relay(tmp_path, pair, monkeypatch):
    a, b, _, _ = pair
    calls = []

    async def run():
        server = a.scheduler()
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        _relay_through(monkeypatch, addr, calls=calls)
        try:
            ok = await fss.open_peer_channel(
                a.machine.public_hex, ["ws://127.0.0.1:1", addr],
                authenticator=b.channel, timeout=3.0, org_channel=b.channel)
            await ok.channel.close()
            none = await fss.open_peer_channel(
                a.machine.public_hex, ["ws://127.0.0.1:1"],
                authenticator=b.channel, timeout=1.0)
            relayed = await fss.open_peer_channel(
                a.machine.public_hex, [addr], authenticator=b.channel,
                timeout=3.0, relay_slot=("persona", a.machine.public_hex),
                relay_connector=object(), relay_operation_id="op-1")
            await relayed.channel.close()
            return ok, none, relayed
        finally:
            await server.stop()

    ok, none, relayed = asyncio.run(run())
    assert ok.address.endswith(str(ok.address.rsplit(":", 1)[-1]))
    assert ok.address != "ws://127.0.0.1:1" and len(ok.failures) == 1
    assert none.channel is None and none.last_error is not None
    assert [f[0] for f in none.failures] == ["ws://127.0.0.1:1"]
    # The relay slot is used INSTEAD of the addresses, under the caller's id.
    assert relayed.address == f"relay:{a.machine.public_hex[:12]}"
    assert calls == [{"persona": "persona", "machine": a.machine.public_hex,
                      "operation_id": "op-1",
                      "expected": a.machine.public_hex}]


def test_relay_job_asks_then_fetches_on_the_one_channel(tmp_path, pair, monkeypatch):
    a, b, served, pulled = pair
    built, data = _file(tmp_path / "built", 2 * (8 << 20) + 7)

    async def answer(org, query, peer):
        return built

    served.set_answer(answer, link=False)
    calls = []

    async def run():
        server = a.scheduler()
        await server.start()
        _relay_through(monkeypatch, f"ws://127.0.0.1:{server.port}", calls=calls)
        client = b.scheduler()
        job: dict = {}
        try:
            await ft.relay_object_job(
                client, object(), a.machine.public_hex,
                org_channel=b.channel, relay_slot=("p", a.machine.public_hex),
                operation_id="op-ask", job=job,
                args={"org": ORG, "query": {"head": "h", "base": "m"}},
            )
            return job
        finally:
            await server.stop()

    job = asyncio.run(run())
    name = hashlib.sha256(data).hexdigest()
    assert job["result"]["object"] == name and job["result"]["size"] == len(data)
    assert job["progress"]["done"] == len(data)
    assert len(calls) == 1                         # one operation, one channel
    assert pulled.registry.holds(name)
    assert Path(job["result"]["path"]).read_bytes() == data


def test_start_relay_pull_runs_the_fetch_object_body(tmp_path, pair, monkeypatch):
    a, b, served, pulled = pair
    path, data = _file(tmp_path / "delta", 1 << 20)
    name = asyncio.run(served.seed(path, org=ORG))

    async def run():
        server = a.scheduler()
        await server.start()
        _relay_through(monkeypatch, f"ws://127.0.0.1:{server.port}", calls=[])
        client = b.scheduler(with_channel=True)
        runtime = type("R", (), {"scheduler": client})()
        try:
            started = await frc.start_relay_pull(
                object(), runtime, peer_machine_pub=a.machine.public_hex,
                scope="alpha", operation_id="op-fetch",
                persona_pub="p", machine=a.machine.public_hex,
                org_scope="alpha", body="fetch-object",
                job_args={"org": ORG, "object": name,
                          "dest": str(tmp_path / "got")},
            )
            assert started["ok"] is True
            for _ in range(200):
                status = frc.relay_pull_status("op-fetch")
                if status["state"] != "running":
                    return status
                await asyncio.sleep(0.05)
            return status
        finally:
            await server.stop()

    status = asyncio.run(run())
    assert status["state"] == "done", status
    assert status["result"]["object"] == name
    assert status["progress"]["done"] == len(data)
    assert (tmp_path / "got").read_bytes() == data
    refused = asyncio.run(frc.start_relay_pull(
        object(), type("R", (), {"scheduler": object()})(),
        peer_machine_pub="x", scope="s", operation_id="op-bad",
        persona_pub="p", machine="m", body="nonsense"))
    assert refused["ok"] is False and refused["error_kind"] == "invalid-args"


def _relay_delegate(a, b, addr, monkeypatch, *, ran):
    """config.relay_pull stand-in: what the dashboard delegate and the
    connector job do, minus the control socket (tested separately)."""
    _relay_through(monkeypatch, addr, calls=[])

    async def delegate(*, peer_machine_pub, scope, operation_id, org="personal",
                       slot=None, job=None, on_progress=None):
        ran.append({"peer": peer_machine_pub, "job": job, "org": org})
        state: dict = {}
        await ft.relay_object_job(
            b_sched_holder[0], object(), peer_machine_pub,
            org_channel=b.channel, relay_slot=("p", peer_machine_pub),
            operation_id=operation_id, args=job, job=state)
        if on_progress is not None and "progress" in state:
            on_progress(state["progress"])
        return {"outcome": "ok", "channel": "relay", "result": state.get("result")}

    b_sched_holder: list = []
    return delegate, b_sched_holder


def _relay_only(b, a, delegate):
    client = b.scheduler()
    client.config = dataclasses.replace(
        client.config, relay_pull=delegate,
        org_relay_slots=lambda: {"alpha": [
            {"persona_pub": a.persona.public_hex, "machine": a.machine.public_hex}]},
    )
    return client


def test_relay_only_holder_answers_ask_and_fetch_moves_it_into_place(
        tmp_path, pair, monkeypatch):
    a, b, served, pulled = pair
    built, data = _file(tmp_path / "built", 1 << 20)

    async def answer(org, query, peer):
        if query.get("base") != "m1":
            raise Unavailable("no-base")
        return built

    served.set_answer(answer, link=False)
    ran = []

    async def run():
        server = a.scheduler()
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        delegate, holder = _relay_delegate(a, b, addr, monkeypatch, ran=ran)
        # A is a co-member with NO direct address: the org's relay lists its
        # serving slot, the way relay-only co-members reach fleet sync too.
        client = _relay_only(b, a, delegate)
        holder.append(client)
        try:
            refused = await ft.ask_holders({"base": "m0"}, org="alpha",
                                           scheduler=client)
            seen = []
            replies = await ft.ask_holders({"base": "m1"}, org="alpha",
                                           scheduler=client,
                                           progress=lambda p: seen.append(p.done))
            name = replies[a.machine.public_hex]["object"]
            report = await ft.fetch(name, str(tmp_path / "got"), org="alpha",
                                    scheduler=client)
            return refused, replies, seen, report
        finally:
            await server.stop()

    refused, replies, seen, report = asyncio.run(run())
    me = a.machine.public_hex
    assert refused == {me: {"error": "no-base", "path": "relay"}}
    assert replies == {me: {"object": hashlib.sha256(data).hexdigest(),
                            "size": len(data), "path": "relay"}}
    assert seen and seen[-1] == len(data)
    assert (tmp_path / "got").read_bytes() == data
    assert pulled.registry.path(report.object) == str(tmp_path / "got")
    assert report.pulled_from == [me]
    assert all(r["job"]["org"] == ORG for r in ran)


def test_relay_fetch_by_name_and_never_when_a_direct_holder_has_it(
        tmp_path, pair, monkeypatch):
    a, b, served, pulled = pair
    path, data = _file(tmp_path / "delta", 1 << 20)
    ran = []

    async def run():
        name = await served.seed(path, org=ORG)
        server = a.scheduler()
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        delegate, holder = _relay_delegate(a, b, addr, monkeypatch, ran=ran)
        relay_only = _relay_only(b, a, delegate)
        direct = b.scheduler(org_peers=lambda: {"alpha": {a.machine.public_hex: [addr]}})
        direct.config = dataclasses.replace(direct.config, relay_pull=delegate)
        holder.append(relay_only)
        try:
            first = await ft.fetch(name, str(tmp_path / "by-relay"), org="alpha",
                                   scheduler=relay_only)
            relayed = len(ran)
            pulled.unseed(name)
            second = await ft.fetch(name, str(tmp_path / "by-direct"), org="alpha",
                                    scheduler=direct)
            return relayed, len(ran), [first, second]
        finally:
            await server.stop()

    relayed, total, reports = asyncio.run(run())
    assert relayed == 1 and total == 1             # direct holder: no relay job
    assert [r.pulled_from for r in reports] == [[a.machine.public_hex]] * 2
    assert (tmp_path / "by-relay").read_bytes() == data
    assert (tmp_path / "by-direct").read_bytes() == data


def test_dashboard_delegate_sends_fetch_op_and_reports_progress(monkeypatch):
    from tools.dashboard import fleet_enrollment_routes as fer
    from tools.dashboard import link_serving_supervisor as lss

    sent = []
    statuses = iter([
        {"ok": True, "state": "running", "progress": {"object": "o", "done": 5, "total": 9}},
        {"ok": True, "state": "done", "progress": {"object": "o", "done": 9, "total": 9},
         "result": {"object": "o" * 64, "size": 9}},
    ])

    def control(org, op, args, timeout=12.0):
        sent.append((org, op, dict(args)))
        if op == "fleet-relay-fetch":
            return {"ok": True, "state": "running"}
        return next(statuses)

    monkeypatch.setattr(lss, "control", control)
    seen = []
    delegate = fer._relay_pull_delegate(poll_interval=0.01)
    outcome = asyncio.run(delegate(
        peer_machine_pub="m", scope="alpha", operation_id="op", org="alpha",
        job={"org": ORG, "object": "o" * 64}, on_progress=seen.append))
    assert sent[0][1] == "fleet-relay-fetch" and sent[0][2]["job"]["object"] == "o" * 64
    assert {op for _, op, _ in sent[1:]} == {"fleet-relay-pull-status"}
    assert [p["done"] for p in seen] == [5, 9]
    assert outcome["result"] == {"object": "o" * 64, "size": 9}


def test_ask_named_machines_only(tmp_path, pair):
    a, b, served, _ = pair
    asked = []

    async def answer(org, query, peer):
        asked.append(peer)
        raise Unavailable("applied-noted")

    served.set_answer(answer, link=False)

    async def run():
        server = a.scheduler()
        await server.start()
        addr = f"ws://127.0.0.1:{server.port}"
        client = b.scheduler(
            org_peers=lambda: {"alpha": {a.machine.public_hex: [addr]}})
        try:
            none = await ft.ask_holders({"applied": 1}, org="alpha",
                                        scheduler=client, machines=["ab" * 32])
            named = await ft.ask_holders({"applied": 1}, org="alpha",
                                         scheduler=client,
                                         machines=[a.machine.public_hex])
            return none, named
        finally:
            await server.stop()

    none, named = asyncio.run(run())
    assert none == {} and asked == [b.machine.public_hex]
    assert named == {a.machine.public_hex: {"error": "applied-noted"}}
