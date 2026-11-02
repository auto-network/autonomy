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
