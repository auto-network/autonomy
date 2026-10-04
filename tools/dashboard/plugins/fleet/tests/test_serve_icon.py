"""The Service icon on a session that an active published link serves."""
from __future__ import annotations

import asyncio
import importlib
import socket
import types

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugin_api.session_contributions import normalize_descriptor
from tools.dashboard.plugins.fleet.entrypoints import serve_icon
from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.serve_zone import SERVE_BASE_DOMAIN
from tools.graph.schemas.service_target import DASHBOARD_ACCESS_MODE


RESERVATIONS = "autonomy.network.namespace-reservation"
TARGETS = "autonomy.network.service-target"
ACTIVE = "11111111-1111-4111-8111-111111111111"
ACTIVE_2 = "44444444-4444-4444-8444-444444444444"
PAUSED = "22222222-2222-4222-8222-222222222222"
RELEASED = "33333333-3333-4333-8333-333333333333"
DASHBOARD = "55555555-5555-4555-8555-555555555555"
OPERATOR = types.SimpleNamespace(global_authority=True)
AGENT = types.SimpleNamespace(global_authority=False)
STAMP = "2026-08-30T12:00:00.000Z"
LOCAL_MACHINE = "aa" * 32
OTHER_MACHINE = "cc" * 32


def _reservation(state: str, app_label: str) -> dict:
    payload = {
        "persona_pub": "00" * 32, "persona_label": "persona-66687aadf862bd776c8f",
        "app_label": app_label, "state": state, "created_at": STAMP, "updated_at": STAMP,
    }
    if state == "released":
        payload["released_at"] = STAMP
    return payload


def _target(session_id: str | None, kind: str = "session", machine_id: str = LOCAL_MACHINE) -> dict:
    payload = {
        "machine_id": machine_id, "container_id": "bb" * 32, "port": 8000,
        "created_at": STAMP, "updated_at": STAMP, "kind": kind,
    }
    if session_id is not None:
        payload["session_id"] = session_id
    else:
        payload["access_mode"] = DASHBOARD_ACCESS_MODE
    return payload


@pytest.fixture
def org(tmp_path, monkeypatch):
    GraphDB.close_all_pooled()
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    GraphDB.create_org_db("personal", type_="personal", path=orgs / "personal.db").close()
    GraphDB.create_org_db("acme", type_="shared", path=orgs / "acme.db").close()
    GraphDB.close_all_pooled()
    importlib.import_module("tools.graph.schemas.namespace_reservation")
    importlib.import_module("tools.graph.schemas.service_target")

    for key, state, label in (
        (ACTIVE, "active", "port-8000"), (ACTIVE_2, "active", "docs"),
        (PAUSED, "paused", "paused-app"), (RELEASED, "released", "released-app"),
        (DASHBOARD, "active", "dash"),
    ):
        settings_ops.upsert_by_key(RESERVATIONS, 1, key, _reservation(state, label), org="acme")
    for key, session_id, kind in (
        (ACTIVE, "session-a", "session"), (ACTIVE_2, "session-a", "session"),
        (PAUSED, "session-b", "session"), (RELEASED, "session-b", "session"),
        (DASHBOARD, None, "dashboard"),
    ):
        settings_ops.upsert_by_key(TARGETS, 2, key, _target(session_id, kind), org="acme")

    sessions = {name: {"tmux_name": name, "type": "container", "project": "acme"}
                for name in ("session-a", "session-b", "session-c")}
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: sessions.get(name))
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: OPERATOR)
    monkeypatch.setattr(serve_icon, "_known_bindings", {})

    def no_network(*args, **kwargs):
        raise AssertionError("the serve icon must never touch the network")

    monkeypatch.setattr(socket, "create_connection", no_network)
    service = importlib.import_module("tools.dashboard.service_publication")
    monkeypatch.setattr(service, "_probe_tcp", no_network)
    monkeypatch.setattr(service, "_inspect_session_container", no_network)
    monkeypatch.setattr(service, "_read_local_machine_id", lambda: LOCAL_MACHINE)
    yield service
    GraphDB.close_all_pooled()


def test_operator_sees_one_icon_per_active_session_link(org, monkeypatch):
    rows = serve_icon.session_contributions(["session-a", "session-b", "session-c", "ghost"], None)

    assert rows["session-b"] == [], "paused and released links show no icon"
    assert rows["session-c"] == [] and rows["ghost"] == []
    by_href = {row["href"]: row for row in rows["session-a"]}
    assert set(by_href) == {
        f"/api/plugins/fleet/serve/{ACTIVE}/open?org=acme",
        f"/api/plugins/fleet/serve/{ACTIVE_2}/open?org=acme",
    }
    first = by_href[f"/api/plugins/fleet/serve/{ACTIVE}/open?org=acme"]
    second = by_href[f"/api/plugins/fleet/serve/{ACTIVE_2}/open?org=acme"]
    assert first["label"] == "Serving" and first["new_tab"] and first["hard_reload"]
    # One state only: the icon claims publication, never live serving.
    assert first["title"] == f"Published at port-8000.persona-66687aadf862bd776c8f.{SERVE_BASE_DOMAIN}"
    assert first["accent"] == second["accent"] == "#34d399"
    assert first["id"] != second["id"]
    for row in rows["session-a"]:
        normalized = normalize_descriptor("fleet", "session-a", row)
        assert normalized is not None and normalized["new_tab"] is True


def test_links_bound_on_another_machine_show_no_icon(org, monkeypatch):
    settings_ops.upsert_by_key(
        TARGETS, 2, ACTIVE, _target("session-a", machine_id=OTHER_MACHINE), org="acme",
    )
    rows = serve_icon.session_contributions(["session-a"], None)
    assert [row["href"] for row in rows["session-a"]] == [
        f"/api/plugins/fleet/serve/{ACTIVE_2}/open?org=acme",
    ]


def test_a_machine_that_cannot_identify_itself_claims_nothing(org, monkeypatch):
    monkeypatch.setattr(org, "_read_local_machine_id", lambda: None)
    assert serve_icon.session_contributions(["session-a"], None) == {"session-a": []}


def test_agent_principal_sees_nothing(org, monkeypatch):
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: AGENT)
    assert serve_icon.session_contributions(["session-a"], None) == {"session-a": []}


def test_lookup_never_reads_a_whole_set(org, monkeypatch):
    real = settings_ops.read_set
    calls = []

    def spy(set_id, **kwargs):
        calls.append((set_id, kwargs.get("where_payload"), kwargs.get("key_equals")))
        return real(set_id, **kwargs)

    monkeypatch.setattr(settings_ops, "read_set", spy)
    serve_icon.session_contributions(["session-a", "session-b"], None)
    assert calls, "the lookup reads Settings through read_set"
    for set_id, where, key in calls:
        assert where is not None or key is not None, f"unfiltered read of {set_id}"


def test_open_redirects_operator_to_the_origin_only_when_active(org, monkeypatch):
    refused = JSONResponse({"error": "operator only"}, status_code=403)
    authority = {"refusal": None}
    monkeypatch.setattr(api_auth, "require_global_api_authority",
                        lambda request: authority["refusal"])
    client = TestClient(Starlette(routes=[
        Route(serve_icon.SERVE_OPEN_PATH, serve_icon.open_served, methods=["GET"]),
    ]))

    response = client.get(f"/api/plugins/fleet/serve/{ACTIVE}/open?org=acme",
                          follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == (
        f"https://port-8000.persona-66687aadf862bd776c8f.{SERVE_BASE_DOMAIN}"
    )
    for path in (f"/api/plugins/fleet/serve/{PAUSED}/open?org=acme",
                 f"/api/plugins/fleet/serve/{ACTIVE}/open",
                 "/api/plugins/fleet/serve/not-a-uuid/open?org=acme"):
        assert client.get(path, follow_redirects=False).status_code == 404

    authority["refusal"] = refused
    assert client.get(f"/api/plugins/fleet/serve/{ACTIVE}/open?org=acme",
                      follow_redirects=False).status_code == 403


def test_binding_changes_push_a_refresh_to_both_sessions(org, monkeypatch):
    events: asyncio.Queue = asyncio.Queue()
    sent = []

    class Bus:
        def subscribe(self, client_id=None):
            return events

        def unsubscribe(self, queue):
            pass

        async def broadcast(self, topic, data, dedup=True):
            sent.append((topic, data["session_id"]))

    bus_module = importlib.import_module("tools.dashboard.event_bus")
    monkeypatch.setattr(bus_module, "event_bus", Bus())
    serve_icon.session_contributions(["session-a"], None)   # the icon was shown

    async def scenario():
        task = asyncio.create_task(serve_icon._refresh_on_changes())
        # Rebind ACTIVE from session-a to session-c: both must refresh.
        settings_ops.upsert_by_key(TARGETS, 2, ACTIVE, _target("session-c"), org="acme")
        events.put_nowait(("setting.changed", {"set_id": TARGETS, "key": ACTIVE, "org": "acme"}, 1))
        events.put_nowait(("session:registry", {}, 2))        # irrelevant topics are ignored
        events.put_nowait(("setting.changed", {"set_id": "other.set", "key": ACTIVE, "org": "acme"}, 3))
        for _ in range(50):
            if len(sent) >= 2:
                break
            await asyncio.sleep(0.02)
        snapshot = sorted(sent)
        sent.clear()
        # Unbind: the session that held it refreshes from the remembered binding.
        member = settings_ops.read_set_key(TARGETS, ACTIVE, org="acme", peers=[])
        settings_ops.remove_setting(member["id"], org="acme")
        events.put_nowait(("setting.changed", {"set_id": TARGETS, "key": ACTIVE, "org": "acme"}, 4))
        for _ in range(50):
            if sent:
                break
            await asyncio.sleep(0.02)
        task.cancel()
        return snapshot

    rebound = asyncio.run(scenario())
    assert rebound == [("session-contributions", "session-a"), ("session-contributions", "session-c")]
    assert sent == [("session-contributions", "session-c")]


def test_globe_refresh_imports_the_event_bus_singleton(monkeypatch):
    """The browser globe's push used the event_bus module, whose missing
    ``broadcast`` was swallowed; it must reach the singleton."""
    from tools.dashboard.plugins.browser.entrypoints import api as browser_api

    sent = []

    class Bus:
        async def broadcast(self, topic, data, dedup=True):
            sent.append((topic, data))

    bus_module = importlib.import_module("tools.dashboard.event_bus")
    monkeypatch.setattr(bus_module, "event_bus", Bus())
    asyncio.run(browser_api._refresh_session_icon("auto-one"))
    assert sent == [("session-contributions", {"session_id": "auto-one"})]
