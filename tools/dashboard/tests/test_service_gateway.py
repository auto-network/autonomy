"""Red-first contract for the local Caddy Service gateway (auto-dbex5)."""

from __future__ import annotations

import asyncio
import io
import json
from types import SimpleNamespace

import pytest

from tools.dashboard import service_gateway
from tools.dashboard.service_publication import ServiceTargetDescriptor


HOSTNAME = "port-8000.persona-66687aadf862bd776c8f.serve.auto.network"
CONTAINER_ID = "ab" * 32


def _route(**changes):
    values = {
        "reservation_id": "91674161-2d14-55a0-be9d-21237d02c2dc",
        "hostname": HOSTNAME,
        "session_id": "auto-0831-011653",
        "container_id": CONTAINER_ID,
        "network": "autonomy_default",
        "upstream_ip": "172.16.0.42",
        "port": 8000,
        "expires_at": "2026-08-31T05:20:43.000Z",
    }
    values.update(changes)
    return service_gateway.ServiceGatewayRoute(**values)


def test_rendered_caddyfile_has_one_exact_route_and_no_http3_or_tcp_admin():
    rendered = service_gateway.render_caddyfile([_route()])

    assert "admin unix//run/autonomy-service-gateway/admin.sock|0660" in rendered
    assert "persist_config off" in rendered
    assert "servers :9443" in rendered
    assert "protocols h1 h2" in rendered
    assert "strict_sni_host on" in rendered
    assert f"https://{HOSTNAME}:9443" in rendered
    assert "reverse_proxy 172.16.0.42:8000" in rendered
    assert "tls /run/autonomy-service-gateway-certs/tls.crt /run/autonomy-service-gateway-certs/tls.key" in rendered
    assert "*.serve.auto.network" not in rendered
    assert "h3" not in rendered
    assert ":2019" not in rendered
    assert "docker.sock" not in rendered


def test_unavailable_host_is_exact_and_never_falls_through_to_an_upstream():
    rendered = service_gateway.render_caddyfile([], unavailable_hosts=[HOSTNAME])

    assert f"https://{HOSTNAME}:9443" in rendered
    assert "This service is not running" in rendered
    assert "publication still exists" in rendered
    assert 'header Content-Type "text/html; charset=utf-8"' in rendered
    assert " 503" in rendered
    assert "reverse_proxy" not in rendered
    assert "*.serve.auto.network" not in rendered


def test_paused_host_explains_operator_pause_without_an_upstream():
    rendered = service_gateway.render_caddyfile([], paused_hosts=[HOSTNAME])

    assert f"https://{HOSTNAME}:9443" in rendered
    assert "This service is paused" in rendered
    assert "owner has paused this publication" in rendered
    assert "Autonomy Service" in rendered
    assert "reverse_proxy" not in rendered
    assert "This service is not running" not in rendered


def test_active_route_brands_transport_failure_without_changing_upstream():
    rendered = service_gateway.render_caddyfile([_route()])

    assert "reverse_proxy 172.16.0.42:8000" in rendered
    assert "handle_errors" in rendered
    assert "This service is temporarily unavailable" in rendered
    assert "application is not responding" in rendered
    assert 'header Cache-Control "no-store"' in rendered
    assert " 502" in rendered


def test_transport_failure_page_leaves_misdirected_requests_unbranded():
    """A browser reusing one HTTP/2 connection for two Services under the
    same wildcard certificate gets Caddy's 421 from ``strict_sni_host``; it
    retries on a fresh connection only if the 421 reaches it unchanged. The
    branded 502 page must therefore cover upstream failures alone."""
    rendered = service_gateway.render_caddyfile([_route()])

    assert "handle_errors 5xx {" in rendered
    assert "\thandle_errors {" not in rendered
    assert "strict_sni_host on" in rendered


def test_each_persona_hostname_uses_its_own_certificate_pair():
    other = "app.persona-other.serve.auto.network"
    rendered = service_gateway.render_caddyfile(
        [_route(), _route(
            reservation_id="d1fbc17d-527d-5c3c-b276-37e62963a693",
            hostname=other,
            session_id="auto-other",
        )],
        certificates={
            HOSTNAME: ("/certs/persona-a.crt", "/certs/persona-a.key"),
            other: ("/certs/persona-b.crt", "/certs/persona-b.key"),
        },
    )

    assert f"https://{HOSTNAME}:9443" in rendered
    assert "tls /certs/persona-a.crt /certs/persona-a.key" in rendered
    assert f"https://{other}:9443" in rendered
    assert "tls /certs/persona-b.crt /certs/persona-b.key" in rendered


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("hostname", "*.serve.auto.network"),
        ("hostname", "app.example.com"),
        ("hostname", "app.persona.serve.auto.network\nreverse_proxy attacker:80"),
        ("session_id", "session:80"),
        ("session_id", "session name"),
        ("container_id", "not-hex"),
        ("network", "bridge"),
        ("upstream_ip", "session-name"),
        ("upstream_ip", "127.0.0.1"),
        ("port", 0),
        ("port", True),
    ],
)
def test_route_refuses_non_descriptor_values(field, value):
    with pytest.raises(ValueError):
        _route(**{field: value})


def test_route_is_derived_from_the_existing_live_target_descriptor(monkeypatch):
    reservation = SimpleNamespace(
        payload={
            "app_label": "port-8000",
            "persona_label": "persona-66687aadf862bd776c8f",
        }
    )
    descriptor = ServiceTargetDescriptor(
        session_id="auto-0831-011653",
        container_id=CONTAINER_ID,
        network="autonomy_default",
        network_ip="172.16.0.42",
        port=8000,
        checked_at="2026-08-31T05:20:38.000Z",
        expires_at="2026-08-31T05:20:43.000Z",
    )
    monkeypatch.setattr(
        service_gateway.service_publication,
        "_reservation_for_target",
        lambda org, key, serving=False: reservation,
    )

    async def resolve(org, key):
        assert (org, key) == ("autonomy", "91674161-2d14-55a0-be9d-21237d02c2dc")
        return descriptor

    monkeypatch.setattr(
        service_gateway.service_publication, "resolve_service_target", resolve
    )

    route = asyncio.run(
        service_gateway.resolve_gateway_route(
            "autonomy", "91674161-2d14-55a0-be9d-21237d02c2dc"
        )
    )
    assert route == _route()


def test_admin_load_uses_only_the_unix_socket_and_posts_the_complete_config(monkeypatch):
    seen = {}

    class FakeResponse:
        status = 200
        reason = "OK"

        def read(self):
            return b""

    class FakeConnection:
        def __init__(self, socket_path, timeout):
            seen["init"] = (socket_path, timeout)

        def request(self, method, path, *, body, headers):
            seen["request"] = (method, path, body, headers)

        def getresponse(self):
            return FakeResponse()

        def close(self):
            seen["closed"] = True

    monkeypatch.setattr(service_gateway, "UnixHTTPConnection", FakeConnection)
    rendered = service_gateway.render_caddyfile([_route()])
    service_gateway.load_caddyfile(rendered, timeout=3.0)

    assert seen["init"] == (service_gateway.ADMIN_SOCKET, 3.0)
    assert seen["request"] == (
        "POST",
        "/load",
        rendered.encode(),
        {"Content-Type": "text/caddyfile", "Content-Length": str(len(rendered.encode()))},
    )
    assert seen["closed"] is True


def test_admin_load_surfaces_failed_config_without_retrying(monkeypatch):
    class FakeResponse:
        status = 400
        reason = "Bad Request"

        def read(self):
            return b"adapt failed"

    class FakeConnection:
        def __init__(self, socket_path, timeout):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(service_gateway, "UnixHTTPConnection", FakeConnection)
    with pytest.raises(service_gateway.ServiceGatewayControlError, match="adapt failed"):
        service_gateway.load_caddyfile("bad config")


def test_the_visitor_is_believed_from_the_dashboard_only_and_kept_out_of_the_log(monkeypatch):
    assert "proxy_protocol" not in service_gateway.render_caddyfile([_route()])
    rendered = service_gateway.render_caddyfile([_route()], visitors_from=("172.18.0.5", "fd00::5"))
    assert "allow 172.18.0.5/32 fd00::5/128\n" in rendered and "fallback_policy ignore" in rendered
    assert "request>remote_ip delete" in rendered and "request>client_ip delete" in rendered
    with pytest.raises(ValueError):
        service_gateway.render_caddyfile([_route()], visitors_from=("0.0.0.0/0",))


@pytest.mark.parametrize("servers, reads", [
    ({"srv0": {"listener_wrappers": [{"wrapper": "proxy_protocol"}, {"wrapper": "tls"}]}}, True),
    ({"srv0": {}}, False), (None, False), ({}, False)])
def test_whether_the_running_gateway_reads_the_visitor(monkeypatch, servers, reads):
    class Answer:
        status = 200

        def __init__(self, *_a):
            pass
        request = close = lambda self, *_a, **_k: None

        def getresponse(self):
            return self

        def read(self):
            return json.dumps(servers).encode()
    monkeypatch.setattr(service_gateway, "UnixHTTPConnection", Answer)
    assert service_gateway.takes_proxy_line() is reads


def test_addresses_that_cannot_be_read_just_now_stay_the_last_known_ones(monkeypatch):
    found = [(2, 1, 6, "", ("172.18.0.5", 0))]
    monkeypatch.setattr(service_gateway.socket, "getaddrinfo", lambda *_a, **_k: found)
    assert service_gateway.own_addresses() == ("172.18.0.5",)

    def fails(*_a, **_k):
        raise OSError("not now")
    monkeypatch.setattr(service_gateway.socket, "getaddrinfo", fails)
    assert service_gateway.own_addresses() == ("172.18.0.5",)


@pytest.mark.parametrize("header", service_gateway.VISITOR_CLAIMS)
def test_what_visitors_write_about_themselves_is_not_handed_on(header):
    assert f"request_header -{header}\n" in service_gateway.render_caddyfile([_route()])
