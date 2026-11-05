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
