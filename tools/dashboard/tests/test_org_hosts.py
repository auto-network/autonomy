"""The Hosts screen's server side (auto-vqd76, design 3ccb4b19): each host of
an organization classified into one state from its status reply, its rows,
and the claim its Remove revokes (graph://eb245082-b76 L4)."""

from __future__ import annotations

import asyncio

import pytest

from tools.dashboard import fleet_machines

SMALL = {"vcpu": 16, "mem_mib": 16384}
LARGE = {"vcpu": 32, "mem_mib": 32768}
RES = {"cpus": 128, "load_1m": 0.49, "ram_total_gb": 125.6, "ram_free_gb": 87.9,
       "disk_total_gb": 1612.0, "disk_free_gb": 1611.9}


def status(small_ok, small_check=None, large_ok=True, active=2):
    """A host's GET /api/machine/status reply, as the host service answers
    it (session_api.SessionService.status)."""
    return {"v": 1, "ok": True, "result": {
        "machine_pub": "c3" * 32, "active": active, "live_sessions": active, "resources": RES,
        "firecracker": {"machine_types": [SMALL, LARGE], "admits": [
            {**SMALL, "ok": small_ok, "check": small_check},
            {**LARGE, "ok": large_ok, "check": None if large_ok else "memory"}],
            "usage": {"vms": active}}}}


def test_a_host_that_admits_its_first_machine_type_is_ready():
    assert fleet_machines.host_state(status(True, large_ok=False)) == {
        "state": "ready", "since": None, "check": None, "reason": None}


def test_a_host_that_refuses_it_is_full_and_names_the_check():
    assert fleet_machines.host_state(status(False, "memory")) == {
        "state": "full", "since": None, "check": "memory", "reason": None}


@pytest.mark.parametrize("refusal", ["session-control-not-granted", "peer-scope-missing"])
def test_a_host_reachable_but_refusing_is_not_serving_with_its_code(refusal):
    reply = {"v": 1, "ok": False, "refusal": refusal, "detail": "why", "at": "peer"}
    assert fleet_machines.host_state(reply) == {
        "state": "not_serving", "since": None, "check": None, "reason": refusal}


@pytest.mark.parametrize("refusal", ["destination-slot-absent", "reply-timeout"])
def test_a_host_that_does_not_answer_is_offline(refusal):
    reply = {"v": 1, "ok": False, "refusal": refusal}
    assert fleet_machines.host_state(reply) == {
        "state": "offline", "since": None, "check": None, "reason": None}


def test_rows_are_one_per_host_asked_in_their_organization(monkeypatch):
    hosts = [
        {"org": "boatlore", "persona_pub": "d3" * 32, "machine_pub": "c3" * 32,
         "machine_id": "a3" * 32, "invite_id": "i3", "claim_id": "e3" * 32},
        {"org": "boatlore", "persona_pub": "d4" * 32, "machine_pub": "c4" * 32,
         "machine_id": "a4" * 32, "invite_id": "i4", "claim_id": "e4" * 32},
    ]
    asked = []

    async def ask(pub, *, now=None, target=None):
        asked.append((pub, target))
        return (status(False, "cpu", active=4) if pub == "c3" * 32
                else {"v": 1, "ok": False, "refusal": "destination-slot-absent"})

    monkeypatch.setattr(fleet_machines, "org_hosts", lambda orgs=None: hosts if orgs == ["boatlore"] else [])
    monkeypatch.setattr(fleet_machines, "host_labels", lambda org: {"i3": "SJC-3", "i4": "SJC-4"})
    monkeypatch.setattr(fleet_machines, "_ask", ask)
    rows = asyncio.run(fleet_machines.org_host_rows("boatlore"))
    assert rows == [
        {"label": "SJC-3", "claim_id": "e3" * 32, "state": "full", "since": None, "check": "cpu",
         "reason": None, "resources": RES, "vms": 4},
        {"label": "SJC-4", "claim_id": "e4" * 32, "state": "offline", "since": None,
         "check": None, "reason": None, "resources": None, "vms": None},
    ]
    assert [(pub, target[0], target[1]) for pub, target in asked] == [
        ("c3" * 32, "org", {"org": "boatlore", "persona_pub": "d3" * 32, "machine_pub": "c3" * 32}),
        ("c4" * 32, "org", {"org": "boatlore", "persona_pub": "d4" * 32, "machine_pub": "c4" * 32})]


def test_a_host_names_its_own_claim_the_revoke_that_removes_it_targets(monkeypatch):
    from tools.dashboard import org_authority, org_sync_channels
    from tools.fleet.hostsvc import join
    from tools.network.ledger.fold import MemberView

    view = MemberView(persona="d3" * 32, current_key="d3" * 32, roles=("host",), sponsor="7c" * 32,
                      claim_id="e3" * 32, invite_id="i3",
                      profile={"kind": join.PROFILE_KIND, "serving_pub": "c3" * 32,
                               "machine_id": "a3" * 32})
    monkeypatch.setattr(org_sync_channels, "provider", lambda: (lambda: {"boatlore": None}))
    monkeypatch.setattr(org_authority, "hosts", lambda slug: [view])
    assert fleet_machines.org_hosts(["boatlore"]) == [{
        "org": "boatlore", "persona_pub": "d3" * 32, "machine_pub": "c3" * 32,
        "machine_id": "a3" * 32, "invite_id": "i3", "claim_id": "e3" * 32}]


def test_a_hosts_usage_is_asked_in_the_organization_that_lists_it(monkeypatch):
    """auto-6ojyn: the host answers its usage for the calling organization;
    a host that organization's fold does not list is not called."""
    from tools.dashboard import remote_api

    host = {"org": "boatlore", "persona_pub": "d3" * 32, "machine_pub": "c3" * 32,
            "machine_id": "a3" * 32, "invite_id": "i3", "claim_id": "e3" * 32}
    called = []

    async def call_json(target, method, path, body=None, **kw):
        called.append((target, method, path))
        return 200, {"sessions": [], "other_orgs": {"sessions": 2}}, {"ok": True}

    monkeypatch.setattr(fleet_machines, "org_hosts", lambda orgs=None: [host] if orgs == ["boatlore"] else [])
    monkeypatch.setattr(remote_api, "call_json", call_json)
    assert asyncio.run(fleet_machines.org_host_usage("boatlore", "c3" * 32)) == (
        200, {"sessions": [], "other_orgs": {"sessions": 2}})
    assert called == [(("org", {"org": "boatlore", "persona_pub": "d3" * 32, "machine_pub": "c3" * 32}),
                       "GET", "/api/machine/usage")]
    assert asyncio.run(fleet_machines.org_host_usage("other", "c3" * 32))[0] == 404
    assert len(called) == 1
