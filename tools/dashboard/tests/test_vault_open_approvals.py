"""vault_open as a Settings-native Central approval (auto-fkhq0.27).

Against the real ApprovalService (in-memory store) and a real vault (sealed
Setting, policy class, the operator's content key computed exactly as the
browser does), this proves:

- the request is frozen under the proven requesting session; the staged
  context holds identifiers and digests only; the decision carries nothing;
- the operator's bootstrap is the frozen ceremony and open bundle;
- delivery is a separate operator step bound to the canonical Grant: the right
  content key writes the exact bytes to the requester's ramfs once; a wrong key
  opens nothing and can be retried; a replay returns the same receipt;
- it refuses a pending, declined, foreign-machine, drifted, or ended-session
  release, with fixed codes, and the content key never appears in a Central
  row, the audit row, a response, an error or a log line;
- the requester's result is null until the receipt exists;
- the production composition claims the kind and mounts the two routes.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import secrets
import uuid
from types import SimpleNamespace

import pytest

from tools.dashboard import (
    api_auth,
    vault_open_approvals,
    vault_open_central as central,
    vault_release_delivery,
)
from tools.dashboard.approval_kind_registry import build_production_registry
from tools.dashboard.approval_service import (
    ApprovalService,
    ApprovalServiceError,
    HumanApprovalActor,
    InMemoryApprovalStore,
)
from tools.dashboard.dao import vault_audit
from tools.graph import ops, settings_ops
from tools.graph.schemas.central_attention import ApprovalRequestV1
from tools.graph.schemas.personal_identity import (
    PERSONAL_IDENTITY_REVISION,
    PERSONAL_IDENTITY_SET_ID,
)
from tools.graph.schemas.vault_credential import (
    VAULT_CREDENTIAL_REVISION,
    VAULT_SECURED_SET_ID,
)
from tools.graph.tests.vault_read_harness import VaultWorld, clear_seams
from tools.network.idkit import KeyPair
from tools.network.idkit.root_factor_policy import (
    build_envelope,
    create_password_factor,
    emit_armored_envelope,
    factor_leaf,
)
from tools.vault.policy_class import (
    create_root_reachable_class,
    extend_class,
    open_cek,
    revoke_factor,
)
from tools.vault.root_anchor import create_root_anchor
from tools.vault.store import VaultStore
from tools.vault.testkit import make_test_identity

ROOT = KeyPair.generate()
HERE = "h" * 43
ELSEWHERE = "e" * 43
NOW = 10_000.0


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def env(tmp_path, monkeypatch):
    graph_db = tmp_path / "personal.db"
    monkeypatch.setenv("GRAPH_DB", str(graph_db))
    monkeypatch.delenv("GRAPH_API", raising=False)
    from tools.graph import db as graph_db_module
    original = graph_db_module._org_db_path
    monkeypatch.setattr(
        graph_db_module, "_org_db_path",
        lambda org, root=None: (
            graph_db if org == "personal"
            else (graph_db.parent / "machine.db") if org == "machine"
            else original(org, root)
        ),
    )
    delivered: dict = {}

    def fake_deliver(container, filename, data, **_kw):
        delivered[(container, filename)] = data
        return f"/run/secrets/{filename}"

    monkeypatch.setattr(vault_release_delivery, "deliver_secret_file", fake_deliver)
    sessions = {"auto-real": {"tmux_name": "auto-real", "project": "autonomy-codex",
                              "label": "Vault test requester"}}
    monkeypatch.setattr(vault_open_approvals.dashboard_db, "get_session", sessions.get)

    world = VaultWorld(tmp_path / "vault").register()
    world.mint_policy_class()
    with VaultStore(graph_db) as store:
        store.put_class(world.policy_class)
        store.put_password_factor(world.identity.factor_id,
                                  world.identity.published.public_key, world.identity.armor)
    clock = Clock()
    # Audit rows live in the worker's shared machine store: ids unique per test.
    run = secrets.token_hex(4)
    ids = iter(f"central-vault-{run}-{n:04d}" for n in range(1, 99))
    approvals = ApprovalService(
        registry=build_production_registry(runtimes={
            central.KIND: central.build_approval_runtime(
                destination_resolver=lambda: HERE, machine_label=lambda: "Home"),
        }),
        store=InMemoryApprovalStore(),
        personal_root_resolver=lambda: ROOT.public_hex,
        session_label_resolver=lambda subject: f"{subject} · Signing a release",
        clock=clock,
        id_factory=lambda: next(ids),
    )
    live = {"auto-real": True}
    notes: list = []
    delivery = central.VaultOpenDelivery(
        approvals=approvals, destination_resolver=lambda: HERE,
        session_live=lambda s: live.get(s, False),
        notify=lambda session, approval_id, **spec: notes.append((session, approval_id, spec)),
    )
    try:
        yield SimpleNamespace(graph_db=graph_db, world=world, approvals=approvals,
                              delivery=delivery, clock=clock, delivered=delivered,
                              sessions=sessions, live=live, notes=notes)
    finally:
        world.close()
        clear_seams()


def _agent(subject="auto-real", org="autonomy"):
    return api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject=subject, org=org)


def _actor():
    return HumanApprovalActor._verified(ROOT.public_hex)


def _seal(env, key="test.disposable", value=None):
    value = value or ("-----BEGIN OPENSSH PRIVATE KEY-----\n"
                      + base64.b64encode(secrets.token_bytes(96)).decode("ascii")
                      + "\n-----END OPENSSH PRIVATE KEY-----\n")
    setting_id = ops.add_setting(
        VAULT_SECURED_SET_ID, VAULT_CREDENTIAL_REVISION, f"autonomy:{key}",
        {"value": value}, org=ops.CALLER_ORG,
        vault_policy_class_id=env.world.policy_class.class_id,
    )
    return setting_id, value


def _request(env, key="test.disposable", ttl=60, principal=None):
    record = env.approvals.create_from_principal(
        central.KIND, principal or _agent(),
        {"set_id": VAULT_SECURED_SET_ID, "key": key, "ttl_seconds": ttl},
    )
    return record.approval_id


def _content_key(env, bundle, seeds=None, policy_class=None):
    return open_cek(
        policy_class or env.world.policy_class, seeds or env.world.opener_seeds,
        bundle["sealed_cek"], genesis_id=bundle["genesis_id"],
        setting_name=bundle["setting_name"], required_policy=bundle["policy"],
    ).hex()


def _grant(env, approval_id):
    env.approvals.decide(approval_id, _actor(), outcome="granted", decision={})


def _code(fn, *args):
    with pytest.raises(central.VaultOpenDeliveryError) as exc:
        fn(*args)
    return exc.value.code


# ── the full path ──────────────────────────────────────────────────────────

def test_a_granted_release_is_delivered_once_with_the_operators_key(env, caplog):
    caplog.set_level(logging.DEBUG)
    setting_id, value = _seal(env)
    approval_id = _request(env)
    status = env.approvals.status(approval_id)
    payload = status.request.payload
    ApprovalRequestV1.validate(payload)
    request = payload["request"]
    assert request["requester"] == {"session": "auto-real", "organization": "autonomy",
                                    "workspace": "autonomy-codex",
                                    "label": "Vault test requester"}
    assert request["setting"] == {"set_id": VAULT_SECURED_SET_ID,
                                  "key": "autonomy:test.disposable", "id": setting_id}
    assert payload["safe_review"]["machine_label"] == "Home"
    staged = payload["staged"]
    assert set(staged) == {"v", "org", "setting_id", "sealed_digest", "class_id", "gen_id",
                           "class_digest", "factor_digest", "result_destination_id",
                           "machine_label"}
    assert env.delivery.state(status) == central.PENDING
    assert env.delivery.requester_result(status) is None

    boot = env.delivery.bootstrap(approval_id)
    assert boot["ceremony"]["policy"] == "password"
    assert boot["ceremony"]["factors"][0]["armor"] == env.world.identity.armor
    assert boot["bundle"]["class_id"] == env.world.policy_class.class_id
    key = _content_key(env, boot["bundle"])

    # Before the Grant, a key opens nothing.
    assert _code(env.delivery.deliver, approval_id, {"content_key": key}) == "not_actionable"
    _grant(env, approval_id)
    status = env.approvals.status(approval_id)
    assert status.resolution.payload["decision"] == {}
    assert env.delivery.state(status) == central.AWAITING
    assert env.delivery.requester_result(status) is None  # null until the receipt

    done = env.delivery.deliver(approval_id, {"content_key": key})
    receipt = done["receipt"]
    assert receipt == {"release_id": approval_id, "delivery": "session-ramfs",
                       "path": "/run/secrets/test.disposable", "ttl_seconds": 60}
    assert env.delivered[("auto-real", "test.disposable")].decode() == value
    status = env.approvals.status(approval_id)
    assert env.delivery.state(status) == central.DELIVERED
    assert env.delivery.requester_result(status) == {
        "approved": True, "execution": {"ok": True, "receipt": receipt}}
    assert env.delivery.operator_result(status)["path"] == "/run/secrets/test.disposable"
    assert env.notes[-1][0:2] == ("auto-real", approval_id)
    assert env.notes[-1][2]["status"] == "released"

    # A replay returns the same receipt and writes nothing again.
    env.delivered.clear()
    assert env.delivery.deliver(approval_id, {"content_key": key}) == done
    assert env.delivered == {}

    # The key and the value are nowhere: Central rows, audit row, receipt, logs.
    scanned = json.dumps([payload, status.resolution.payload, vault_audit.get(approval_id),
                          done, env.notes])
    for needle in (key, value, env.world.opener_seeds[env.world.identity.factor_id].hex()):
        assert needle not in scanned
        assert needle not in caplog.text


def test_a_wrong_key_opens_nothing_and_the_right_one_still_works(env, caplog):
    caplog.set_level(logging.DEBUG)
    _seal(env)
    approval_id = _request(env)
    key = _content_key(env, env.delivery.bootstrap(approval_id)["bundle"])
    _grant(env, approval_id)
    wrong = secrets.token_hex(32)
    assert _code(env.delivery.deliver, approval_id, {"content_key": wrong}) == "open_failed"
    assert vault_audit.get(approval_id) is None
    assert env.delivered == {}
    assert env.delivery.deliver(approval_id, {"content_key": key})["receipt"]["path"]
    assert wrong not in caplog.text and key not in caplog.text


def test_the_root_reachable_anchor_releases_exact_bytes(env):
    root = KeyPair.generate()
    pw_factor, pw_seed = create_password_factor(root.public_hex, "pw.test",
                                                "disposable-root-password", iterations=10_000)
    pw_seed[:] = b"\x00" * len(pw_seed)
    envelope = build_envelope(root, generation=1, factors=[pw_factor], access=["pw.test"],
                              policy=factor_leaf("pw.test"))
    root_armor = emit_armored_envelope(envelope)
    with settings_ops.identity_write_context():
        settings_ops.upsert_by_key(
            PERSONAL_IDENTITY_SET_ID, PERSONAL_IDENTITY_REVISION, "default",
            {"armored_private_key": root_armor, "root_pub": root.public_hex,
             "display_name": "Disposable Operator", "created_at": "2026-08-24T00:00:00Z"},
            org=None,
        )
    anchor, anchor_seed = create_root_anchor(root, anchor_id="personal-root-vault",
                                             display_name="Personal root vault",
                                             created_at="2026-08-24T00:01:00Z")
    root_class = create_root_reachable_class(anchor.published_recipient(),
                                             display_name="Personal root vault",
                                             created_at="2026-08-24T00:02:00Z",
                                             root=root)
    env.world.policy_class = root_class
    with VaultStore(env.graph_db) as store:
        store.put_root_anchor(anchor)
        store.put_class(root_class)
    _, value = _seal(env, key="test.root-reachable-ssh")
    approval_id = _request(env, key="test.root-reachable-ssh")
    boot = env.delivery.bootstrap(approval_id)
    assert boot["ceremony"]["v"] == 2
    assert boot["ceremony"]["root"]["armor"] == root_armor
    assert boot["ceremony"]["root"]["methods"] == ["password"]
    key = _content_key(env, boot["bundle"], seeds={anchor.anchor_id: anchor_seed},
                       policy_class=root_class)
    _grant(env, approval_id)
    env.delivery.deliver(approval_id, {"content_key": key})
    assert env.delivered[("auto-real", "test.root-reachable-ssh")].decode() == value
    assert anchor_seed.hex() not in json.dumps(env.approvals.status(approval_id).request.payload)


def test_the_generation_named_by_an_older_setting_is_the_one_served(env):
    """A later revocation must not substitute today's wraps for old ciphertext."""
    _seal(env, key="test.older-generation", value="sealed-before-revocation")
    original = env.world.policy_class
    old_generation = original.current().gen_id
    survivor = make_test_identity()
    current = revoke_factor(extend_class(original, env.world.opener_seeds, survivor.published),
                            env.world.identity.factor_id, created_at="2026-08-24T00:00:00Z")
    with VaultStore(env.graph_db) as store:
        store.put_class(current)
        store.put_password_factor(survivor.factor_id, survivor.published.public_key,
                                  survivor.armor)
    approval_id = _request(env, key="test.older-generation")
    assert env.approvals.status(approval_id).request.payload["staged"]["gen_id"] == old_generation
    factors = {f["factor_id"] for f in env.delivery.bootstrap(approval_id)["ceremony"]["factors"]}
    assert factors == {env.world.identity.factor_id, survivor.factor_id}


# ── refusals ───────────────────────────────────────────────────────────────

def test_the_request_names_nothing_the_bearer_does_not_prove(env):
    _seal(env)
    with pytest.raises(ApprovalServiceError) as foreign:  # a server-derived prefix cannot be injected
        env.approvals.create_from_principal(
            central.KIND, _agent(),
            {"set_id": VAULT_SECURED_SET_ID, "key": "other-org:test.disposable"})
    assert foreign.value.public_detail is None             # nothing is said of what is there
    with pytest.raises(Exception):  # the same suffix under another org cannot cross
        env.approvals.create_from_principal(
            central.KIND, _agent(org="other-org"),
            {"set_id": VAULT_SECURED_SET_ID, "key": "test.disposable"})
    for field, said in (("session", None), ("color", "accepts only")):  # no field outside set_id / key / ttl_seconds
        with pytest.raises(ApprovalServiceError) as form:
            env.approvals.create_from_principal(
                central.KIND, _agent(),
                {"set_id": VAULT_SECURED_SET_ID, "key": "test.disposable", field: "x"})
        assert said is None or said in form.value.public_detail
    with pytest.raises(Exception):  # a session without a launcher record
        env.approvals.create_from_principal(
            central.KIND, _agent(subject="auto-stranger"),
            {"set_id": VAULT_SECURED_SET_ID, "key": "test.disposable"})


def test_a_decision_carrying_a_key_is_refused(env):
    _seal(env)
    approval_id = _request(env)
    with pytest.raises(Exception):
        env.approvals.decide(approval_id, _actor(), outcome="granted",
                             decision={"content_key": "00" * 32})
    assert env.approvals.status(approval_id).resolution is None


@pytest.mark.parametrize("body", [
    {}, {"content_key": "00" * 31}, {"content_key": "ZZ" * 32}, {"content_key": "00" * 32, "x": 1},
    {"approved": True, "content_key": "00" * 32}, ["00" * 32], None,
])
def test_the_delivery_body_is_exactly_one_content_key(env, body):
    _seal(env)
    approval_id = _request(env)
    _grant(env, approval_id)
    assert _code(env.delivery.deliver, approval_id, body) == "invalid_request"


def test_a_declined_release_delivers_nothing_and_wakes_the_requester(env):
    _seal(env)
    approval_id = _request(env)
    key = _content_key(env, env.delivery.bootstrap(approval_id)["bundle"])
    env.approvals.decide(approval_id, _actor(), outcome="declined", decision={})
    assert _code(env.delivery.deliver, approval_id, {"content_key": key}) == "not_actionable"
    assert _code(env.delivery.bootstrap, approval_id) == "not_actionable"
    assert env.delivered == {}
    coordinator = central.VaultOpenCoordinator(
        delivery=env.delivery, approvals=env.approvals)
    coordinator.reconcile_exact(approval_id)
    assert env.notes[-1][2]["status"] == "declined"


def _other_machine(env):
    return central.VaultOpenDelivery(
        approvals=env.approvals, destination_resolver=lambda: ELSEWHERE,
        session_live=lambda s: True, notify=lambda *a, **k: None)


def test_approved_on_another_machine_the_requesting_machine_delivers(env):
    """Operator approves on another machine: it seals the value to the
    request's one-time key, the sealed value rides the Grant, and the
    requesting machine opens it and delivers exactly as a local release."""
    _setting_id, value = _seal(env)
    approval_id = _request(env)
    other = _other_machine(env)
    assert other.state(env.approvals.status(approval_id)) == central.PENDING
    assert other.operator_result(env.approvals.status(approval_id))["seal"] is True
    key = _content_key(env, other.bootstrap(approval_id)["bundle"])
    sealed = other.deliver(approval_id, {"content_key": key})["sealed_value"]
    assert value not in base64.b64decode(sealed).decode("latin-1")
    assert env.delivered == {}
    env.approvals.decide(approval_id, _actor(), outcome="granted",
                         decision={"sealed_value": sealed})
    coordinator = central.VaultOpenCoordinator(delivery=env.delivery, approvals=env.approvals)
    status = coordinator.reconcile_exact(approval_id)
    assert env.delivery.state(status) == central.DELIVERED
    assert list(env.delivered.values()) == [value.encode()]
    assert env.notes and env.notes[-1][2]["status"] == "released"
    # The one-time key is used once.
    assert central._take_reply_key(approval_id) is None


def test_a_machine_without_the_reply_key_cannot_open_the_sealed_grant(env):
    _seal(env)
    approval_id = _request(env)
    other = _other_machine(env)
    key = _content_key(env, other.bootstrap(approval_id)["bundle"])
    sealed = other.deliver(approval_id, {"content_key": key})["sealed_value"]
    central._take_reply_key(approval_id)  # as after a restart of the requesting dashboard
    env.approvals.decide(approval_id, _actor(), outcome="granted",
                         decision={"sealed_value": sealed})
    central.VaultOpenCoordinator(delivery=env.delivery, approvals=env.approvals) \
        .reconcile_exact(approval_id)
    assert env.delivered == {}
    assert env.delivery.state(env.approvals.status(approval_id)) == central.AWAITING


def test_a_grant_carries_nothing_but_a_sealed_value(env):
    _seal(env)
    approval_id = _request(env)
    with pytest.raises(Exception):
        env.approvals.decide(approval_id, _actor(), outcome="granted",
                             decision={"content_key": "00" * 32})
    with pytest.raises(Exception):
        env.approvals.decide(approval_id, _actor(), outcome="declined",
                             decision={"sealed_value": "AAAA"})


def test_after_a_local_grant_another_machine_has_nothing_to_do(env):
    _seal(env)
    approval_id = _request(env)
    key = _content_key(env, env.delivery.bootstrap(approval_id)["bundle"])
    _grant(env, approval_id)
    other = _other_machine(env)
    assert other.state(env.approvals.status(approval_id)) == central.ELSEWHERE
    assert _code(other.bootstrap, approval_id) == "not_actionable"
    assert _code(other.deliver, approval_id, {"content_key": key}) == "elsewhere"
    assert env.delivered == {}


def test_a_late_grant_still_delivers_but_not_into_an_ended_session(env):
    _seal(env)
    approval_id = _request(env)
    key = _content_key(env, env.delivery.bootstrap(approval_id)["bundle"])
    _grant(env, approval_id)
    env.clock.t = NOW + 86400
    assert env.delivery.state(env.approvals.status(approval_id)) == central.AWAITING
    env.live["auto-real"] = False
    status = env.approvals.status(approval_id)
    assert env.delivery.state(status) == central.SESSION_GONE
    assert env.delivery.requester_result(status)["execution"]["ok"] is False
    assert _code(env.delivery.deliver, approval_id, {"content_key": key}) == "session_gone"
    assert env.delivered == {}


def _plant_unsigned_replacement(env, key, payload):
    """Replace the live secured row for *key* with an unsigned new revision.

    The write API now refuses this with signer_tier_persona_required (D8,
    auto-r2lpw.15), so the drift is planted the way such a row arrives from
    before D8 was enforced: sealed by the same helper, the old row deleted and
    the new one inserted in one transaction, no envelope."""
    sid = str(uuid.uuid4())
    sealed = settings_ops._seal_vault_payload(
        set_id=VAULT_SECURED_SET_ID, schema_revision=VAULT_CREDENTIAL_REVISION,
        key=key, setting_id=sid, payload=payload, tier="secured", org=None,
        policy_class_id=env.world.policy_class.class_id,
    )
    db = settings_ops._open(None, VAULT_SECURED_SET_ID)
    try:
        db.conn.execute(
            "DELETE FROM settings WHERE set_id = ? AND key = ? "
            "AND supersedes IS NULL AND excludes IS NULL",
            (VAULT_SECURED_SET_ID, key),
        )
        db.conn.execute(
            "INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state,"
            "created_at,updated_at) VALUES(?,?,?,?,?,'raw','t','t')",
            (sid, VAULT_SECURED_SET_ID, VAULT_CREDENTIAL_REVISION, key, json.dumps(sealed)),
        )
        db.conn.commit()
    finally:
        db.close()


def test_a_drifted_setting_is_refused_before_the_key_touches_it(env):
    setting_id, _ = _seal(env, key="test.drift", value="first")
    approval_id = _request(env, key="test.drift")
    key = _content_key(env, env.delivery.bootstrap(approval_id)["bundle"])
    _grant(env, approval_id)
    _plant_unsigned_replacement(env, "autonomy:test.drift", {"value": "second"})
    assert _code(env.delivery.deliver, approval_id, {"content_key": key}) in {"binding_drift", "open_failed"}
    assert env.delivered == {}


def test_a_moved_session_is_binding_drift(env):
    _seal(env)
    approval_id = _request(env)
    key = _content_key(env, env.delivery.bootstrap(approval_id)["bundle"])
    _grant(env, approval_id)
    env.sessions["auto-real"] = {**env.sessions["auto-real"], "project": "another-workspace"}
    assert _code(env.delivery.deliver, approval_id, {"content_key": key}) == "binding_drift"


def test_a_failed_ramfs_write_is_terminal_and_logs_no_key(env, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    _seal(env)
    approval_id = _request(env)
    key = _content_key(env, env.delivery.bootstrap(approval_id)["bundle"])
    _grant(env, approval_id)

    def broken(container, filename, data, **_kw):
        raise OSError(f"ramfs refused {data!r}")

    monkeypatch.setattr(vault_release_delivery, "deliver_secret_file", broken)
    assert _code(env.delivery.deliver, approval_id, {"content_key": key}) == "delivery_failed"
    status = env.approvals.status(approval_id)
    assert env.delivery.state(status) == central.FAILED
    assert env.delivery.requester_result(status)["execution"]["ok"] is False
    assert _code(env.delivery.deliver, approval_id, {"content_key": key}) == "delivery_failed"
    assert key not in caplog.text


def test_an_unknown_item_is_not_found(env):
    assert _code(env.delivery.bootstrap, "central-nope") == "not_found"
    assert _code(env.delivery.deliver, "not-an-id", {"content_key": "00" * 32}) == "not_found"


# ── composition and routes ─────────────────────────────────────────────────

def test_production_composition_claims_vault_open_and_mounts_the_routes():
    from tools.dashboard import attention_routes

    runtime = attention_routes.build_production_runtime()
    assert runtime.approval_http.claims_kind(central.KIND)
    assert runtime.approval_http.migrated_kind(central.KIND)
    assert isinstance(runtime.vault_open_delivery, central.VaultOpenDelivery)
    assert central.KIND in runtime.operator_result_projectors
    paths = {route.path for route in attention_routes.routes}
    assert "/api/attention/items/{attention_id:path}/vault-open-bootstrap" in paths
    assert "/api/attention/items/{attention_id:path}/vault-open-delivery" in paths


def test_the_legacy_vault_open_hooks_are_gone():
    from tools.dashboard import approvals_routes

    for name in ("PREPARE_CREATE_FROM_REQUEST", "AUTHORIZE_GET", "ENRICH_FROM_REQUEST",
                 "RESULT_BUILDERS", "WAIT_RESULT_BUILDERS", "SESSION_NOTIFIERS"):
        assert not hasattr(approvals_routes, name), name
    assert central.KIND not in approvals_routes.AUTHORIZE_DECISION
    assert central.KIND not in approvals_routes.EXECUTORS


def test_the_delivery_route_never_echoes_the_body(monkeypatch):
    from starlette.applications import Starlette
    from starlette.testclient import TestClient
    from tools.dashboard import attention_routes

    key = "ab" * 32

    class Refusing:
        def deliver(self, approval_id, body):
            raise central.VaultOpenDeliveryError("open_failed")

    monkeypatch.setattr(attention_routes, "operator_mutation_guard", lambda request: None)
    runtime = attention_routes.build_production_runtime()
    previous = attention_routes.configure_runtime(
        attention_routes.AttentionRouteRuntime(
            approvals=runtime.approvals, inbox_texts=runtime.inbox_texts,
            hub=runtime.hub, approval_http=runtime.approval_http,
            vault_open_delivery=Refusing()))
    try:
        client = TestClient(Starlette(routes=attention_routes.routes))
        resp = client.post("/api/attention/items/central-x/vault-open-delivery",
                           json={"content_key": key})
        assert resp.status_code == 409
        assert resp.json() == {"error": "open_failed"}
        assert key not in resp.text
    finally:
        attention_routes.configure_runtime(previous)


def test_deliver_to_is_the_session_or_the_browser_capability_only():
    from tools.dashboard import api_auth
    from tools.dashboard import vault_open_approvals as approvals

    principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION,
                                      subject="auto-requester", org="personal")
    with pytest.raises(ValueError, match="deliver_to"):
        approvals.freeze_request(principal, {"set_id": "autonomy.vault.secured",
                                             "key": "STOREADDR", "deliver_to": "elsewhere"})
    assert approvals.DELIVERY_TARGETS == ("session", "browser")


def test_only_the_browser_sign_in_store_may_go_to_the_browser(monkeypatch):
    """The review calls a browser release the sign-in store, so no other key may claim it."""
    from tools.dashboard import api_auth
    from tools.dashboard import vault_open_approvals as approvals
    from tools.dashboard.plugins.browser import logins

    monkeypatch.setattr(logins, "store_address", lambda: "STOREADDR")
    principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION,
                                      subject="auto-requester", org="personal")
    with pytest.raises(ValueError, match="only for the browser sign-in store"):
        approvals.freeze_request(principal, {"set_id": "autonomy.vault.secured",
                                             "key": "github.token", "deliver_to": "browser"})
    # The store itself passes this check and goes on to the requester proof.
    with pytest.raises(PermissionError):
        approvals.freeze_request(principal, {"set_id": "autonomy.vault.secured",
                                             "key": "STOREADDR", "deliver_to": "browser"})


# ── the shared browser's sign-in store ─────────────────────────────────────

@pytest.fixture
def signins(env, tmp_path, monkeypatch):
    """The person's own store of sign-ins and what the browser asks for it
    with: the capability's own code, on the real vault and approval service."""
    from tools.dashboard import approvals_routes, vault_routes
    from tools.dashboard.plugins.browser import grants, logins
    from tools.dashboard.plugins.browser.entrypoints import api

    monkeypatch.setattr(grants, "ROOT", tmp_path / "grants")
    monkeypatch.setattr(api, "_PENDING_GRANTS", {})
    monkeypatch.setattr(vault_routes, "resolve_personal_root_class_id",
                        lambda _selector: env.world.policy_class.class_id)
    monkeypatch.setattr(approvals_routes, "_approval_http_bridge", lambda: SimpleNamespace(
        create=lambda *args: env.approvals.create_from_principal(*args).approval_id))

    def at(address):
        monkeypatch.setattr(logins, "store_address", lambda: address)
        return address
    at("S" + "a" * 42)
    return SimpleNamespace(api=api, logins=logins, at=at)


def _local(subject="auto-real"):
    return api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject=subject)


@pytest.mark.parametrize("first", ["S", "-", "_"])          # a digest may begin with either sign
@pytest.mark.parametrize("who, organization", [
    (lambda: _agent(org="autonomy"), "autonomy"), (lambda: _agent(org="acorn"), "acorn"),
    (lambda: _agent(org="personal"), "personal"), (_local, "local")])
def test_every_session_gets_the_persons_sign_ins_through_the_browser(env, signins, who, organization, first):
    address = signins.at(first + "a" * 42)
    with pytest.raises(signins.logins.GrantNeeded) as needed:
        signins.logins.open_store("auto-real")
    status, reply = signins.api._grant_reply(who(), needed.value)
    assert (status, reply["reason"]) == (202, "approval-required")
    approval_id = reply["approval_id"]

    # The person is told who asks and that it is for the browser.
    payload = env.approvals.status(approval_id).request.payload
    assert payload["safe_review"]["title"] == central.BROWSER_TITLE
    assert payload["request"]["requester"]["organization"] == organization
    assert payload["request"]["requester"]["session"] == "auto-real"

    key = _content_key(env, env.delivery.bootstrap(approval_id)["bundle"])
    assert _code(env.delivery.deliver, approval_id, {"content_key": key}) == "not_actionable"
    _grant(env, approval_id)
    done = env.delivery.deliver(approval_id, {"content_key": key})
    assert done["receipt"]["delivery"] == "capability"

    # The browser holds it for this session alone; no session has it.
    held = signins.logins.open_store("auto-real")
    assert len(held._backend._sealed_index) == 32
    assert env.delivered == {}
    assert held._backend._sealed_index.hex() not in json.dumps(
        [done, payload, env.delivery.requester_result(env.approvals.status(approval_id)), env.notes])
    with pytest.raises(signins.logins.GrantNeeded):
        signins.logins.open_store("auto-another")


def test_there_is_one_store_and_no_session_is_handed_it(env, signins):
    address = signins.logins.store_address()
    assert signins.logins.ensure_sealed_index(address) is True
    assert signins.logins.ensure_sealed_index(address) is False
    for principal in (_agent(org="autonomy"), _agent(org="personal"), _local()):
        with pytest.raises(ApprovalServiceError):
            env.approvals.create_from_principal(central.KIND, principal, {
                "set_id": VAULT_SECURED_SET_ID, "key": address})
    # Another secret of the person's own is not reached by calling it the browser's.
    _seal(env)
    for key in ("test.disposable", "autonomy:test.disposable"):
        with pytest.raises(ApprovalServiceError):
            env.approvals.create_from_principal(central.KIND, _agent(), {
                "set_id": VAULT_SECURED_SET_ID, "key": key, "deliver_to": "browser"})


def test_a_refused_request_for_the_sign_ins_says_why_in_the_log(env, signins, caplog):
    address = signins.logins.store_address()                # nothing is stored there
    status, reply = signins.api._grant_reply(_agent(), signins.logins.GrantNeeded(address))
    assert (status, reply["reason"]) == (200, "approval-unavailable")
    assert "no secured Setting matches" in caplog.text and address not in caplog.text
    assert "matches" not in json.dumps(reply)


@pytest.mark.parametrize("outcome", ["granted", "declined"])
def test_the_session_reads_what_it_asked_for_without_the_stores_address(env, signins, outcome, monkeypatch):
    from tools.dashboard import approval_http_bridge
    from tools.dashboard.approval_http_bridge import ApprovalHttpBridge, ApprovalHttpRegistry

    monkeypatch.setattr(approval_http_bridge, "is_central_approval_id", lambda _id: True)   # this file's ids are short

    bridge = ApprovalHttpBridge(approvals=env.approvals, registry=ApprovalHttpRegistry(
        approvals=env.approvals.registry, adapters={central.KIND: central.build_http_adapter(env.delivery)}))
    address = signins.logins.store_address()
    signins.logins.ensure_sealed_index(address)
    _status, reply = signins.api._grant_reply(_agent(), signins.logins.GrantNeeded(address))
    approval_id, read = reply["approval_id"], []
    read.append(bridge.envelope(approval_id, _agent()))
    key = _content_key(env, env.delivery.bootstrap(approval_id)["bundle"])
    env.approvals.decide(approval_id, _actor(), outcome=outcome, decision={})
    if outcome == "granted":
        env.delivery.deliver(approval_id, {"content_key": key})
    else:
        central.VaultOpenCoordinator(delivery=env.delivery, approvals=env.approvals).reconcile_exact(approval_id)
    read.append(bridge.envelope(approval_id, _agent()))
    assert [r["request"]["target"] for r in read] == ["browser sign-ins"] * 2
    assert read[1]["result"]["approved"] is (outcome == "granted")
    [(session, _id, note)] = env.notes
    assert session == "auto-real" and note["summary"].endswith(": browser sign-ins")
    assert address not in json.dumps([reply, read, env.notes])
