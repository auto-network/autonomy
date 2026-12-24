"""The dashboard's side of its passkey gate (tools/dashboard/passkey_gate.py):
the record, the one-time enrollment token, the helper's projection and
container, and the two callbacks the helper makes."""

from __future__ import annotations

import json
import os
import shutil
import time
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import network_routes, passkey_gate
from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.machine_vault import MACHINE_VAULT_AUDITED_SET_ID
from tools.network import passkey_gate as helper

HOST = "dashboard.alice-25dacd12af16373e566c.serve.auto.network"


@pytest.fixture
def gate_env(tmp_path, monkeypatch):
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("personal", type_="personal", path=orgs / "personal.db").close()
    GraphDB.create_org_db("machine", type_="personal", path=orgs / "machine.db").close()
    # The machine vault rows the module writes (cookie key, helper secret,
    # the open token) are plain Settings here: nothing is sealed.
    store: dict[str, dict] = {}

    def read_set_key(set_id, key, *, org=None, peers=None):
        if set_id == MACHINE_VAULT_AUDITED_SET_ID:
            return {"payload": store[key]} if key in store else None
        return real_read(set_id, key, org=org, peers=peers)

    def write_by_key(set_id, revision, key, payload, *, org=None, **kw):
        if set_id == MACHINE_VAULT_AUDITED_SET_ID:
            store[key] = dict(payload)
            return "vault-row"
        return real_write(set_id, revision, key, payload, org=org, **kw)

    real_read, real_write = settings_ops.read_set_key, settings_ops.write_by_key
    monkeypatch.setattr(settings_ops, "read_set_key", read_set_key)
    monkeypatch.setattr(settings_ops, "write_by_key", write_by_key)
    runtime = tmp_path / "keycache" / "service-auth"
    runtime.mkdir(parents=True)
    monkeypatch.setattr(passkey_gate, "RUNTIME_ROOT", runtime)
    monkeypatch.setattr(passkey_gate, "assert_memory_backed", lambda path: None)
    monkeypatch.setattr(passkey_gate, "_own_runtime_cache", None)
    monkeypatch.setattr(passkey_gate, "_last_materialization", None)
    monkeypatch.setattr(passkey_gate, "own_runtime",
                        lambda: ("autonomy-node:local", {"type": "volume", "source": "autonomy_autonomy-code"}))
    minted: list[dict] = []
    monkeypatch.setattr(passkey_gate.auth_db, "insert_scoped_service_token",
                        lambda token_hash, name, **kw: minted.append({"hash": token_hash, "name": name, **kw}))
    yield SimpleNamespace(vault=store, runtime=runtime, minted=minted)
    GraphDB.close_all_pooled()


def _credential(**overrides):
    return {
        "token": overrides.pop("token", None), "credential_id": "Y3JlZC0x", "public_key": "cHVibGljLWtleQ",
        "sign_count": 0, "transports": ["internal"], "rp_id": HOST, **overrides,
    }


# ── record and token ───────────────────────────────────────────────────

def test_fresh_record_has_nothing_and_enrollment_closed(gate_env):
    assert passkey_gate.record()["credentials"] == []
    assert passkey_gate.enrolled_count() == 0
    assert passkey_gate.enrollment_state() == {"open": False, "expires_at": None}
    assert passkey_gate.open_token() is None
    assert passkey_gate.enrollment_url("https://" + HOST) is None


def test_open_enrollment_mints_a_token_whose_plaintext_lives_only_in_the_vault(gate_env):
    minted = passkey_gate.open_enrollment(opened_by="onboarding", now=1_000_000)
    assert minted["expires_at"] == 1_000_000 + passkey_gate.ENROLLMENT_TTL_S
    row = passkey_gate.record()
    assert row["enrollment"]["open"] is True
    assert row["enrollment"]["token_sha256"] == helper.token_sha256(minted["token"])
    assert minted["token"] not in json.dumps(row)
    assert json.loads(gate_env.vault[passkey_gate.TOKEN_VAULT_KEY]["value"])["token"] == minted["token"]
    assert passkey_gate.open_token(now=1_000_001)["token"] == minted["token"]
    assert passkey_gate.enrollment_url("https://" + HOST, now=1_000_001) == (
        f"https://{HOST}/oauth2/enroll?token={minted['token']}")
    # Expired: closed, no link.
    assert passkey_gate.enrollment_state(now=minted["expires_at"] + 1) == {"open": False, "expires_at": None}
    assert passkey_gate.open_token(now=minted["expires_at"] + 1) is None
    # Re-opening replaces the token; closing wipes it.
    again = passkey_gate.open_enrollment(opened_by="operator", now=1_000_100)
    assert again["token"] != minted["token"]
    assert passkey_gate.open_token(now=1_000_101)["token"] == again["token"]
    passkey_gate.close_enrollment()
    assert passkey_gate.enrollment_state(now=1_000_102)["open"] is False
    assert passkey_gate.open_token(now=1_000_102) is None


def test_register_credential_needs_the_open_token_and_closes_enrollment(gate_env):
    with pytest.raises(passkey_gate.GateRefusal) as refused:
        passkey_gate.register_credential(_credential(token="never-minted"))
    assert refused.value.code == "enrollment_closed" and refused.value.status == 403
    minted = passkey_gate.open_enrollment(opened_by="onboarding")
    saved = passkey_gate.register_credential(_credential(token=minted["token"]))
    assert [c["credential_id"] for c in saved["credentials"]] == ["Y3JlZC0x"]
    assert saved["credentials"][0]["rp_id"] == HOST
    assert saved.get("enrollment") is None
    assert passkey_gate.open_token() is None
    # The token is single-use: the same one is refused now.
    with pytest.raises(passkey_gate.GateRefusal) as again:
        passkey_gate.register_credential(_credential(token=minted["token"], credential_id="b3RoZXI"))
    assert again.value.code == "enrollment_closed"
    # A second enrollment under a new token cannot re-register the same id.
    second = passkey_gate.open_enrollment(opened_by="operator")
    with pytest.raises(passkey_gate.GateRefusal) as dup:
        passkey_gate.register_credential(_credential(token=second["token"]))
    assert dup.value.code == "credential_exists"
    passkey_gate.register_credential(_credential(token=second["token"], credential_id="b3RoZXI"))
    assert passkey_gate.enrolled_count() == 2
    passkey_gate.update_sign_count("Y3JlZC0x", 9)
    passkey_gate.update_sign_count("Y3JlZC0x", 3)  # never backwards
    assert passkey_gate.record()["credentials"][0]["sign_count"] == 9
    assert [c["credential_id"] for c in passkey_gate.revoke_credential("Y3JlZC0x")["credentials"]] == ["b3RoZXI"]
    with pytest.raises(passkey_gate.GateRefusal):
        passkey_gate.revoke_credential("Y3JlZC0x")


# ── the helper's projection and container ──────────────────────────────

def test_materialize_writes_the_projection_and_describes_the_helper_container(gate_env):
    minted = passkey_gate.open_enrollment(opened_by="onboarding")
    first = passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    assert first.helper_id == "dashboard-passkey"
    directory = gate_env.runtime / "dashboard-passkey"
    assert first.runtime_dir == str(directory)
    projection = json.loads((directory / "gate.json").read_text())
    assert projection["rp_id"] == helper.gate_rp_id(HOST) and projection["origin"] == "https://" + HOST
    assert projection["origins"] == ["https://" + HOST]
    assert projection["dashboard_upstream"] == "172.16.0.9:8081"
    assert projection["credentials"] == []
    assert projection["enrollment"]["token_sha256"] == helper.token_sha256(minted["token"])
    assert minted["token"] not in (directory / "gate.json").read_text()
    assert set(projection["enrollment"]) == {"open", "token_sha256", "expires_at"}
    assert len(bytes.fromhex((directory / "cookie-secret").read_text())) == 32
    assert (directory / "helper-secret").read_text() == passkey_gate.helper_secret()
    assert (directory / "cookie-secret").stat().st_mode & 0o777 == 0o600
    service = first.service
    assert service["image"] == "autonomy-node:local"
    assert service["command"] == ["--runtime", "/run/gate", "--port", "4181"]
    assert service["volumes"][1] == {"type": "volume", "source": "autonomy_autonomy-code", "target": "/app", "read_only": True}
    # The record changed: the projection is rewritten and the revision moves.
    passkey_gate.register_credential(_credential(token=minted["token"]))
    projection = json.loads((directory / "gate.json").read_text())
    assert projection["enrollment"] is None
    assert projection["credentials"] == [{"credential_id": "Y3JlZC0x", "public_key": "cHVibGljLWtleQ",
                                          "sign_count": 0, "transports": ["internal"], "rp_id": HOST}]
    second = passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    assert second.revision != first.revision
    assert second.service == first.service, "what is read at every request needs no new container"
    # A credential enrolled for another hostname is not offered on this one.
    other = passkey_gate.open_enrollment(opened_by="operator")
    passkey_gate.register_credential(_credential(token=other["token"], credential_id="b3RoZXI", rp_id="other.example"))
    assert [c["credential_id"] for c in passkey_gate.projection(HOST, "x:1")["credentials"]] == ["Y3JlZC0x"]


def test_helper_credential_is_a_scoped_service_token_for_its_two_routes(gate_env):
    """Windows run 9: a bespoke secret was refused by the API's default-deny
    gate (policy=authenticated). The helper now holds the dashboard's own
    machine credential, scoped to exactly its two callback routes."""
    import hashlib

    token = passkey_gate.helper_secret(now=1_000_000)
    assert len(gate_env.minted) == 1
    mint = gate_env.minted[0]
    assert mint["hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert mint["name"] == "dashboard-passkey"
    assert mint["capabilities"] == [
        {"method": "POST", "path": "/api/network/remote-access/gate/registered"},
        {"method": "POST", "path": "/api/network/remote-access/gate/sign-count"},
        {"method": "POST", "path": "/api/network/remote-access/gate/handoff"},
    ]
    assert mint["expires_at"] == 1_000_000 + passkey_gate.HELPER_TOKEN_TTL_S
    # Reused while it has more than a day left; re-minted when it does not.
    assert passkey_gate.helper_secret(now=1_000_000 + 5 * 86400) == token
    assert len(gate_env.minted) == 1
    fresh = passkey_gate.helper_secret(now=1_000_000 + passkey_gate.HELPER_TOKEN_TTL_S - 3600)
    assert fresh != token and len(gate_env.minted) == 2
    # The routes recognise the token's principal, nothing else.
    from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind

    def request_as(principal):
        return SimpleNamespace(state=SimpleNamespace(api_principal=principal))

    assert passkey_gate.helper_authorized(request_as(
        ApiPrincipal(ApiPrincipalKind.EXTERNAL_SERVICE, subject="dashboard-passkey")))
    assert not passkey_gate.helper_authorized(request_as(
        ApiPrincipal(ApiPrincipalKind.EXTERNAL_SERVICE, subject="voice-gateway")))
    assert not passkey_gate.helper_authorized(request_as(
        ApiPrincipal(ApiPrincipalKind.OPERATOR_COOKIE, subject="browser")))
    assert not passkey_gate.helper_authorized(SimpleNamespace(state=SimpleNamespace()))


# ── the callbacks over the routes ──────────────────────────────────────

def _app():
    """The two callback routes behind the real identity middleware, with the
    service-token verifier standing in for auth.db: the helper's bearer
    classifies as its external-service principal, any other bearer as nothing."""
    from starlette.middleware import Middleware

    from tools.dashboard import api_auth

    def authenticate_service(request):
        value = request.headers.get("authorization", "")
        if value == f"Bearer {passkey_gate.helper_secret()}":
            return api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.EXTERNAL_SERVICE, subject="dashboard-passkey")
        return None

    return Starlette(
        routes=[
            Route("/api/network/remote-access/gate/registered", network_routes.post_remote_access_gate_registered, methods=["POST"]),
            Route("/api/network/remote-access/gate/sign-count", network_routes.post_remote_access_gate_sign_count, methods=["POST"]),
            Route("/api/network/remote-access/gate/handoff", network_routes.post_remote_access_gate_handoff, methods=["POST"]),
        ],
        middleware=[Middleware(api_auth.ApiIdentityMiddleware, authenticate_bearer=lambda request: (None, None),
                               verify_cookie=lambda value: None, cookie_name="dash",
                               authenticate_service=authenticate_service)],
    )


def test_gate_callbacks_take_only_the_helper_secret(gate_env):
    minted = passkey_gate.open_enrollment(opened_by="onboarding")
    with TestClient(_app()) as client:
        refused = client.post("/api/network/remote-access/gate/registered", json=_credential(token=minted["token"]),
                              headers={"Authorization": "Bearer wrong"})
        assert refused.status_code == 403 and refused.json()["error"] == "helper_unauthorized"
        assert passkey_gate.enrolled_count() == 0
        headers = {"Authorization": f"Bearer {passkey_gate.helper_secret()}"}
        closed = client.post("/api/network/remote-access/gate/registered", json=_credential(token="stale"), headers=headers)
        assert closed.status_code == 403 and closed.json()["error"] == "enrollment_closed"
        ok = client.post("/api/network/remote-access/gate/registered", json=_credential(token=minted["token"]), headers=headers)
        assert ok.status_code == 200 and ok.json() == {"ok": True, "enrolled": 1}
        assert passkey_gate.enrollment_state()["open"] is False
        count = client.post("/api/network/remote-access/gate/sign-count",
                            json={"credential_id": "Y3JlZC0x", "sign_count": 4}, headers=headers)
        assert count.status_code == 200
        assert passkey_gate.record()["credentials"][0]["sign_count"] == 4
        bad = client.post("/api/network/remote-access/gate/sign-count", json={"sign_count": "x"}, headers=headers)
        assert bad.status_code == 400


def test_two_registrations_racing_on_one_token_enroll_exactly_one_passkey(gate_env):
    """F3: the token is single-use even under two concurrent callbacks. The
    record lock re-reads inside the critical section, so the loser sees the
    token spent."""
    import threading

    minted = passkey_gate.open_enrollment(opened_by="onboarding")
    outcomes: list = []
    barrier = threading.Barrier(2)

    def attempt(credential_id):
        barrier.wait()
        try:
            passkey_gate.register_credential(_credential(token=minted["token"], credential_id=credential_id))
            outcomes.append("ok")
        except passkey_gate.GateRefusal as exc:
            outcomes.append(exc.code)

    threads = [threading.Thread(target=attempt, args=(cid,)) for cid in ("Y3JlZC0x", "b3RoZXI")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(outcomes) == ["enrollment_closed", "ok"], outcomes
    assert passkey_gate.enrolled_count() == 1


def test_revoke_rotates_the_cookie_key_and_rewrites_the_projection(gate_env):
    """A gate cookie is not bound to a credential: revoking a passkey must
    end every session minted so far (U4, a lost device)."""
    minted = passkey_gate.open_enrollment(opened_by="onboarding")
    passkey_gate.register_credential(_credential(token=minted["token"]))
    passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    directory = gate_env.runtime / "dashboard-passkey"
    before = passkey_gate.cookie_secret()
    assert bytes.fromhex((directory / "cookie-secret").read_text()) == before
    old_cookie = helper.mint_cookie(before)
    passkey_gate.revoke_credential("Y3JlZC0x")
    after = passkey_gate.cookie_secret()
    assert after != before
    assert bytes.fromhex((directory / "cookie-secret").read_text()) == after
    assert not helper.cookie_valid(after, old_cookie)
    assert json.loads((directory / "gate.json").read_text())["credentials"] == []


# ── one passkey for every Personal service (auto-z98nc) ────────────────

def test_the_projection_covers_every_gated_host_under_the_shared_relying_party(gate_env):
    """The relying party is the operator's suffix; a passkey enrolled for it
    is projected, a passkey enrolled for the dashboard hostname alone (from
    before services) is projected with its own rp_id, and a passkey for an
    unrelated name is not."""
    suffix = helper.gate_rp_id(HOST)
    docs = "docs." + suffix
    minted = passkey_gate.open_enrollment(opened_by="test")
    passkey_gate.register_credential(_credential(token=minted["token"], credential_id="c2hhcmVk", rp_id=suffix))
    minted = passkey_gate.open_enrollment(opened_by="test")
    passkey_gate.register_credential(_credential(token=minted["token"], credential_id="bGVnYWN5", rp_id=HOST))
    minted = passkey_gate.open_enrollment(opened_by="test")
    passkey_gate.register_credential(_credential(token=minted["token"], credential_id="b3RoZXI", rp_id="other.example"))
    projection = passkey_gate.projection(HOST, "172.16.0.9:8081", (docs,))
    assert projection["rp_id"] == suffix
    assert projection["origins"] == sorted(["https://" + HOST, "https://" + docs])
    assert [(c["credential_id"], c["rp_id"]) for c in projection["credentials"]] == [("c2hhcmVk", suffix), ("bGVnYWN5", HOST)]
    assert "public_key" in projection["credentials"][0]
    materialized = passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081", (docs, docs))
    written = json.loads((passkey_gate.runtime_dir() / "gate.json").read_text())
    assert written["origins"] == projection["origins"] and materialized.helper_id == "dashboard-passkey"
    assert passkey_gate._last_materialization["gated_hosts"] == (docs,)


def test_a_passkey_enrolled_in_a_custom_zone_survives_the_projection(gate_env):
    """A dashboard published under a custom zone registers its passkey for
    the zone's suffix (neither the shared suffix nor a gated hostname); the
    rewritten projection must keep it for the zone's hosts and only then."""
    zone_host = "jeremy.autonomy.example.com"
    minted = passkey_gate.open_enrollment(opened_by="test")
    passkey_gate.register_credential(_credential(token=minted["token"], credential_id="em9uZQ", rp_id="autonomy.example.com"))
    kept = passkey_gate.projection(HOST, "172.16.0.9:8081", (zone_host,))
    assert [(c["credential_id"], c["rp_id"]) for c in kept["credentials"]] == [("em9uZQ", "autonomy.example.com")]
    assert passkey_gate.projection(HOST, "172.16.0.9:8081")["credentials"] == []


# ── first use: pending until the operator approves in Central ────────────
# Operator, 2026-10-29: a registration without a token is trust on first use.
# The passkey is held as pending and a Central approval opens; a Grant makes
# it a gate credential, anything else forgets it.

SERVICE = "mirror." + helper.gate_rp_id(HOST)


def _first_use(**overrides):
    return _credential(rp_id=helper.gate_rp_id(HOST), host=SERVICE, user_agent="Phone Safari", **overrides)


def _approval_service():
    """The production catalog with this kind's runtime active, on an
    in-memory store, as the Central approval service tests build it."""
    from tools.dashboard import passkey_gate_central
    from tools.dashboard.approval_kind_registry import build_production_registry
    from tools.dashboard.approval_service import ApprovalService, InMemoryApprovalStore

    return ApprovalService(
        registry=build_production_registry(runtimes={
            passkey_gate_central.KIND: passkey_gate_central.build_approval_runtime()}),
        store=InMemoryApprovalStore(), personal_root_resolver=lambda: "a" * 64,
    )


def test_a_first_use_waits_for_central_and_a_grant_makes_it_a_gate_credential(gate_env, monkeypatch):
    from tools.dashboard import passkey_gate_central
    from tools.dashboard.approval_service import HumanApprovalActor

    approvals = _approval_service()
    monkeypatch.setattr(passkey_gate, "_approvals", lambda: approvals)
    monkeypatch.setattr(passkey_gate_central, "this_machine_label", lambda: "Home")

    result = passkey_gate.register_credential(_first_use())
    assert result["pending"] is True
    status = approvals.status(result["approval_id"])
    payload = status.request.payload
    assert payload["kind"] == passkey_gate_central.KIND and status.resolution is None
    review = payload["safe_review"]
    code = helper.match_code("Y3JlZC0x")
    assert (review["host"], review["match_code"], review["user_agent"], review["machine_label"]) == (
        SERVICE, code, "Phone Safari", "Home")
    assert code in review["detail"] and "client_ip" not in review
    assert payload["request"]["credential_id"] == "Y3JlZC0x"
    assert passkey_gate_central.inbox_text(status)[1] == f"{SERVICE} · code {code}"
    # Pending is not trusted: it is not a credential, and the helper sees only its id.
    assert passkey_gate.enrolled_count() == 0
    projection = passkey_gate.projection(SERVICE, "172.16.0.9:8081", (SERVICE,))
    assert projection["credentials"] == [] and projection["pending"] == ["Y3JlZC0x"]
    desk = passkey_gate_central.PasskeyGateDesk(approvals=approvals)
    coordinator = passkey_gate_central.PasskeyGateCoordinator(desk=desk, approvals=approvals)
    assert desk.operator_result(status) == {"state": "pending"}
    assert coordinator.reconcile_exact(result["approval_id"]).resolution is None
    assert passkey_gate.enrolled_count() == 0

    approvals.decide(result["approval_id"], HumanApprovalActor._verified(decider_ref="a" * 64),
                     outcome="granted", decision={})
    coordinator.reconcile_exact(result["approval_id"])
    assert [c["credential_id"] for c in passkey_gate.record()["credentials"]] == ["Y3JlZC0x"]
    assert passkey_gate.record()["pending"] == []
    assert desk.operator_result(approvals.status(result["approval_id"])) == {"state": "trusted"}
    projection = passkey_gate.projection(SERVICE, "172.16.0.9:8081", (SERVICE,))
    assert [c["credential_id"] for c in projection["credentials"]] == ["Y3JlZC0x"]


def test_a_granted_first_use_becomes_a_gate_credential_and_a_declined_one_is_forgotten(gate_env, monkeypatch):
    approvals = iter(["approval-one", "approval-two"])
    monkeypatch.setattr(passkey_gate, "_approvals", lambda: SimpleNamespace(
        create_from_producer=lambda kind, producer, body: SimpleNamespace(approval_id=next(approvals))))
    passkey_gate.register_credential(_first_use())
    passkey_gate.register_credential(_first_use(credential_id="b3RoZXI"))
    assert passkey_gate.apply_decision("approval-one", True) is True
    assert passkey_gate.apply_decision("approval-two", False) is True
    assert passkey_gate.apply_decision("approval-two", True) is False  # already applied
    row = passkey_gate.record()
    assert [c["credential_id"] for c in row["credentials"]] == ["Y3JlZC0x"]
    assert row["pending"] == []
    assert passkey_gate.pending_state("approval-one") == "trusted"
    assert passkey_gate.pending_state("approval-two") is None
    trusted = passkey_gate.projection(SERVICE, "172.16.0.9:8081", (SERVICE,))["credentials"]
    assert [c["credential_id"] for c in trusted] == ["Y3JlZC0x"]


def test_first_use_refuses_duplicates_and_bounds_what_waits(gate_env, monkeypatch):
    ids = iter(f"approval-{n}" for n in range(10))
    created = []

    def create(kind, producer, body):
        created.append(body)
        return SimpleNamespace(approval_id=next(ids))

    monkeypatch.setattr(passkey_gate, "_approvals", lambda: SimpleNamespace(create_from_producer=create))
    passkey_gate.register_credential(_first_use())
    with pytest.raises(passkey_gate.GateRefusal) as dup:
        passkey_gate.register_credential(_first_use())
    assert dup.value.code == "credential_exists"
    for cid in ("Yg", "Yw"):
        passkey_gate.register_credential(_first_use(credential_id=cid))
    with pytest.raises(passkey_gate.GateRefusal) as full:
        passkey_gate.register_credential(_first_use(credential_id="ZA"))
    assert (full.value.code, full.value.status) == ("too_many_pending", 429)
    assert len(created) == passkey_gate.PENDING_MAX
    # An hour later the waiting passkeys are forgotten and a new one may register.
    later = time.time() + passkey_gate.PENDING_TTL_S + 1
    passkey_gate.register_credential(_first_use(credential_id="ZA"), now=later)
    assert [r["credential_id"] for r in passkey_gate.record()["pending"]] == ["ZA"]
    with pytest.raises(passkey_gate.GateRefusal) as hostless:
        passkey_gate.register_credential(_credential(credential_id="ZQ"))
    assert hostless.value.code == "invalid_credential"


def test_the_registered_callback_reports_a_first_use_as_pending(gate_env, monkeypatch):
    monkeypatch.setattr(passkey_gate, "_approvals", lambda: SimpleNamespace(
        create_from_producer=lambda kind, producer, body: SimpleNamespace(approval_id="approval-one")))
    with TestClient(_app()) as client:
        headers = {"Authorization": f"Bearer {passkey_gate.helper_secret()}"}
        reply = client.post("/api/network/remote-access/gate/registered", json=_first_use(), headers=headers)
    assert reply.status_code == 200
    assert reply.json() == {"ok": True, "pending": True, "approval_id": "approval-one"}
    assert passkey_gate.enrolled_count() == 0


def test_the_first_use_request_planner_takes_only_the_gates_fields():
    from tools.dashboard import passkey_gate_central as central

    context = SimpleNamespace(producer_id=central.PRODUCER.producer_id, approval_id="approval-one")
    body = {"credential_id": "Y3JlZC0x", "match_code": "123 456", "host": SERVICE, "user_agent": "Phone",
            "machine_label": "Home"}
    plan = central._plan(context, body)
    assert plan.request == body
    with pytest.raises(ValueError):
        central._plan(SimpleNamespace(producer_id="someone.else", approval_id="x"), body)
    with pytest.raises(ValueError):
        central._plan(context, {**body, "extra": 1})
    with pytest.raises(ValueError):
        central._validate_decision(None, None, {"anything": 1}, True)
    assert central._validate_decision(None, None, {}, True) == {}



def test_a_helper_token_minted_before_the_handoff_route_is_replaced(gate_env):
    """A token's capabilities are fixed when minted: one from before the
    handoff route existed would be refused there, so it is re-minted."""
    import json as _json
    from tools.graph import settings_ops as _so

    token = passkey_gate.helper_secret(now=1_000_000)
    row = _so.read_set_key(passkey_gate.MACHINE_VAULT_AUDITED_SET_ID, passkey_gate.HELPER_VAULT_KEY,
                           org="machine", peers=[])
    stored = _json.loads(row["payload"]["value"])
    stored.pop("capabilities")  # as written before this change
    _so.write_by_key(passkey_gate.MACHINE_VAULT_AUDITED_SET_ID, 1, passkey_gate.HELPER_VAULT_KEY,
                     {"value": _json.dumps(stored)}, org="machine")
    assert passkey_gate.helper_secret(now=1_000_000 + 60) != token


def test_the_gate_redeems_a_handoff_once_for_its_own_host(gate_env, monkeypatch):
    from tools.dashboard import session_handoff, unlock_routes

    session_handoff.reset_for_tests()
    monkeypatch.setattr(unlock_routes, "mint_session_token",
                        lambda method, **kw: f"session-{method}-{kw.get('expires_at')}")
    exp = int(time.time()) + 3600
    minted = session_handoff.mint("https://dashboard.alex-0123.serve.auto.network",
                                  method="password", session_expires_at=exp)
    headers = {"Authorization": f"Bearer {passkey_gate.helper_secret()}"}
    with TestClient(_app()) as client:
        refused = client.post("/api/network/remote-access/gate/handoff",
                              json={"token": minted["token"], "host": "dashboard.alex-0123.serve.auto.network"},
                              headers={"Authorization": "Bearer wrong"})
        assert refused.status_code == 403 and refused.json()["error"] == "helper_unauthorized"
        ok = client.post("/api/network/remote-access/gate/handoff",
                         json={"token": minted["token"], "host": "dashboard.alex-0123.serve.auto.network"},
                         headers=headers)
        assert ok.status_code == 200
        cookie = ok.json()["cookie"]
        # A continuation of the minting session: same method, same expiry.
        assert cookie["name"] == unlock_routes.SESSION_COOKIE
        assert cookie["value"] == f"session-password-{exp}"
        again = client.post("/api/network/remote-access/gate/handoff",
                            json={"token": minted["token"], "host": "dashboard.alex-0123.serve.auto.network"},
                            headers=headers)
        assert again.status_code == 403 and again.json()["error"] == "handoff_expired"


def test_a_link_that_only_opens_the_address_brings_no_sign_in(gate_env, monkeypatch):
    from tools.dashboard import session_handoff, unlock_routes

    session_handoff.reset_for_tests()
    minted_sessions = []
    monkeypatch.setattr(unlock_routes, "mint_session_token", lambda *a, **kw: minted_sessions.append(a) or "x")
    host = "dashboard.alex-0123.serve.auto.network"
    minted = session_handoff.mint(f"https://{host}", method="password", session_expires_at=int(time.time()) + 3600, sign_in=False)
    headers = {"Authorization": f"Bearer {passkey_gate.helper_secret()}"}
    with TestClient(_app()) as client:
        said = [client.post("/api/network/remote-access/gate/handoff", json={"token": minted["token"], "host": host}, headers=headers)
                for _ in range(2)]
    assert said[0].status_code == 200 and said[0].json() == {"ok": True, "sign_in_there": True}
    assert "set-cookie" not in said[0].headers and minted_sessions == []
    assert said[1].status_code == 403 and said[1].json()["error"] == "handoff_expired"


def test_a_helper_whose_program_changed_is_made_anew(gate_env, monkeypatch):
    """A running helper keeps the code it began with; its container is made
    anew when what describes it changes."""
    first = passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    assert passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081").revision == first.revision
    monkeypatch.setattr(passkey_gate, "_helper_code", lambda: b"another program")
    second = passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    assert second.revision != first.revision
    assert second.service["labels"] != first.service["labels"]


def test_a_helper_whose_folder_was_made_anew_is_made_anew(gate_env):
    """Its container still holds the removed folder and would find no file."""
    first = passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    held = os.open(passkey_gate.runtime_dir(), os.O_RDONLY)     # as the container does
    shutil.rmtree(passkey_gate.runtime_dir())
    second = passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    assert os.listdir(held) == []
    os.close(held)
    assert second.service["labels"] != first.service["labels"]
    assert second.service["volumes"] == first.service["volumes"]
    assert second.revision != first.revision, "so the gateway sees that something changed"


# ── the helper finds its files whole ─────────────────────────────────────

def test_a_rewritten_file_is_whole_at_every_moment(gate_env, monkeypatch):
    passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    gate = helper.GateRuntime(gate_env.runtime / "dashboard-passkey")
    before, seen = gate.cookie_key(), []
    real = passkey_gate.os.replace
    monkeypatch.setattr(passkey_gate.os, "replace", lambda a, b: seen.append(gate.cookie_key()) or real(a, b))
    passkey_gate.rotate_cookie_secret()
    assert gate.cookie_key() == passkey_gate.cookie_secret()
    passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    assert seen == [before] and gate.cookie_key() != before
    assert sorted(p.name for p in gate.directory.iterdir()) == ["cookie-secret", "gate.json", "helper-secret"]
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in gate.directory.iterdir())


@pytest.mark.parametrize("held", ["", "ab", "ab" * 31, "ab" * 33, "no hex"])
def test_a_key_that_is_not_whole_signs_nothing_and_accepts_nothing(gate_env, held):
    from tools.network.passkey_gate import GateApp

    passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    gate = helper.GateRuntime(gate_env.runtime / "dashboard-passkey")
    (gate.directory / "cookie-secret").write_text(held)
    with pytest.raises(ValueError):
        gate.cookie_key()
    try:
        key = bytes.fromhex(held)
    except ValueError:
        key = b""
    import asyncio
    app = GateApp.__new__(GateApp)
    app.runtime = gate
    request = SimpleNamespace(cookies={helper.COOKIE_NAME: helper.mint_cookie(key)})
    assert asyncio.run(app.auth(request)).status_code == 503


@pytest.mark.parametrize("fails", ["vault", "file", "record"])
def test_removing_a_passkey_is_done_whole_or_can_be_done_again(gate_env, monkeypatch, fails):
    minted = passkey_gate.open_enrollment(opened_by="onboarding")
    passkey_gate.register_credential(_credential(token=minted["token"]))
    passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    gate = helper.GateRuntime(gate_env.runtime / "dashboard-passkey")
    session = helper.mint_cookie(gate.cookie_key())

    def refuse(*a, **kw):
        raise OSError("refused")

    with monkeypatch.context() as broken:
        where, name = {"vault": (settings_ops, "write_by_key"), "file": (passkey_gate, "_write_whole"),
                       "record": (passkey_gate, "_save")}[fails]
        broken.setattr(where, name, refuse)
        with pytest.raises(OSError):
            passkey_gate.revoke_credential("Y3JlZC0x")
    assert passkey_gate.enrolled_count() == 1                   # still listed: it says that it isn't done
    assert passkey_gate.revoke_credential("Y3JlZC0x")["credentials"] == []
    assert not helper.cookie_valid(gate.cookie_key(), session)


def test_ending_the_gates_sessions_makes_a_new_key_only_where_there_is_a_gate(gate_env):
    passkey_gate.end_sessions()
    assert gate_env.vault == {} and not passkey_gate.in_use()
    passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    gate = helper.GateRuntime(gate_env.runtime / "dashboard-passkey")
    session = helper.mint_cookie(gate.cookie_key())
    passkey_gate.end_sessions()
    assert not helper.cookie_valid(gate.cookie_key(), session)


@pytest.mark.parametrize("second", ["done", "refused"])
def test_a_session_opened_in_the_moment_of_the_removal_ends_too(gate_env, monkeypatch, second):
    minted = passkey_gate.open_enrollment(opened_by="onboarding")
    passkey_gate.register_credential(_credential(token=minted["token"]))
    passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    gate = helper.GateRuntime(gate_env.runtime / "dashboard-passkey")
    opened = []
    real = passkey_gate._save

    def save(payload):
        opened.append(helper.mint_cookie(gate.cookie_key()))    # it comes in just before it is off the list
        if second == "refused":
            monkeypatch.setattr(passkey_gate, "rotate_cookie_secret", lambda: (_ for _ in ()).throw(OSError("refused")))
        return real(payload)

    monkeypatch.setattr(passkey_gate, "_save", save)
    assert passkey_gate.revoke_credential("Y3JlZC0x")["credentials"] == []       # done either way
    assert helper.cookie_valid(gate.cookie_key(), opened[0]) is (second == "refused")


# ── a locked vault: the gate goes on with what it runs on ────────────────

def _locked(gate_env, monkeypatch):
    """As a worker that has come up again after a crash sees it: the rows are
    there and can't be opened. -> the writes made meanwhile."""
    real, real_write, writes = settings_ops.read_set_key, settings_ops.write_by_key, []

    def read(set_id, key, *, org=None, peers=None):
        if set_id == MACHINE_VAULT_AUDITED_SET_ID and key in gate_env.vault:
            return {"payload": None, "vault_error": {"reason": "no_key_holder", "message": "locked"}}
        return real(set_id, key, org=org, peers=peers)

    monkeypatch.setattr(settings_ops, "read_set_key", read)
    monkeypatch.setattr(settings_ops, "write_by_key", lambda *a, **kw: writes.append(a) or real_write(*a, **kw))
    return writes


@pytest.fixture
def running(gate_env):
    passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    gate = helper.GateRuntime(gate_env.runtime / "dashboard-passkey")
    # Just these: what any version before this one left there is enough.
    assert sorted(p.name for p in gate.directory.iterdir()) == ["cookie-secret", "gate.json", "helper-secret"]
    return gate


def test_a_locked_vault_keeps_the_gate_and_its_sessions(gate_env, monkeypatch, running):
    before = running.cookie_key(), running.helper_secret()
    writes = _locked(gate_env, monkeypatch)
    passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    assert (running.cookie_key(), running.helper_secret()) == before and writes == []


@pytest.mark.parametrize("name,secret", [("cookie-secret", "cookie_secret"), ("helper-secret", "helper_secret")])
def test_a_locked_vault_and_nothing_held_mints_nothing(gate_env, monkeypatch, running, name, secret):
    (running.directory / name).unlink()
    writes = _locked(gate_env, monkeypatch)
    with pytest.raises(passkey_gate.GateSecretUnavailable):
        getattr(passkey_gate, secret)()
    assert writes == []


def test_the_helpers_bearer_is_minted_anew_once_the_vault_opens(gate_env, monkeypatch, running):
    later = time.time() + passkey_gate.HELPER_TOKEN_TTL_S + 1
    with monkeypatch.context() as locked:
        _locked(gate_env, locked)
        assert passkey_gate.helper_secret(now=later) == running.helper_secret()
    assert passkey_gate.helper_secret(now=later) != running.helper_secret()


def test_an_open_vault_counts_over_what_is_held(gate_env, running):
    """Also when it holds nothing: a dashboard set up anew has secrets of its own."""
    session, bearer = helper.mint_cookie(running.cookie_key()), running.helper_secret()
    gate_env.vault.clear()
    passkey_gate.materialize_helper(HOST, 4181, "172.16.0.9:8081")
    assert not helper.cookie_valid(running.cookie_key(), session) and running.helper_secret() != bearer
