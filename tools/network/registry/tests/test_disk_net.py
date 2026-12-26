"""With the disk nearly full nothing new is accepted without a grant, and
everything a known organization needs goes on."""

from __future__ import annotations

import base64
import uuid
from types import SimpleNamespace

import pytest

from tools.network.idkit import KeyPair
from tools.network.registry import disk
from tools.network.registry.disk import NO_ROOM, DiskNet
from tools.network.registry.relay import _adds_a_row
from tools.network.registry.tests import test_host_leases as hosts
from tools.network.registry.tests.conftest import (
    NOW, ORG, ctrl, mint_link, open_tunnel, register, revoke_link, signed,
)

TOPIC = "0" * 64
HEAD = "a" * 64


@pytest.fixture
def full(app, monkeypatch):
    """The disk says 90 percent from the moment this is called."""
    def fill(percent=disk.FULL_PCT):
        monkeypatch.setattr(disk, "used_pct", lambda _path: percent)
        app.state.store.disk_net._until = float("-inf")
        app.state.grants._loaded_at = None
    return fill


def _adds(client, clock, root):
    """Every signed request of an organization that adds a row."""
    bundle = {"v": 1, "hashes": [HEAD], "ciphertext": base64.b64encode(b"x" * 200).decode()}
    for path, payload in (("heads", {"heads": [HEAD]}), ("bundles", bundle),
                          ("witness", {"heads": [HEAD]})):
        yield signed(client, "POST", f"/v1/orgs/{ORG}/topics/{TOPIC}/{path}", root, payload, clock)


def test_a_known_organization_goes_on_and_nothing_new_is_added(client, app, clock, root, full):
    register(client, clock, root)
    token = mint_link(client, clock, root)["token"]
    full()
    stranger = KeyPair.generate()
    refused = signed(client, "POST", "/v1/orgs", stranger, {
        "org_uuid": str(uuid.uuid4()), "root_pub": stranger.public_hex,
        "recovery_policy": "none"}, clock)
    assert refused.status_code == 507 and refused.json()["detail"] == NO_ROOM
    for reply in _adds(client, clock, root):
        assert (reply.status_code, reply.json()["detail"]) == (507, NO_ROOM)
    with open_tunnel(client, clock, root) as tunnel:            # connecting goes on
        said = ctrl(tunnel, "0" * 32, "create-link", {"target_uuid": ORG, "target_type": "note"})
        assert said["ok"] is False and NO_ROOM in str(said["error"])

    assert client.get(f"/v1/links/{token}/envelope").status_code == 200
    assert signed(client, "POST", f"/v1/orgs/{ORG}/renew", root, {}, clock).status_code == 200
    assert register(client, clock, root).status_code == 201     # signing in again
    assert signed(client, "POST", f"/v1/orgs/{ORG}/topics/{TOPIC}/bundles/fetch",
                  root, {}, clock).status_code == 200
    assert signed(client, "POST", f"/v1/orgs/{ORG}/reachability", root,
                  {"addrs": []}, clock).status_code == 201
    revoke_link(client, clock, root, token)
    assert client.get(f"/v1/links/{token}/envelope").status_code == 404
    assert app.state.store.set_org_block(ORG, True, by_whom="a", reason="b", now=NOW)


def test_a_grant_is_not_touched_and_room_opens_it_again(client, app, clock, root, full):
    register(client, clock, root)
    full()
    assert {r.status_code for r in _adds(client, clock, root)} == {507}
    app.state.store.set_relay_grant(ORG, window_bytes=1 << 20, window_slots=256,
                                    shaping_exempt=False, note="", now=NOW)
    full()
    assert {r.status_code for r in _adds(client, clock, root)} == {201}
    app.state.store.remove_relay_grant(ORG)
    full(disk.FULL_PCT - 1)
    assert {r.status_code for r in _adds(client, clock, root)} == {201}


def test_the_disk_is_read_once_in_a_while(monkeypatch):
    reads, now = [], [0.0]
    monkeypatch.setattr(disk, "used_pct", lambda _path: reads.append(1) or 95)
    net = DiskNet("x", lambda org: org == "paid", clock=lambda: now[0])
    assert all(net.refuses(org) for org in ("a", "b", None)) and not net.refuses("paid")
    assert len(reads) == 1
    now[0] = disk.CHECK_EVERY_S
    net.refuses("a")
    assert len(reads) == 2


def test_the_reading_is_the_disks_own(tmp_path, monkeypatch):
    monkeypatch.setattr(disk.shutil, "disk_usage",
                        lambda path: SimpleNamespace(total=1000, used=0, free=100))
    assert disk.used_pct(str(tmp_path / "r.db")) == 90
    assert disk.used_pct(":memory:") == 0


def test_known_public_names_come_back_on_a_new_connection(client, app, clock, root, full):
    """The connector registers all of its names again whenever it connects."""
    register(client, clock, root)

    def advertise(ws, app_label):
        return hosts._ctrl(ws, "host-register", {
            "reservation": hosts._reservation(hosts.PERSONA_A, app_label),
            "host": hosts._host(app_label, hosts.PERSONA_A)})

    with hosts._tunnel(client, clock, root) as (ws, *_rest):
        assert advertise(ws, "known")["ok"] is True
    known = hosts._host("known", hosts.PERSONA_A)
    assert app.state.host_routes.route(known) is None           # the tunnel is gone
    full()
    with hosts._tunnel(client, clock, root) as (ws, *_rest):
        assert advertise(ws, "known")["ok"] is True
        assert app.state.host_routes.route(known) is not None   # and answers again
        refused = advertise(ws, "another")
        assert refused["ok"] is False and NO_ROOM in str(refused["error"])


def test_a_known_zone_is_claimed_again_and_a_new_one_is_not(app):
    store, tunnel = app.state.store, SimpleNamespace(org=ORG)
    store.upsert_serve_zone("pages.example.com", org=ORG, binding_kind="txt", binding_value="v",
                            state="active", now=NOW)
    claim = lambda zone, org=ORG: _adds_a_row(
        SimpleNamespace(org=org), "serve.zone.claim", {"zone": zone}, store)
    assert not claim("pages.example.com")
    assert claim("new.example.com") and claim("pages.example.com", org="another")
    store.create_org(ORG, "ab" * 32, "none", None, now=NOW, expires_at=NOW * 2)
    for zone in ("maya12.serve.auto.network", "maya12.home.uni.lat"):
        store.reserve_managed_zone(zone, org=ORG, now=NOW)
    name = lambda org=ORG, **args: _adds_a_row(SimpleNamespace(org=org), "serve.name.claim", args, store)
    assert not name(name="maya12") and not name(name="maya12", under="home.uni.lat")
    assert name(name="maya12", under="host.uni.lat") and name(name="robin12") and name(org="another", name="maya12")
    assert name(name=7, under=[])                                    # refused as malformed further down
    assert _adds_a_row(tunnel, "create-link", {}, store)
    for op in ("revoke-link", "host-renew", "host-renew-all", "host-release",
               "re-prove-membership", "serve.zone.release", "sync-frontier", "fleet-open"):
        assert not _adds_a_row(tunnel, op, {}, store)
