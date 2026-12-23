"""No new organizations, and nobody reached from outside: at once, without a
restart, for nobody who has a grant, and undone by switching on again."""

from __future__ import annotations

import asyncio
import json
import uuid
from types import SimpleNamespace

import pytest

from tools.network.idkit import KeyPair
from tools.network.registry import admin
from tools.network.registry.metrics import RegistryMetrics
from tools.network.registry.relay import CAP_TLS_STREAM
from tools.network.registry.store import RegistryStore
from tools.network.registry.switches import NO_NEW_ORGANIZATIONS, Switches, flip
from tools.network.registry.tests import test_host_leases as hosts
from tools.network.registry.tests.conftest import (
    NOW, ORG, mint_link, open_tunnel, register, signed,
)


def _flip(app, name, off=True):
    assert flip(app.state.store, name, off, by_whom="the operator", reason="away", now=NOW)
    app.state.switches._until = float("-inf")
    app.state.grants._loaded_at = None


def _register_new(client, clock):
    key = KeyPair.generate()
    return signed(client, "POST", "/v1/orgs", key, {
        "org_uuid": str(uuid.uuid4()), "root_pub": key.public_hex,
        "recovery_policy": "none"}, clock)


def test_no_new_organizations_and_everybody_else_goes_on(client, app, clock, root):
    register(client, clock, root)
    _flip(app, "new-organizations")
    refused = _register_new(client, clock)
    assert (refused.status_code, refused.json()["detail"]) == (503, NO_NEW_ORGANIZATIONS)
    assert register(client, clock, root).status_code == 201             # signing in again
    assert signed(client, "POST", f"/v1/orgs/{ORG}/renew", root, {}, clock).status_code == 200
    with open_tunnel(client, clock, root):
        pass
    assert client.get(f"/l/{mint_link(client, clock, root)['token']}").status_code == 200
    _flip(app, "new-organizations", off=False)
    assert _register_new(client, clock).status_code == 201


class _Visit:
    host = "page.example"

    def __init__(self):
        self.ended = None

    def signal_reset(self, code):
        self.ended = code


class _Pair(_Visit):
    host = None


def test_the_brake_closes_what_comes_from_outside_and_nothing_else(client, app, clock, root):
    register(client, clock, root)
    routes, page = app.state.host_routes, hosts._host("page", hosts.PERSONA_A)
    with hosts._tunnel(client, clock, root) as (ws, *_rest):
        advertise = {"reservation": hosts._reservation(hosts.PERSONA_A, "page"), "host": page}
        assert hosts._ctrl(ws, "host-register", advertise)["ok"] is True
        tunnel = routes.route(page)
        visit, pair = _Visit(), _Pair()
        tunnel.raw_streams.update({b"v" * 16: visit, b"p" * 16: pair})
        assert not routes.closed_to_outside(ORG)

        _flip(app, "reached-from-outside")
        assert routes.closed_to_outside(ORG)
        assert app.state.switches.close_open_visits(app.state.hub) == 1
        assert visit.ended is not None and pair.ended is None       # synchronizing goes on
        assert hosts._ctrl(ws, "host-register", advertise)["ok"] is True    # and keeps its name
        assert client.get(f"/l/{mint_link(client, clock, root)['token']}").status_code == 200

        app.state.store.set_relay_grant(ORG, window_bytes=1 << 20, window_slots=256,
                                        shaping_exempt=False, note="", now=NOW)
        app.state.grants._loaded_at = None
        assert not routes.closed_to_outside(ORG)
        app.state.store.remove_relay_grant(ORG)
        _flip(app, "reached-from-outside", off=False)
        assert not routes.closed_to_outside(ORG) and routes.route(page) is tunnel
        tunnel.raw_streams.clear()


@pytest.mark.asyncio
async def test_a_visitor_reaches_nobody_while_the_brake_is_pulled():
    from tools.network.registry import stream_ingress as si
    from tools.network.registry.tests import test_stream_hardening as h

    sent = []
    tunnel = SimpleNamespace(org=ORG, caps=(CAP_TLS_STREAM,), raw_streams={},
                             send_frame=lambda *a: sent.append(a))
    routes = SimpleNamespace(route=lambda _sni: tunnel, closed_to_outside=lambda org: org == ORG)
    reader, metrics = asyncio.StreamReader(), RegistryMetrics()
    reader.feed_data(h._client_hello("page.example"))
    closed = []
    writer = SimpleNamespace(get_extra_info=lambda _n: ("203.0.113.5", 1),
                             close=lambda: closed.append(1))
    await si.handle_stream_connection(reader, writer, host_routes=routes, metrics=metrics)
    assert closed and not sent and not tunnel.raw_streams
    assert 'relay_stream_refusals_total{reason="closed_to_outside"} 1' in metrics.render()


def test_it_is_read_once_in_a_while():
    asked, now = [], [0.0]
    store = SimpleNamespace(network_setting=lambda name: asked.append(name))
    switches = Switches(store, lambda org: False, clock=lambda: now[0])
    for _ in range(50):
        assert not switches.closed_to_outside("a") and not switches.new_organizations_off()
    assert len(asked) == 2
    now[0] = 5.0
    switches.closed_to_outside("a")
    assert len(asked) == 4


def test_the_command_records_who_and_why_and_refuses_in_a_session(tmp_path, monkeypatch, capsys):
    path = tmp_path / "registry.db"
    RegistryStore(str(path)).close()
    monkeypatch.setattr(admin.os, "geteuid", lambda: path.stat().st_uid)
    monkeypatch.delenv("AUTONOMY_SESSION", raising=False)
    run = lambda *args: admin.main(["--db", str(path), *args])
    who = ("--by", "the operator", "--why", "away for a week")
    assert run("switch", "reached-from-outside", "off", *who) == 0
    assert json.loads(capsys.readouterr().out) == {"new-organizations": "on", "reached-from-outside": "off"}
    assert run("switch", "reached-from-outside", "off", *who) == 2                     # already so
    assert run("switch", "reached-from-outside", "on", "--by", "x", "--why", " ") == 2
    monkeypatch.setenv("AUTONOMY_SESSION", "auto-1")
    assert run("switch", "reached-from-outside", "on", *who) == 2
    assert "operator's own act" in capsys.readouterr().err
    assert run("switch", "show") == 0 and run("block", "log") == 0
    assert '"action": "reached-from-outside off"' in capsys.readouterr().out
