"""The org sync channel's membership callable (org_sync_channels._callables)
against a real org ledger: ``ledger_members`` is the member list of this
dashboard's own fold of the organization's whole ledger, and it follows the
store as events arrive."""

from __future__ import annotations

import pytest

from tools.network.idkit import KeyPair
from tools.network.ledger import membership_commitment as mc
from tools.network.ledger.tests.test_membership_commitment import add_member, org_with_owner

from tools.dashboard import org_sync_channels as osc
from tools.dashboard.tests.test_membership_checkpoint import ORG, _install_org


@pytest.fixture(autouse=True)
def _org_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    from tools.graph.db import GraphDB
    (tmp_path / "orgs").mkdir(parents=True, exist_ok=True)
    GraphDB.close_all_pooled()
    # The org's file, as every org has one: the channel's ledger reads open
    # only an existing organization file (auto-ozhzm, open_org_ledger).
    GraphDB.create_org_db(ORG).close()
    GraphDB.close_all_pooled()
    try:
        yield
    finally:
        GraphDB.close_all_pooled()


def test_ledger_members_are_the_folds_members_and_follow_new_events():
    """With a real org ledger installed, the channel's ledger_members returns
    the fold's member personas; once another member's events are installed,
    the next call returns the new set (the store changed, so the cached
    answer is not reused)."""
    sim, founder = org_with_owner()
    member = add_member(sim)
    _install_org(sim)
    members = osc._callables(ORG)["ledger_members"]
    first = members()
    assert set(first) == set(mc.member_pubs(sim.fold()))
    assert set(first) == {founder.public_hex, member.public_hex}
    assert set(members()) == set(first)          # unchanged store, same answer

    newcomer = add_member(sim)
    _install_org(sim)
    assert set(members()) == {founder.public_hex, member.public_hex, newcomer.public_hex}
    assert KeyPair.generate().public_hex not in set(members())


def test_an_organization_that_is_not_registered_gets_its_certificate_too(monkeypatch):
    """The certificate is what lets this machine write which sessions run in
    the organization. It was asked for only of registered ones."""
    from tools.graph import org_ops

    sim, founder = org_with_owner()
    _install_org(sim)
    monkeypatch.setattr(org_ops, "persona_pub_for_org", lambda genesis: founder.public_hex)
    founding_id = sim.ledger.get(sim.genesis_id).payload["org"]
    expected = {"scope": ORG, "genesis_id": sim.genesis_id,
                "persona_pub": founder.public_hex, "org_uuid": founding_id}
    # Not registered: the id is the founding record's.
    monkeypatch.setattr(osc, "_org_uuid", lambda slug: None)
    assert osc.sync_org_targets() == [expected]
    # Registered: the registration's own word counts.
    monkeypatch.setattr(osc, "_org_uuid", lambda slug: "registered-id")
    assert osc.sync_org_targets() == [{**expected, "org_uuid": "registered-id"}]
    # Without a persona here nothing is asked for, as before.
    monkeypatch.setattr(org_ops, "persona_pub_for_org", lambda genesis: None)
    assert osc.sync_org_targets() == []


@pytest.fixture
def second_computer(monkeypatch):
    """A person's second computer, signed in, with an organization that has
    arrived since."""
    from tools.dashboard import fleet_enrollment_routes, session_presence
    from tools.graph import org_ops

    sim, founder = org_with_owner()
    _install_org(sim)
    monkeypatch.setattr(org_ops, "persona_pub_for_org", lambda genesis: founder.public_hex)
    monkeypatch.setattr(session_presence, "_active_roster", lambda: {"a": "1", "b": "2"})
    monkeypatch.setattr(fleet_enrollment_routes, "_load_runtime_credential", lambda: ({"signed": "in"}, None))
    monkeypatch.setattr(session_presence, "wake", lambda: None)
    osc.install({}, {})
    yield sim
    osc.install({}, {})


def test_an_organization_that_arrived_after_the_sign_in_waits_for_the_next_one(second_computer):
    assert osc.waiting_for_sign_in(now=1000) == [ORG]
    # What a sign-in makes: exactly the organizations it is asked to.
    osc.install({t["scope"]: {"child_pub": "ab", "not_after": 2000} for t in osc.sync_org_targets()}, {})
    assert osc.waiting_for_sign_in(now=1000) == []
    # Run out: the next sign-in makes it anew, so it is said again.
    assert osc.waiting_for_sign_in(now=2001) == [ORG]


def test_nothing_is_said_after_a_restart_before_the_certificates_are_installed(second_computer, monkeypatch):
    from tools.dashboard import fleet_enrollment_routes

    kept = {"org_sync_certs": {ORG: {"child_pub": "ab", "not_after": 2000}}}
    monkeypatch.setattr(fleet_enrollment_routes, "_load_runtime_credential", lambda: (kept, None))
    assert osc.report() == {}
    assert osc.waiting_for_sign_in(now=1000) == []
    assert osc.waiting_for_sign_in(now=2001) == [ORG]


@pytest.mark.parametrize("why", ["only computer", "no roster", "locked", "nothing a sign-in could cure", "can't be told"])
def test_nothing_is_said_where_a_sign_in_would_not_help(second_computer, monkeypatch, why):
    from tools.dashboard import fleet_enrollment_routes, session_presence

    def broken():
        raise RuntimeError("no")

    where, name, instead = {
        "only computer": (session_presence, "_active_roster", lambda: {"a": "1"}),
        "no roster": (session_presence, "_active_roster", lambda: None),
        "locked": (fleet_enrollment_routes, "_load_runtime_credential", lambda: (None, "locked")),
        "nothing a sign-in could cure": (osc, "sync_org_targets", lambda: []),
        "can't be told": (fleet_enrollment_routes, "_load_runtime_credential", broken),
    }[why]
    monkeypatch.setattr(where, name, instead)
    assert osc.waiting_for_sign_in() == []


def test_on_the_only_computer_it_lacks_the_certificate_and_no_other_waits(second_computer, monkeypatch):
    from tools.dashboard import session_presence

    monkeypatch.setattr(session_presence, "_active_roster", lambda: {"a": "1"})
    assert osc.without_certificate() == [ORG] and osc.waiting_for_sign_in() == []
