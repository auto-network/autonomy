"""Signed out stops sync, and every surface must say so (auto-2a69z).

Replays 2026-11-02 14:56-15:45Z: SJC-2's registry announce was refused (HTTP
403), so it could neither publish its address nor look Home up; Home
recorded SJC-2 discovery_unavailable; sync stopped ~50 minutes until the
operator signed in on SJC-2. fleet_doctor printed STALE-CODE on SJC-2 and
"[ok] ... started 43m ago" for the peer, and the 403's reason was lost.

The refusal here is the REAL registry's: a reachability cert that has
expired, which is what an operator who has been signed out holds.
"""

from __future__ import annotations

import logging
import time

import pytest
from fastapi.testclient import TestClient

from tools.dashboard import fleet_pause_watch
from tools.network import fleet_doctor, fleet_verdict
from tools.network import fleet_reachability as fr
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.registry.app import create_app
from tools.network.registry.signing import sign_request

NOW = 1_800_000_000
DAY = 86_400
ORG = "11111111-1111-4111-8111-111111111111"
SJC2 = "5" * 64
HOME = "3" * 64
# 2026-11-02T14:56:00Z, the first discovery_unavailable for SJC-2 on Home.
INCIDENT_START = 1_793_631_360.0


@pytest.fixture
def registry():
    app = create_app(":memory:", now_fn=lambda: NOW, secure_cookies=False)
    client = TestClient(app)
    root = KeyPair.generate()
    reg = client.request("POST", "http://testserver/v1/orgs", json=sign_request(
        root, "POST", "/v1/orgs",
        {"org_uuid": ORG, "root_pub": root.public_hex, "recovery_policy": "none"},
        ts=NOW))
    assert reg.status_code == 201, reg.text
    return client, root


def _machine(root, *, expired: bool):
    key = KeyPair.generate()
    not_after = NOW - DAY if expired else NOW + 200 * DAY
    cert = issue_cert(root, key.public_hex, scope=["node:announce", "node:lookup"],
                      org=ORG, subject=Subject("agent", "m"),
                      not_before=NOW - 30 * DAY, not_after=not_after)
    return key, cert


def _cache(client, key, cert, roster):
    return fr.ReachabilityCache(
        binding_getter=lambda: {"registry_url": "http://testserver", "org_uuid": ORG},
        machine_key_getter=lambda: key, cert_getter=lambda: cert,
        roster_getter=lambda: roster, advertise_addrs=["ws://sjc2:9410"],
        ts=NOW, clock=lambda: 1000.0, client=client)


# ── the cache records what the registry said, in full ──────────────────────


def test_a_refused_announce_is_recorded_with_the_registry_body_and_logged_in_full(
        registry, caplog):
    client, root = registry
    key, cert = _machine(root, expired=True)
    cache = _cache(client, key, cert, [key.public_hex, HOME])
    with caplog.at_level(logging.WARNING, logger="tools.network.fleet_reachability"):
        cache.peers()
    state = cache.discovery_state()
    announce = state["announce"]
    assert announce["ok"] is False
    assert announce["http_status"] == 403
    assert announce["body"]  # the registry's own reason
    assert isinstance(announce["at"], float)
    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "announce failed: HTTP 403" in logged
    assert announce["body"] in logged  # not truncated to the exception repr


def test_a_refused_lookup_is_not_mistaken_for_an_unannounced_peer(registry):
    client, root = registry
    key, cert = _machine(root, expired=True)
    cache = _cache(client, key, cert, [key.public_hex, HOME])
    cache.peers()
    lookup = cache.discovery_state()["lookup"]
    assert lookup["resolved"] == 0 and lookup["of"] == 1
    assert lookup["ok"] is False
    assert lookup["errors"][HOME]["http_status"] == 403
    assert lookup["errors"][HOME]["body"]


def test_an_unannounced_peer_is_not_a_refusal(registry):
    client, root = registry
    key, cert = _machine(root, expired=False)
    cache = _cache(client, key, cert, [key.public_hex, HOME])
    cache.peers()
    state = cache.discovery_state()
    assert state["announce"]["ok"] is True
    assert state["lookup"] == {**state["lookup"], "ok": True, "resolved": 0, "of": 1}
    assert fr.registry_refusal(state) is None


def test_refusal_classifies_403_and_a_missing_reachability_credential():
    refused = {"announce": {"ok": False, "http_status": 403, "body": '{"detail":"x"}'}}
    assert fr.registry_refusal(refused)["step"] == "announce"
    assert fr.registry_refusal({"lookup": {"ok": False, "errors": {
        HOME: {"http_status": 401, "body": "no"}}}})["http_status"] == 401
    no_cred = {"cred": {"state": "inactive:no-credential",
                        "detail": "credential carries no reachability key/cert"}}
    assert fr.registry_refusal(no_cred)["step"] == "credential"
    # A 5xx or a network error is not "signed out": nothing is inferred.
    assert fr.registry_refusal({"announce": {"ok": False, "http_status": 502}}) is None
    assert fr.registry_refusal({"announce": {"ok": False, "error": "ConnectError"}}) is None


# ── the verdict: refusal and undiscoverable outrank STALE-CODE ──────────────


def _stub_verdict_inputs(monkeypatch, *, stale: bool):
    monkeypatch.setattr(fleet_verdict, "_connector_version_check",
                        lambda scope: {"status": "stale" if stale else "current"})
    monkeypatch.setattr(fleet_verdict, "_dashboard_process_version_check",
                        lambda: {"status": "current"})
    monkeypatch.setattr(fleet_verdict, "_cred_check", lambda scope: {"configured": True})
    monkeypatch.setattr(fleet_verdict, "_data_check", lambda org: {})
    monkeypatch.setattr(fleet_verdict, "_direct_check", lambda: {})
    monkeypatch.setattr(fleet_verdict, "_connector_direct_listener", lambda scope: None)
    monkeypatch.setattr(fleet_verdict, "_paths_check", lambda: {})


def test_replay_sjc2_the_403_takes_the_top_line_over_stale_code(registry, monkeypatch):
    """SJC-2 read STALE-CODE (a ComfyUI-only file); the 403 was invisible."""
    client, root = registry
    key, cert = _machine(root, expired=True)
    cache = _cache(client, key, cert, [key.public_hex, HOME])
    cache.peers()
    _stub_verdict_inputs(monkeypatch, stale=True)
    monkeypatch.setattr(fleet_verdict, "_local_discovery_state", cache.discovery_state)
    monkeypatch.setattr(fleet_pause_watch, "undiscoverable", lambda: {})
    monkeypatch.setattr(fleet_pause_watch, "label_resolver", lambda: (lambda pub: "SJC-2"))
    from tools.dashboard import session_presence
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(key.public_hex, "m" * 64))

    verdict = fleet_verdict.compute_verdict()
    assert verdict["top_line"] == "BLOCKED:registry-refused"
    assert verdict["action"].startswith("synchronization paused — sign in on SJC-2")
    assert "HTTP 403" in verdict["action"]


def _home_undiscoverable(since=INCIDENT_START):
    return {SJC2: {"reason": "discovery_unavailable", "misses": 17, "since": since,
                   "direct_absent": True, "relay_absent": True}}


def test_replay_home_a_peer_undiscoverable_past_five_minutes_says_since_when(monkeypatch):
    _stub_verdict_inputs(monkeypatch, stale=True)
    monkeypatch.setattr(fleet_verdict, "_local_discovery_state",
                        lambda: {"cred": {"state": "active"},
                                 "announce": {"ok": True}, "lookup": {"ok": True}})
    monkeypatch.setattr(fleet_pause_watch, "undiscoverable", _home_undiscoverable)
    monkeypatch.setattr(fleet_pause_watch, "label_resolver", lambda: (lambda pub: "SJC-2"))
    monkeypatch.setattr(fleet_pause_watch, "_remote", {})
    monkeypatch.setattr(fleet_pause_watch.time, "time", lambda: INCIDENT_START + 49 * 60)

    verdict = fleet_verdict.compute_verdict()
    assert verdict["top_line"] == "BLOCKED:peer-undiscoverable"
    assert verdict["action"] == "SJC-2 not discoverable since 14:56Z"


def test_home_names_the_sign_in_only_when_the_peer_itself_said_refused():
    label = lambda pub: "SJC-2"  # noqa: E731
    now = INCIDENT_START + 49 * 60
    unknown = fleet_pause_watch.paused_peers(_home_undiscoverable(), {}, label, now)
    assert unknown[SJC2]["text"].startswith("SJC-2 not discoverable since ")
    assert unknown[SJC2]["reason"] == "unknown"
    # The relay ask failed: still unknown, never an invented cause.
    failed = fleet_pause_watch.paused_peers(
        _home_undiscoverable(), {SJC2: {"ok": False, "error": "slot-lookup-failed"}},
        label, now)
    assert failed[SJC2]["reason"] == "unknown"
    told = fleet_pause_watch.paused_peers(
        _home_undiscoverable(),
        {SJC2: {"ok": True, "refusal": {"step": "announce", "http_status": 403}}},
        label, now)
    assert told[SJC2]["text"] == "SJC-2 synchronization paused — sign in on SJC-2"
    assert told[SJC2]["event_id"] != unknown[SJC2]["event_id"]
    # Under five minutes (the fleet page's threshold) it is not yet paused.
    assert fleet_pause_watch.paused_peers(
        _home_undiscoverable(), {}, label, INCIDENT_START + 60) == {}


# ── the doctor ──────────────────────────────────────────────────────────────


def _dashboard_env(monkeypatch):
    monkeypatch.delenv("AUTONOMY_SESSION", raising=False)
    monkeypatch.setenv("AUTONOMY_HOST_DATA_ROOT", "/srv/autonomy")
    import pwd

    real = pwd.getpwuid
    monkeypatch.setattr(pwd, "getpwuid", lambda uid: type("P", (), {"pw_name": "autonomy"})())
    return real


def test_outside_the_dashboard_container_it_refuses_with_the_command(monkeypatch, capsys):
    monkeypatch.delenv("AUTONOMY_SESSION", raising=False)
    monkeypatch.delenv("AUTONOMY_HOST_DATA_ROOT", raising=False)
    monkeypatch.setattr("sys.argv", ["fleet_doctor"])
    monkeypatch.setattr(fleet_doctor, "_dashboard_container", lambda: "autonomy-dashboard-1")
    ran = []
    monkeypatch.setattr(fleet_doctor, "check_verdict", lambda *a, **k: ran.append(1))
    assert fleet_doctor.main() == 2
    out = capsys.readouterr()
    assert out.out == ""  # no partial sections
    lines = out.err.strip().splitlines()
    assert len(lines) == 1
    assert ("docker exec -u autonomy -e CROSSTALK_TOKEN autonomy-dashboard-1 "
            "python3 -m tools.network.fleet_doctor") in lines[0]
    assert ran == []


def test_as_another_user_or_missing_a_module_it_refuses(monkeypatch):
    _dashboard_env(monkeypatch)
    import pwd

    monkeypatch.setattr(pwd, "getpwuid", lambda uid: type("P", (), {"pw_name": "jeremy"})())
    assert "not the app user autonomy" in fleet_doctor._environment_problem()
    _dashboard_env(monkeypatch)
    import builtins

    real_import = builtins.__import__

    def no_websockets(name, *a, **k):
        if name == "websockets":
            raise ModuleNotFoundError("No module named 'websockets'")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_websockets)
    assert "websockets" in fleet_doctor._environment_problem()


def test_in_the_dashboard_container_as_the_app_user_it_runs(monkeypatch):
    _dashboard_env(monkeypatch)
    assert fleet_doctor._environment_problem() is None


def test_a_pull_line_is_judged_by_age_not_by_its_last_result(monkeypatch, capsys):
    """'[ok] last success ... started 43m ago' while sync had stopped."""
    now = time.time_ns()
    minute = 60_000_000_000
    rows = [{"peer": SJC2, "scope": "personal", "channel": "direct", "direction": "pull",
             "payload": {"last_outcome": "success",
                         "last_started_at_ns": now - 43 * minute,
                         "last_success_at_ns": now - 43 * minute,
                         "last_bytes_received": 90_000, "last_mutation_frames": 4,
                         "last_bytes_sent": 1000, "total_bytes_received": 1}}]
    monkeypatch.setattr("tools.network.fleet_sync_telemetry.read_channel_rows", lambda: rows)
    fleet_doctor.check_sync_traffic({})
    out = capsys.readouterr().out
    age_line = next(line for line in out.splitlines() if "newest successful pull" in line)
    assert "[WARN]" in age_line and "43m ago" in age_line


def _replayed_status(top_line, action, discovery):
    return {"top_line": top_line, "action": action, "discovery": discovery}


def test_replay_sjc2_doctor_prints_the_refusal_and_its_full_reason(monkeypatch, capsys):
    body = '{"error":"cert_expired","detail":"delegation not valid after 1799913600"}'
    discovery = {
        "available": True,
        "refusal": {"step": "announce", "http_status": 403, "detail": f"HTTP 403: {body}"},
        "state": {
            "cred": {"state": "active", "detail": "registry=https://registry.example"},
            "announce": {"at": INCIDENT_START, "ok": False, "http_status": 403,
                         "body": body, "error": "HTTPStatusError: 403"},
            "lookup": {"at": INCIDENT_START, "ok": False, "resolved": 0, "of": 1,
                       "errors": {HOME: {"http_status": 403, "body": body}}},
        },
        "undiscoverable": {}, "paused_peers": {},
    }
    reply = _replayed_status(
        "BLOCKED:registry-refused",
        f"synchronization paused — sign in on SJC-2 (registry announce: HTTP 403: {body})",
        discovery)
    monkeypatch.setattr(fleet_doctor, "_api_get", lambda base, path, token: (reply, None))
    report: dict = {}
    fleet_doctor.check_verdict(report, "https://localhost:8080", None)
    fleet_doctor.check_discovery(report)
    out = capsys.readouterr().out
    assert "VERDICT: BLOCKED:registry-refused" in out
    assert "sign in on SJC-2" in out
    assert f"[FAIL] last announce: FAILED at 14:56:00Z" in out
    assert body in out
    assert "resolved 0 of 1 roster peer(s)" in out
    assert f"{HOME[:12]}: HTTP 403: {body}" in out


def test_replay_home_doctor_names_the_undiscoverable_peer(monkeypatch, capsys):
    discovery = {
        "available": True, "refusal": None,
        "state": {"cred": {"state": "active", "detail": ""},
                  "announce": {"at": INCIDENT_START, "ok": True, "addrs": []},
                  "lookup": {"at": INCIDENT_START, "ok": True, "resolved": 0, "of": 1,
                             "errors": {}}},
        "undiscoverable": _home_undiscoverable(),
        "paused_peers": {SJC2: {"text": "SJC-2 not discoverable since 14:56Z",
                                "reason": "unknown"}},
    }
    reply = _replayed_status("BLOCKED:peer-undiscoverable",
                             "SJC-2 not discoverable since 14:56Z", discovery)
    monkeypatch.setattr(fleet_doctor, "_api_get", lambda base, path, token: (reply, None))
    report: dict = {}
    fleet_doctor.check_verdict(report, "https://localhost:8080", None)
    fleet_doctor.check_discovery(report)
    out = capsys.readouterr().out
    assert "VERDICT: BLOCKED:peer-undiscoverable" in out
    assert "[FAIL] peer: SJC-2 not discoverable since 14:56Z (17 miss(es))" in out
    assert "[WARN] last lookup: ok at 14:56:00Z" in out  # 0 of 1 resolved


def test_doctor_says_unknown_when_the_dashboard_cannot_be_asked(monkeypatch, capsys):
    monkeypatch.setattr(fleet_doctor, "_api_get",
                        lambda base, path, token: (None, "HTTP 401 from https://x"))
    computed = []
    monkeypatch.setattr(fleet_verdict, "compute_verdict",
                        lambda org=None: computed.append(org) or {"top_line": "STALE-CODE"})
    report: dict = {}
    fleet_doctor.check_verdict(report, "https://x", None)
    fleet_doctor.check_discovery(report)
    out = capsys.readouterr().out
    assert "VERDICT: UNKNOWN -- could not ask the running dashboard: HTTP 401" in out
    assert "STALE-CODE" not in out and computed == []  # no partial local verdict
    assert "[WARN] discovery: UNKNOWN -- HTTP 401" in out


# ── Home's watcher, end to end on this side of the relay ────────────────────


def _real_scheduler(tmp_path):
    from tools.graph.db import GraphDB
    from tools.network.fleet_sync_scheduler import FleetSyncRuntimeConfig, FleetSyncScheduler

    key = KeyPair.generate()
    path = tmp_path / "home.db"
    db = GraphDB(path)
    try:
        db.activate_fleet_sync_writers(key.public_hex)
    finally:
        db.close()
    return FleetSyncScheduler(FleetSyncRuntimeConfig(
        machine_key=key, personal_root_pub=KeyPair.generate().public_hex,
        roster_entries=lambda: (), peer_addresses=lambda: {},
        personal_db_path=path, poll_interval=0.03,
        min_backoff=0.01, max_backoff=0.05, connect_timeout=1.0,
    ))


def test_tick_asks_only_undiscoverable_peers_notifies_once_then_cancels(
    registry, tmp_path, monkeypatch,
):
    """The real watcher, scheduler record and Web Push store; only the relay
    round trip is replaced, and it answers what SJC-2's own dashboard says
    with a registry 403 (its real discovery_summary over a real refusal)."""
    import asyncio
    import sqlite3

    from tools.dashboard import remote_api, web_push
    from tools.dashboard.tests.test_web_push import _enroll
    from tools.network import fleet_sync_scheduler as fss

    # SJC-2's side: its expired cert is refused by the real registry, and its
    # /api/machine/status carries the summary of that refusal.
    client, root = registry
    key, cert = _machine(root, expired=True)
    sjc2_cache = _cache(client, key, cert, [key.public_hex, HOME])
    sjc2_cache.peers()
    monkeypatch.setattr(fleet_verdict, "_local_discovery_state", sjc2_cache.discovery_state)
    sjc2_status = {"discovery": fleet_verdict.discovery_summary(), "machine_pub": SJC2}
    assert sjc2_status["discovery"]["refusal"]["http_status"] == 403

    asked = []

    async def relay(target, method, path, body=None, *, query="", timeout=0):
        asked.append((target[1], path))
        return 200, sjc2_status, {"ok": True}

    monkeypatch.setattr(remote_api, "call_json", relay)

    # Home's side: the real scheduler records SJC-2 undiscoverable 49 minutes
    # ago; a second peer has an address and must not be asked.
    other = "6" * 64
    scheduler = _real_scheduler(tmp_path)
    first_miss = time.time() - 49 * 60
    with monkeypatch.context() as m:
        m.setattr(fss.time, "time", lambda: first_miss)
        scheduler._resolve_peers({SJC2: None, other: None}, {other: ["ws://x:1"]}, 0.0)
    monkeypatch.setattr(fss.dashboard_fleet_sync_service, "_scheduler", scheduler)
    monkeypatch.setattr(fleet_pause_watch, "_remote", {})

    db_path = tmp_path / "web-push.db"
    monkeypatch.setattr(web_push, "DB_PATH", db_path)
    monkeypatch.setattr(web_push, "VAPID_DIR", tmp_path / "web-push-keys")
    web_push._vapid.clear()
    monkeypatch.setattr(web_push, "_stable_owner_id", lambda: "a" * 64)
    web_push.init_db()
    _enroll()

    def events():
        connection = sqlite3.connect(db_path)
        connection.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in connection.execute(
                "SELECT e.event_id, e.detail, e.canceled_at, "
                "(SELECT COUNT(*) FROM web_push_outbox o WHERE o.event_id=e.event_id) AS queued "
                "FROM web_push_attention_events e WHERE e.attention_class=?",
                (web_push.FLEET_SYNC_PAUSED,))]
        finally:
            connection.close()

    paused = asyncio.run(fleet_pause_watch.tick())
    asyncio.run(fleet_pause_watch.tick())  # the next poll: same pause, same reason
    assert asked == [(SJC2, "/api/machine/status")] * 2
    label = paused[SJC2]["label"]
    [event] = events()
    assert event["event_id"] == paused[SJC2]["event_id"]
    assert event["detail"] == f"{label} synchronization paused — sign in on {label}"
    assert event["queued"] == 1 and event["canceled_at"] is None

    # SJC-2 discovered again: nobody is asked and the open event is cancelled.
    scheduler._resolve_peers({SJC2: None, other: None},
                             {SJC2: ["ws://y:1"], other: ["ws://x:1"]}, 1.0)
    asked.clear()
    assert asyncio.run(fleet_pause_watch.tick()) == {}
    assert asked == []
    [event] = events()
    assert event["canceled_at"] is not None
    assert fleet_pause_watch.remote_reasons() == {}


def test_fleet_status_answers_only_global_operator_authority(monkeypatch):
    """The in-container doctor carries the host bearer, not a browser cookie;
    /api/fleet/status answers it like the other operator-only APIs, and
    refuses everyone else before computing anything (R1). The decision is
    the real require_global_api_authority over the real identity middleware."""
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    from tools.dashboard import api_auth, fleet_enrollment_routes as fer, unlock_routes

    def bearer(request):
        identity = {"Bearer host": ("host-local", None),
                    "Bearer org-a": ("agent-a", "org-a")}.get(
            request.headers.get("authorization", ""))
        if identity is not None:
            return identity, None
        return None, JSONResponse({"error": "invalid bearer"}, status_code=401)

    computed = []
    monkeypatch.setattr(fleet_verdict, "compute_verdict",
                        lambda org=None: computed.append(org) or {"top_line": "SYNCED-OK"})
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    app = Starlette(
        routes=[Route("/api/fleet/status", fer.fleet_status)],
        middleware=[Middleware(
            api_auth.ApiIdentityMiddleware, authenticate_bearer=bearer,
            verify_cookie=lambda value: {"sid": "b"} if value == "ok" else None,
            cookie_name="sess",
        )],
    )
    with TestClient(app) as client:
        assert client.get("/api/fleet/status").status_code == 401
        assert client.get("/api/fleet/status",
                          headers={"Authorization": "Bearer org-a"}).status_code == 403
        assert computed == []
        host = client.get("/api/fleet/status", headers={"Authorization": "Bearer host"})
        assert host.status_code == 200 and host.json()["top_line"] == "SYNCED-OK"
        browser = client.get("/api/fleet/status", cookies={"sess": "ok"})
        assert browser.status_code == 200


def test_a_peer_on_code_from_before_the_discovery_field_is_reason_unknown(monkeypatch):
    """Machines are deployed one at a time: a reachable peer whose status
    reply has no ``discovery`` field reports no refusal (reason unknown)
    instead of ending the watcher with a KeyError."""
    import asyncio

    from tools.dashboard import fleet_machines

    async def older_peer(pub, timeout):
        return {"ok": True, "result": {"machine": "SJC-2"}}

    monkeypatch.setattr(fleet_machines, "remote_status", older_peer)
    answer = asyncio.run(fleet_pause_watch._ask("571d62ab69c5" + "0" * 52))
    assert answer["ok"] is True and answer["refusal"] is None
