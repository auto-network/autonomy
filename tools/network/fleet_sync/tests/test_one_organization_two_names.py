"""One organization under two short names (auto-j1n2k).

A short name is a machine's own: a joiner whose name was taken holds the
organization under another. Whoever pulls over a connection admitted for the
organization names it by its identity, so what either calls it at home does
not matter. A name that is not the organization's stays refused, and the
refusal is said once.
"""
from __future__ import annotations

import asyncio
import logging

import pytest

from tools.network import fleet_sync_scheduler as fss
from tools.network.fleet_sync.tests.test_org_channel_routing import (
    ORG, OTHER_ORG, Member, _has, _insert,
)
from tools.network.fleet_sync_channel import fleet_direct_connect
from tools.network.idkit import KeyPair
from tools.network.relaykit.direct import new_session_id


def _two(tmp_path, *, joiner_seeded=True):
    pa, pb = KeyPair.generate(), KeyPair.generate()
    members = [pa.public_hex, pb.public_hex]
    return (Member(tmp_path, "a", pa, members, scope="autonomy"),
            Member(tmp_path, "b", pb, members, scope="autonomy-network", seeded=joiner_seeded))


async def _pull(puller, server, port, **kw):
    kw.setdefault("org_channel", puller.channel)
    return await puller.scheduler()._pull_scope(
        server.machine.public_hex, [f"ws://127.0.0.1:{port}"], puller.scope, **kw)


@pytest.mark.parametrize("joiner_seeded", [True, False], ids=["later pulls", "the first, whole one"])
def test_content_arrives_both_ways_whatever_each_calls_it(tmp_path, joiner_seeded):
    a, b = _two(tmp_path, joiner_seeded=joiner_seeded)

    async def run():
        for server, puller, row in ((a, b, "from-a"), (b, a, "from-b")):
            _insert(server.alpha, row, row)
            serving = server.scheduler()
            await serving.start()
            try:
                await _pull(puller, server, serving.port)
                assert _has(puller.alpha, row), f"{row} did not arrive"
                # The next round of the same two finds the store's own position.
                _insert(server.alpha, f"{row}-later", row)
                await _pull(puller, server, serving.port)
                assert _has(puller.alpha, f"{row}-later")
            finally:
                await serving.stop()
    asyncio.run(run())


def _asked(monkeypatch):
    names, real = [], fss.encode_pull_request

    def spy(*args, **kw):
        names.append(kw.get("scope"))
        return real(*args, **kw)
    monkeypatch.setattr(fss, "encode_pull_request", spy)
    return names


def test_only_a_connection_admitted_for_the_organization_is_asked_by_identity(tmp_path, monkeypatch):
    """The operator's own machines keep asking by name: their connection was
    admitted for no organization, so there is nothing an identity is checked
    against."""
    a, b = _two(tmp_path)
    asked = _asked(monkeypatch)

    async def run():
        serving = a.scheduler()
        await serving.start()
        try:
            await _pull(b, a, serving.port)
            with pytest.raises(Exception):
                await _pull(b, a, serving.port, org_channel=None)      # not in a's fleet
        finally:
            await serving.stop()
        assert asked[0] == ORG and "autonomy-network" not in asked
    asyncio.run(run())

    one = Member(tmp_path / "fleet", "one", KeyPair.generate(), [], scope="autonomy")
    two = Member(tmp_path / "fleet", "two", KeyPair.generate(), [], scope="autonomy")
    from tools.network.fleet_roster import enroll
    two.root = one.root
    one.entries = two.entries = (enroll(one.root, machine_pub=one.machine.public_hex),
                                 enroll(one.root, machine_pub=two.machine.public_hex, seq=1))
    _insert(one.alpha, "own", "own")
    del asked[:]

    async def own_fleet():
        serving, asking = one.scheduler(), two.scheduler()
        await serving.start()
        await asking.refresh_roster()
        try:
            await asking._pull_scope(one.machine.public_hex, [f"ws://127.0.0.1:{serving.port}"], "autonomy")
        finally:
            await serving.stop()
    asyncio.run(own_fleet())
    assert asked == ["autonomy"] and _has(two.alpha, "own")


def test_another_name_stays_refused_and_is_said_once(tmp_path, caplog):
    a, b = _two(tmp_path)
    _insert(a.alpha, "secret", "secret")

    async def ask(port, scope):
        channel = await fleet_direct_connect(
            f"ws://127.0.0.1:{port}", authenticator=b.channel,
            expected_machine_pub=a.machine.public_hex, session=new_session_id())
        async with channel:
            store = b.scheduler()._store_for(b.scope)
            await channel.send_message(fss.encode_pull_request(
                "00" * 32, compat=store.compatibility_digest(), scope=scope, watermarks={}))
            try:
                return await asyncio.wait_for(channel.recv_message(), timeout=5.0)
            except Exception:
                return None

    async def run():
        serving = a.scheduler()
        await serving.start()
        try:
            for _round in range(3):
                for scope in ("personal", OTHER_ORG, "autonomy-network"):
                    assert await ask(serving.port, scope) is None, scope
            said = [r.getMessage() for r in caplog.records if "refused" in r.getMessage() and "said once" in r.getMessage()]
            assert len(said) == 3 and all(b.machine.public_hex[:12] in line for line in said), said
            assert await ask(serving.port, ORG), "the same peer, asking for the organization, is served"
            assert await ask(serving.port, "personal") is None
            assert len([r for r in caplog.records if "said once" in r.getMessage()]) == 4      # served since, so said again
        finally:
            await serving.stop()
    with caplog.at_level(logging.WARNING):
        asyncio.run(run())
