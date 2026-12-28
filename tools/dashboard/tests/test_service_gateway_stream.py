"""Red-first contract for RelayKit TLS streams entering local Caddy."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from tools.dashboard import link_serving, service_gateway_stream
from tools.dashboard.service_publication import ServicePublicationError


RESERVATION = "91674161-2d14-55a0-be9d-21237d02c2dc"
HOST = "port-8000.persona-66687aadf862bd776c8f.serve.auto.network"


def _reservation(state="active"):
    return SimpleNamespace(
        payload={
            "app_label": "port-8000",
            "persona_label": "persona-66687aadf862bd776c8f",
            "state": state,
        }
    )


def test_active_reservation_dials_only_the_fixed_local_caddy(monkeypatch):
    seen = {}

    def reservation_for_target(org, key, *, serving=False):
        seen["reservation"] = (org, key, serving)
        return _reservation()

    async def open_connection(host, port):
        seen["dial"] = (host, port)
        return "reader", "writer"

    monkeypatch.setattr(
        service_gateway_stream.service_publication,
        "_reservation_for_target",
        reservation_for_target,
    )
    monkeypatch.setattr(asyncio, "open_connection", open_connection)

    handler = service_gateway_stream.LocalCaddyStreamHandler("autonomy")
    result = asyncio.run(handler(HOST, RESERVATION))

    assert result == ("reader", "writer")
    assert seen == {
        "reservation": ("autonomy", RESERVATION, False),
        "dial": ("service-gateway", 9443),
    }


def test_paused_reservation_still_dials_caddy_for_its_paused_response(monkeypatch):
    monkeypatch.setattr(
        service_gateway_stream.service_publication,
        "_reservation_for_target",
        lambda *_args, **_kwargs: _reservation("paused"),
    )

    async def open_connection(_host, _port):
        return "reader", "writer"

    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    handler = service_gateway_stream.LocalCaddyStreamHandler("autonomy")

    assert asyncio.run(handler(HOST, RESERVATION)) == ("reader", "writer")


def test_unknown_released_or_wrong_host_refuses_without_dial(monkeypatch):
    dialed = False

    async def open_connection(_host, _port):
        nonlocal dialed
        dialed = True

    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    handler = service_gateway_stream.LocalCaddyStreamHandler("autonomy")

    monkeypatch.setattr(
        service_gateway_stream.service_publication,
        "_reservation_for_target",
        lambda *_args, **_kwargs: _reservation(),
    )
    assert asyncio.run(handler("other." + HOST, RESERVATION)) is None

    def refused(*_args, **_kwargs):
        raise ServicePublicationError("reservation_released", 409)

    monkeypatch.setattr(
        service_gateway_stream.service_publication, "_reservation_for_target", refused
    )
    assert asyncio.run(handler(HOST, RESERVATION)) is None
    assert dialed is False


def test_caddy_dial_failure_refuses_stream(monkeypatch):
    monkeypatch.setattr(
        service_gateway_stream.service_publication,
        "_reservation_for_target",
        lambda *_args, **_kwargs: _reservation(),
    )

    async def open_connection(_host, _port):
        raise ConnectionRefusedError

    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    handler = service_gateway_stream.LocalCaddyStreamHandler("autonomy")

    assert asyncio.run(handler(HOST, RESERVATION)) is None


def test_production_connector_negotiates_stream_cap_and_installs_handler():
    captured = {}

    def factory(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return object()

    link_serving._make_ice_serving_connector(
        "wss://relay.auto.network",
        "org-id",
        key=object(),
        cert=object(),
        channel_cert=object(),
        graph_org="autonomy",
        publisher=object(),
        min_backoff=0.2,
        max_backoff=5.0,
        machine_key=object(),
        connector_factory=factory,
    )

    assert "tls-stream/1" in captured["kwargs"]["caps"]
    assert "host-lease/1" in captured["kwargs"]["caps"]
    assert "dns-01/1" in captured["kwargs"]["caps"]
    assert isinstance(
        captured["kwargs"]["stream_handler"],
        service_gateway_stream.LocalCaddyStreamHandler,
    )


def test_production_connector_without_warm_machine_key_stays_legacy():
    captured = {}

    def factory(*args, **kwargs):
        captured.update(kwargs)
        return object()

    link_serving._make_ice_serving_connector(
        "wss://relay.auto.network",
        "org-id",
        key=object(),
        cert=object(),
        channel_cert=object(),
        graph_org="autonomy",
        publisher=object(),
        min_backoff=0.2,
        max_backoff=5.0,
        machine_key=None,
        connector_factory=factory,
    )

    assert "caps" not in captured
    assert "stream_handler" not in captured


def test_the_visitor_is_named_once_the_gateway_reads_it(monkeypatch):
    reads, written = False, []
    monkeypatch.setattr(service_gateway_stream.service_publication, "_reservation_for_target",
                        lambda *_a, **_k: _reservation())
    monkeypatch.setattr(service_gateway_stream.service_gateway, "takes_proxy_line",
                        lambda: reads)
    monkeypatch.setattr(service_gateway_stream, "ASK_AGAIN_SECONDS", 0.0)

    async def open_connection(_host, _port):
        return "reader", SimpleNamespace(write=written.append)
    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    handler = service_gateway_stream.LocalCaddyStreamHandler("autonomy")
    maya = ("203.0.113.7", 51000)

    asyncio.run(handler(HOST, RESERVATION, maya))      # an older config: left out
    assert written == []
    reads = True
    asyncio.run(handler(HOST, RESERVATION, maya))
    asyncio.run(handler(HOST, RESERVATION))            # an older relay names nobody
    for inside in ("127.0.0.1", "::1", "0.0.0.0", "::", "224.0.0.1"):
        assert asyncio.run(handler(HOST, RESERVATION, (inside, 5)))[0] == "reader"
    assert written == [b"PROXY TCP4 203.0.113.7 0.0.0.0 51000 443\r\n"]
    reads = False                                      # another config was loaded
    assert asyncio.run(handler(HOST, RESERVATION, maya))[0] == "reader"
    assert len(written) == 1
