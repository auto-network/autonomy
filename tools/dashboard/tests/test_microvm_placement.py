"""Placement of a microvm launch among the Firecracker hosts
(graph://11b8d0f1-4b0 §6.3, §7 row 1, §10.2; auto-4htph, D2 server half).

The member picks a machine type, never a host. Placement keeps the hosts
whose live status admits it, tries them round-robin, the next on a refusal;
when none takes it, the launch is refused with every host's refusal and
check, and the row the attempts wrote is FAILED (P7).

launch_on_host (lane 2, tools/dashboard/microvm_launch.py) is played by a
fake that records each attempt and writes the session row first, as the
real one does.
"""

from __future__ import annotations

import asyncio
import json
import sys
import types

import pytest

from tools.dashboard import fleet_machines, microvm_placement, session_presence
from tools.dashboard.dao import dashboard_db
from tools.dashboard.session_lifecycle_worker import STATE_AUTHORITY

HOME = "a0" * 32
SJC2 = "b2" * 32
H3 = "c3" * 32
H4 = "c4" * 32
SMALL = {"vcpu": 16, "mem_mib": 16384}
LARGE = {"vcpu": 32, "mem_mib": 32768}
TYPES = [SMALL, LARGE]


def _fc(admits_small=True, admits_large=True, check="memory"):
    return {"machine_types": TYPES,
            "admits": [{**SMALL, "ok": admits_small, "check": None if admits_small else check},
                       {**LARGE, "ok": admits_large, "check": None if admits_large else check}],
            "usage": {}}


def _host(pub, org="autonomy"):
    """An organization host's target as fleet_machines.org_hosts gives it."""
    return {"org": org, "persona_pub": "d" + pub[1:], "machine_pub": pub}


def _targets(h3=None, h4=None):
    return [
        {"machine_pub": HOME, "label": "Home", "local": True, "reachable": True},
        {"machine_pub": SJC2, "label": "SJC-2", "local": False, "reachable": True},
        {"machine_pub": H3, "label": "SJC-3", "local": False, "reachable": True,
         "org": "autonomy", "host": _host(H3), "firecracker": h3 or _fc()},
        {"machine_pub": H4, "label": "SJC-4", "local": False, "reachable": True,
         "org": "autonomy", "host": _host(H4), "firecracker": h4 or _fc(admits_large=False)},
    ]


class Hosts:
    """launch_on_host, scripted per host: an answer, or accept (202)."""

    def __init__(self, monkeypatch, answers: dict | None = None):
        self.answers = answers or {}
        self.attempts: list[dict] = []
        self.discarded: list[str] = []
        from tools.dashboard.microvm_launch import LOST_REPLY

        module = types.ModuleType("tools.dashboard.microvm_launch")
        module.LOST_REPLY = LOST_REPLY          # the real one: what a lost reply is
        module.launch_on_host = self.launch_on_host
        module.discard_launch_secrets = self.discarded.append
        monkeypatch.setitem(sys.modules, "tools.dashboard.microvm_launch", module)
        import tools.dashboard as pkg
        monkeypatch.setattr(pkg, "microvm_launch", module, raising=False)

    async def launch_on_host(self, request, launch, target, size, host_folders=None):
        host = target["machine_pub"]
        self.attempts.append({"host": host, "target": target, **launch, "size": size})
        if dashboard_db.get_session(launch["session"]) is None:
            dashboard_db.insert_session(tmux_name=launch["session"], session_type="container",
                                        project=launch["project"], state="LAUNCHING")
        dashboard_db.set_session_placement(launch["session"], backend="microvm",
                                           host_machine_pub=host, grant_id=f"g-{host[:4]}")
        answer = self.answers.get(host)
        if answer is None:
            return 202, {"tmux_name": launch["session"], "vm_state": "ALLOCATED"}, {"ok": True}
        return answer


@pytest.fixture
def db(tmp_path, monkeypatch):
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None
    dashboard_db.init_db(tmp_path / "dashboard.db")
    monkeypatch.setattr(STATE_AUTHORITY, "_on_transition", None)
    monkeypatch.setattr(session_presence, "local_machine",
                        lambda: session_presence.LocalMachine(HOME, "machine-home"))
    monkeypatch.setattr(microvm_placement, "_next", {})
    forgot = []
    monkeypatch.setattr(fleet_machines, "forget", lambda pub: forgot.append(pub))
    from types import SimpleNamespace

    from agents import workspace_settings
    from tools.dashboard import session_monitor as sm

    workspaces = {"autonomy-developer": SimpleNamespace(mounts={}, id="autonomy-developer",
                                                        harness="claude",
                                                        graph_project="autonomy")}

    def get_workspace(name):
        return workspaces[name]

    monkeypatch.setattr(workspace_settings, "get_workspace", get_workspace)
    monitor = sm.SessionMonitor()
    monitor._event_bus = None
    monkeypatch.setattr(sm, "session_monitor", monitor)
    yield forgot
    if dashboard_db._conn is not None:
        dashboard_db._conn.close()
    dashboard_db._conn = None


def _status(monkeypatch, targets):
    async def launch_targets(org=None):
        return targets
    monkeypatch.setattr(fleet_machines, "launch_targets", launch_targets)


def _place(size, **launch):
    return asyncio.run(microvm_placement.place(None, {"project": "autonomy-developer", **launch},
                                               size))


def _at_capacity(check="memory", **measured):
    """The host's capacity refusal, as contract H shapes it."""
    return 409, {"error": f"short of {check}", "refusal": "host-at-capacity", "check": check,
                 "measured": measured}, {"ok": True}


def test_a_launch_lands_on_a_host_that_admits_its_type(db, monkeypatch):
    _status(monkeypatch, _targets())
    hosts = Hosts(monkeypatch)
    status, body = _place(LARGE)
    assert status == 202
    assert [a["host"] for a in hosts.attempts] == [H3]      # SJC-4 does not admit 32/32
    assert body["machine_pub"] == H3 and body["backend"] == "microvm"
    assert body["tmux_name"] == hosts.attempts[0]["session"]
    assert dashboard_db.get_session(body["tmux_name"])["state"] == "LAUNCHING"


def test_launches_go_round_robin_among_admitting_hosts(db, monkeypatch):
    _status(monkeypatch, _targets())
    hosts = Hosts(monkeypatch)
    for _ in range(3):
        _place(SMALL)
    assert [a["host"] for a in hosts.attempts] == [H3, H4, H3]


def test_a_refusal_moves_to_the_next_host_with_the_same_session(db, monkeypatch):
    forgot = db
    _status(monkeypatch, _targets(h4=_fc()))
    hosts = Hosts(monkeypatch, {H3: _at_capacity("memory", mem_available_min_15m_mib=14400)})
    status, body = _place(LARGE)
    assert status == 202 and body["machine_pub"] == H4
    first, second = hosts.attempts
    assert (first["host"], second["host"]) == (H3, H4)
    assert first["session"] == second["session"]
    assert first["operation_id"] != second["operation_id"]      # one per host
    assert forgot == [H3]


def test_no_host_with_room_bounces_with_every_refusal_and_fails_the_row(db, monkeypatch):
    _status(monkeypatch, _targets())
    hosts = Hosts(monkeypatch, {H3: _at_capacity("cpu", load_15m=70.2, threads=64)})
    status, body = _place(LARGE, harness="claude")
    assert status == 409 and body["refusal"] == "no-host-has-room"
    assert body["size"] == LARGE
    assert [a["host"] for a in hosts.attempts] == [H3]
    by_host = {r["machine_pub"]: r for r in body["refusals"]}
    assert set(by_host) == {H3, H4}
    assert by_host[H3]["check"] == "cpu" and by_host[H3]["refusal"] == "host-at-capacity"
    assert by_host[H3]["measured"] == {"load_15m": 70.2, "threads": 64}
    assert by_host[H4]["check"] == "memory"                 # from its status, no attempt
    assert {r["label"] for r in body["refusals"]} == {"SJC-3", "SJC-4"}
    row = dashboard_db.get_session(body["tmux_name"])
    assert row["state"] == "FAILED"
    assert json.loads(row["lifecycle_detail"])["reason"] == \
        "no Firecracker host has room for 32 vCPU / 32 GB"
    assert hosts.discarded == [body["tmux_name"]]       # its opened secrets go


def test_an_unreachable_host_is_a_refusal_and_the_next_is_tried(db, monkeypatch):
    _status(monkeypatch, _targets(h4=_fc()))
    hosts = Hosts(monkeypatch, {H3: (None, None, {"ok": False, "refusal": "unreachable",
                                                  "detail": "no route"})})
    status, body = _place(SMALL)
    assert status == 202 and [a["host"] for a in hosts.attempts] == [H3, H4]


def test_when_status_admits_nowhere_nothing_is_attempted(db, monkeypatch):
    _status(monkeypatch, _targets(h3=_fc(admits_large=False, check="disk")))
    hosts = Hosts(monkeypatch)
    status, body = _place(LARGE)
    assert status == 409 and body["refusal"] == "no-host-has-room"
    assert hosts.attempts == []
    assert {r["check"] for r in body["refusals"]} == {"disk", "memory"}
    # The row was written first, so the card shows the failure (P7).
    assert dashboard_db.get_session(body["tmux_name"])["state"] == "FAILED"


def test_a_refusal_made_before_any_host_stops_placement(db, monkeypatch):
    _status(monkeypatch, _targets(h4=_fc()))
    hosts = Hosts(monkeypatch, {H3: (409, {"error": "clone unreadable",
                                           "refusal": "repo-bundle-refused", "at": "local"},
                                     {"v": 1, "ok": True})})
    status, body = _place(SMALL)
    assert status == 409 and body["refusal"] == "repo-bundle-refused"
    assert [a["host"] for a in hosts.attempts] == [H3]
    assert dashboard_db.get_session(body["tmux_name"])["state"] == "FAILED"
    assert hosts.discarded == [body["tmux_name"]]


def test_a_hosts_own_launch_refused_moves_to_the_next_host(db, monkeypatch):
    """Only ``at: local`` stops placement: the same code from a host is that
    host's answer."""
    _status(monkeypatch, _targets(h4=_fc()))
    hosts = Hosts(monkeypatch, {H3: (409, {"error": "image pull failed",
                                           "refusal": "launch-refused"}, {"ok": True})})
    status, body = _place(SMALL)
    assert status == 202 and body["machine_pub"] == H4
    assert [a["host"] for a in hosts.attempts] == [H3, H4]


def test_a_hosts_own_refusal_reaches_the_card_as_that_refusal(db, monkeypatch):
    """§7, register P7: "no host has room" only when every host was at
    capacity; an image or grant refusal is named (auto-4htph item 1)."""
    _status(monkeypatch, _targets(h4=_fc()))
    Hosts(monkeypatch, {
        H3: (409, {"error": "no golden for this image", "refusal": "image-unavailable"},
             {"ok": True}),
        H4: (403, {"error": "grant expired", "refusal": "grant-expired"}, {"ok": True})})
    status, body = _place(SMALL)
    assert status == 409 and body["refusal"] == "image-unavailable"
    reason = json.loads(dashboard_db.get_session(body["tmux_name"])["lifecycle_detail"])["reason"]
    assert "SJC-3: image-unavailable (no golden for this image)" in reason
    assert "SJC-4: grant-expired (grant expired)" in reason
    assert "has room" not in reason


def test_a_lost_reply_is_not_a_refusal_and_no_other_host_is_tried(db, monkeypatch):
    """§6.3: only a refusal moves on. The first host may have started the VM,
    so the row stays there for its events and reconcile (item 2, L9)."""
    forgot = db
    _status(monkeypatch, _targets(h4=_fc()))
    hosts = Hosts(monkeypatch, {H3: (None, None, {"ok": False, "refusal": "reply-timeout",
                                                  "at": "peer"})})
    status, body = _place(SMALL)
    assert status == 502 and body["refusal"] == "reply-timeout"
    assert [a["host"] for a in hosts.attempts] == [H3]
    assert body["machine_pub"] == H3
    row = dashboard_db.get_session(body["tmux_name"])
    assert row["state"] == "LAUNCHING" and row["host_machine_pub"] == H3
    assert hosts.discarded == [] and forgot == []


def test_the_row_is_written_before_any_work(db, monkeypatch):
    """Two creates in one second do not take the same name: the first one's
    row exists before its first host is asked (item 3)."""
    _status(monkeypatch, _targets())
    seen = {}

    class Recording(Hosts):
        async def launch_on_host(self, request, launch, host, size, host_folders=None):
            seen.setdefault(launch["session"], dashboard_db.get_session(launch["session"]))
            return await super().launch_on_host(request, launch, host, size)

    Recording(monkeypatch)
    monkeypatch.setattr(microvm_placement.time, "strftime", lambda fmt: "1120-031600")
    first = _place(SMALL)[1]["tmux_name"]
    second = _place(SMALL)[1]["tmux_name"]
    assert first != second
    assert seen[first] is not None and seen[first]["state"] == "LAUNCHING"


def test_an_unknown_workspace_writes_no_row(db, monkeypatch):
    _status(monkeypatch, _targets())
    hosts = Hosts(monkeypatch)
    status, body = _place(SMALL, project="no-such-workspace")
    assert status == 400 and body["refusal"] == "unknown-project"
    assert hosts.attempts == []


def test_a_repeated_create_is_read_from_the_hosts_own_field(db, monkeypatch):
    """The host's 202 for a repeated (grant, operation) or an already
    running VM, as session_api.SessionService.create shapes it."""
    _status(monkeypatch, _targets())
    Hosts(monkeypatch, {H3: (202, {"session": "x", "vm_state": "RUNNING", "vmid": "v1",
                                   "repeated": True}, {"ok": True})})
    status, body = _place(LARGE)
    assert status == 202 and body["repeated"] is True


def test_a_first_create_is_not_marked_repeated(db, monkeypatch):
    _status(monkeypatch, _targets())
    Hosts(monkeypatch, {H3: (202, {"session": "x", "vm_state": "BOOTING", "vmid": "v1"},
                             {"ok": True})})
    status, body = _place(LARGE)
    assert status == 202 and "repeated" not in body


def test_only_a_host_of_the_workspaces_organization_is_placed_on(db, monkeypatch):
    """auto-yhsbs.7: the pool is the hosts the workspace's organization's
    ledger admits. A roster machine that reports a Firecracker block, and a
    host of another organization (whose grant check would refuse), are not
    in it; the organization's own host is, called by its target."""
    targets = _targets()
    roster = {**targets[1], "firecracker": _fc()}             # no host role
    other = {**targets[3], "org": "elsewhere", "host": _host(H4, org="elsewhere")}
    _status(monkeypatch, [roster, other])
    hosts = Hosts(monkeypatch)
    assert _place(SMALL)[1]["refusal"] == "no-firecracker-host" and hosts.attempts == []
    _status(monkeypatch, [roster, other, targets[2]])
    status, _body = _place(SMALL)
    assert status == 202 and [a["target"] for a in hosts.attempts] == [_host(H3)]


def test_no_firecracker_host_and_an_unknown_type(db, monkeypatch):
    _status(monkeypatch, _targets()[:2])
    assert _place(SMALL)[1]["refusal"] == "no-firecracker-host"
    _status(monkeypatch, _targets())
    status, body = _place({"vcpu": 8, "mem_mib": 8192})
    assert status == 400 and body["refusal"] == "unknown-machine-type"


class _Ledger:
    """One organization's ledger, folded by the real fold: a host admitted
    with its claim profile (hostsvc join.profile), revocable."""

    def __init__(self, monkeypatch):
        from tools.dashboard import org_authority, org_sync_channels
        from tools.fleet.hostsvc import join
        from tools.network.idkit import KeyPair
        from tools.network.ledger.tests.conftest import Sim

        self.sim = Sim()
        self.sim.role_define(self.sim.root, "host", ["host:serve"])
        self.host = KeyPair.generate()
        self.invite = self.sim.invite(self.sim.root, "host", invite_key=self.host)
        self.claim = self.sim.claim(self.invite, self.host, self.host,
                                    profile=join.profile("e3" * 32, H3))
        # The same machine (machine id e3...) is also a host of a second
        # organization, under its serving key there (H4): one machine, two
        # organization identities.
        self.other = Sim()
        self.other.role_define(self.other.root, "host", ["host:serve"])
        other_host = KeyPair.generate()
        self.other_invite = self.other.invite(self.other.root, "host", invite_key=other_host)
        self.other.claim(self.other_invite, other_host, other_host,
                         profile=join.profile("e3" * 32, H4))
        folds = {"autonomy": self.sim.fold, "anchore": self.other.fold}
        monkeypatch.setattr(org_authority, "_fold_at", lambda org, at_head: folds[org]())
        monkeypatch.setattr(org_sync_channels, "provider",
                            lambda: lambda: {"autonomy": object(), "anchore": object()})

    def revoke(self):
        self.sim.revoke_event(self.sim.root, self.claim)


def _chooser(monkeypatch):
    """launch_targets with every status answered, and the targets asked."""
    from types import SimpleNamespace

    from tools.dashboard import machine_resources

    monkeypatch.setattr(fleet_machines, "_context", lambda: (
        SimpleNamespace(machine_pub=HOME), {HOME: "m-home", SJC2: "m-2"},
        {"m-home": "Home", "m-2": "SJC-2"}, {}))
    monkeypatch.setattr(dashboard_db, "get_live_sessions", lambda: [])
    monkeypatch.setattr(machine_resources, "sample", lambda: {})
    asked = {}

    async def ask(pub, *, target=None, **kw):
        asked[pub] = target
        return {"ok": True, "result": {"live_sessions": 0, "resources": {},
                                       "firecracker": _fc()}}

    monkeypatch.setattr(fleet_machines, "_ask", ask)
    return asked


def test_an_organization_host_is_listed_from_the_ledger_and_asked_in_its_organization(
        monkeypatch):
    """auto-yhsbs.7: the chooser's Firecracker hosts are the members holding
    host:serve, each asked for status at the target its claim names; a
    roster machine answering with a Firecracker block is not one."""
    from tools.dashboard import remote_api

    ledger = _Ledger(monkeypatch)
    _labels(monkeypatch, ledger)
    asked = _chooser(monkeypatch)
    targets = asyncio.run(fleet_machines.launch_targets("autonomy"))
    by_pub = {t["machine_pub"]: t for t in targets}
    host = {"org": "autonomy", "persona_pub": ledger.host.public_hex, "machine_pub": H3}
    assert by_pub[H3]["host"] == host and by_pub[H3]["firecracker"]["machine_types"] == TYPES
    assert asked[H3] == (remote_api.ORG, host)
    assert asked[SJC2] is None and "firecracker" not in by_pub[SJC2]


def test_a_revoked_host_is_no_longer_listed(monkeypatch):
    ledger = _Ledger(monkeypatch)
    _labels(monkeypatch, ledger)
    _chooser(monkeypatch)
    assert H3 in {t["machine_pub"] for t in asyncio.run(fleet_machines.launch_targets("autonomy"))}
    ledger.revoke()
    assert H3 not in {t["machine_pub"] for t in asyncio.run(fleet_machines.launch_targets("autonomy"))}
    assert fleet_machines.host_target("autonomy", H3) == ("unknown", H3)


def _labels(monkeypatch, ledger):
    """The organizations' org:join link rows, as Membership reads them: each
    host's invitation was labelled SJC-3 in both."""
    from tools.dashboard import org_membership_routes

    rows = {"autonomy": {ledger.invite: {"label": "SJC-3"}},
            "anchore": {ledger.other_invite: {"label": "SJC-3"}}}
    monkeypatch.setattr(org_membership_routes, "_link_grants", lambda org: rows[org])


def _hosts(targets):
    return [(t["machine_pub"], t["label"]) for t in targets if not t["local"] and "host" in t]


def test_a_workspaces_picker_lists_its_organizations_hosts_once_by_their_invitation_label(
        monkeypatch):
    """auto-q8gyj (operator, 2026-11-20): the picker listed SJC-3 twice, by
    its serving keys in both organizations ("246934f6fef8", "Ec634a407d72").
    The picker is for one workspace, so one organization: only that
    organization's hosts, once, named by the label its invitation was given.
    Without an organization, no host is listed."""
    ledger = _Ledger(monkeypatch)
    _labels(monkeypatch, ledger)
    _chooser(monkeypatch)
    assert _hosts(asyncio.run(fleet_machines.launch_targets("autonomy"))) == [(H3, "SJC-3")]
    assert _hosts(asyncio.run(fleet_machines.launch_targets("anchore"))) == [(H4, "SJC-3")]
    assert _hosts(asyncio.run(fleet_machines.launch_targets())) == []


def test_a_host_that_is_not_serving_is_not_offered(monkeypatch):
    """auto-q8gyj: a joined host whose membership proof is still pending
    cannot answer its organization's status call, and was offered as an
    'unreachable' place to launch. It is not listed. A roster machine that
    does not answer is still listed as unreachable (its own state)."""
    ledger = _Ledger(monkeypatch)
    _labels(monkeypatch, ledger)
    _chooser(monkeypatch)

    async def ask(pub, *, target=None, **kw):
        return {"ok": False, "refusal": "timeout"}

    monkeypatch.setattr(fleet_machines, "_ask", ask)
    targets = asyncio.run(fleet_machines.launch_targets("autonomy"))
    assert _hosts(targets) == []
    assert [t["machine_pub"] for t in targets if not t["local"]] == [SJC2]


def test_a_host_whose_invitation_label_cannot_be_read_is_surfaced_not_invented(
        monkeypatch, caplog):
    """Trace on 5fb81f19f: a host whose invitation carries no label was
    listed as "Unnamed host", and a failure to read the labels was swallowed
    into "no labels". A host with no label is logged with its invite id and
    not listed, while a labelled one is; a failed read raises."""
    from tools.dashboard import org_membership_routes

    ledger = _Ledger(monkeypatch)
    _chooser(monkeypatch)
    monkeypatch.setattr(org_membership_routes, "_link_grants", lambda org: {
        "anchore": {ledger.other_invite: {"label": "SJC-3"}}}.get(org, {}))
    with caplog.at_level("WARNING", logger="tools.dashboard.fleet_machines"):
        assert _hosts(asyncio.run(fleet_machines.launch_targets("autonomy"))) == []
    assert ledger.invite in caplog.text and "no invitation label" in caplog.text
    assert _hosts(asyncio.run(fleet_machines.launch_targets("anchore"))) == [(H4, "SJC-3")]

    def unreadable(org):
        raise RuntimeError("link grants unreadable")

    monkeypatch.setattr(org_membership_routes, "_link_grants", unreadable)
    with pytest.raises(RuntimeError, match="link grants unreadable"):
        asyncio.run(fleet_machines.launch_targets("autonomy"))


# ── the route ──────────────────────────────────────────────────────────────


@pytest.fixture
def operator(monkeypatch):
    from tools.dashboard import api_auth

    monkeypatch.setattr(api_auth, "require_global_api_authority", lambda request: None)


def _create(app, body):
    from tools.dashboard.tests import remote_loopback

    status, _h, out = asyncio.run(remote_loopback.http(app, "POST", "/api/session/create",
                                                       body=body))
    return status, json.loads(out)


def test_the_create_route_places_a_microvm_launch(test_app, operator, monkeypatch):
    seen = []

    async def place(request, launch, size, host=None):
        seen.append((launch, size))
        assert host is None
        return 202, {"tmux_name": "auto-x", "backend": "microvm"}

    monkeypatch.setattr(microvm_placement, "place", place)
    status, body = _create(test_app, {"project": "autonomy-developer", "backend": "microvm",
                                      "size": LARGE, "harness": "claude"})
    assert status == 202 and body["tmux_name"] == "auto-x"
    assert seen == [({"project": "autonomy-developer", "harness": "claude"}, LARGE)]


@pytest.mark.parametrize("body", [
    {"project": "p", "backend": "microvm"},
    {"project": "p", "backend": "microvm", "size": {"vcpu": "16", "mem_mib": 16384}},
    {"backend": "microvm", "size": SMALL},
    {"project": "p", "backend": "microvm", "size": SMALL, "machine": "SJC-3"},
])
def test_the_create_route_refuses_a_malformed_microvm_launch(test_app, operator, monkeypatch,
                                                             body):
    monkeypatch.setattr(microvm_placement, "place",
                        lambda *a: pytest.fail("placed a malformed launch"))
    status, _body = _create(test_app, body)
    assert status == 400


def test_a_host_chosen_in_the_picker_is_the_host_launched_on(test_app, operator, db, monkeypatch):
    """auto-1sbir: the launch picker lists hosts as places to launch, but a
    host row could not launch there. The machine path never reaches a host,
    and the microvm path ignored any host and round-robined. A launch naming
    a host (its serving key) goes to that host only. Here round-robin would
    have picked SJC-3 first. A host that cannot take it is refused by name;
    no other host is tried."""
    monkeypatch.setattr(microvm_placement, "_next", {})
    _status(monkeypatch, _targets())
    hosts = Hosts(monkeypatch)
    launch = {"project": "autonomy-developer", "backend": "microvm"}
    status, body = _create(test_app, {**launch, "size": SMALL, "host": H4})
    assert status == 202, body
    assert [a["host"] for a in hosts.attempts] == [H4] and body["machine_pub"] == H4

    for host, size, code, refusal in (
            ("e5" * 32, SMALL, 409, "host-not-serving"),          # not this org's serving host
            ("", SMALL, 409, "host-not-serving"),                 # not a key at all
            (7, SMALL, 409, "host-not-serving"),
            (H4, {"vcpu": 8, "mem_mib": 8192}, 400, "unknown-machine-type")):
        status, body = _create(test_app, {**launch, "size": size, "host": host})
        assert (status, body["refusal"]) == (code, refusal), body
    assert [a["host"] for a in hosts.attempts] == [H4]            # no fallback, ever


def test_a_named_host_decides_on_its_own_figures_not_the_auto_placement_status(
        test_app, operator, db, monkeypatch):
    """Operator ruling, 2026-11-30: auto-placement may decline a host, but a
    launch pinned to a host runs when that host physically fits it. The
    status's admits are the auto rule's (SJC-4 does not admit LARGE there),
    so a named launch is not refused on them: it goes to the host marked
    named, and the host's own refusal, when it has one, is the answer. An
    auto-placed launch is never marked named."""
    monkeypatch.setattr(microvm_placement, "_next", {})
    _status(monkeypatch, _targets())
    hosts = Hosts(monkeypatch)
    launch = {"project": "autonomy-developer", "backend": "microvm"}
    status, body = _create(test_app, {**launch, "size": LARGE, "host": H4})
    assert status == 202, body
    assert [(a["host"], a.get("named")) for a in hosts.attempts] == [(H4, True)]

    hosts.answers[H4] = _at_capacity("memory", mem_available_mib=3000, floor_mib=4096,
                                     expected_mib=1024)
    status, body = _create(test_app, {**launch, "size": LARGE, "host": H4})
    assert status == 409, body
    assert [r["machine_pub"] for r in body["refusals"]] == [H4]
    assert body["refusals"][0]["check"] == "memory"
    assert [a["host"] for a in hosts.attempts] == [H4, H4]        # no other host tried

    status, body = _create(test_app, {**launch, "size": SMALL})
    assert status == 202, body
    assert "named" not in hosts.attempts[-1]


def test_the_session_api_names_a_vm_sessions_host_on_the_vm_seam(test_app, operator, db,
                                                                   monkeypatch):
    """auto-q6upb (live, 2026-11-20 19:56Z): GET /api/session/<name> for a
    running microVM session had no backend or host. Through the route itself:
    it gives the backend, the host, its key and the label the organization
    gave it, from the launch row, and no ``machine`` (that names a remote
    dashboard, 81e147715)."""
    from tools.dashboard import session_presence

    monkeypatch.setattr(fleet_machines, "org_hosts", lambda orgs=None: [
        {**_host(H3), "machine_id": "e3" * 32, "invite_id": "inv-3"}])
    monkeypatch.setattr(fleet_machines, "host_labels", lambda org: {"inv-3": "Rack-7"})
    monkeypatch.setattr(session_presence, "session_org", lambda row: "autonomy")
    dashboard_db.insert_session(tmux_name="auto-vm", session_type="container",
                                project="autonomy-developer", state="ACTIVE")
    dashboard_db.set_session_placement("auto-vm", backend="microvm", host="SJC-3",
                                       host_machine_pub=H3, grant_id="g-vm")

    status, _h, out = asyncio.run(_remote_loopback().http(test_app, "GET", "/api/session/auto-vm"))
    body = json.loads(out)
    assert status == 200, body
    assert {k: body.get(k) for k in ("backend", "host", "host_machine_pub", "host_label")} == {
        "backend": "microvm", "host": "SJC-3", "host_machine_pub": H3, "host_label": "Rack-7"}
    assert "machine" not in body


def _remote_loopback():
    from tools.dashboard.tests import remote_loopback

    return remote_loopback
