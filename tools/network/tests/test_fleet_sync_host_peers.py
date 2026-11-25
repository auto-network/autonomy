"""auto-bbfl1 (Home, 2026-11-20, since 17:59:52Z): fleet sync dialled each
organization host as a sync peer every ~17 s, in both organizations, and
each pull failed "fleet-open refused: destination-capability-not-negotiated".
A host offers member-message/1 only; it is not a fleet-sync peer. The
candidates come from three sources (reachability rows, the install seed, the
relay's live serving slots), and each admitted any member. A host, read from
the fold (config.is_host), is never a candidate from any of them; a member
is, and a persona whose membership cannot be told yet still is (the org
hello proves who on connect).

The real _org_peer_candidates, on a scheduler with only the fields it reads.
"""

from __future__ import annotations

from types import SimpleNamespace

from tools.network import fleet_org_reachability as reach
from tools.network import fleet_sync_scheduler as fss

GENESIS = "a0" * 32


class _Channel:
    org = GENESIS
    persona_pub = "me"
    machine_pub = "my-serving-key"

    def is_member(self, persona):
        return {"member": True, "host": True, "member-2": True, "host-2": True,
                "member-3": True, "host-3": True}.get(persona)

    def admitted_addresses(self):
        return {}


def _offered(pairs):
    """A reachability source offering (machine, persona) pairs, filtered by
    the is_member callable the scheduler passes, as the real helpers do
    (they drop only an explicit False)."""
    def source(*_args, is_member=None, **_kwargs):
        return {machine: [f"{machine}.addr:1"] for machine, persona in pairs
                if is_member is None or is_member(persona) is not False}
    return source


def test_a_host_is_never_a_sync_peer_a_member_is(monkeypatch):
    monkeypatch.setattr(reach, "co_member_addresses",
                        _offered([("m2", "member-2"), ("h2", "host-2")]))
    monkeypatch.setattr(reach, "seeded_co_member_addresses",
                        _offered([("m3", "member-3"), ("h3", "host-3")]))
    scheduler = fss.FleetSyncScheduler.__new__(fss.FleetSyncScheduler)
    scheduler.config = SimpleNamespace(
        org_peer_addresses=None,
        is_host=lambda genesis, persona: genesis == GENESIS and persona.startswith("host"))
    scheduler.authenticator = SimpleNamespace(machine_pub="my-fleet-key")
    scheduler._org_relay_locators = {}
    scheduler._org_host_locators = {}
    scheduler._host_check_failing = {}
    scheduler._scope_paths = lambda: {"acme": "/unused"}
    scheduler._org_relay_slots = lambda: {"acme": [
        {"persona_pub": "member", "machine": "m1"},
        {"persona_pub": "host", "machine": "h1"},
        {"persona_pub": "not-yet-known", "machine": "u1"},
    ]}
    candidates = scheduler._org_peer_candidates({"acme": _Channel()})
    # One member and one host from each source: rows (m2/h2), the install
    # seed (m3/h3), the relay's slots (m1/h1); u1's membership is unknown.
    assert sorted(candidates["acme"]) == ["m1", "m2", "m3", "u1"]
