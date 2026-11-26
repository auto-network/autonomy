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

def _as_host(monkeypatch, store_path, claim_id, calls, *, heads, post=None, on_post=None,
             on_get=None):
    """The organization's fold lists one host whose claim is *claim_id*
    (fleet_machines.org_hosts; its own tests cover the listing). The host's
    GET /api/host/ledger answers *heads*; each POST is recorded with what the
    dashboard's own ledger held then, and answered *post* (default: kept,
    removed on a batch whose events include the revoke's parents... simply
    {"removed": True}), or raises it when it is an exception. *on_post* runs
    first (a change to the ledger during the delivery)."""
    from tools.dashboard import fleet_machines, remote_api

    host = {"org": "testorg", "persona_pub": "d3" * 32, "machine_pub": "c3" * 32,
            "machine_id": "a3" * 32, "invite_id": "i3", "claim_id": claim_id}
    monkeypatch.setattr(fleet_machines, "org_hosts",
                        lambda orgs=None: [host] if orgs == ["testorg"] else [])

    async def call_json(target, method, path, body=None, *, query="", **kw):
        assert target == ("org", {"org": "testorg", "persona_pub": "d3" * 32,
                                  "machine_pub": "c3" * 32})
        assert path == "/api/host/ledger" and "timeout" not in kw   # the api op's own
        if method == "GET":
            calls.append({"method": "GET"})
            if on_get is not None:
                on_get()
            if isinstance(heads, Exception):
                raise heads
            if isinstance(heads, tuple):
                return heads
            return 200, {"heads": heads}, {}
        if on_post is not None:
            on_post()
        with LedgerStore(store_path) as store:
            held = [e.to_json().decode("utf-8") for e in store.events()]
        calls.append({"method": "POST", "body": body, "held": held})
        answer = post if post is not None else (200, {"removed": True}, {})
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(remote_api, "call_json", call_json)


def _invites(store, founder, n, start):
    ids = []
    for i in range(n):
        ids.append(store.append(make_event(founder, {
            "type": "invite", "granted_role": "owner", "expiry": NOW_MS + 999_999_999,
            "sponsor": founder.public_hex,
            "token_hash": hashlib.sha256(f"bearer-{start + i}".encode()).hexdigest(),
        }, list(store.heads()), HLC(NOW_MS + 3_000 + start + i, 0))))
    return ids


def _wires(store, ids):
    return [store.get(i).to_json().decode("utf-8") for i in ids]


def test_the_host_is_sent_exactly_the_revokes_ancestry_it_lacks_before_the_append(founded, monkeypatch):
    store, record, founder, _invite_id = founded
    host = derive_persona(OTHER_SEED, record.genesis_id)
    host_claim = admit(store, founder, host, NOW_MS + 2_000)
    later = _invites(store, founder, 3, 0)            # the host does not hold these
    before = [e.to_json().decode("utf-8") for e in store.events()]
    calls = []
    _as_host(monkeypatch, store.path, host_claim, calls, heads=[host_claim])
    wire = _revoke_wire(store, founder, host_claim)
    response = _client().post("/api/network/ledger/revoke", json={"org": "testorg", "event": wire})
    assert response.status_code == 200, response.text
    assert [c["method"] for c in calls] == ["GET", "POST"]
    events = calls[1]["body"]["events"]
    assert events[-1] == wire and sorted(events[:-1]) == sorted(_wires(store, later))
    assert calls[1]["held"] == before                    # delivered before the append
    assert response.json()["host_delivery"] == {"delivered": True, "removed": True}
    with LedgerStore(store.path) as fresh:
        assert host.public_hex not in fresh.fold().members


def test_a_removal_over_the_bound_is_not_delivered_and_is_reported(founded, monkeypatch):
    """One delivery of exactly what the host lacks: over the api op's body
    bound it is not sent; the operator learns so from the answer, and the
    removal is not recorded."""
    from tools.dashboard import remote_api

    store, record, founder, _invite_id = founded
    host = derive_persona(OTHER_SEED, record.genesis_id)
    host_claim = admit(store, founder, host, NOW_MS + 2_000)
    _invites(store, founder, 400, 0)
    calls = []
    _as_host(monkeypatch, store.path, host_claim, calls, heads=[host_claim])
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, founder, host_claim)})
    assert response.status_code == 502, response.text
    assert [c["method"] for c in calls] == ["GET"]
    report = response.json()["host_delivery"]
    assert report["delivered"] is False
    assert f"over the {remote_api.MAX_BODY_BYTES}-byte bound" in report["error"]
    with LedgerStore(store.path) as fresh:
        assert host.public_hex in fresh.fold().members


def test_a_delivery_that_fails_is_reported_and_the_removal_not_recorded(founded, monkeypatch):
    store, record, founder, _invite_id = founded
    host = derive_persona(OTHER_SEED, record.genesis_id)
    host_claim = admit(store, founder, host, NOW_MS + 2_000)
    calls = []
    _as_host(monkeypatch, store.path, host_claim, calls, heads=[host_claim],
             post=(400, {"error": "the delivery carries no single revoke of this host's claim",
                         "refusal": "ledger-refused"}, {}))
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, founder, host_claim)})
    assert response.status_code == 502, response.text
    body = response.json()
    assert body["host_delivery"]["delivered"] is False
    assert "no single revoke" in body["host_delivery"]["error"]
    assert body["error"].startswith("the host was not told of its removal")
    assert body["error"].endswith("the removal was not recorded")
    with LedgerStore(store.path) as fresh:
        assert host.public_hex in fresh.fold().members


def test_a_host_whose_heads_cannot_be_read_is_reported(founded, monkeypatch):
    store, record, founder, _invite_id = founded
    host = derive_persona(OTHER_SEED, record.genesis_id)
    host_claim = admit(store, founder, host, NOW_MS + 2_000)
    calls = []
    _as_host(monkeypatch, store.path, host_claim, calls, heads=ConnectionError("unreachable"))
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, founder, host_claim)})
    assert response.status_code == 502, response.text
    assert response.json()["host_delivery"] == {"delivered": False, "error": "unreachable"}
    assert [c["method"] for c in calls] == ["GET"]
    with LedgerStore(store.path) as fresh:
        assert host.public_hex in fresh.fold().members


def test_an_append_that_fails_after_the_host_took_its_removal_says_so_plainly(founded, monkeypatch):
    """The heads moved while the host was told (coordinator ruling B: the
    delivery comes before the append, and the append keeps its 409 gate; the
    browser re-signs and posts again, a repeated delivery being a no-op).
    The refusal says the host closed out but the organization did not record
    the removal, and to run Remove again."""
    store, record, founder, _invite_id = founded
    host = derive_persona(OTHER_SEED, record.genesis_id)
    host_claim = admit(store, founder, host, NOW_MS + 2_000)
    calls = []
    _as_host(monkeypatch, store.path, host_claim, calls, heads=[host_claim],
             on_post=lambda: _invites(store, founder, 1, 900))
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, founder, host_claim)})
    assert response.status_code == 409, response.text
    body = response.json()
    assert body["error"].startswith(
        "the host received its removal and closed the organization out, but the "
        "organization did not record the removal")
    assert body["error"].endswith("run Remove again")
    assert body["host_delivery"] == {"delivered": True, "removed": True}
    with LedgerStore(store.path) as fresh:
        assert host.public_hex in fresh.fold().members


def test_a_members_removal_is_delivered_to_no_host(founded, monkeypatch):
    store, record, founder, _invite_id = founded
    bob = derive_persona(OTHER_SEED, record.genesis_id)
    bob_claim = admit(store, founder, bob, NOW_MS + 2_000)
    calls = []
    _as_host(monkeypatch, store.path, "f0" * 32, calls, heads=[])   # a host, but not bob
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, founder, bob_claim)})
    assert response.status_code == 200, response.text
    assert calls == [] and "host_delivery" not in response.json()


def test_an_append_that_fails_after_a_delivery_the_host_did_not_close_out_on_says_what_it_said(
        founded, monkeypatch):
    """The host took the delivery but its merged fold did not show the removal
    (removed false): the refusal never claims a close-out, and reports the
    delivery."""
    store, record, founder, _invite_id = founded
    host = derive_persona(OTHER_SEED, record.genesis_id)
    host_claim = admit(store, founder, host, NOW_MS + 2_000)
    calls = []
    _as_host(monkeypatch, store.path, host_claim, calls, heads=[host_claim],
             post=(200, {"removed": False, "added": 0}, {}),
             on_post=lambda: _invites(store, founder, 1, 900))
    response = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, founder, host_claim)})
    assert response.status_code == 409, response.text
    body = response.json()
    assert "closed the organization out, but" not in body["error"]
    assert body["error"].startswith("the host took the delivery but did not close the "
                                    "organization out")
    assert body["host_delivery"] == {"delivered": True, "removed": False}


def test_a_remove_run_again_after_the_host_closed_out_is_recorded(founded, monkeypatch):
    """The host took its removal and closed out, but the append failed (the
    heads moved); on Remove run again the host answers its heads read that it
    serves no such organization: nothing is sent, and the removal is
    recorded (coordinator ruling on Pass B 275c)."""
    store, record, founder, _invite_id = founded
    host = derive_persona(OTHER_SEED, record.genesis_id)
    host_claim = admit(store, founder, host, NOW_MS + 2_000)
    calls = []
    _as_host(monkeypatch, store.path, host_claim, calls, heads=[host_claim],
             on_post=lambda: _invites(store, founder, 1, 900))
    first = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, founder, host_claim)})
    assert first.status_code == 409, first.text
    calls.clear()
    _as_host(monkeypatch, store.path, host_claim, calls, heads=(
        404, {"error": "this host does not serve that organization",
              "refusal": "unknown-organization"}, {}))
    again = _client().post("/api/network/ledger/revoke", json={
        "org": "testorg", "event": _revoke_wire(store, founder, host_claim)})
    assert again.status_code == 200, again.text
    assert [c["method"] for c in calls] == ["GET"]
    assert again.json()["host_delivery"] == {
        "delivered": False, "already_closed_out": True,
        "text": "the host had already closed the organization out"}
    with LedgerStore(store.path) as fresh:
        assert host.public_hex not in fresh.fold().members

