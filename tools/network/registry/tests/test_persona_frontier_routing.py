"""auto-xs9hz: route links by advertised per-persona frontiers.

A link carries R, the author personas of its rows with timestamps. Each
serving member advertises one frontier per member persona (ctrl op
sync-frontier). The relay dials only members whose frontiers cover every
entry of R, orders the publisher first inside the fresh-link pin window,
and least-loaded after it; the pin orders, it never refuses
(graph://d9153c5a-76e O-C, graph://6ad52a52-f75 principle 2).
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from tools.network.registry import relay as relay_mod
from tools.network.registry.relay import (
    CLOSE_NO_COVERING_MEMBER, FRESH_LINK_PIN_S, PERSONA_MAP_MAX, Tunnel, TunnelHub,
    viewer_endpoint,
)
from tools.network.relaykit.close_codes import MEANINGS

from .conftest import ORG, TARGET, register
from .test_machine_pinned_routing import _TunnelSocket, _ViewerSocket, _ctrl, _opened, _tunnel

P1, P2 = "11" * 32, "22" * 32
MACHINE_A, MACHINE_B = "aa" * 32, "bb" * 32


def _link(requires):
    class _Link:
        org_uuid = ORG
        target_type = "note"
        serving_machine = None
    _Link.requires = requires
    return _Link()


def _pool():
    hub = TunnelHub()
    a_sock, b_sock = _TunnelSocket(), _TunnelSocket()
    a = Tunnel(a_sock, ORG, persona_pub=P1, machine=MACHINE_A)
    b = Tunnel(b_sock, ORG, persona_pub=P2, machine=MACHINE_B)
    hub.register(a); hub.register(b)
    return hub, (a, a_sock), (b, b_sock)


def _dial(hub, token, now=1_010.0):
    ws = _ViewerSocket()
    asyncio.run(viewer_endpoint(ws, token, hub, None, lambda: now))
    return ws


# ── selection ────────────────────────────────────────────────────────

def test_a_covering_member_is_preferred_over_a_less_loaded_one_that_is_behind(monkeypatch):
    hub, (a, a_sock), (b, b_sock) = _pool()
    a.frontiers = {P1: 100}                    # covers the link
    b.frontiers = {P1: 50}                     # behind on P1
    a.channels[b"x" * 16] = object()           # least-loaded would pick b
    monkeypatch.setattr(relay_mod, "_resolve_live_link", lambda s, t, n: _link({P1: 80}))
    _dial(hub, "a" * 32)
    assert _opened(a_sock) and not _opened(b_sock)


def test_a_member_behind_on_one_listed_persona_is_never_dialed(monkeypatch):
    hub, (a, a_sock), (b, b_sock) = _pool()
    a.frontiers = {P1: 100, P2: 10}            # current on P1, behind on P2
    b.frontiers = {P1: 100, P2: 100}
    monkeypatch.setattr(relay_mod, "_resolve_live_link", lambda s, t, n: _link({P1: 80, P2: 50}))
    _dial(hub, "b" * 32)
    assert _opened(b_sock) and not _opened(a_sock)


def test_no_covering_member_and_no_publisher_closes_4431_with_a_meaning(monkeypatch):
    hub, (a, a_sock), (b, b_sock) = _pool()
    a.frontiers = {P1: 10}
    b.frontiers = {}
    monkeypatch.setattr(relay_mod, "_resolve_live_link", lambda s, t, n: _link({P1: 80}))
    ws = _dial(hub, "c" * 32)
    assert ws.close_codes == [CLOSE_NO_COVERING_MEMBER]
    assert not _opened(a_sock) and not _opened(b_sock)
    assert CLOSE_NO_COVERING_MEMBER in MEANINGS


def test_the_publisher_is_dialed_first_inside_the_pin_window_even_before_its_cut_covers(monkeypatch):
    hub, (a, a_sock), (b, b_sock) = _pool()
    a.frontiers = {P1: 50}                     # the publisher; its persona cut lags its write
    b.frontiers = {P1: 100}                    # a covering member
    monkeypatch.setattr(relay_mod, "_resolve_live_link", lambda s, t, n: _link({P1: 80}))
    token = "d" * 32
    hub.pin_fresh_link(token, MACHINE_A, now=1_000.0)
    _dial(hub, token, now=1_010.0)
    assert _opened(a_sock) and not _opened(b_sock)
    # After the window only covering members are candidates.
    hub2, (a2, a2_sock), (b2, b2_sock) = _pool()
    a2.frontiers = {P1: 50}; b2.frontiers = {P1: 100}
    hub2.pin_fresh_link(token, MACHINE_A, now=1_000.0)
    _dial(hub2, token, now=1_000.0 + FRESH_LINK_PIN_S + 1)
    assert _opened(b2_sock) and not _opened(a2_sock)


def test_a_link_without_requirements_routes_as_before(monkeypatch):
    hub, (a, a_sock), (b, b_sock) = _pool()
    a.channels[b"x" * 16] = object()
    monkeypatch.setattr(relay_mod, "_resolve_live_link", lambda s, t, n: _link(None))
    _dial(hub, "e" * 32)
    assert _opened(b_sock) and not _opened(a_sock)   # least-loaded


# ── the advert and the link row, over the real tunnel ─────────────────

def test_sync_frontier_sets_the_tunnels_map_and_refuses_bad_shapes(app, client, clock, root):
    register(client, clock, root, org_uuid=ORG)
    with _tunnel(client, clock, root, caps=()) as (ws, machine):
        reply = _ctrl(ws, "sync-frontier", {"org_uuid": ORG, "frontiers": {P1: 5, P2: 7}})
        assert reply["ok"] is True and reply["personas"] == 2
        tunnel = next(t for t in app.state.hub.tunnels_for(ORG) if t.machine == machine)
        assert tunnel.frontiers == {P1: 5, P2: 7}
        assert _ctrl(ws, "sync-frontier", {"org_uuid": "other", "frontiers": {}})["ok"] is False
        assert _ctrl(ws, "sync-frontier", {"org_uuid": ORG, "frontiers": {"nope": 1}})["ok"] is False
        assert _ctrl(ws, "sync-frontier", {"org_uuid": ORG, "frontiers": {P1: -1}})["ok"] is False
        assert _ctrl(ws, "sync-frontier", {"org_uuid": ORG})["ok"] is False
        assert tunnel.frontiers == {P1: 5, P2: 7}, "a refused advert leaves the map alone"


def test_an_oversized_advert_closes_the_tunnel_4406(app, client, clock, root):
    from tools.network.relaykit.frames import CTRL_CHANNEL_ID, FRAME_CTRL, encode_frame
    register(client, clock, root, org_uuid=ORG)
    with _tunnel(client, clock, root, caps=()) as (ws, machine):
        too_many = {format(i, "064x"): 1 for i in range(PERSONA_MAP_MAX + 1)}
        ws.send_bytes(encode_frame(
            FRAME_CTRL, CTRL_CHANNEL_ID,
            json.dumps({"id": "0" * 32, "op": "sync-frontier",
                        "args": {"org_uuid": ORG, "frontiers": too_many}}).encode(),
        ))
        with pytest.raises(Exception):
            ws.receive_bytes()
        deadline = time.time() + 2
        while time.time() < deadline and app.state.hub.tunnels_for(ORG):
            time.sleep(0.02)
        assert app.state.hub.tunnels_for(ORG) == []


def test_create_link_stores_requires_as_persona_keys_and_integers_only(app, client, clock, root):
    register(client, clock, root, org_uuid=ORG)
    with _tunnel(client, clock, root, caps=()) as (ws, machine):
        ok = _ctrl(ws, "create-link", {
            "target_uuid": TARGET, "target_type": "note", "requires": {P2: 40, P1: 30},
        })
        assert ok["ok"] is True, ok
        grant = app.state.store.get_link(ok["token"])
        assert grant.requires == {P1: 30, P2: 40}
        raw = app.state.store._conn.execute(
            "SELECT requires FROM links WHERE token=?", (ok["token"],)
        ).fetchone()[0]
        assert json.loads(raw) == {P1: 30, P2: 40}
        for bad in ({"x": 1}, {P1: "1"}, {P1: -5}, [P1]):
            refused = _ctrl(ws, "create-link", {
                "target_uuid": TARGET, "target_type": "note", "requires": bad,
            })
            assert refused["ok"] is False, bad
        plain = _ctrl(ws, "create-link", {"target_uuid": TARGET, "target_type": "note"})
        assert plain["ok"] is True and app.state.store.get_link(plain["token"]).requires is None


def test_create_link_carries_the_grant_id_and_hands_it_to_the_member(app, client, clock, root):
    """O-C (2026-09-20): R and the publisher-minted grant id ride in the one
    create-link; the registry stores the id on the link. A link without one
    is resolved by its token."""
    register(client, clock, root, org_uuid=ORG)
    with _tunnel(client, clock, root, caps=()) as (ws, machine):
        made = _ctrl(ws, "create-link", {
            "target_uuid": TARGET, "target_type": "note",
            "requires": {P1: 12}, "grant_id": "ab" * 16,
        })
        assert made["ok"] is True
        link = app.state.store.get_link(made["token"])
        assert link.requires == {P1: 12} and link.grant_id == "ab" * 16
        for bad in ("short", "AB" * 16, 7):
            refused = _ctrl(ws, "create-link", {
                "target_uuid": TARGET, "target_type": "note", "grant_id": bad,
            })
            assert refused["ok"] is False, bad
        plain = _ctrl(ws, "create-link", {"target_uuid": TARGET, "target_type": "note"})
        assert app.state.store.get_link(plain["token"]).grant_id is None
        assert _ctrl(ws, "set-link-requires", {"token": made["token"], "requires": {P1: 1}})["ok"] is False


def test_a_plain_create_link_pins_its_publisher_so_a_fresh_link_routes(app, client, clock, root):
    """The dashboard publishes through the PLAIN create-link branch (no Central
    receipt). That branch never recorded the fresh-link pin (2026-09-15 to
    2026-09-23), so a just-published note whose requirement no advertised
    frontier covers yet had no candidate and was refused 4431 at the
    publisher's own probe. Drive the production entry point, not the pin."""
    register(client, clock, root, org_uuid=ORG)
    with _tunnel(client, clock, root, caps=()) as (ws, machine):
        made = _ctrl(ws, "create-link", {
            "target_uuid": TARGET, "target_type": "note", "requires": {P1: 10**18},
        })
        assert made["ok"] is True, made
        hub, now = app.state.hub, float(app.state.now_fn())
        assert hub.fresh_link_machine(made["token"], now) == machine
        link = app.state.store.get_link(made["token"])
        candidates = relay_mod._route_candidates(link, hub, made["token"], now)
        assert [t.machine for t in candidates] == [machine]


def _host_marked(tunnel):
    from tools.network.relaykit.fleet_stream_wire import CAP_MEMBER_MESSAGE, CAP_SERVES_NO_LINKS

    tunnel.caps = (CAP_MEMBER_MESSAGE, CAP_SERVES_NO_LINKS)
    return tunnel


def test_a_tunnel_that_serves_no_links_is_never_a_viewer_candidate(monkeypatch):
    """auto-nskts (SJC-3, 2026-11-20 17:53:57Z, close 4503 twice): the relay
    offered an organization's link viewers to a host's tunnel, which serves
    no links. A tunnel marked serves-no-links/1 is never a candidate, even
    as the least-loaded; with only such tunnels live the org has no tunnel
    for the link (CLOSE_NO_TUNNEL), never a host refusal."""
    from tools.network.relaykit.close_codes import CLOSE_NO_TUNNEL

    hub, (a, a_sock), (b, b_sock) = _pool()
    _host_marked(a)                            # least-loaded, and a host
    b.channels[b"x" * 16] = object()
    monkeypatch.setattr(relay_mod, "_resolve_live_link", lambda s, t, n: _link({}))
    _dial(hub, "e" * 32)
    assert _opened(b_sock) and not _opened(a_sock)

    only_hosts = TunnelHub()
    host_sock = _TunnelSocket()
    only_hosts.register(_host_marked(Tunnel(host_sock, ORG, persona_pub=P1, machine=MACHINE_A)))
    ws = _dial(only_hosts, "f" * 32)
    assert ws.close_codes == [CLOSE_NO_TUNNEL] and not _opened(host_sock)


# ── an invitation goes to whoever invited ─────────────────────────────

def _crowd(hub, count=8):
    for i in range(count):
        hub.register(Tunnel(_TunnelSocket(), ORG, persona_pub=f"{i + 1:064x}", machine=f"{i + 100:064x}"))


def _invited(app, client, clock, root, target_type="org:join"):
    """(token, the inviter's machine) of a link published over a real tunnel,
    in an organization with eight others and the inviter's second computer."""
    register(client, clock, root, org_uuid=ORG)
    hub, now = app.state.hub, app.state.now_fn()
    join = target_type == "org:join"
    with _tunnel(client, clock, root, caps=()) as (ws, machine):
        made = _ctrl(ws, "create-link", {
            "target_uuid": ORG if join else TARGET, "target_type": target_type,
            **({"invite_ref": "ab" * 32, "expires_at": (now + 7 * 86400) * 1000} if join else {})})
        assert made["ok"] is True, made
        (mine,) = hub.tunnels_for(ORG)
        mine.channels.update({bytes([n]) * 16: object() for n in range(3)})     # the busiest
        _crowd(hub)
        second = Tunnel(_TunnelSocket(), ORG, persona_pub=mine.persona_pub, machine=MACHINE_B)
        second.channels[b"y" * 16] = object()
        hub.register(second)
        link = app.state.store.get_link(made["token"])

        def order(later):
            return [t.machine for t in relay_mod._route_candidates(
                link, hub, made["token"], float(now + later))]
        yield order, machine, lambda: hub.unregister(mine)
        mine.channels.clear()


def test_an_invitation_reaches_the_inviter_first_until_it_ends(app, client, clock, root):
    for order, machine, leave in _invited(app, client, clock, root):
        for later in (10, 3600, 7 * 86400 - 1):
            assert order(later)[:2] == [machine, MACHINE_B]
            assert len(order(later)) == 10              # it orders, nobody is refused
        leave()                                         # that computer goes off
        assert order(3600)[0] == MACHINE_B
        assert MACHINE_B not in order(7 * 86400 + 1)[:3]


def test_any_other_link_keeps_its_five_minutes_and_no_persona(app, client, clock, root):
    for order, machine, _leave in _invited(app, client, clock, root, "note"):
        assert order(10)[0] == machine and MACHINE_B not in order(10)[:3]
        assert machine not in order(FRESH_LINK_PIN_S + 1)[:3]


def test_an_invitation_without_end_is_forgotten_after_the_longest_time():
    hub, token = TunnelHub(), "f" * 32
    hub.pin_fresh_link(token, MACHINE_A, 1_000.0, invitation=(P1, 1e15))
    ends = 1_000.0 + relay_mod.INVITATION_PIN_MAX_S
    assert hub.inviter(token, ends - 1) == P1
    assert hub.sweep_fresh_links(ends) == 1 and hub.inviter(token, ends) is None
