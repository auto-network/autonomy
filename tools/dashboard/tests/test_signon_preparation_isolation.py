"""Sign-in preparation must isolate failures, not turn one bad input into a
lockout of every sign-in method.

``signon_preparation.collect()`` is awaited by the browser BEFORE the
credential POST on the password, passkey AND recovery paths. If any single
input raises — one organization's ledger, the fleet runtime read, the
personal vault inventory — ``get_preparation`` answers 503 and the operator
cannot sign in at all, including with the recovery code. Before fa760a61 the
unlock plan isolated failures per organization and a failed fleet read was
reported as unreadable and skipped.

Each test here stubs every OTHER input healthy and breaks exactly one.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import (
    fleet_enrollment_routes as fleet,
    identity_routes,
    link_serving_supervisor,
    network_routes,
    org_storage_delegate,
    signon_preparation,
    vault_routes,
)


def _entry(slug: str) -> dict:
    return {
        "slug": slug,
        "genesis_id": "ab" * 32,
        "org_uuid": "8a2d6c7a-498c-42ba-a4a6-b3b27a024bac",
        "committed_membership_org": True,
        "checkpoint": {"needed": False},
    }


@pytest.fixture
def healthy(monkeypatch):
    """Every preparation input answers; tests then break exactly one."""
    monkeypatch.setattr(identity_routes, "_personal_member",
                        lambda: SimpleNamespace(payload={"root_pub": "cd" * 32}))
    monkeypatch.setattr(vault_routes, "root_anchor_inventory", lambda: {"anchors": []})
    monkeypatch.setattr(fleet, "runtime_preparation",
                        lambda: JSONResponse({"enabled": False}))
    monkeypatch.setattr(fleet, "_local_completion_state", lambda: (None, None, None))
    monkeypatch.setattr(link_serving_supervisor, "serve_cert_state", lambda org: {})
    monkeypatch.setattr(network_routes, "_first_member", lambda set_id, org: None)
    monkeypatch.setattr(org_storage_delegate, "prepare",
                        lambda org: {"key_exists": False, "parents": []})
    monkeypatch.setattr(signon_preparation, "organization_plans",
                        lambda: iter([(_entry("good"), "ef" * 32), (_entry("bad"), "ef" * 32)]))
    monkeypatch.setattr(signon_preparation, "organization_encryption_recovery",
                        lambda org: {"genesis_id": "ab" * 32, "counter": 0, "credentials": []})


_VAULT = {"root_pub": "cd" * 32, "inventory": {"anchors": []}}


def _prepared_slugs(result: dict) -> list[str]:
    return [o["slug"] for o in result["organizations"] if not o.get("error")]


def test_one_organizations_failure_does_not_block_sign_in(healthy, monkeypatch):
    """One corrupt or half-migrated org ledger must cost THAT org its
    preparation, not the operator every sign-in method."""
    def prepare(org):
        if org == "bad":
            raise RuntimeError("ledger has no genesis event")
        return {"key_exists": False, "parents": []}

    monkeypatch.setattr(org_storage_delegate, "prepare", prepare)

    result = signon_preparation.collect()

    assert result["vault"] == _VAULT
    assert _prepared_slugs(result) == ["good"]
    bad = [o for o in result["organizations"] if o["slug"] == "bad"]
    # Reported as unavailable, or omitted — never raised.
    assert not bad or bad[0].get("error")


def test_encryption_preparation_failure_preserves_signing_and_other_org_inputs(healthy, monkeypatch):
    def prepare(org):
        if org == "bad":
            raise ValueError("cannot read credential records")
        return {"genesis_id": "ab" * 32, "counter": 0, "credentials": []}
    monkeypatch.setattr(signon_preparation, "organization_encryption_recovery", prepare)
    result = signon_preparation.collect()
    assert _prepared_slugs(result) == ["good", "bad"]
    assert result["organizations"][0]["encryption_recovery"]["counter"] == 0
    assert result["organizations"][1]["encryption_recovery"]["error"]
    assert "storage_delegate" in result["organizations"][1]


def test_fleet_runtime_failure_does_not_block_sign_in(healthy, monkeypatch):
    """A stale roster row or a connector that is down is a fleet problem;
    the personal root still opens and every org still prepares."""
    monkeypatch.setattr(fleet, "runtime_preparation",
                        lambda: JSONResponse({"error": "roster mismatch"}, status_code=400))

    result = signon_preparation.collect()

    assert result["vault"] == _VAULT
    assert _prepared_slugs(result) == ["good", "bad"]
    assert not result["runtime"] or result["runtime"].get("error")


def test_route_answers_sealed_preparation_when_one_org_fails(healthy, monkeypatch):
    """End to end: the GET must be 200 with ciphertext, not 503, when one
    organization's preparation raises."""
    import json
    from tools.vault.personal_object import derive_delegate_audited_recipient
    from tools.network.idkit import sealing
    private, public = derive_delegate_audited_recipient(b"r" * 32)
    class _Store:
        def __init__(self, *_a, **_k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get_delegate_audited_recipient(self):
            return public

    monkeypatch.setattr(signon_preparation, "VaultStore", _Store)
    monkeypatch.setattr(signon_preparation, "_scoped_db", lambda *_a, **_k: ":memory:")

    def prepare(org):
        if org == "bad":
            raise RuntimeError("ledger has no genesis event")
        return {"key_exists": False, "parents": []}

    monkeypatch.setattr(org_storage_delegate, "prepare", prepare)
    app = Starlette(routes=[
        Route("/api/identity/unlock/preparation", signon_preparation.get_preparation),
    ])
    with TestClient(app) as client:
        response = client.get("/api/identity/unlock/preparation")
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"sealed"}
    decrypted = json.loads(sealing.open(bytes.fromhex(response.json()["sealed"]),
                                       private, signon_preparation.PURPOSE))
    assert _prepared_slugs(decrypted) == ["good"]
    assert decrypted["organizations"][1]["error"]


def test_plan_failure_does_not_abort_iteration_before_healthy_org(monkeypatch):
    from tools.graph import org_ops
    monkeypatch.setattr(org_ops, "list_orgs", lambda: [
        SimpleNamespace(slug="bad"), SimpleNamespace(slug="good")])
    monkeypatch.setattr(org_ops, "persona_pub_for_org", lambda genesis: "ef" * 32)
    def plan(slug, *_args):
        if slug == "bad":
            raise RuntimeError("ledger read failed")
        return _entry(slug)
    monkeypatch.setattr(network_routes, "_org_unlock_plan", plan)
    plans = list(signon_preparation.organization_plans())
    assert plans[0] == ({"slug": "bad", "error": "organization-preparation-unavailable"}, None)
    assert plans[1][0] == _entry("good")


def test_checkpoint_failure_does_not_block_another_org(healthy, monkeypatch):
    from tools.dashboard import membership_checkpoint
    bad = _entry("bad")
    bad["checkpoint"]["needed"] = True
    monkeypatch.setattr(signon_preparation, "organization_plans", lambda: iter([
        (bad, "ef" * 32), (_entry("good"), "ef" * 32)]))
    def fail(*_args, **_kwargs):
        raise RuntimeError("checkpoint read failed")
    monkeypatch.setattr(membership_checkpoint, "checkpoint_due", fail)
    result = signon_preparation.collect()
    assert _prepared_slugs(result) == ["good"]
    assert result["organizations"][0]["error"]


@pytest.mark.parametrize("owner,name,key", [
    (fleet, "_local_completion_state", "completion"),
    (link_serving_supervisor, "serve_cert_state", "personal_serve"),
    (vault_routes, "root_anchor_inventory", "vault"),
])
def test_other_unavailable_inputs_remain_explicit_failures(healthy, monkeypatch, owner, name, key):
    def fail(*_args):
        raise RuntimeError("input read failed")
    monkeypatch.setattr(owner, name, fail)
    result = signon_preparation.collect()
    assert result[key]["error"]
    assert _prepared_slugs(result) == ["good", "bad"]


def test_the_join_window_prepares_only_the_joined_organization(healthy):
    """C6 scope (reviewer on d1c8f293): the join page runs the sign-in's
    phases for the organization it just installed only; every other
    organization's maintenance is neither run nor reported there."""
    result = signon_preparation.collect(only_org="good")
    assert [o["slug"] for o in result["organizations"]] == ["good"]
    assert result["vault"] == _VAULT          # personal inputs unchanged
    everything = signon_preparation.collect()
    assert sorted(o["slug"] for o in everything["organizations"]) == ["bad", "good"]


def test_personal_serve_carries_the_renewal_rule(healthy, monkeypatch):
    """A personal credential still valid inside its renewal window reads
    status ok; the preparation must also say it is due (the one rule,
    serve_cert_requirement), or the unlock skips it until it has expired."""
    monkeypatch.setattr(link_serving_supervisor, "serve_cert_state",
                        lambda org, now=None: {"status": "ok", "row": {
                            "dns01_cert": "{}", "not_after": int(__import__("time").time()) + 86400}})
    result = signon_preparation.collect()
    assert result["personal_serve"]["status"] == "ok"
    assert result["personal_serve"]["required"] is True


def test_an_organization_sign_in_cannot_prepare_is_reported_with_what_is_missing(monkeypatch):
    """auto-7nsl8 (from the auto-jq9yt inventory): an organization with no
    founded ledger or no recorded persona for this
    node was skipped by organization_plans with no entry, so the sign-in
    reported nothing for an organization whose storage key and maintenance
    were in fact never prepared. Each is now an organization-preparation
    failure naming that organization and the one thing missing; a fully
    prepared organization is unchanged."""
    from tools.graph import org_ops
    monkeypatch.setattr(org_ops, "list_orgs", lambda: [SimpleNamespace(slug=s) for s in (
        "unfounded", "unregistered", "no-persona", "good")])
    monkeypatch.setattr(org_ops, "persona_pub_for_org",
                        lambda genesis: None if genesis == "cc" * 32 else "ef" * 32)

    def plan(slug, *_args):
        entry = _entry(slug)
        if slug == "unfounded":
            entry.update(genesis_id=None, committed_membership_org=False)
        if slug == "unregistered":
            entry.update(org_uuid=None, committed_membership_org=False)
        if slug == "no-persona":
            entry.update(genesis_id="cc" * 32)
        return entry

    monkeypatch.setattr(network_routes, "_org_unlock_plan", plan)
    plans = list(signon_preparation.organization_plans())
    assert [p for p in plans if "error" in p[0]] == [
        ({"slug": "unfounded", "error": "org-not-founded"}, None),
        ({"slug": "no-persona", "error": "org-persona-missing"}, None),
    ]
    assert plans[3] == (_entry("good"), "ef" * 32)
    # Founded and not registered with auto.network (auto-za800): prepared like
    # any other, without the registry's part.
    unregistered, persona = plans[1]
    assert persona == "ef" * 32 and unregistered["genesis_id"] == _entry("unregistered")["genesis_id"]
    assert unregistered["checkpoint"]["needed"] is False
    assert unregistered["serve_cert"]["required"] is False
