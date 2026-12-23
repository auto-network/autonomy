"""/api/onboarding/state: the operator's alone, and it only ever closes the gate."""

from __future__ import annotations

import pytest

from tools.dashboard import api_auth, onboarding_state
from tools.graph.schemas.onboarding_state import OnboardingStateV1
from tools.graph.schemas.registry import SchemaValidationError

K = api_auth.ApiPrincipalKind
OPERATOR = api_auth.ApiPrincipal(K.OPERATOR_COOKIE, subject="operator")
ORG_SESSION = api_auth.ApiPrincipal(K.ORG_SESSION, subject="auto-1", org="autonomy")
HOST_SESSION = api_auth.ApiPrincipal(K.LOCAL_SESSION, subject="host-1")


@pytest.fixture
def store(monkeypatch):
    """The machine row, in memory; written payloads must pass the schema."""
    row: dict = {}

    def write(payload):
        OnboardingStateV1.validate(payload)
        row.clear()
        row.update(payload)
    monkeypatch.setattr(onboarding_state, "read_state", lambda: dict(row))
    monkeypatch.setattr(onboarding_state, "_write", write)
    return row


def _as(monkeypatch, principal):
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: principal)


def test_operator_records_each_step(test_client, monkeypatch, store):
    _as(monkeypatch, OPERATOR)
    assert test_client.get("/api/onboarding/state").json() == {"ok": True, "state": {}}
    for body in ({"org_step": "skipped"}, {"vault_remote_unlock": "local_only"}, {"finished": True}):
        r = test_client.post("/api/onboarding/state", json=body)
        assert r.status_code == 200, r.text
    state = test_client.get("/api/onboarding/state").json()["state"]
    assert state["org_step"] == "skipped"
    assert state["vault_remote_unlock"] == "local_only"
    assert state["finished_at"] and state["org_step_at"] and state["vault_remote_unlock_at"]


@pytest.mark.parametrize("body", [
    {"vault_remote_unlock": "always"},
    {"org_step": "later"},
    {"finished": False},
    {"enabled": True},
    {},
])
def test_unknown_fields_and_values_are_refused(test_client, monkeypatch, store, body):
    _as(monkeypatch, OPERATOR)
    assert test_client.post("/api/onboarding/state", json=body).status_code == 400
    assert store == {}


@pytest.mark.parametrize("principal", [ORG_SESSION, HOST_SESSION], ids=["org-session", "host-session"])
def test_a_session_can_neither_read_nor_write(test_client, monkeypatch, store, principal):
    store["vault_remote_unlock"] = "local_only"
    _as(monkeypatch, principal)
    assert test_client.get("/api/onboarding/state").status_code == 403
    r = test_client.post("/api/onboarding/state", json={"vault_remote_unlock": "allowed"})
    assert r.status_code == 403
    assert store == {"vault_remote_unlock": "local_only"}


def test_schema_refuses_what_the_route_refuses():
    with pytest.raises(SchemaValidationError):
        OnboardingStateV1.validate({"vault_remote_unlock": "always"})
    with pytest.raises(SchemaValidationError):
        OnboardingStateV1.validate({"enabled": True})
    OnboardingStateV1.validate({})


# ── The gate: a finish only closes it ─────────────────────────────────

@pytest.mark.parametrize("ident, org, row, open_", [
    (True, True, {}, False),                        # an existing machine with no row stays past onboarding
    (True, False, {}, True),                        # identity, no org, not finished: still onboarding
    (True, False, {"finished_at": "2026-12-23T05:00:00Z"}, False),   # Just me for now, then finished
    (True, False, {"org_step": "skipped"}, True),   # skipping the org alone doesn't finish
    (False, False, {"finished_at": "2026-12-23T05:00:00Z"}, True),   # no identity: always onboarding
])
def test_gate(monkeypatch, ident, org, row, open_):
    from tools.dashboard import server
    monkeypatch.setattr(server, "_has_personal_identity", lambda: ident)
    monkeypatch.setattr(server, "_has_collaborative_org", lambda: org)
    monkeypatch.setattr(onboarding_state, "read_state", lambda: dict(row))
    assert server._welcome_gate_open() is open_
