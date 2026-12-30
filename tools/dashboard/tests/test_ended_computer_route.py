"""Removing a computer tells the person's organizations: the page derives the
key it showed there, the server hands out the record, the persona signs it in
the page's own code, and the server stores it."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import ended_in_organizations, fleet_enrollment_routes, org_sync_channels, unlock_routes
from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.network import machine_boot, org_member_channel
from tools.network.fleet_sync.tests.test_ended_computer import ORG, Shed
from tools.network.idkit import derive_persona
from tools.network.idkit.persona import derive_serving_machine_key
from tools.network.settingskit import authority

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH")
DRIVER = Path(__file__).parent / "node_programs" / "ended_computer_driver.mjs"
ROUTE, SEED, LOST = "/api/fleet/machines/ended", bytes(range(32)), "ab" * 32


def page(*answers, store=False) -> dict:
    out = subprocess.run(["node", str(DRIVER), json.dumps(
        {"seed": SEED.hex(), "machine_id": LOST, "answers": answers, "store": store})],
        capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.fixture
def server(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    shed = Shed(tmp_path, monkeypatch, person=lambda genesis: derive_persona(SEED, genesis))
    shed.at(shed.home, shed.ann)
    monkeypatch.setattr(unlock_routes, "session_from_request", lambda _r: object())
    monkeypatch.setattr(machine_boot, "machine_id", lambda org=None: "ef" * 32)
    monkeypatch.setattr(org_sync_channels, "sync_org_targets", lambda: [
        {"scope": ORG, "genesis_id": shed.sim.genesis_id, "persona_pub": shed.ann.public_hex, "org_uuid": "u"}])
    monkeypatch.setattr(org_sync_channels, "provider", lambda *a: lambda: {ORG: shed.home.channel})
    with TestClient(Starlette(routes=fleet_enrollment_routes.ROUTES)) as client:
        client.shed = shed
        client.key = derive_serving_machine_key(SEED, shed.sim.genesis_id, LOST).public_hex
        client.ended = lambda: org_member_channel.ended_computer(shed.home.alpha, client.key, shed.ann.public_hex)
        yield client
    authority.forget(); GraphDB.close_all_pooled()


def test_the_page_signs_the_key_the_lost_computer_showed_and_the_server_keeps_it(server):
    organizations = server.post(ROUTE, json={}).json()
    keys = page(organizations)["asked"][1][1]
    assert keys == {"machine_id": LOST, "keys": {ORG: server.key}}
    asked = server.post(ROUTE, json=keys).json()
    assert asked["failed"] == {} and asked["done"] == [] and not server.ended()
    signed = page(organizations, asked)["prepared"]
    assert signed["failed"] == {}
    body = {"signed": [{k: item[k] for k in ("setting_id", "signature")} for item in signed["signed"]]}
    assert server.post(ROUTE, json=body).json() == {"ok": True, "done": [ORG], "failed": {}}
    assert server.ended() and ended_in_organizations.untold(LOST) == []
    assert ended_in_organizations.untold("cd" * 32) == [ORG]
    assert server.post(ROUTE, json=keys).json()["done"] == [ORG]        # said once, for good
    assert server.post(ROUTE, json=body).status_code == 400             # and a signature is used once


def test_what_was_not_said_is_named(server):
    organizations = server.post(ROUTE, json={}).json()
    own = server.shed.home.channel.machine_pub
    assert ORG in server.post(ROUTE, json={"machine_id": LOST, "keys": {ORG: own}}).json()["failed"]
    assert "elsewhere" in server.post(ROUTE, json={"machine_id": LOST, "keys": {"elsewhere": server.key}}).json()["failed"]
    assert page({"ok": False, "error": "no"})["prepared"] == {"signed": [], "failed": {"*": "no"}}
    asked = server.post(ROUTE, json={"machine_id": LOST, "keys": {ORG: server.key}}).json()
    assert page(organizations, asked, {"ok": False, "error": "gone"}, store=True)["failed"] == {ORG: "gone"}
    # A record for another key than the one derived is not signed.
    asked["sign"][0]["record"]["key"] = own
    assert page(organizations, asked)["prepared"]["signed"] == []
    assert not server.ended() and ended_in_organizations.untold(LOST) == [ORG]
    ended_in_organizations._keep(LOST, server.shed.sim.genesis_id, server.key)      # a note alone is no word
    assert ended_in_organizations.untold(LOST) == [ORG]


def test_only_the_operator_asks(server, monkeypatch):
    monkeypatch.setattr(unlock_routes, "session_from_request", lambda _r: None)
    assert server.post(ROUTE, json={}).status_code in (401, 403)
