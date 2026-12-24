"""/api/onboarding/state: the operator's browser alone, the vault answer only
from the signed-in operator, and a finish that only ever closes the gate."""

from __future__ import annotations

import threading
import time

import pytest

from tools.dashboard import api_auth, onboarding_state, unlock_routes
from tools.graph import settings_ops
from tools.graph.schemas.onboarding_state import SET_ID, OnboardingStateV1
from tools.graph.schemas.registry import SchemaValidationError

K = api_auth.ApiPrincipalKind
OPERATOR = api_auth.ApiPrincipal(K.OPERATOR_COOKIE, subject="operator")
NOBODY = api_auth.COMPATIBILITY_PRINCIPAL
ORG_SESSION = api_auth.ApiPrincipal(K.ORG_SESSION, subject="auto-1", org="autonomy")
HOST_SESSION = api_auth.ApiPrincipal(K.LOCAL_SESSION, subject="host-1")
OTHER_MACHINE = api_auth.ApiPrincipal(K.REMOTE_MACHINE, subject="laptop")

URL = "https://testserver/api/onboarding/state"
SAME_ORIGIN = {"Origin": "https://testserver"}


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
    monkeypatch.setattr(onboarding_state, "_has_personal_identity", lambda: True)
    monkeypatch.setattr(onboarding_state, "_setup_open", lambda: True)
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)
    return row


def _as(monkeypatch, principal):
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: principal)


def test_operator_records_each_step(test_client, monkeypatch, store):
    _as(monkeypatch, OPERATOR)
    assert test_client.get(URL).json() == {"ok": True, "state": {}}
    for body in ({"org_step": "skipped"}, {"vault_remote_unlock": "local_only"}, {"finished": True}):
        r = test_client.post(URL, json=body, headers=SAME_ORIGIN)
        assert r.status_code == 200, r.text
    state = test_client.get(URL).json()["state"]
    assert state["org_step"] == "skipped"
    assert state["vault_remote_unlock"] == "local_only"
    assert state["finished_at"] and state["org_step_at"] and state["vault_remote_unlock_at"]


@pytest.mark.parametrize("body", [
    {"vault_remote_unlock": "always"},
    {"org_step": "later"},
    {"finished": False},
    {"enabled": True},
    {"address_waiting": "javascript:alert(1)"},
    {"address_waiting": 5},
    {},
])
def test_unknown_fields_and_values_are_refused(test_client, monkeypatch, store, body):
    _as(monkeypatch, OPERATOR)
    assert test_client.post(URL, json=body, headers=SAME_ORIGIN).status_code == 400
    assert store == {}


@pytest.mark.parametrize("principal", [ORG_SESSION, HOST_SESSION, OTHER_MACHINE],
                         ids=["org-session", "host-session", "operator-from-another-machine"])
def test_only_the_operators_browser_reads_or_writes(test_client, monkeypatch, store, principal):
    store["vault_remote_unlock"] = "local_only"
    _as(monkeypatch, principal)
    assert test_client.get(URL).status_code == 403
    r = test_client.post(URL, json={"vault_remote_unlock": "allowed"}, headers=SAME_ORIGIN)
    assert r.status_code == 403
    assert store == {"vault_remote_unlock": "local_only"}


@pytest.mark.parametrize("headers", [{}, {"Origin": "https://evil.example"}], ids=["no-origin", "other-origin"])
def test_a_cross_site_post_is_refused(test_client, monkeypatch, store, headers):
    _as(monkeypatch, OPERATOR)
    assert test_client.post(URL, json={"finished": True}, headers=headers).status_code == 403
    assert store == {}


def test_before_enrolment_nobody_sets_the_vault_answer(test_client, monkeypatch, store):
    """With the gate open anybody on the network arrives as the operator would;
    the organization step may be recorded, the vault answer may not."""
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: False)
    _as(monkeypatch, NOBODY)
    assert test_client.post(URL, json={"vault_remote_unlock": "allowed"}).status_code == 403
    assert test_client.post(URL, json={"org_step": "skipped"}).status_code == 200
    assert "vault_remote_unlock" not in store


def test_the_vault_answer_needs_a_personal_identity(test_client, monkeypatch, store):
    monkeypatch.setattr(onboarding_state, "_has_personal_identity", lambda: False)
    _as(monkeypatch, OPERATOR)
    r = test_client.post(URL, json={"vault_remote_unlock": "allowed"}, headers=SAME_ORIGIN)
    assert r.status_code == 403
    assert store == {}


def test_two_answers_at_once_both_stand(monkeypatch):
    """The finish and the vault answer, sent at the same moment."""
    row: dict = {}

    def slow_read():
        snapshot = dict(row)
        time.sleep(0.05)
        return snapshot

    def write(payload):
        row.clear()
        row.update(payload)
    monkeypatch.setattr(onboarding_state, "read_state", slow_read)
    monkeypatch.setattr(onboarding_state, "_write", write)
    threads = [threading.Thread(target=onboarding_state.apply, args=(body,))
               for body in ({"finished": True}, {"vault_remote_unlock": "local_only"})]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert row["finished_at"] and row["vault_remote_unlock"] == "local_only"


def test_a_generic_settings_write_is_refused(tmp_path, monkeypatch):
    """`graph set add` from any session cannot set it past the route."""
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    with settings_ops.generic_write():
        with pytest.raises(settings_ops.ProtectedSettingError, match="written only by the dashboard"):
            settings_ops.write_by_key(SET_ID, 1, "default", {"vault_remote_unlock": "allowed"},
                                      org="machine")


def test_an_organization_made_in_the_set_up_is_recorded_by_the_server(monkeypatch, store):
    # Founding (POST /api/orgs) and joining (the join's outcome) record it
    # where they happen, only while the set-up was open before; so a page read
    # anew at that moment still shows the set-up as under way.
    onboarding_state.note_org_made(False)
    assert store == {}
    onboarding_state.note_org_made(True)
    assert onboarding_state.read_state()["org_step"] == "created"


def test_the_address_waited_for_is_kept_until_opened_or_put_away(test_client, monkeypatch, store):
    # 'Go on here' records the address waited for (no browser storage); the
    # front page asks and speaks only while it stands; opening it or putting
    # it away clears it.
    _as(monkeypatch, OPERATOR)
    origin = "https://home.maya12.serve.auto.network"
    r = test_client.post(URL, json={"address_waiting": origin}, headers=SAME_ORIGIN)
    assert r.status_code == 200 and r.json()["state"]["address_waiting"] == origin
    r = test_client.post(URL, json={"address_waiting": ""}, headers=SAME_ORIGIN)
    assert r.status_code == 200 and "address_waiting" not in r.json()["state"]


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


# ── http://localhost, where a person sets up at the computer ──────────────

def test_plain_http_localhost_with_its_own_origin_may_record(test_client, monkeypatch, store):
    _as(monkeypatch, OPERATOR)
    r = test_client.post("http://localhost/api/onboarding/state", json={"org_step": "skipped"},
                         headers={"Origin": "http://localhost"})
    assert r.status_code == 200, r.text
    assert store["org_step"] == "skipped"


@pytest.mark.parametrize("url, origin", [
    ("http://localhost/api/onboarding/state", "http://evil.example"),
    ("http://localhost/api/onboarding/state", "http://localhost:9999"),
    ("http://dashboard.example/api/onboarding/state", "http://dashboard.example"),
], ids=["other-site", "other-port", "plain-http-not-loopback"])
def test_plain_http_is_refused_anywhere_else(test_client, monkeypatch, store, url, origin):
    _as(monkeypatch, OPERATOR)
    assert test_client.post(url, json={"finished": True}, headers={"Origin": origin}).status_code == 403
    assert store == {}


def test_a_machine_set_up_long_ago_never_records_a_finish(test_client, monkeypatch, store):
    """The operator's own /welcome (start=1, assistant=1) with the gate closed:
    'finished' is dropped, so their '/' never changes; other fields still record."""
    monkeypatch.setattr(onboarding_state, "_setup_open", lambda: False)
    _as(monkeypatch, OPERATOR)
    r = test_client.post(URL, json={"finished": True}, headers=SAME_ORIGIN)
    assert r.status_code == 200
    assert "finished_at" not in store
    r = test_client.post(URL, json={"finished": True, "org_step": "skipped"}, headers=SAME_ORIGIN)
    assert r.status_code == 200 and store.get("org_step") == "skipped" and "finished_at" not in store


# ── where '/' leads ──────────────────────────────────────────────────────

def _home(test_client, monkeypatch, switches):
    from tools.dashboard import harness_bootstrap as hb, server
    monkeypatch.setattr(hb, "has_verified_harness", lambda: True)
    monkeypatch.setattr(server, "_has_personal_identity", lambda: True)
    monkeypatch.setattr(server, "_has_collaborative_org", lambda: True)
    monkeypatch.setattr(server, "_fleet_enrollment_first_render", lambda: None)
    monkeypatch.setattr(server, "_plugin_enabled_map", switches)
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: False)   # signed in: past the human gate
    monkeypatch.setattr(unlock_routes, "human_auth_enrolled", lambda: False)
    return test_client.get("/", follow_redirects=False).headers["location"]


@pytest.mark.parametrize("finished_at", [None, "2026-12-23T10:00:00Z"])
def test_every_machine_opens_at_home_however_it_was_set_up(test_client, monkeypatch, store, finished_at):
    if finished_at:
        store["finished_at"] = finished_at
    assert _home(test_client, monkeypatch, lambda: {"summary": True}) == "/summary?home=1"


def test_switches_that_cannot_be_read_still_lead_home(test_client, monkeypatch, store):
    def broken():
        raise RuntimeError("store unreadable")
    assert _home(test_client, monkeypatch, broken) == "/summary?home=1"


def test_without_that_page_the_board_opens(test_client, monkeypatch, store):
    assert _home(test_client, monkeypatch, lambda: {"summary": False}) == "/beads"
