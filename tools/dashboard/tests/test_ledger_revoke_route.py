"""POST /api/network/ledger/revoke (auto-j1833): deactivate an invitation.

Real founded ledgers back every case; the trial-fold gate is what keeps an
unauthorized revoke OUT of the ledger instead of appended as an invalid row.
"""
from __future__ import annotations

import hashlib

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import network_routes
from tools.network.idkit import KeyPair
from tools.network.idkit.persona import derive_persona
import tools.network.ledger as ledger_package
from tools.network.ledger.events import HLC, make_event
from tools.network.ledger.found import found_org_ledger
from tools.network.ledger import store as ledger_store_module
from tools.network.ledger.store import LedgerStore
from tools.dashboard.tests._member_removal_kit import (
    admit,
    private_charter_event,
    group_event_count,
)


NOW_MS = 1_777_000_000_000
SEED = b"\x33" * 32
OTHER_SEED = b"\x44" * 32


@pytest.fixture
def founded(tmp_path, monkeypatch):
    def _path(slug, root=None):
        return tmp_path / f"{slug}.db"
    # The handler imports the package-level re-export; patch both namespaces.
    monkeypatch.setattr(ledger_store_module, "org_ledger_db_path", _path)
    monkeypatch.setattr(ledger_package, "org_ledger_db_path", _path)
    monkeypatch.setattr(network_routes, "_mock_mode", lambda: False)
    monkeypatch.setattr(
        network_routes, "resolve_scoped_org",
        lambda org, request=None: (org, None),
    )
    store = LedgerStore(tmp_path / "testorg.db")
    record = found_org_ledger(
        store,
        org_id="11111111-1111-4111-8111-111111111111",
        org_root=KeyPair.generate(),
        personal_root_seed=SEED,
        now=NOW_MS,
    )
    founder = derive_persona(SEED, record.genesis_id)
    invite_id = store.append(make_event(
        founder,
        {
            "type": "invite",
            "granted_role": "owner",
            "expiry": NOW_MS + 999_999_999,
            "sponsor": founder.public_hex,
            "token_hash": hashlib.sha256(b"bearer").hexdigest(),
        },
        list(store.heads()),
        HLC(NOW_MS + 1_000, 0),
    ))
    yield store, record, founder, invite_id
    store.db.close()


def _client() -> TestClient:
    return TestClient(Starlette(routes=network_routes.ROUTES))


def _revoke_wire(store, author, target_event, *, parents=None, reason=None):
    payload = {"type": "revoke", "target_event": target_event}
    if reason is not None:
        payload["reason"] = reason
    event = make_event(
        author,
        payload,
        list(store.heads()) if parents is None else parents,
        HLC(NOW_MS + 5_000, 0),
    )
    return event.to_json().decode("utf-8")


def test_sponsor_deactivates_own_invitation(founded):
    store, _record, founder, invite_id = founded
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, founder, invite_id),
    })
    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    # The route wrote through its own store handle; fold a fresh one.
    with LedgerStore(store.path) as fresh:
        assert fresh.fold().invites[invite_id] == "revoked"


def test_unauthorized_persona_is_refused_and_nothing_appends(founded):
    store, record, _founder, invite_id = founded
    stranger = derive_persona(OTHER_SEED, record.genesis_id)
    before = len(store.events())
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, stranger, invite_id),
    })
    assert response.status_code == 403
    assert "revoke-unauthorized" in response.json()["error"]
    assert len(store.events()) == before, "an invalid revoke must never append"


def test_stale_heads_get_a_retryable_409(founded):
    store, _record, founder, invite_id = founded
    wire = _revoke_wire(store, founder, invite_id, parents=[store.ledger.genesis_id])
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": wire,
    })
    assert response.status_code == 409


def test_non_invite_non_member_targets_are_refused(founded):
    store, record, founder, _invite_id = founded
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg",
        "event": _revoke_wire(store, founder, record.role_define_id),
    })
    assert response.status_code == 400
    assert "not an invitation or a member" in response.json()["error"]


# -- removing a member (auto-r2lpw.18) ------------------------------------


def test_owner_removes_member_and_every_group_fold_drops_them(founded):
    """The revoke of a member's claim removes them from the roster, and so
    from every secret group's fold ∩ roster -- folded over the private
    group's events, as a member's view holds them -- with no group event
    written."""
    from tools.network.ledger import fold as fold_ledger
    from tools.network.storagekit.private_log import augmented_ledger

    store, record, founder, _invite_id = founded
    bob = derive_persona(OTHER_SEED, record.genesis_id)
    bob_claim = admit(store, founder, bob, NOW_MS + 2_000)
    charter, group_id = private_charter_event(
        store, founder, [founder.public_hex, bob.public_hex], NOW_MS + 3_000,
    )
    assert fold_ledger(augmented_ledger(store.ledger, [charter])).group_members(group_id) == {
        founder.public_hex, bob.public_hex,
    }
    groups_before = group_event_count(store)

    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg",
        "event": _revoke_wire(store, founder, bob_claim, reason="left the team"),
    })
    assert response.status_code == 200, response.text
    with LedgerStore(store.path) as fresh:
        fold = fresh.fold()
        assert bob.public_hex not in fold.members
        augmented = fold_ledger(augmented_ledger(fresh.ledger, [charter]))
        assert augmented.group_members(group_id) == {founder.public_hex}
        assert group_event_count(fresh) == groups_before, "no group event"
        revoke = fresh.get(response.json()["revoke_id"])
        assert revoke.payload == {
            "type": "revoke", "target_event": bob_claim, "reason": "left the team",
        }


def test_member_revoke_outside_the_sponsor_chain_is_refused(founded):
    """Under today's fold rule a revoke of a claim needs the root, the member,
    or the sponsor chain; another member's revoke is refused, not appended."""
    store, record, founder, _invite_id = founded
    bob = derive_persona(OTHER_SEED, record.genesis_id)
    carol = derive_persona(b"\x55" * 32, record.genesis_id)
    admit(store, founder, bob, NOW_MS + 2_000)
    carol_claim = admit(store, founder, carol, NOW_MS + 3_000)
    before = len(store.events())
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, bob, carol_claim),
    })
    assert response.status_code == 403
    assert "revoke-unauthorized" in response.json()["error"]
    assert len(store.events()) == before
    assert carol.public_hex in store.fold().members


# ── a host's removal is delivered to it before the append (auto-lndht) ─────

def _as_host(monkeypatch, record, claim_id, calls, *, answer=(200, {"removed": True}, {}),
             adopted=None):
    """The organization's fold lists one host whose claim is *claim_id*
    (fleet_machines.org_hosts; its own tests cover the listing), and the
    host's POST /api/host/ledger is recorded with what the dashboard's own
    ledger held at that moment."""
    from tools.dashboard import fleet_machines, membership_checkpoint, remote_api

    # The registry's adopted checkpoint records (none: the whole ancestry goes).
    monkeypatch.setattr(membership_checkpoint, "adopted_history",
                        lambda org: {} if adopted is None else {7: {"ledger_head": adopted}})
    host = {"org": "testorg", "persona_pub": "d3" * 32, "machine_pub": "c3" * 32,
            "machine_id": "a3" * 32, "invite_id": "i3", "claim_id": claim_id}
    monkeypatch.setattr(fleet_machines, "org_hosts",
                        lambda orgs=None: [host] if orgs == ["testorg"] else [])

    async def call_json(target, method, path, body=None, *, query="", timeout=0):
        with LedgerStore(record) as store:
            held = [e.to_json().decode("utf-8") for e in store.events()]
        calls.append({"target": target, "method": method, "path": path, "body": body,
                      "held": held, "timeout": timeout})
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(remote_api, "call_json", call_json)


def test_a_hosts_removal_is_delivered_to_it_before_the_revoke_is_appended(founded, monkeypatch):
    store, record, founder, _invite_id = founded
    host = derive_persona(OTHER_SEED, record.genesis_id)
    host_claim = admit(store, founder, host, NOW_MS + 2_000)
    calls = []
    _as_host(monkeypatch, store.path, host_claim, calls)
    before = [e.to_json().decode("utf-8") for e in store.events()]
    wire = _revoke_wire(store, founder, host_claim)
    response = _client().post("/api/network/ledger/revoke", json={"org": "testorg", "event": wire})
    assert response.status_code == 200, response.text
    [call] = calls
    assert call["target"] == ("org", {"org": "testorg", "persona_pub": "d3" * 32,
                                      "machine_pub": "c3" * 32})
    assert (call["method"], call["path"]) == ("POST", "/api/host/ledger")
    # No adopted checkpoint: the revoke and all its ancestors.
    assert call["body"] == {"events": before + [wire], "final": True}
    # Delivered before the append: the dashboard's own fold still listed the host.
    assert call["held"] == before
    assert call["timeout"] == network_routes.DELIVER_TIMEOUT_S
    with LedgerStore(store.path) as fresh:
        assert host.public_hex not in fresh.fold().members


def test_a_removal_the_host_refused_is_still_appended(founded, monkeypatch):
    """A host that cannot be told (unreachable, refused) stays refused at its
    hello; the organization's removal stands."""
    store, record, founder, _invite_id = founded
    host = derive_persona(OTHER_SEED, record.genesis_id)
    host_claim = admit(store, founder, host, NOW_MS + 2_000)
    calls = []
    _as_host(monkeypatch, store.path, host_claim, calls,
             answer=(None, None, {"ok": False, "refusal": "destination-slot-absent"}))
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, founder, host_claim)})
    assert response.status_code == 200, response.text
    assert len(calls) == 1
    with LedgerStore(store.path) as fresh:
        assert host.public_hex not in fresh.fold().members


def test_a_removal_the_host_failed_to_take_with_an_error_is_still_appended(founded, monkeypatch):
    store, record, founder, _invite_id = founded
    host = derive_persona(OTHER_SEED, record.genesis_id)
    host_claim = admit(store, founder, host, NOW_MS + 2_000)
    calls = []
    _as_host(monkeypatch, store.path, host_claim, calls, answer=ConnectionError("down"))
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, founder, host_claim)})
    assert response.status_code == 200, response.text
    assert len(calls) == 1
    with LedgerStore(store.path) as fresh:
        assert host.public_hex not in fresh.fold().members


def test_a_members_removal_is_delivered_to_no_host(founded, monkeypatch):
    store, record, founder, _invite_id = founded
    bob = derive_persona(OTHER_SEED, record.genesis_id)
    bob_claim = admit(store, founder, bob, NOW_MS + 2_000)
    calls = []
    _as_host(monkeypatch, store.path, "f0" * 32, calls)      # a host, but not bob
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, founder, bob_claim)})
    assert response.status_code == 200, response.text
    assert calls == []


def test_only_what_the_host_cannot_hold_is_delivered_however_large_the_ledger(founded, monkeypatch):
    """The delivery rides the api op, whose body is bounded
    (remote_api.MAX_BODY_BYTES): the revoke goes with only its ancestors
    outside the adopted checkpoint head's ancestry, which the host keeps up
    with, so a ledger past the bound is delivered."""
    import json

    from tools.dashboard import remote_api

    store, record, founder, _invite_id = founded
    host = derive_persona(OTHER_SEED, record.genesis_id)
    host_claim = admit(store, founder, host, NOW_MS + 2_000)
    for i in range(400):                         # past the api op's body bound
        store.append(make_event(founder, {
            "type": "invite", "granted_role": "owner", "expiry": NOW_MS + 999_999_999,
            "sponsor": founder.public_hex,
            "token_hash": hashlib.sha256(f"bearer-{i}".encode()).hexdigest(),
        }, list(store.heads()), HLC(NOW_MS + 3_000 + i, 0)))
    whole = [e.to_json().decode("utf-8") for e in store.events()]
    assert len(json.dumps({"events": whole})) > remote_api.MAX_BODY_BYTES
    [adopted] = store.heads()
    calls = []
    _as_host(monkeypatch, store.path, host_claim, calls, adopted=adopted)
    wire = _revoke_wire(store, founder, host_claim)
    response = _client().post("/api/network/ledger/revoke", json={"org": "testorg", "event": wire})
    assert response.status_code == 200, response.text
    [call] = calls
    assert call["body"] == {"events": [wire], "final": True}
    assert len(json.dumps(call["body"])) < remote_api.MAX_BODY_BYTES


def test_without_a_checkpoint_a_large_removal_goes_in_batches_under_the_bound(founded, monkeypatch):
    """No adopted checkpoint and a ledger past the api op's bound: the
    revoke's ancestry goes in batches, in ancestry order, each under the
    bound, the revoke last in the final one."""
    import json

    from tools.dashboard import remote_api

    store, record, founder, _invite_id = founded
    host = derive_persona(OTHER_SEED, record.genesis_id)
    host_claim = admit(store, founder, host, NOW_MS + 2_000)
    for i in range(400):
        store.append(make_event(founder, {
            "type": "invite", "granted_role": "owner", "expiry": NOW_MS + 999_999_999,
            "sponsor": founder.public_hex,
            "token_hash": hashlib.sha256(f"bearer-{i}".encode()).hexdigest(),
        }, list(store.heads()), HLC(NOW_MS + 3_000 + i, 0)))
    before = [e.to_json().decode("utf-8") for e in store.events()]
    calls = []
    _as_host(monkeypatch, store.path, host_claim, calls)
    wire = _revoke_wire(store, founder, host_claim)
    response = _client().post("/api/network/ledger/revoke", json={"org": "testorg", "event": wire})
    assert response.status_code == 200, response.text
    assert len(calls) > 1
    assert all(len(json.dumps(c["body"])) < remote_api.MAX_BODY_BYTES for c in calls)
    assert [c["body"]["final"] for c in calls] == [False] * (len(calls) - 1) + [True]
    assert [w for c in calls for w in c["body"]["events"]] == before + [wire]
    assert all(c["held"] == before for c in calls)       # all before the local append
