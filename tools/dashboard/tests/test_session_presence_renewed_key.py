"""Rows this machine signed before its key for the organization was renewed.

A storage delegate is minted anew at a sign-in near the end of the old one.
The rows of the sessions that ran then carry the old key; when such a session
ended its row was refused ("signed_by_another_signer"), and with it every row
after it in the same pass: the members went on seeing sessions at work that had
ended. (auto-v10ei)
"""
from __future__ import annotations

import logging

import pytest

from tools.dashboard import org_identity
from tools.dashboard import session_presence as sp
from tools.graph import settings_ops
from tools.graph.tests.settings_signing_harness import ORG, _provider_for, _rows, founded_org  # noqa: F401 - fixture
from tools.network.fleet_sync.materialize import _verify_settings_row
from tools.network.idkit import KeyPair
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.storagekit import storage_delegate_scopes

MACHINE = sp.LocalMachine("aa" * 32, "11" * 32)
SERVING = "bb" * 32


@pytest.fixture
def machine(founded_org, monkeypatch):  # noqa: F811
    monkeypatch.setattr(org_identity, "session_org_slug", lambda session: ORG)
    monkeypatch.setattr(sp, "_said_refused", set(), raising=False)
    settings_ops.install_signer_provider(_provider_for(founded_org))
    return founded_org


def _renew(founded):
    scopes = storage_delegate_scopes(organization_content_domain_id(founded.genesis_id))
    key = KeyPair.generate()
    founded.sim.delegate(founded.member, key, scopes, ttl=60_000)
    founded.sync()
    settings_ops.install_signer_provider(_provider_for(founded, key))
    return key


def _reconcile(founded, *names, **extra):
    return sp.reconcile(MACHINE, [{"tmux_name": n, "created_at": 5, "type": "container", **extra} for n in names],
                        sink=sp.OrgSink(ORG, SERVING, founded.member.public_hex))


def _said(caplog):
    """What this module said. A task that an earlier test left behind can end
    now, and asyncio's line about it lands in the same records."""
    return [r.getMessage() for r in caplog.records if r.name == sp.logger.name]


def _a_member_sees(founded):
    """What another member's computer lists of this one, which is on."""
    return sorted(r["tmux_name"] for r in sp.read_org_presence(
        ORG, local_pubs=set(), relay_slots={SERVING}, peer_last_success={}, names={},
        machine_personas={SERVING: founded.member.public_hex}, now=100))


def test_sessions_that_end_after_the_renewal_are_taken_back(machine):
    _reconcile(machine, "auto-1", "auto-2", "auto-3")
    key = _renew(machine)
    _reconcile(machine, "auto-1", "auto-2", "auto-3", "auto-4")
    assert _a_member_sees(machine) == ["auto-1", "auto-2", "auto-3", "auto-4"]

    assert _reconcile(machine, "auto-3") == {"upserted": 0, "deprecated": 3}
    assert _a_member_sees(machine) == ["auto-3"]
    rows = _rows(ORG, sp.ORG_SESSION_PRESENCE_SET_ID)
    assert len(rows) == 4                                               # no second row for any of them
    for row in rows:
        assert row["signing_key"] == (machine.delegate if row["key"].endswith("auto-3") else key).public_hex
        assert _verify_settings_row(row, machine.genesis_id) is None    # another computer takes it
    assert _reconcile(machine, "auto-3") == {"upserted": 0, "deprecated": 0}


def test_two_machines_of_one_member_leave_each_others_sessions(machine):
    """Home and a second computer: the same person, each with its own key."""
    other_pub, member = "cc" * 32, machine.member.public_hex
    _reconcile(machine, "auto-1", "auto-2")
    other = sp.LocalMachine("dd" * 32, "22" * 32)
    there = sp.OrgSink(ORG, other_pub, member)
    sp.reconcile(other, [{"tmux_name": n, "created_at": 5} for n in ("auto-1", "auto-9")], sink=there)
    _renew(machine)
    _reconcile(machine)                                                 # all of this one's have ended
    live = [r["key"] for r in _rows(ORG, sp.ORG_SESSION_PRESENCE_SET_ID) if not r["deprecated"]]
    assert sorted(live) == [f"{other_pub}:auto-1", f"{other_pub}:auto-9"]
    assert sp.reconcile(other, [{"tmux_name": "auto-9", "created_at": 5}], sink=there) == {"upserted": 0, "deprecated": 1}


def test_a_refusal_of_any_kind_stops_neither_new_rows_nor_ended_ones(machine, monkeypatch, caplog):
    _reconcile(machine, "auto-1", "auto-2", "auto-3")
    ids = {r["key"].split(":")[1]: r["id"] for r in _rows(ORG, sp.ORG_SESSION_PRESENCE_SET_ID)}
    deprecate, upsert = settings_ops.deprecate_setting, settings_ops.upsert_by_key

    def refuse(key):
        raise settings_ops.SettingsSignerRefused(ORG, sp.ORG_SESSION_PRESENCE_SET_ID, key, "some_reason")

    monkeypatch.setattr(settings_ops, "deprecate_setting",
                        lambda sid, **kw: refuse("k") if sid == ids["auto-1"] else deprecate(sid, **kw))
    monkeypatch.setattr(settings_ops, "upsert_by_key",
                        lambda s, r, key, p, **kw: refuse(key) if key.endswith("auto-4") else upsert(s, r, key, p, **kw))
    with caplog.at_level(logging.WARNING, logger=sp.logger.name):
        assert _reconcile(machine, "auto-4", "auto-5") == {"upserted": 1, "deprecated": 2}
        assert _reconcile(machine, "auto-4", "auto-5") == {"upserted": 0, "deprecated": 0}
    assert _a_member_sees(machine) == ["auto-1", "auto-5"]
    assert sorted(line.split("the row of ")[1] for line in _said(caplog)) == [
        "auto-1 stays as it is (some_reason)", "auto-4 stays as it is (some_reason)"]


def test_another_members_row_under_this_key_is_left_and_the_others_go(machine, caplog):
    """Not this person's statement: it is left as it is, said once, and stops nothing."""
    other, delegate = machine.storage_member()
    settings_ops.install_signer_provider(_provider_for(machine, delegate, other.public_hex))
    sp.reconcile(MACHINE, [{"tmux_name": "auto-1", "created_at": 5}], sink=sp.OrgSink(ORG, SERVING, other.public_hex))
    theirs = _rows(ORG, sp.ORG_SESSION_PRESENCE_SET_ID)[0]
    settings_ops.install_signer_provider(_provider_for(machine))
    _reconcile(machine, "auto-2", "auto-3")
    with caplog.at_level(logging.WARNING, logger=sp.logger.name):
        assert _reconcile(machine) == {"upserted": 0, "deprecated": 2}
        assert _reconcile(machine) == {"upserted": 0, "deprecated": 0}
    assert [r for r in _rows(ORG, sp.ORG_SESSION_PRESENCE_SET_ID) if not r["deprecated"]] == [theirs]
    assert sum("auto-1" in line for line in _said(caplog)) == 1


def test_a_refusal_for_now_leaves_the_rows_and_asks_for_another_pass(machine):
    _reconcile(machine, "auto-1", "auto-2")
    settings_ops.install_signer_provider(lambda org: None)                    # the vault is locked
    assert _reconcile(machine, "auto-2") == {"upserted": 0, "deprecated": 0, "again": 1}
    assert _a_member_sees(machine) == ["auto-1", "auto-2"]
    settings_ops.install_signer_provider(_provider_for(machine))
    assert _reconcile(machine, "auto-2") == {"upserted": 0, "deprecated": 1}
    assert _a_member_sees(machine) == ["auto-2"]
