"""One publish call performs the whole relay publish, idempotently, and the
status endpoint reports its stages (auto-3q4qn, graph://c9d72ea4-feb §10)."""

from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, network_routes, unlock_routes
from tools.graph import settings_ops
from tools.graph.db import GraphDB

MACHINE_ID = "aa" * 32
DASHBOARD_CID = "0d" * 32
DASHBOARD_IP = "172.30.0.2"
PERSONA = "00" * 32
COOKIE = "dashboard_session"


def _authenticate_bearer(request):
    from starlette.responses import JSONResponse

    if request.headers.get("authorization", "") == "Bearer local":
        return ("host-local", None), None
    return None, JSONResponse({"error": "invalid bearer"}, status_code=401)


def _verify_cookie(value):
    return {"sid": "browser-1"} if value == "valid-cookie" else None


@pytest.fixture
def remote_api(tmp_path, monkeypatch):
    GraphDB.close_all_pooled()
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.create_org_db("personal", type_="personal", path=orgs / "personal.db").close()
    GraphDB.close_all_pooled()
    importlib.import_module("tools.graph.schemas.namespace_reservation")
    importlib.import_module("tools.graph.schemas.service_target")
    importlib.import_module("tools.graph.schemas.dashboard_remote_access")
    service = importlib.import_module("tools.dashboard.service_publication")
    remote_access = importlib.import_module("tools.dashboard.remote_access")
    # The status cache is process-wide; each test starts with a cold one.
    monkeypatch.setattr(remote_access, "_status_cache", None)
    monkeypatch.setattr(remote_access, "_status_lock", None)
    # The person here has an address from before names were given out; who has
    # none is test_own_name's.
    monkeypatch.setattr(remote_access, "_has_address_with_digits", lambda org: True)

    monkeypatch.setattr(service, "_persona_for_org", lambda org: (PERSONA, "Jeremy"))
    monkeypatch.setattr(service, "_read_local_machine_id", lambda: MACHINE_ID)
    monkeypatch.setattr(service, "discover_topology", lambda: SimpleNamespace(network="autonomy_default"))
    containers = {"__dashboard__": service.ContainerInspection(DASHBOARD_CID, DASHBOARD_IP)}

    async def inspect_dashboard(network):
        inspection = containers.get("__dashboard__")
        if inspection is None:
            raise service.ServicePublicationError("dashboard_container_unavailable", 409)
        return inspection

    async def probe(ip, port):
        return (ip, port) == (DASHBOARD_IP, 8081)

    monkeypatch.setattr(service, "_inspect_dashboard_container", inspect_dashboard)
    monkeypatch.setattr(service, "_probe_tcp", probe)
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    from tools.dashboard import tls_certificate
    monkeypatch.setattr(tls_certificate, "read_certificate", lambda *a, **k: None)   # no served certificate

    converged = {"reconcile": 0, "reload": 0}
    from tools.dashboard import service_certificate_manager, web_gateway_supervisor, service_status

    monkeypatch.setattr(service_certificate_manager, "request_reconcile",
                        lambda: converged.__setitem__("reconcile", converged["reconcile"] + 1))

    def reload():
        # Counted when requested (the task itself runs later on the loop).
        converged["reload"] += 1

        async def done():
            return {"ok": True}
        return done()
    monkeypatch.setattr(web_gateway_supervisor, "request_reload", reload)
    gateway = {"state": "healthy", "advertised_routes": [], "auth_helpers": []}
    monkeypatch.setattr(web_gateway_supervisor, "status", lambda: dict(gateway))
    certificates: list[dict] = []
    monkeypatch.setattr(service_certificate_manager, "certificate_states", lambda: list(certificates))

    async def link_status(org, reservation_id, **_kw):
        return {"state": "Unavailable", "failed_stage": "certificate",
                "detail": "no certificate", "stages": [{"name": "reservation", "ok": True}]}
    monkeypatch.setattr(service_status, "service_status", link_status)

    # The gate's machine-vault rows (cookie key, helper secret, the open
    # enrollment token) are plain rows here: nothing is sealed in this test.
    from tools.dashboard import passkey_gate
    from tools.graph.schemas.machine_vault import MACHINE_VAULT_AUDITED_SET_ID
    vault: dict[str, dict] = {}
    real_read, real_write = settings_ops.read_set_key, settings_ops.write_by_key

    def read_set_key(set_id, key, *, org=None, peers=None):
        if set_id == MACHINE_VAULT_AUDITED_SET_ID:
            return {"payload": vault[key]} if key in vault else None
        return real_read(set_id, key, org=org, peers=peers)

    def write_by_key(set_id, revision, key, payload, *, org=None, **kw):
        if set_id == MACHINE_VAULT_AUDITED_SET_ID:
            vault[key] = dict(payload)
            return "vault-row"
        return real_write(set_id, revision, key, payload, org=org, **kw)

    monkeypatch.setattr(settings_ops, "read_set_key", read_set_key)
    monkeypatch.setattr(settings_ops, "write_by_key", write_by_key)
    monkeypatch.setattr(passkey_gate, "_last_materialization", None)

    app = Starlette(
        routes=[
            Route("/api/network/remote-access/publish", network_routes.post_remote_access_publish, methods=["POST"]),
            Route("/api/network/remote-access/status", network_routes.get_remote_access_status, methods=["GET"]),
            Route("/api/network/remote-access/enrollment/open", network_routes.post_remote_access_enrollment_open, methods=["POST"]),
            Route("/api/network/remote-access/enrollment/close", network_routes.post_remote_access_enrollment_close, methods=["POST"]),
            Route("/api/network/remote-access/gate/passkeys/{credential_id}",
                  network_routes.delete_remote_access_gate_passkey, methods=["DELETE"]),
        ],
        middleware=[Middleware(api_auth.ApiIdentityMiddleware, authenticate_bearer=_authenticate_bearer,
                               verify_cookie=_verify_cookie, cookie_name=COOKIE)],
    )
    with TestClient(app, base_url="http://localhost:80") as client:
        yield SimpleNamespace(client=client, app=app, service=service, remote_access=remote_access,
                              containers=containers, converged=converged, gateway=gateway,
                              certificates=certificates)
    GraphDB.close_all_pooled()


def _headers():
    return {"Authorization": "Bearer local"}


def _publish(client, **body):
    return client.post("/api/network/remote-access/publish", json=body, headers=_headers())


def _reservations():
    from tools.graph.schemas.namespace_reservation import NAMESPACE_RESERVATION_SET_ID
    return settings_ops.read_owned_set(NAMESPACE_RESERVATION_SET_ID, org="personal").members


def _targets():
    from tools.graph.schemas.service_target import SERVICE_TARGET_SET_ID
    return settings_ops.read_owned_set(SERVICE_TARGET_SET_ID, org="personal").members


def test_one_call_publishes_the_dashboard_under_the_personal_persona(remote_api):
    r = _publish(remote_api.client, mode="autonomy")
    assert r.status_code == 200, r.text
    row = r.json()["remote_access"]
    assert row["mode"] == "autonomy" and row["app_label"] == "dashboard"
    assert row["publisher"] == "personal"
    assert row["local_origin"] == "http://localhost"    # links use it until the relay route is live
    assert row["origin"].startswith("https://dashboard.jeremy-") and row["origin"].endswith(".serve.auto.network")
    [reservation] = _reservations()
    assert reservation.key == row["reservation_id"] and reservation.payload["state"] == "active"
    [target] = _targets()
    assert target.payload["kind"] == "dashboard" and target.payload["access_mode"] == "personal"
    assert target.payload["port"] == 8081 and "session_id" not in target.payload
    assert remote_api.converged == {"reconcile": 1, "reload": 1}
    assert remote_api.remote_access.current()["reservation_id"] == row["reservation_id"]


def test_publish_is_idempotent(remote_api):
    first = _publish(remote_api.client, mode="autonomy").json()["remote_access"]
    second = _publish(remote_api.client, mode="autonomy").json()["remote_access"]
    assert second["origin"] == first["origin"] and second["reservation_id"] == first["reservation_id"]
    assert len(_reservations()) == 1 and len(_targets()) == 1


def test_local_and_tailscale_record_the_origin_the_operator_used(remote_api):
    r = _publish(remote_api.client, mode="local")
    assert r.status_code == 200, r.text
    row = r.json()["remote_access"]
    # The origin is the request's own scheme and Host, never body input.
    assert row == {"mode": "local", "origin": "http://localhost", "published_at": row["published_at"]}
    assert _reservations() == [] and _targets() == []
    assert remote_api.remote_access.current()["mode"] == "local"


@pytest.mark.parametrize("mode, host, ok", [
    ("local", "localhost", True), ("local", "127.0.0.1:8088", True), ("local", "192.168.1.20", True),
    ("local", "desktop.local", True), ("local", "dash.example.com", False), ("local", "100.101.1.1", False),
    ("tailscale", "desktop.tail1234.ts.net:8080", True), ("tailscale", "100.101.1.1", True),
    ("tailscale", "localhost", False), ("tailscale", "dash.example.com", False),
    ("local", "[::1]:80", True), ("local", "[fd00::5]:8081", True), ("tailscale", "[fd7a:115c:a1e0::1]", True),
    ("tailscale", "[2001:db8::1]", False),
])
def test_the_recorded_origin_must_fit_the_mode(remote_api, mode, host, ok):
    r = remote_api.client.post("/api/network/remote-access/publish", json={"mode": mode},
                               headers={**_headers(), "Host": host})
    if ok:
        assert r.status_code == 200, r.text
        # IPv6 literals keep their brackets (reviewer): the origin is a link base.
        assert r.json()["remote_access"]["origin"] == f"http://{host.rstrip('.')}"
    else:
        assert r.status_code == 400 and r.json()["error"] == "origin_invalid"


def test_switching_away_from_the_relay_pauses_the_publication(remote_api):
    """Reviewer: local-only must not leave the dashboard reachable remotely."""
    relay = _publish(remote_api.client, mode="autonomy").json()["remote_access"]
    remote_api.converged["reload"] = 0
    local = _publish(remote_api.client, mode="local").json()["remote_access"]
    assert local["paused_relay"] == {"publisher": "personal", "reservation_id": relay["reservation_id"],
                                     "origin": relay["origin"]}
    [reservation] = _reservations()
    assert reservation.payload["state"] == "paused"
    assert remote_api.converged["reload"] == 1
    status = remote_api.client.get("/api/network/remote-access/status", headers=_headers()).json()["status"]
    assert status["mode"] == "local" and status["relay_publication"] == "paused"
    assert status["relay_origin"] == relay["origin"] and "advertised" not in status
    # Choosing the relay again resumes the same reservation.
    again = _publish(remote_api.client, mode="autonomy").json()["remote_access"]
    assert again["reservation_id"] == relay["reservation_id"]
    assert _reservations()[0].payload["state"] == "active" and len(_reservations()) == 1


def test_whoever_comes_back_to_the_network_has_the_same_address(remote_api):
    """Also when this computer's piece of it was their own choice, which the way back doesn't say again."""
    first = remote_api.client.post("/api/network/remote-access/publish", json={"mode": "autonomy", "app_label": "studio"}, headers=_headers()).json()["remote_access"]
    assert first["origin"].startswith("https://studio.")
    for away in ("local", "local"):
        assert _publish(remote_api.client, mode=away).status_code == 200
    again = _publish(remote_api.client, mode="autonomy").json()["remote_access"]
    assert again["origin"] == first["origin"] and len(_reservations()) == 1


def test_a_tailnet_name_that_is_not_this_computers_changes_nothing(remote_api, monkeypatch):
    from tools.dashboard import tls_certificate

    _publish(remote_api.client, mode="local")
    facts = SimpleNamespace(names=("desktop.tail1234.ts.net",), tailnet_name="desktop.tail1234.ts.net")
    monkeypatch.setattr(tls_certificate, "read_certificate", lambda *a, **k: facts)
    ask = lambda origin: remote_api.client.post("/api/network/remote-access/publish", json={"mode": "tailscale", "origin": origin}, headers=_headers())  # noqa: E731
    assert ask("https://other.tail1234.ts.net").json()["error"] == "origin_not_this_node"
    assert remote_api.remote_access.current()["mode"] == "local"
    status = remote_api.client.get("/api/network/remote-access/status", headers=_headers()).json()["status"]
    assert status["tailnet_origin"] == "https://desktop.tail1234.ts.net" and status["address"]["default_slug"]
    assert ask(status["tailnet_origin"]).status_code == 200


def test_publish_is_refused_through_the_relay_route(remote_api):
    relay = _publish(remote_api.client, mode="autonomy").json()["remote_access"]
    relay_host = relay["origin"].removeprefix("https://")
    via_host = remote_api.client.post("/api/network/remote-access/publish", json={"mode": "local"},
                                      headers={**_headers(), "Host": relay_host})
    assert via_host.status_code == 403 and via_host.json()["error"] == "through_gateway"
    via_marker = remote_api.client.post("/api/network/remote-access/publish", json={"mode": "local"},
                                        headers={**_headers(), "X-Forwarded-Host": relay_host})
    assert via_marker.status_code == 403
    assert remote_api.remote_access.current()["mode"] == "autonomy"


def test_a_page_opened_through_tailscale_serve_may_change_the_reach(remote_api):
    """`tailscale serve` with HTTPS adds X-Forwarded-Host naming the Tailnet
    host the browser asked for (seen 2026-12-23): that is the person's own
    network, not the published relay route."""
    host = "box.tail1234.ts.net"
    published = remote_api.client.post(
        "/api/network/remote-access/publish", json={"mode": "tailscale", "origin": f"https://{host}"},
        headers={**_headers(), "Host": host, "X-Forwarded-Host": host, "X-Forwarded-For": "100.64.0.2"})
    assert published.status_code == 200, published.text
    assert remote_api.remote_access.current()["mode"] == "tailscale"


@pytest.mark.parametrize("extra", [{}, {"Tailscale-Funnel-Request": "?1"}])
@pytest.mark.parametrize("host, forwarded", [
    ("{relay}", "{relay}"),                                # the public gateway as it is
    ("{relay}", "box.tail1234.ts.net"),                    # a visitor's own marker behind it
    ("box.tail1234.ts.net", "{relay}"),
    ("box.tail1234.ts.net", "box.tail1234.ts.net, {relay}"),
    ("box.tail1234.ts.net", "other.tail1234.ts.net"),      # the two must agree
    ("app.example.com", "app.example.com"),                # a custom public domain
    ("box.tail1234.ts.net.example.com", "box.tail1234.ts.net.example.com"),
])
def test_a_visitor_through_the_public_gateway_still_cannot_change_the_reach(remote_api, host, forwarded, extra):
    relay = _publish(remote_api.client, mode="autonomy").json()["remote_access"]
    public = relay["origin"].removeprefix("https://")
    refused = remote_api.client.post(
        "/api/network/remote-access/publish", json={"mode": "local"},
        headers={**_headers(), **extra, "Host": host.format(relay=public),
                 "X-Forwarded-Host": forwarded.format(relay=public)})
    assert refused.status_code == 403 and refused.json()["error"] == "through_gateway"
    assert remote_api.remote_access.current()["mode"] == "autonomy"


def test_tailscale_funnel_is_public_whatever_name_it_carries(remote_api):
    """`tailscale funnel` puts the same page on the internet under the same
    .ts.net name in both headers. Tailscale marks it and clears a visitor's own
    value (ipn/ipnlocal/serve.go, addTailscaleIdentityHeaders)."""
    _publish(remote_api.client, mode="autonomy")
    host = "box.tail1234.ts.net"
    refused = remote_api.client.post(
        "/api/network/remote-access/publish", json={"mode": "local"},
        headers={**_headers(), "Host": host, "X-Forwarded-Host": host, "Tailscale-Funnel-Request": "?1"})
    assert refused.status_code == 403 and refused.json()["error"] == "through_gateway"
    assert remote_api.remote_access.current()["mode"] == "autonomy"


def test_the_chosen_label_names_the_persona_label_slug(remote_api):
    refused = _publish(remote_api.client, mode="autonomy", label="aut0n0my")
    assert refused.status_code == 400 and refused.json()["error"] == "label_platform_name"
    assert _reservations() == []
    r = _publish(remote_api.client, mode="autonomy", label="boat-lore")
    assert r.status_code == 200, r.text
    assert r.json()["remote_access"]["origin"].startswith("https://dashboard.boat-lore-")
    # Once reserved, the persona's label is bound: another slug is refused,
    # the same slug (or no label) republishes the same origin.
    other = _publish(remote_api.client, mode="autonomy", label="other-name")
    assert other.status_code == 400 and other.json()["error"] == "label_already_bound"
    same = _publish(remote_api.client, mode="autonomy", label="boat-lore")
    assert same.status_code == 200 and same.json()["remote_access"]["origin"] == r.json()["remote_access"]["origin"]


def test_status_is_single_flight_and_cached_briefly(remote_api, monkeypatch):
    from tools.dashboard import service_status

    probes = {"n": 0}

    async def counting(org, reservation_id, **_kw):
        probes["n"] += 1
        return {"state": "Live", "stages": [], "failed_stage": None, "detail": ""}
    monkeypatch.setattr(service_status, "service_status", counting)
    _publish(remote_api.client, mode="autonomy")
    for _ in range(3):
        remote_api.client.get("/api/network/remote-access/status", headers=_headers())
    assert probes["n"] == 1


def test_since_when_the_address_is_worked_on_begins_anew_once_the_vault_is_open(remote_api, monkeypatch):
    """After a restart of the computer the vault is locked until somebody signs
    in, and nothing works on the address: it isn't slow."""
    from tools.graph import settings_ops

    warm, clock = [True], ["2026-01-01T00:00:00Z"]
    monkeypatch.setattr(settings_ops, "personal_delegate_audited_is_warm", lambda: warm[0])
    monkeypatch.setattr(remote_api.remote_access, "_vault_open_since", None)
    monkeypatch.setattr(remote_api.remote_access, "_utc_now", lambda: clock[0])
    since = remote_api.remote_access._working_since
    assert since("2026-01-01T00:00:05Z") == "2026-01-01T00:00:05Z"        # open before the choice
    clock[0] = "2026-01-02T00:00:00Z"
    assert since("2026-01-01T00:00:05Z") == "2026-01-01T00:00:05Z"        # and a day later still from then
    warm[0] = False
    assert since("2026-01-01T00:00:05Z") is None
    warm[0] = True
    assert since("2026-01-01T00:00:05Z") == "2026-01-02T00:00:00Z"


def test_what_is_recorded_is_said_without_trying_the_address(remote_api, monkeypatch):
    """Just arrived at the address, the try from outside can take many
    seconds; that a choice was made is known at once."""
    from tools.dashboard import service_status

    async def tried(*_args, **_kw):
        raise AssertionError("the address was tried")
    monkeypatch.setattr(service_status, "service_status", tried)
    path = "/api/network/remote-access/status?stored=1"

    def said(**headers):
        return remote_api.client.get(path, headers={**_headers(), **headers}).json()
    assert said() == {"ok": True, "status": {"mode": None, "origin": None, "recorded": False}}
    origin = _publish(remote_api.client, mode="autonomy").json()["remote_access"]["origin"]
    now = {"ok": True, "status": {"mode": "autonomy", "origin": origin, "recorded": True}}
    assert said() == said(**{"X-Forwarded-Host": origin.removeprefix("https://")}) == now
    full = "/api/network/remote-access/status"
    assert (remote_api.client.get(path).status_code == remote_api.client.get(full).status_code) and (
        remote_api.client.get(path).status_code in (401, 403))


@pytest.mark.parametrize("what", ["the machine", "the row"])
def test_a_choice_that_cannot_be_read_is_not_called_none(remote_api, monkeypatch, what):
    def unreadable(*_args):
        raise OSError("the disk is away")
    where, name = ((remote_api.service, "_read_local_machine_id") if what == "the machine"
                   else (remote_api.remote_access, "_read_row"))
    monkeypatch.setattr(where, name, unreadable)
    with pytest.raises(OSError):
        remote_api.remote_access.stored()


@pytest.mark.parametrize("body, code", [
    ({"mode": "carrier-pigeon"}, "invalid_mode"),
    ({"mode": "autonomy", "session_id": "x"}, "unknown_fields"),
    ({}, "unknown_fields"),
    ({"mode": "autonomy", "app_label": "Bad Label"}, "invalid_app_label"),
])
def test_refusals_are_exact(remote_api, body, code):
    r = _publish(remote_api.client, **body)
    assert r.status_code == 400 and r.json()["error"] == code


def test_a_stopped_dashboard_container_refuses_and_records_nothing(remote_api):
    remote_api.containers.pop("__dashboard__")
    r = _publish(remote_api.client, mode="autonomy")
    assert r.status_code == 409 and r.json()["error"] == "dashboard_container_unavailable"
    assert remote_api.remote_access.current() is None


def test_status_reports_the_stages_certificate_gate_and_advertisement(remote_api):
    before = remote_api.client.get("/api/network/remote-access/status", headers=_headers()).json()["status"]
    assert before["recorded"] is False and before["mode"] is None and before["tailnet_origin"] is None

    row = _publish(remote_api.client, mode="autonomy").json()["remote_access"]
    status = remote_api.client.get("/api/network/remote-access/status", headers=_headers()).json()["status"]
    assert status["mode"] == "autonomy" and status["origin"] == row["origin"]
    assert status["route_state"] == "Unavailable" and status["failed_stage"] == "certificate"
    assert status["certificate"] == "pending" and status["advertised"] is False
    # The publish opened gate enrollment (no passkey yet): the link, with its
    # one-time token, is shown to this local caller only.
    assert status["gate"] == "pending" and status["enrollment"] == "open" and status["enrolled"] == 0
    assert status["enrollment_url"].startswith(row["origin"] + "/oauth2/enroll?token=")
    relayed = remote_api.client.get("/api/network/remote-access/status", headers={
        **_headers(), "X-Forwarded-Host": row["origin"].removeprefix("https://")}).json()["status"]
    assert relayed["enrollment"] == "open" and "enrollment_url" not in relayed

    label = row["origin"].split(".", 1)[1].split(".serve.auto.network")[0]
    remote_api.certificates.append({"org": "personal", "persona_label": label, "state": "issuance_failed",
                                    "reason": "Certificate issuance failed: boom · next attempt at 21:08:00 UTC"})
    remote_api.remote_access._invalidate_status()   # past the 2 s cache
    status = remote_api.client.get("/api/network/remote-access/status", headers=_headers()).json()["status"]
    # A failed attempt the manager will retry is "retrying" (Windows run 6:
    # the first attempt raced the connector and the second succeeded).
    assert status["certificate"] == "retrying" and "boom" in status["certificate_detail"]

    # Without a scheduled next attempt the manager still retries on its
    # interval (Windows run 9 stopped the step on exactly this reading), so
    # every issuance failure reads as retrying with its last reason carried.
    remote_api.certificates[0]["reason"] = "Certificate issuance failed: boom"
    remote_api.gateway["advertised_routes"] = [row["reservation_id"]]
    remote_api.gateway["auth_helpers"] = ["dashboard-passkey"]
    remote_api.remote_access._invalidate_status()
    status = remote_api.client.get("/api/network/remote-access/status", headers=_headers()).json()["status"]
    assert status["certificate"] == "retrying" and "boom" in status["certificate_detail"]
    assert status["advertised"] is True and status["gate"] == "up"


def test_requires_operator_authority(remote_api):
    r = remote_api.client.post("/api/network/remote-access/publish", json={"mode": "local"})
    assert r.status_code in (401, 403)


def test_tailscale_may_name_its_tailnet_origin_explicitly(remote_api, monkeypatch):
    """Chosen from the local address, the request's own origin is localhost;
    the operator names the Tailnet origin, validated as Tailscale. Without a
    Tailnet name in the served certificate it is recorded unverified."""
    from tools.dashboard import tls_certificate

    monkeypatch.setattr(tls_certificate, "read_certificate", lambda *a, **k: None)
    r = _publish(remote_api.client, mode="tailscale", origin="https://desktop.tail1234.ts.net:8080")
    assert r.status_code == 200, r.text
    row = r.json()["remote_access"]
    assert row["origin"] == "https://desktop.tail1234.ts.net:8080" and row["origin_verified"] is False
    status = remote_api.client.get("/api/network/remote-access/status", headers=_headers()).json()["status"]
    assert status["origin_verified"] is False
    bad = _publish(remote_api.client, mode="tailscale", origin="https://dash.example.com")
    assert bad.status_code == 400 and bad.json()["error"] == "origin_invalid"
    other_mode = _publish(remote_api.client, mode="local", origin="http://localhost")
    assert other_mode.status_code == 400 and other_mode.json()["error"] == "unknown_fields"


def test_a_typed_tailnet_name_must_be_this_nodes_certificate(remote_api, monkeypatch):
    """Reviewer: a typo or another node's name would silently become every
    link's base. With a Tailnet name in the served certificate, only that
    name is accepted, and it is recorded verified."""
    from tools.dashboard import tls_certificate

    facts = SimpleNamespace(names=("localhost", "desktop.tail1234.ts.net"), tailnet_name="desktop.tail1234.ts.net")
    monkeypatch.setattr(tls_certificate, "read_certificate", lambda *a, **k: facts)
    wrong = _publish(remote_api.client, mode="tailscale", origin="https://other.tail9999.ts.net:8080")
    assert wrong.status_code == 400 and wrong.json()["error"] == "origin_not_this_node"
    assert "desktop.tail1234.ts.net" in wrong.json().get("detail", "")
    assert remote_api.remote_access.current() is None
    right = _publish(remote_api.client, mode="tailscale", origin="https://desktop.tail1234.ts.net:8080")
    assert right.status_code == 200, right.text
    assert right.json()["remote_access"]["origin_verified"] is True


def test_status_before_recording_carries_what_the_question_needs(remote_api, monkeypatch):
    from tools.dashboard import tls_certificate

    facts = SimpleNamespace(names=("desktop.tail1234.ts.net",), tailnet_name="desktop.tail1234.ts.net")
    monkeypatch.setattr(tls_certificate, "read_certificate", lambda *a, **k: facts)
    monkeypatch.setattr(remote_api.remote_access, "bound_slug", lambda org: "jeremy")
    monkeypatch.setenv("DASHBOARD_PORT", "8080")   # the container listener: never the Tailnet origin's port
    monkeypatch.setattr(remote_api.remote_access, "default_machine_label", lambda: "macbook-air")
    status = remote_api.client.get("/api/network/remote-access/status", headers=_headers()).json()["status"]
    from tools.dashboard import own_name

    address = status.pop("address")   # the fill-in-the-blank parts (auto-ft7nt)
    assert set(address) == {"app", "default_slug", "suffix", "zone"}
    assert status == {"mode": None, "origin": None, "recorded": False, "domains": list(own_name.BEFORE_ASKING),
                      "bound_label": "jeremy", "tailnet_origin": "https://desktop.tail1234.ts.net",
                      "default_machine": "macbook-air"}


# ── the Remote access control: passkeys, revoke, and the fleet-peer path (auto-fnj20) ──

def _enroll(remote_api, credential_id="Y3JlZC0x"):
    """A gate passkey enrolled under the open token, as the helper's
    callback records it."""
    from tools.dashboard import passkey_gate

    token = passkey_gate.open_token()["token"]
    return passkey_gate.register_credential({
        "token": token, "credential_id": credential_id, "public_key": "cHVibGljLWtleQ",
        "sign_count": 3, "transports": ["internal"], "rp_id": "example.serve.auto.network",
    })


def _status(remote_api, **headers):
    remote_api.remote_access._invalidate_status()
    return remote_api.client.get("/api/network/remote-access/status", headers={**_headers(), **headers}).json()["status"]


def test_status_lists_the_enrolled_gate_passkeys_without_their_public_keys(remote_api):
    _publish(remote_api.client, mode="autonomy")
    assert _status(remote_api)["gate_passkeys"] == []
    _enroll(remote_api)
    status = _status(remote_api)
    assert status["enrolled"] == 1 and status["enrollment"] == "closed"
    [row] = status["gate_passkeys"]
    assert row["credential_id"] == "Y3JlZC0x" and row["transports"] == ["internal"] and row["sign_count"] == 3
    assert row["created_at"] and "public_key" not in row


def test_revoke_drops_the_passkey_and_is_refused_through_the_relay_route(remote_api):
    from tools.dashboard import passkey_gate

    row = _publish(remote_api.client, mode="autonomy").json()["remote_access"]
    _enroll(remote_api)
    key_before = passkey_gate.cookie_secret()
    relay_host = row["origin"].removeprefix("https://")
    via_relay = remote_api.client.delete("/api/network/remote-access/gate/passkeys/Y3JlZC0x",
                                         headers={**_headers(), "X-Forwarded-Host": relay_host})
    assert via_relay.status_code == 403 and via_relay.json()["error"] == "through_gateway"
    assert passkey_gate.enrolled_count() == 1
    unknown = remote_api.client.delete("/api/network/remote-access/gate/passkeys/bm9wZQ", headers=_headers())
    assert unknown.status_code == 404 and unknown.json()["error"] == "unknown_credential"
    unauthorized = remote_api.client.delete("/api/network/remote-access/gate/passkeys/Y3JlZC0x")
    assert unauthorized.status_code in (401, 403)
    revoked = remote_api.client.delete("/api/network/remote-access/gate/passkeys/Y3JlZC0x", headers=_headers())
    assert revoked.status_code == 200 and revoked.json() == {"ok": True, "enrolled": 0}
    assert passkey_gate.enrolled_count() == 0 and _status(remote_api)["gate_passkeys"] == []
    # Every existing gate session is refused from the next request (U4).
    assert passkey_gate.cookie_secret() != key_before


def test_reopen_and_close_enrollment_from_the_local_listener(remote_api):
    from tools.dashboard import passkey_gate

    row = _publish(remote_api.client, mode="autonomy").json()["remote_access"]
    _enroll(remote_api)
    assert _status(remote_api)["enrollment"] == "closed"
    opened = remote_api.client.post("/api/network/remote-access/enrollment/open", headers=_headers())
    assert opened.status_code == 200
    assert opened.json()["enrollment_url"].startswith(row["origin"] + "/oauth2/enroll?token=")
    assert not passkey_gate.record()["enrollment"]["opened_by"].startswith("fleet:")
    assert _status(remote_api)["enrollment_url"] == opened.json()["enrollment_url"]
    closed = remote_api.client.post("/api/network/remote-access/enrollment/close", headers=_headers())
    assert closed.status_code == 200 and _status(remote_api)["enrollment"] == "closed"


@pytest.fixture
def fleet_peer(remote_api, monkeypatch):
    """Another active machine of the fleet, reached through the remote API
    (graph://9642ab99-bae T5a). In process the far machine is this same app,
    dispatched as the fleet machine its handshake would have proved."""
    from tools.dashboard import network_routes as nr
    from tools.dashboard import session_control_client as scc
    from tools.dashboard.tests import remote_loopback as loop

    PEER = "b1" * 32
    calls: list[tuple] = []
    monkeypatch.setattr(nr, "_is_this_machine",
                        lambda machine: None if machine == "nowhere" else machine != PEER)
    monkeypatch.setattr(scc, "resolve_machine", lambda name, **_: PEER if name == PEER else None)
    loop.install(monkeypatch, remote_api.app, calls=calls)
    return SimpleNamespace(pub=PEER, calls=calls, caller=loop.CALLER_MACHINE)


def test_a_fleet_machine_performs_the_operations_on_the_owning_machine(remote_api, fleet_peer):
    """Each operation runs its own route on the owning machine through the
    remote API, which records the machine the handshake proved as the
    opener, never a body field."""
    from tools.dashboard import passkey_gate

    client = remote_api.client
    machine = {"machine": fleet_peer.pub}
    refused = client.post("/api/network/remote-access/enrollment/open", json=machine,
                          headers=_headers())
    assert refused.status_code == 409 and refused.json()["error"] == "not_published"
    row = _publish(client, mode="autonomy").json()["remote_access"]
    _enroll(remote_api)
    status = client.get("/api/network/remote-access/status", params=machine, headers=_headers())
    assert status.status_code == 200 and status.json()["status"]["enrolled"] == 1
    opened = client.post("/api/network/remote-access/enrollment/open", json=machine,
                         headers=_headers())
    assert opened.status_code == 200
    assert opened.json()["enrollment_url"].startswith(row["origin"] + "/oauth2/enroll?token=")
    assert passkey_gate.record()["enrollment"]["opened_by"] == "fleet:" + fleet_peer.caller[:12]
    closed = client.post("/api/network/remote-access/enrollment/close", json=machine,
                         headers=_headers())
    assert closed.status_code == 200 and passkey_gate.enrollment_state()["open"] is False
    unknown = client.delete("/api/network/remote-access/gate/passkeys/bm9wZQ", params=machine,
                            headers=_headers())
    assert unknown.status_code == 404 and unknown.json()["error"] == "unknown_credential"
    revoked = client.delete("/api/network/remote-access/gate/passkeys/Y3JlZC0x", params=machine,
                            headers=_headers())
    assert revoked.status_code == 200 and revoked.json()["enrolled"] == 0
    assert [c[3] for c in fleet_peer.calls] == [
        "/api/network/remote-access/enrollment/open", "/api/network/remote-access/status",
        "/api/network/remote-access/enrollment/open", "/api/network/remote-access/enrollment/close",
        "/api/network/remote-access/gate/passkeys/bm9wZQ",
        "/api/network/remote-access/gate/passkeys/Y3JlZC0x"]
    # A machine this fleet does not know.
    nowhere = client.post("/api/network/remote-access/enrollment/open", json={"machine": "nowhere"},
                          headers=_headers())
    assert nowhere.status_code == 404 and nowhere.json()["error"] == "unknown_machine"
    # Naming this machine is the local path, not a forward.
    own = client.post("/api/network/remote-access/enrollment/open",
                      json={"machine": "this-machine"}, headers=_headers())
    assert own.status_code == 200 and len(fleet_peer.calls) == 6


def test_a_peer_that_does_not_answer_is_a_typed_refusal(remote_api, fleet_peer, monkeypatch):
    from tools.dashboard.tests import remote_loopback as loop

    loop.refusing(monkeypatch, {"v": 1, "ok": False, "refusal": "connector-call-failed",
                                "detail": "down", "at": "local"})
    down = remote_api.client.post("/api/network/remote-access/enrollment/open",
                                  json={"machine": fleet_peer.pub}, headers=_headers())
    assert down.status_code == 502 and down.json()["refusal"] == "connector-call-failed"


def test_the_fleet_peer_path_is_still_refused_through_the_relay_route(remote_api, fleet_peer):
    row = _publish(remote_api.client, mode="autonomy").json()["remote_access"]
    relay = {**_headers(), "X-Forwarded-Host": row["origin"].removeprefix("https://")}
    for call in (
        lambda: remote_api.client.post("/api/network/remote-access/enrollment/open", json={"machine": fleet_peer.pub}, headers=relay),
        lambda: remote_api.client.delete("/api/network/remote-access/gate/passkeys/x", params={"machine": fleet_peer.pub}, headers=relay),
        lambda: remote_api.client.get("/api/network/remote-access/status", params={"machine": fleet_peer.pub}, headers=relay),
    ):
        r = call()
        assert r.status_code == 403 and r.json()["error"] == "through_gateway"
    assert fleet_peer.calls == []


def test_the_tunnel_phase_reads_from_the_connector():
    from tools.dashboard import remote_access
    assert remote_access._tunnel_state(None) == "connecting"
    assert remote_access._tunnel_state({"running": False, "reason": "missing"}) == "connecting"
    assert remote_access._tunnel_state({"running": True, "reason": "ok"}) == "up"


def test_a_computer_name_becomes_the_dashboards_first_label():
    """Operator, 2026-12-04: the first label of the address names this
    machine — "home.<you>.serve.auto.network", prefilled from the computer."""
    from tools.dashboard import remote_access
    assert remote_access.machine_label("Alex’s MacBook Air (3)") == "macbook-air"
    assert remote_access.machine_label("Sam's iMac") == "imac"
    assert remote_access.machine_label("DESKTOP-ABC1234") == "desktop-abc1234"
    assert remote_access.machine_label("home") == "home"
    assert remote_access.machine_label("   ") is None
    assert remote_access.machine_label(None) is None


def test_the_default_machine_label_prefers_the_fleet_name_then_the_installer(monkeypatch):
    from tools.dashboard import remote_access, session_presence
    from tools.network import machine_boot
    monkeypatch.setattr(machine_boot, "machine_id", lambda org=None: "m1")
    monkeypatch.setattr(session_presence, "_machine_names", lambda: {"m1": "Home"})
    assert remote_access.default_machine_label({"AUTONOMY_HOST_NAME": "Alex s MacBook Air (3)"}) == "home"
    monkeypatch.setattr(session_presence, "_machine_names", lambda: {})
    assert remote_access.default_machine_label({"AUTONOMY_HOST_NAME": "Alex s MacBook Air (3)"}) == "macbook-air"
    assert remote_access.default_machine_label({}) == "dashboard"


def test_status_lists_the_identity_passkey_that_opens_the_address(remote_api, monkeypatch):
    """The gate accepts the identity's passkey for the dashboard's exact host;
    without it the screen said "Reachable · no passkey" to a person who had
    just signed in through one (macOS run, 2026-12-04)."""
    from tools.dashboard import passkey_gate

    row = _publish(remote_api.client, mode="autonomy").json()["remote_access"]
    host = row["origin"].removeprefix("https://")
    seen = {}

    def identity(rp_id, exclude=frozenset()):
        seen["rp_id"] = rp_id
        return [{"credential_id": "aWQtMQ", "public_key": "pk", "sign_count": 0,
                 "transports": ["internal", "hybrid"], "rp_id": rp_id}]

    monkeypatch.setattr(passkey_gate, "identity_credentials", identity)
    status = _status(remote_api)
    assert seen["rp_id"] == host
    assert status["enrolled"] == 1
    [listed] = status["gate_passkeys"]
    assert listed["credential_id"] == "aWQtMQ" and listed["source"] == "identity"
    assert "public_key" not in listed
