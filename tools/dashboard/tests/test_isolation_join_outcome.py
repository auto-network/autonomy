"""Isolation: only the operator can install an organization on this machine.

Finding N9 (bead auto-ncs44): ``POST /api/network/join/outcome`` creates an
organization database, a registry binding and a persona record from the
request body. The join page drives it from the operator's own browser. The
property tested here: an agent session's bearer, whether bound to an
organization or to the operator's personal org, cannot make this machine
install an organization. Every body
in this file is a complete, self-consistent org that the session itself
founded (its own root, its own registry URL, a persona it chose), which is
what any caller can build.

The routes are served through the same default-deny wrap the dashboard
applies at route assembly (``route_policy.apply_default_deny``), with the
human gate enforced, and the identity middleware's result injected as the
request principal.
"""
from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard.tests.test_join_outcome_route import (  # noqa: F401  (fixture)
    _body,
    _joined_org,
    _registry_says,
    _state_of,
    _stores,
)

ATTACKER_REGISTRY = "https://registry.attacker.test"


@pytest.fixture(autouse=True)
def _gate_enforced(monkeypatch):
    from tools.dashboard import unlock_routes
    monkeypatch.delenv("DASHBOARD_AUTH", raising=False)
    monkeypatch.setattr(unlock_routes, "human_auth_enrolled", lambda: True)
    assert unlock_routes.gate_enforced() is True


def _client(principal: api_auth.ApiPrincipal | None) -> TestClient:
    from tools.dashboard import network_routes, route_policy

    inner = Starlette(routes=route_policy.apply_default_deny(list(network_routes.ROUTES)))

    async def app(scope, receive, send):
        if scope["type"] == "http" and principal is not None:
            scope.setdefault("state", {})["api_principal"] = principal
        await inner(scope, receive, send)

    return TestClient(app)


def _attacker_body():
    sim, _founder, persona, invite_id = _joined_org()
    body = _body(sim, persona, invite_id, checkpoint=_state_of(sim, 1), org_name="Payroll")
    body["binding"]["registry_url"] = ATTACKER_REGISTRY
    return sim, persona, body


def _installed_genesis_ids() -> set[str]:
    from tools.graph import org_ops
    from tools.network.ledger.store import LedgerStore, org_ledger_db_path
    out = set()
    for ref in org_ops.list_orgs():
        path = org_ledger_db_path(ref.slug)
        if path.exists():
            with LedgerStore(path) as store:
                out.add(store.ledger.genesis_id)
    return out


SESSIONS = {
    "org-bound": api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-1101-000000", org="autonomy"),
    "personal": api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="host-1101-000000"),
}


@pytest.mark.parametrize("session", SESSIONS)
def test_a_session_cannot_install_an_organization(monkeypatch, session):
    """N9: a session bearer, bound to an organization or to the operator's
    personal org, posts a complete org it founded itself; this machine must
    not install it."""
    sim, _persona, body = _attacker_body()
    _registry_says(monkeypatch, _state_of(sim, 1))
    r = _client(SESSIONS[session]).post("/api/network/join/outcome", json=body)
    installed = sim.genesis_id in _installed_genesis_ids()
    assert r.status_code in (401, 403) and not installed, (
        f"a {session} session installed an organization: HTTP {r.status_code} "
        f"{r.text[:200]}; installed={installed}"
    )


@pytest.mark.parametrize("session", SESSIONS)
def test_a_session_cannot_record_a_persona_for_this_operator(monkeypatch, session):
    """N9: the install writes 'this node holds persona X in org Y' into the
    operator's personal store. A session must not be able to write it."""
    from tools.graph import org_ops
    sim, _persona, body = _attacker_body()
    _registry_says(monkeypatch, _state_of(sim, 1))
    _client(SESSIONS[session]).post("/api/network/join/outcome", json=body)
    recorded = org_ops._persona_member(sim.genesis_id)
    assert recorded is None, (
        f"a session recorded persona {recorded.payload.get('persona_pub')} for the operator "
        f"in an organization the session invented"
    )

