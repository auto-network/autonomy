"""Central ``vault_seal``: an agent asks the operator to vault a secret.

Covers the kind end to end without a browser: the planner freezes the
bearer-derived destination and the proven requesting session, the deposit
route seals the typed value into that destination, the validator refuses a
grant that names anything but a row there, the requester's envelope and the
wake carry no value, and the inbox row goes from needs-attention to resolved.
"""

from __future__ import annotations

import json

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth, approval_service, attention_routes, vault_routes
from tools.dashboard import vault_seal_central as central
from tools.dashboard.approval_http_bridge import (
    ApprovalHttpBridge,
    ApprovalHttpBridgeError,
    ApprovalHttpRegistry,
)
from tools.dashboard.approval_kind_registry import build_production_registry
from tools.dashboard.approval_service import (
    ApprovalService,
    ApprovalServiceError,
    HumanApprovalActor,
    InMemoryApprovalStore,
)
from tools.dashboard.tests._serving_vault_kit import publish_recipient
from tools.graph import ops, settings_ops
from tools.graph.schemas.central_attention import ApprovalRequestV1
from tools.graph.schemas.vault_credential import (
    ORG_VAULT_AUDITED_SET_ID,
    ORG_VAULT_SECURED_SET_ID,
    VAULT_AUDITED_SET_ID,
    VAULT_CREDENTIAL_REVISION,
    VAULT_SECURED_SET_ID,
)
from tools.graph.tests.vault_read_harness import VaultWorld, clear_seams
from tools.network.idkit.keys import KeyPair
from tools.vault.store import VaultStore


ROOT = KeyPair.generate()
APPROVAL_ID = "central-vault-seal-test-000000000001"
SECRET = "ghp_" + "x" * 36
REQUEST = {
    "name": "github.token",
    "tier": "audited",
    "description": "Personal access token for pushing release tags from CI.",
}


def _org_principal(subject="auto-real", org="autonomy"):
    return api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.ORG_SESSION, subject=subject, org=org,
    )


def _local_principal(subject="auto-local"):
    return api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject=subject)


@pytest.fixture
def personal_store(tmp_path, monkeypatch):
    """A pinned personal store that the vault credential sets resolve to."""
    graph_db = tmp_path / "personal.db"
    # Not a GRAPH_DB pin: the planner reads the requester organization's
    # registry (autonomy.vault.definition), and a pin contradicts any
    # explicit org. Every store this kind touches is routed here instead.
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    from tools.graph import db as graph_db_module

    original = graph_db_module._org_db_path
    monkeypatch.setattr(
        graph_db_module, "_org_db_path",
        lambda org, root=None: (
            graph_db if org in (None, "personal")
            else (graph_db.parent / "machine.db") if org == "machine"
            else original(org, root)
        ),
    )
    from tools.graph.db import GraphDB

    orgs_dir = tmp_path / "orgs"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    GraphDB.create_org_db("autonomy", type_="shared", path=orgs_dir / "autonomy.db").close()
    publish_recipient(monkeypatch)
    world = VaultWorld(tmp_path / "vault").register()
    world.mint_policy_class()
    with VaultStore(graph_db) as store:
        store.put_class(world.policy_class)
    try:
        yield graph_db, world
    finally:
        world.close()
        clear_seams()


def _composition(*, clock=lambda: 1000.5):
    registry = build_production_registry(runtimes={central.KIND: central.build_approval_runtime()})
    approvals = ApprovalService(
        registry=registry,
        store=InMemoryApprovalStore(),
        personal_root_resolver=lambda: ROOT.public_hex,
        session_label_resolver=lambda subject: f"{subject} · Release pipeline",
        clock=clock,
        id_factory=lambda: APPROVAL_ID,
    )
    bridge = ApprovalHttpBridge(
        approvals=approvals,
        registry=ApprovalHttpRegistry(
            approvals=registry, adapters={central.KIND: central.build_http_adapter()},
        ),
    )
    runtime = attention_routes.AttentionRouteRuntime(
        approvals=approvals,
        hub=attention_routes.PrivateAttentionHub(),
        inbox_texts={central.KIND: central.inbox_text},
        approval_http=bridge,
        operator_result_projectors={central.KIND: central.project_result},
    )
    return approvals, bridge, runtime


@pytest.fixture
def central_runtime(personal_store):
    _graph_db, world = personal_store
    approvals, bridge, runtime = _composition()
    previous = attention_routes.configure_runtime(runtime)
    try:
        yield approvals, bridge, world
    finally:
        attention_routes.configure_runtime(previous)


def _actor():
    return HumanApprovalActor._verified(ROOT.public_hex)


# ── planning ────────────────────────────────────────────────────────────


def test_org_session_request_freezes_namespaced_destination_and_session(personal_store):
    approvals, _bridge, _runtime = _composition()
    record = approvals.create_from_principal(central.KIND, _org_principal(), dict(REQUEST))
    payload = record.payload
    ApprovalRequestV1.validate(payload)
    assert payload["application_scope"] == "vault"
    assert payload["staged"] == {
        "v": 1, "set_id": VAULT_AUDITED_SET_ID, "key": "autonomy:github.token",
        "tier": "audited", "session": "auto-real",
    }
    assert payload["request"] == {**REQUEST, "replace": False}
    assert payload["subject_ref"] == f"vault-seal:{VAULT_AUDITED_SET_ID}/autonomy:github.token"
    review = payload["safe_review"]
    assert review["approval_id"] == APPROVAL_ID
    assert review["name"] == "github.token"
    assert review["key"] == "autonomy:github.token"
    assert review["tier"] == "audited"
    assert review["tier_label"] == central.TIER_LABELS["audited"]
    assert review["detail"] == REQUEST["description"]
    assert review["requester_label"] == "auto-real · Release pipeline"
    # NEVER expires: the request waits in Central for the operator.
    assert "expires_at" not in payload
    assert "value" not in json.dumps(payload)
    _title, summary = central.inbox_text(approvals.status(APPROVAL_ID))
    assert "auto-real · Release pipeline" in summary and "github.token" in summary


def test_local_session_request_uses_the_bare_personal_key(personal_store):
    approvals, _bridge, _runtime = _composition()
    record = approvals.create_from_principal(
        central.KIND, _local_principal(), {**REQUEST, "tier": "secured"},
    )
    assert record.payload["staged"]["key"] == "github.token"
    assert record.payload["staged"]["set_id"] == VAULT_SECURED_SET_ID
    assert record.payload["staged"]["session"] == "auto-local"


@pytest.mark.parametrize("body,reason", [
    ({**REQUEST, "name": "autonomy:github.token"}, "unprefixed"),
    ({**REQUEST, "name": "bad name"}, "1-128 characters"),
    ({**REQUEST, "tier": "plaintext"}, "tier"),
    ({**REQUEST, "description": "   "}, "description"),
    ({**REQUEST, "purpose": "smuggled field"}, "accepts only"),
    ({**REQUEST, "replace": "yes"}, "replace"),
    ({"name": "github.token"}, "description"),
])
def test_request_rejects_malformed_or_forged_input(personal_store, body, reason):
    approvals, _bridge, _runtime = _composition()
    with pytest.raises(ApprovalServiceError, match="invalid_request") as info:
        approvals.create_from_principal(central.KIND, _org_principal(), body)
    assert reason in str(info.value.__cause__)
    assert approvals.store.get_request(APPROVAL_ID) is None


def test_request_refuses_a_name_that_already_exists_unless_replacing(personal_store):
    ops.add_setting(
        VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION, "autonomy:github.token",
        {"value": "old"}, org=ops.CALLER_ORG,
    )
    approvals, _bridge, _runtime = _composition()
    # Tier is immutable per name: the other tier is refused outright.
    with pytest.raises(ApprovalServiceError) as info:
        approvals.create_from_principal(
            central.KIND, _org_principal(), {**REQUEST, "tier": "secured"},
        )
    assert "already exists at the audited tier" in str(info.value.__cause__)
    with pytest.raises(ApprovalServiceError) as info:
        approvals.create_from_principal(central.KIND, _org_principal(), dict(REQUEST))
    assert "pass replace" in str(info.value.__cause__)
    record = approvals.create_from_principal(
        central.KIND, _org_principal(), {**REQUEST, "replace": True},
    )
    assert record.payload["safe_review"]["replace"] is True


# ── deposit + decision ──────────────────────────────────────────────────


def _deposit_client(monkeypatch, actor=None):
    monkeypatch.setattr(
        approval_service, "resolve_human_approval_actor",
        lambda _request: actor or _actor(),
    )
    return TestClient(Starlette(routes=vault_routes.ROUTES), base_url="https://localhost:8080")


def test_deposit_seals_into_the_frozen_destination_and_grant_names_that_row(
    central_runtime, monkeypatch,
):
    approvals, bridge, _world = central_runtime
    woken: list = []
    coordinator = central.VaultSealCoordinator(
        approvals=approvals, notify=lambda session, spec: woken.append((session, spec)) or "accepted",
    )

    approval_id = bridge.create(central.KIND, _org_principal(), dict(REQUEST))
    assert approval_id == APPROVAL_ID
    # The request is already an inbox row the operator can open.
    items = attention_routes._inbox_items()
    assert [item.approval_id for item in items] == [APPROVAL_ID]
    safe = attention_routes._safe_item(items[0])
    assert safe["attention_state"] == "needs_attention"
    assert safe["open"]["renderer_id"] == central.RENDERER_ID
    assert SECRET not in json.dumps(safe)
    # A change event before any decision wakes nobody.
    assert coordinator.reconcile_exact(APPROVAL_ID) is not None
    assert woken == []

    # A grant that names no deposited row is refused before anything commits.
    with pytest.raises(ApprovalServiceError, match="invalid_decision"):
        approvals.decide(
            APPROVAL_ID, _actor(), outcome="granted", decision={"setting_id": "not-a-row-here"},
        )
    assert approvals.store.get_resolution(APPROVAL_ID) is None

    client = _deposit_client(monkeypatch)
    with client:
        assert client.post(f"/api/vault/deposit/{APPROVAL_ID}", json={"value": ""}).status_code == 400
        assert client.post(
            f"/api/vault/deposit/{APPROVAL_ID}", json={"value": SECRET, "tier": "secured"},
        ).status_code == 400
        assert client.post(
            "/api/vault/deposit/central-missing-000000000000000", json={"value": SECRET},
        ).status_code == 404
        deposited = client.post(f"/api/vault/deposit/{APPROVAL_ID}", json={"value": SECRET})
    assert deposited.status_code == 201, deposited.text
    receipt = deposited.json()
    assert receipt["set_id"] == VAULT_AUDITED_SET_ID
    assert receipt["key"] == "autonomy:github.token"
    assert receipt["tier"] == "audited"
    assert receipt["name"] == "github.token"
    assert SECRET not in deposited.text
    setting_id = receipt["setting_id"]

    # The row is sealed: the stored payload is a locator, never the value.
    layers = settings_ops.layers_for(VAULT_AUDITED_SET_ID, "autonomy:github.token", org=None)
    assert layers["base"]["id"] == setting_id
    assert SECRET not in json.dumps(layers)

    # A row from another destination is not proof of THIS deposit.
    other = ops.add_setting(
        VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION, "autonomy:other.token",
        {"value": "irrelevant"}, org=ops.CALLER_ORG,
    )
    with pytest.raises(ApprovalServiceError, match="invalid_decision"):
        approvals.decide(APPROVAL_ID, _actor(), outcome="granted", decision={"setting_id": other})

    resolution = approvals.decide(
        APPROVAL_ID, _actor(), outcome="granted", decision={"setting_id": setting_id}, now=1002.0,
    )
    assert resolution.payload["decision"] == {
        "setting_id": setting_id, "set_id": VAULT_AUDITED_SET_ID,
        "key": "autonomy:github.token", "tier": "audited",
    }
    assert resolution.payload["result_ref"] == f"vault-seal:{VAULT_AUDITED_SET_ID}/autonomy:github.token"

    # The requester's envelope: value-free terminal result.
    envelope = bridge.envelope(APPROVAL_ID, _org_principal())
    assert envelope["request"] == {**REQUEST, "replace": False}
    assert envelope["result"] == {
        "approved": True,
        "execution": {
            "ok": True, "name": "github.token", "set_id": VAULT_AUDITED_SET_ID,
            "key": "autonomy:github.token", "tier": "audited", "setting_id": setting_id,
        },
    }
    assert SECRET not in json.dumps(envelope)
    # Another session cannot read this requester's envelope.
    with pytest.raises(ApprovalHttpBridgeError, match="not_found"):
        bridge.envelope(APPROVAL_ID, _org_principal(subject="auto-stranger"))

    # The inbox row is resolved; the operator's review carries the same result.
    safe = attention_routes._safe_item(attention_routes._exact_item(APPROVAL_ID))
    assert safe["attention_state"] == "resolved"
    assert central.project_result(approvals.status(APPROVAL_ID))["execution"]["setting_id"] == setting_id

    # The resolution's change event wakes the proven requester once, value-free.
    coordinator.reconcile_exact(APPROVAL_ID)
    assert [w[0] for w in woken] == ["auto-real"]
    spec = woken[0][1]
    assert spec["notification_id"] == f"vault-seal:{APPROVAL_ID}"
    assert spec["status"] == "deposited"
    assert "github.token" in spec["summary"]
    assert "graph vault read github.token" in spec["body"]
    assert SECRET not in json.dumps(spec)

    # Deciding is terminal: a second deposit is refused.
    with _deposit_client(monkeypatch) as client:
        assert client.post(f"/api/vault/deposit/{APPROVAL_ID}", json={"value": "again"}).status_code == 409


def test_deposit_is_refused_for_another_operator_and_a_cold_secured_seal(
    central_runtime, monkeypatch,
):
    approvals, bridge, world = central_runtime
    approval_id = bridge.create(
        central.KIND, _org_principal(), {**REQUEST, "tier": "secured"},
    )
    stranger = HumanApprovalActor._verified(KeyPair.generate().public_hex)
    with _deposit_client(monkeypatch, actor=stranger) as client:
        assert client.post(f"/api/vault/deposit/{approval_id}", json={"value": SECRET}).status_code == 404
    # No personal root is enrolled in this store: the secured seal fails
    # closed with the sealer's message, and nothing is written.
    with _deposit_client(monkeypatch) as client:
        refused = client.post(f"/api/vault/deposit/{approval_id}", json={"value": SECRET})
    assert refused.status_code == 400, refused.text
    assert central.existing_row_id(VAULT_SECURED_SET_ID, "autonomy:github.token") is None
    assert approvals.store.get_resolution(approval_id) is None
    # With the class resolvable the same deposit seals to it.
    monkeypatch.setattr(
        vault_routes, "resolve_personal_root_class_id",
        lambda _selector: world.policy_class.class_id,
    )
    with _deposit_client(monkeypatch) as client:
        sealed = client.post(f"/api/vault/deposit/{approval_id}", json={"value": SECRET})
    assert sealed.status_code == 201, sealed.text
    assert sealed.json()["set_id"] == VAULT_SECURED_SET_ID
    assert central.existing_row_id(VAULT_SECURED_SET_ID, "autonomy:github.token") == sealed.json()["setting_id"]


def test_decline_carries_nothing_and_wakes_with_a_declined_notice(central_runtime):
    approvals, bridge, _world = central_runtime
    woken: list = []
    coordinator = central.VaultSealCoordinator(
        approvals=approvals, notify=lambda session, spec: woken.append((session, spec)) or "accepted",
    )
    approval_id = bridge.create(central.KIND, _org_principal(), dict(REQUEST))
    with pytest.raises(ApprovalServiceError, match="invalid_decision"):
        approvals.decide(approval_id, _actor(), outcome="declined", decision={"setting_id": "x"})
    approvals.decide(approval_id, _actor(), outcome="declined", decision={})
    envelope = bridge.envelope(approval_id, _org_principal())
    assert envelope["result"] == {"approved": False, "outcome": "declined"}
    assert central.project_result(approvals.status(approval_id)) is None
    coordinator.reconcile_exact(approval_id)
    assert woken[0][0] == "auto-real"
    assert woken[0][1]["status"] == "declined"
    assert woken[0][1]["notification_id"] == f"vault-seal:{approval_id}"
    # Other kinds' ids and unknown ids are ignored, never raised on.
    assert coordinator.reconcile_exact("central-unknown-000000000000000000") is None
    assert coordinator.reconcile_exact("not-central") is None


# ── adapter + notification specs ────────────────────────────────────────


def test_http_adapter_maps_legacy_decisions_exactly():
    adapter = central.build_http_adapter()
    assert adapter.legacy_decision_mapper({"approved": False}).outcome == "declined"
    granted = adapter.legacy_decision_mapper({"approved": True, "setting_id": "row-1"})
    assert granted.outcome == "granted" and granted.decision == {"setting_id": "row-1"}
    for body in ({"approved": True}, {"approved": True, "setting_id": "r", "value": "s"}, {"approved": False, "setting_id": "r"}):
        with pytest.raises(ApprovalHttpBridgeError, match="invalid_decision"):
            adapter.legacy_decision_mapper(body)
    with pytest.raises(RuntimeError):
        adapter.request_projector({"request": {}})


def test_notification_specs_never_carry_a_value():
    class _Rec:
        def __init__(self, payload, approval_id="central-x"):
            self.payload = payload
            self.approval_id = approval_id

    def status(outcome, tier):
        return approval_service.ApprovalStatus(
            state="resolved",
            request=_Rec({"request": {"name": "db.password", "tier": tier}, "requester_ref": {}}),
            resolution=_Rec({"outcome": outcome, "resolved_at": 5.0}),
        )

    audited = central.notification(status("granted", "audited"))
    assert audited["status"] == "deposited"
    assert "graph vault read db.password" in audited["body"]
    assert "unattended" in audited["body"]
    secured = central.notification(status("granted", "secured"))
    assert "asks the operator" in secured["body"]
    declined = central.notification(status("declined", "secured"))
    assert declined["status"] == "declined"
    assert central.notification(approval_service.ApprovalStatus(
        state="open", request=_Rec({"request": {}}), resolution=None,
    )) is None


def test_an_access_change_notification_says_what_changed():
    """A signed access change is reported as an access change, not as a
    deposit (operator, 2026-11-01: 'vaulted ... releases unattended' was
    wrong for the seven access changes)."""
    class _Rec:
        def __init__(self, payload, approval_id="central-y"):
            self.payload = payload
            self.approval_id = approval_id

    def status(outcome):
        return approval_service.ApprovalStatus(
            state="resolved",
            request=_Rec({"request": {"name": "github.token", "tier": "audited"},
                          "staged": {"access_change": {"from": "all", "to": "dashboard"}},
                          "requester_ref": {}}),
            resolution=_Rec({"outcome": outcome, "resolved_at": 5.0}),
        )

    signed = central.notification(status("granted"))
    assert signed["status"] == "signed"
    assert signed["summary"] == "Access changed: github.token"
    assert "from all to dashboard" in signed["body"] and "vaulted" not in signed["body"]
    declined = central.notification(status("declined"))
    assert declined["summary"] == "Access unchanged: github.token"

# ── multi-line descriptions and refusal reasons (auto-gf08k) ───────────────

def test_a_multi_line_description_is_accepted_as_one_line(personal_store):
    """Central's approval record keeps review text single-line (no control
    characters), so line breaks are joined rather than the request refused --
    which was a bare `invalid_request`."""
    approvals, _bridge, _runtime = _composition()
    record = approvals.create_from_principal(
        central.KIND, _org_principal(),
        {**REQUEST, "description": "GitHub token for CI\nscopes: contents:read\nrepo: core"})
    joined = "GitHub token for CI · scopes: contents:read · repo: core"
    assert record.payload["safe_review"]["detail"] == joined
    assert record.payload["request"]["description"] == joined


@pytest.mark.parametrize("text", ["one\r\ntwo\r\nthree", "one\rtwo\rthree",
                                  "one\n\n  two\t\tx \nthree\n"])
def test_crlf_cr_blank_lines_and_tabs_fold_the_same_way(personal_store, text):
    approvals, _bridge, _runtime = _composition()
    record = approvals.create_from_principal(
        central.KIND, _org_principal(), {**REQUEST, "description": text})
    assert record.payload["safe_review"]["detail"] in (
        "one · two · three", "one · two x · three")


def test_a_refusal_reaches_the_requester_with_its_reason(personal_store):
    """POST /api/approvals answered a refused vault request with a bare
    {"error": "invalid_request"}; the requester now sees the field and why."""
    from tools.dashboard import approvals_routes
    from tools.dashboard.approval_http_bridge import ApprovalHttpBridgeError
    from tools.dashboard.approval_service import ApprovalServiceError

    approvals, _bridge, _runtime = _composition()
    with pytest.raises(ApprovalServiceError) as info:
        approvals.create_from_principal(
            central.KIND, _org_principal(), {**REQUEST, "name": "bad name"})
    assert info.value.public_detail and "1-128 characters" in info.value.public_detail
    response = approvals_routes._central_error(ApprovalHttpBridgeError(
        "invalid_request", public_detail=info.value.public_detail))
    body = json.loads(response.body)
    assert response.status_code == 400
    assert body == {"error": "invalid_request", "detail": info.value.public_detail}


def test_other_planner_failures_stay_opaque():
    from tools.dashboard import approvals_routes
    from tools.dashboard.approval_http_bridge import ApprovalHttpBridgeError

    body = json.loads(approvals_routes._central_error(
        ApprovalHttpBridgeError("invalid_request")).body)
    assert body == {"error": "invalid_request"}


def test_a_helpers_error_is_not_presented_as_the_requesters_reason(personal_store, monkeypatch):
    """Only the planner's own input checks are written for the requester; a
    helper's ValueError (another kind's wording, a key derivation) stays an
    opaque invalid_request."""
    from tools.dashboard.approval_service import ApprovalServiceError

    def wrong_kind(context):
        raise ValueError("email_send is requested by a session")

    monkeypatch.setattr(central, "_requesting_session", wrong_kind)
    approvals, _bridge, _runtime = _composition()
    with pytest.raises(ApprovalServiceError) as info:
        approvals.create_from_principal(central.KIND, _org_principal(), dict(REQUEST))
    assert info.value.code == "invalid_request" and info.value.public_detail is None


# ── a capability's presentation (personal-p26) ──────────────────────────

BROWSER = {"kind": "browser_sign_in", "origin": "https://github.com:443", "frame": None,
           "field": "password", "workspaces": ["autonomy/autonomy-developer-opus"]}


def test_the_browser_capability_presents_its_sign_in_secret(personal_store, monkeypatch):
    from tools.dashboard import approvals_routes

    approvals, bridge, _runtime = _composition()
    monkeypatch.setattr(approvals_routes, "_approval_http_bridge", lambda: bridge)
    approval_id = central.request_from_capability(
        _org_principal(), name="kabc", tier="audited", description="browser sign-in",
        presentation=BROWSER)
    payload = approvals.store.get_request(approval_id).payload
    ApprovalRequestV1.validate(payload)
    assert payload["safe_review"]["presentation"] == BROWSER
    # It is the person's own, where the capability reads it, and for the
    # dashboard's use; an agent's own request of that name goes elsewhere.
    assert payload["staged"]["key"] == "kabc" and payload["staged"]["access"] == "dashboard"
    assert central.frozen_destination(payload)["access"] == "dashboard"


@pytest.mark.parametrize("organization", ["autonomy", "personal"])
def test_a_sign_in_the_person_typed_is_where_the_browser_reads_it(central_runtime, monkeypatch, organization):
    from tools.dashboard import approvals_routes

    approvals, bridge, _world = central_runtime
    monkeypatch.setattr(approvals_routes, "_approval_http_bridge", lambda: bridge)
    who = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="auto-real", org=organization)
    monkeypatch.setattr(central, "_requesting_session", lambda _context: "auto-real")
    approval_id = central.request_from_capability(
        who, name="kabc", tier="audited", description="browser sign-in", presentation=BROWSER)
    with _deposit_client(monkeypatch) as client:
        deposited = client.post(f"/api/vault/deposit/{approval_id}", json={"value": SECRET})
    assert deposited.status_code == 201 and deposited.json()["key"] == "kabc"
    assert SECRET not in deposited.text
    approvals.decide(approval_id, _actor(), outcome="granted",
                     decision={"setting_id": deposited.json()["setting_id"]}, now=1002.0)
    # Under the one name the browser reads (logins.read_password), and for the
    # dashboard's use (test_vault_click_release shows what a session gets).
    stored = settings_ops.read_set_member(VAULT_AUDITED_SET_ID, "kabc", org=None)
    assert stored.key == "kabc" and stored.vault_access == "dashboard"
    # And no organization's sessions have it under their own name.
    assert settings_ops.read_set_key(VAULT_AUDITED_SET_ID, "autonomy:kabc", org=None, peers=[]) is None


def test_a_request_body_cannot_claim_the_presentation(personal_store):
    approvals, _bridge, _runtime = _composition()
    with pytest.raises(ApprovalServiceError, match="invalid_request") as info:
        approvals.create_from_principal(central.KIND, _org_principal(),
                                        {**REQUEST, "presentation": BROWSER})
    assert "accepts only" in str(info.value.__cause__)
    record = approvals.create_from_principal(central.KIND, _org_principal(), dict(REQUEST))
    assert "presentation" not in record.payload["safe_review"]


@pytest.mark.parametrize("change", [
    {"kind": "other"}, {"origin": "http://github.com"}, {"frame": "javascript:x"},
    {"field": "totp"}, {"workspaces": []}, {"workspaces": ["../x"]}, {"extra": 1},
])
def test_a_presentation_outside_its_shape_is_refused(personal_store, monkeypatch, change):
    from tools.dashboard import approvals_routes

    approvals, bridge, _runtime = _composition()
    monkeypatch.setattr(approvals_routes, "_approval_http_bridge", lambda: bridge)
    with pytest.raises(ValueError):
        central.request_from_capability(
            _org_principal(), name="kabc", tier="audited", description="d",
            presentation={**BROWSER, **change})
    assert approvals.store.get_request(APPROVAL_ID) is None


# ── registry definitions (auto-9ynrc.1) ─────────────────────────────────

from tools.dashboard import vault_definition_kinds as kinds  # noqa: E402
from tools.graph.schemas import registry as schema_registry  # noqa: E402
from tools.graph.schemas.vault_definition import SET_ID as DEFINITION_SET_ID  # noqa: E402

FORK_LINK = (
    "https://github.com/settings/personal-access-tokens/new?name=autonomy-fork"
    "&expires_in=365&contents=write&workflows=write"
)
#: The fork-token definition (graph://9451355b-790 "The link for a fork token").
FORK_DEFINITION = {
    "title": "GitHub token for your fork",
    "description": (
        "A fine-grained token owned by your own GitHub account; your dashboard "
        f"pushes branches to your fork with it. Create it at {FORK_LINK} and set "
        "Repository access to only your fork. Workflows write is required to "
        "push any new branch."
    ),
    "kind": "github-token",
    "scope": "member",
    "tier": "audited",
    "access": "dashboard",
    "expiry": "365 days",
}
FORK_NAME = "github.token.fork"
FORK_KEY = "autonomy:github.token.fork"


@pytest.fixture
def org_store(personal_store):
    """The ``autonomy`` organization store (routed by ``personal_store``)."""
    return personal_store


def _define(name, payload, org="autonomy"):
    return ops.add_setting(DEFINITION_SET_ID, 1, name, dict(payload), org=org)


def test_definition_set_is_organization_homed_signed_and_holds_no_secret():
    cls = schema_registry.SCHEMAS[f"{DEFINITION_SET_ID}#1"]
    assert schema_registry.signer_declaration(DEFINITION_SET_ID, 1) == {
        "tier": "delegate", "explicit": True,
    }
    assert schema_registry.declared_home(DEFINITION_SET_ID) == "organization"
    assert schema_registry.declared_vault_tier(DEFINITION_SET_ID) is None
    fields = set(cls.__annotations__)
    assert {"title", "description", "kind", "scope", "tier", "audience",
            "access", "onboard", "expiry"} <= fields
    assert not {"value", "public_identity"} & fields
    schema_registry.validate_payload(DEFINITION_SET_ID, 1, FORK_DEFINITION)
    with pytest.raises(Exception, match="kind"):
        schema_registry.validate_payload(DEFINITION_SET_ID, 1, {**FORK_DEFINITION, "kind": "token"})


def test_a_defined_name_renders_its_definition_and_freezes_its_destination(org_store):
    _define(FORK_NAME, FORK_DEFINITION)
    approvals, _bridge, _runtime = _composition()
    record = approvals.create_from_principal(
        central.KIND, _org_principal(), {"definition": FORK_NAME},
    )
    payload = record.payload
    ApprovalRequestV1.validate(payload)
    review = payload["safe_review"]
    # The registry's friendly name reaches the Secret field.
    assert review["friendly_name"] == FORK_DEFINITION["title"]
    assert review["detail"] == FORK_DEFINITION["description"]
    assert FORK_LINK in review["detail"]
    assert "contents=write" in FORK_LINK and "workflows=write" in FORK_LINK
    assert review["tier"] == "audited"
    assert payload["staged"] == {
        "v": 1, "set_id": VAULT_AUDITED_SET_ID, "key": FORK_KEY, "tier": "audited",
        "session": "auto-real",
        "definition": {"name": FORK_NAME, "kind": "github-token", "access": "dashboard"},
    }
    assert payload["request"]["description"] == FORK_DEFINITION["description"]


def test_a_request_by_name_for_a_defined_name_takes_the_definition(org_store):
    _define(FORK_NAME, FORK_DEFINITION)
    approvals, _bridge, _runtime = _composition()
    record = approvals.create_from_principal(central.KIND, _org_principal(), {
        "name": FORK_NAME, "description": "my own words", "tier": "audited",
    })
    assert record.payload["safe_review"]["detail"] == FORK_DEFINITION["description"]
    assert record.payload["staged"]["definition"]["kind"] == "github-token"


@pytest.mark.parametrize("body,reason", [
    ({"definition": FORK_NAME, "tier": "secured"}, "defined at the audited tier"),
    ({"definition": "not.defined"}, "has no definition"),
])
def test_definition_requests_that_do_not_match_the_registry_are_refused(org_store, body, reason):
    _define(FORK_NAME, FORK_DEFINITION)
    _define("org.shared", {**FORK_DEFINITION, "kind": "file", "scope": "organization"})
    _define("org.secured", {**FORK_DEFINITION, "kind": "file", "scope": "organization",
                            "tier": "secured", "audience": "ScaleHarness"})
    approvals, _bridge, _runtime = _composition()
    with pytest.raises(ApprovalServiceError, match="invalid_request") as info:
        approvals.create_from_principal(central.KIND, _org_principal(), body)
    assert reason in str(info.value.__cause__)
    assert approvals.store.get_request(APPROVAL_ID) is None


def test_an_undefined_name_still_needs_the_requesters_description(org_store):
    approvals, _bridge, _runtime = _composition()
    with pytest.raises(ApprovalServiceError) as info:
        approvals.create_from_principal(central.KIND, _org_principal(), {"name": "x.token"})
    assert "description" in str(info.value.__cause__)
    record = approvals.create_from_principal(central.KIND, _org_principal(), dict(REQUEST))
    assert "definition" not in record.payload["staged"]
    assert "friendly_name" not in record.payload["safe_review"]


def _defined_deposit(monkeypatch, approvals, bridge, name, definition, value, login=None):
    _define(name, definition)
    if login is not None:
        monkeypatch.setattr(kinds, "github_user_login", login)
    approval_id = bridge.create(central.KIND, _org_principal(), {"definition": name})
    with _deposit_client(monkeypatch) as client:
        response = client.post(f"/api/vault/deposit/{approval_id}", json={"value": value})
    return approval_id, response


def test_a_github_token_that_github_accepts_is_deposited(org_store, monkeypatch):
    approvals, bridge, runtime = _composition()
    previous = attention_routes.configure_runtime(runtime)
    try:
        seen = []
        approval_id, response = _defined_deposit(
            monkeypatch, approvals, bridge, FORK_NAME, FORK_DEFINITION, SECRET + "\n",
            login=lambda token: seen.append(token),
        )
        assert response.status_code == 201, response.text
        assert seen == [SECRET]
        assert central.existing_row_id(VAULT_AUDITED_SET_ID, FORK_KEY) == response.json()["setting_id"]
        approvals.decide(approval_id, _actor(), outcome="granted",
                         decision={"setting_id": response.json()["setting_id"]})
    finally:
        attention_routes.configure_runtime(previous)


def test_a_github_token_whose_live_call_fails_is_refused_and_nothing_stored(org_store, monkeypatch):
    approvals, bridge, runtime = _composition()
    previous = attention_routes.configure_runtime(runtime)

    def refused(_token):
        raise kinds.KindRefused("GitHub refused the token (GET /user returned 401)")

    try:
        approval_id, response = _defined_deposit(
            monkeypatch, approvals, bridge, FORK_NAME, FORK_DEFINITION, SECRET, login=refused,
        )
        assert response.status_code == 400
        assert "GitHub refused the token" in response.json()["error"]
        assert SECRET not in response.text
        assert central.existing_row_id(VAULT_AUDITED_SET_ID, FORK_KEY) is None
        assert approvals.store.get_resolution(approval_id) is None
    finally:
        attention_routes.configure_runtime(previous)


def test_a_value_of_the_wrong_kind_is_refused_before_sealing(org_store, monkeypatch):
    approvals, bridge, runtime = _composition()
    previous = attention_routes.configure_runtime(runtime)
    try:
        approval_id, response = _defined_deposit(
            monkeypatch, approvals, bridge, "harness.ssh",
            {**FORK_DEFINITION, "kind": "ssh-private-key", "access": "session"},
            "not a key",
        )
        assert response.status_code == 400
        assert "not an SSH private key" in response.json()["error"]
        assert central.existing_row_id(VAULT_AUDITED_SET_ID, "autonomy:harness.ssh") is None
        assert approvals.store.get_resolution(approval_id) is None
    finally:
        attention_routes.configure_runtime(previous)


# ── the operator's own deposit: member onboarding (auto-9ynrc.2) ─────────

OPERATOR = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid-1")


def _operator_identity(display_name="Dana Operator"):
    from tools.graph.schemas.personal_identity import (
        PERSONAL_IDENTITY_REVISION, PERSONAL_IDENTITY_SET_ID,
    )
    from tools.network.idkit.root_factor_policy import (
        build_envelope, create_password_factor, emit_armored_envelope, factor_leaf,
    )

    factor, seed = create_password_factor(ROOT.public_hex, "pw.test", "operator-password",
                                          iterations=10_000)
    seed[:] = b"\x00" * len(seed)
    armor = emit_armored_envelope(build_envelope(
        ROOT, generation=1, factors=[factor], access=["pw.test"], policy=factor_leaf("pw.test")))
    with settings_ops.identity_write_context():
        settings_ops.upsert_by_key(
            PERSONAL_IDENTITY_SET_ID, PERSONAL_IDENTITY_REVISION, "default",
            {"armored_private_key": armor, "root_pub": ROOT.public_hex,
             "display_name": display_name, "created_at": "2026-10-31T00:00:00Z"},
            org=None,
        )


def test_the_verified_operator_requests_their_own_deposit(org_store):
    _define(FORK_NAME, FORK_DEFINITION)
    _operator_identity()
    approvals, _bridge, _runtime = _composition()
    record = approvals.create_from_principal(
        central.KIND, OPERATOR, {"definition": FORK_NAME},
        operator_org="autonomy", operator=_actor(),
    )
    payload = record.payload
    ApprovalRequestV1.validate(payload)
    # The requester is the person who decides it; no session to wake.
    assert payload["requester_ref"] == {"kind": "person", "id": ROOT.public_hex}
    assert payload["decider"] == {"kind": "person", "id": ROOT.public_hex}
    assert payload["staged"] == {
        "v": 1, "set_id": VAULT_AUDITED_SET_ID, "key": FORK_KEY, "tier": "audited",
        "session": None,
        "definition": {"name": FORK_NAME, "kind": "github-token", "access": "dashboard"},
    }
    # The review names the operator by their own display name.
    assert payload["safe_review"]["requester_label"] == "Dana Operator"
    summary = central.inbox_text(approvals.status(APPROVAL_ID))[1]
    assert "Dana Operator" in summary and FORK_DEFINITION["title"] in summary


@pytest.mark.parametrize("operator", [None, HumanApprovalActor(decider_ref=ROOT.public_hex)])
def test_an_operator_cookie_without_a_verified_actor_cannot_request(org_store, operator):
    _define(FORK_NAME, FORK_DEFINITION)
    approvals, _bridge, _runtime = _composition()
    with pytest.raises(ApprovalServiceError, match="unauthenticated"):
        approvals.create_from_principal(
            central.KIND, OPERATOR, {"definition": FORK_NAME},
            operator_org="autonomy", operator=operator,
        )
    assert approvals.store.get_request(APPROVAL_ID) is None


def test_a_kind_that_accepts_only_sessions_refuses_the_operator():
    from tools.dashboard import mailbox_central

    registry = build_production_registry(
        runtimes={mailbox_central.KIND: mailbox_central.build_approval_runtime()})
    approvals = ApprovalService(
        registry=registry, store=InMemoryApprovalStore(),
        personal_root_resolver=lambda: ROOT.public_hex, id_factory=lambda: APPROVAL_ID,
    )
    with pytest.raises(ApprovalServiceError, match="unauthenticated"):
        approvals.create_from_principal(
            mailbox_central.KIND, OPERATOR, {"to": "a@example.test"}, operator=_actor())


@pytest.mark.parametrize("tier,set_id", [
    ("audited", VAULT_AUDITED_SET_ID), ("secured", VAULT_SECURED_SET_ID),
])
def test_the_operators_deposit_lands_in_their_personal_store_through_the_deposit_route(
    org_store, monkeypatch, tier, set_id,
):
    _graph_db, world = org_store
    _define(FORK_NAME, {**FORK_DEFINITION, "tier": tier})

    def login(token):
        if token != SECRET:
            raise kinds.KindRefused("GitHub refused the token (GET /user returned 401)")

    monkeypatch.setattr(kinds, "github_user_login", login)
    monkeypatch.setattr(
        vault_routes, "resolve_personal_root_class_id",
        lambda _selector: world.policy_class.class_id,
    )
    approvals, bridge, runtime = _composition()
    previous = attention_routes.configure_runtime(runtime)
    woken = []
    try:
        approval_id = bridge.create(
            central.KIND, OPERATOR, {"definition": FORK_NAME},
            operator_org="autonomy", operator=_actor(),
        )
        with _deposit_client(monkeypatch) as client:
            refused = client.post(f"/api/vault/deposit/{approval_id}", json={"value": "not a token"})
            deposited = client.post(f"/api/vault/deposit/{approval_id}", json={"value": SECRET})
        # The definition's kind check runs on the operator's deposit too.
        assert refused.status_code == 400
        assert deposited.status_code == 201, deposited.text
        setting_id = deposited.json()["setting_id"]
        assert central.existing_row_id(set_id, FORK_KEY) == setting_id
        approvals.decide(approval_id, _actor(), outcome="granted",
                         decision={"setting_id": setting_id})
        coordinator = central.VaultSealCoordinator(
            approvals=approvals, notify=lambda session, spec: woken.append(session) or "absent")
        coordinator.reconcile_exact(approval_id)
    finally:
        attention_routes.configure_runtime(previous)
    assert approvals.status(approval_id).resolution.payload["outcome"] == "granted"
    assert woken == [None]


def test_the_create_route_passes_the_operators_verified_actor(org_store, monkeypatch):
    from tools.dashboard import approvals_routes

    _define(FORK_NAME, FORK_DEFINITION)
    approvals, bridge, runtime = _composition()
    previous = attention_routes.configure_runtime(runtime)
    monkeypatch.setattr(api_auth, "principal_from_request", lambda _request: OPERATOR)
    monkeypatch.setattr(vault_routes, "operator_org_for_request", lambda _r, _p: "autonomy")
    try:
        client = TestClient(Starlette(routes=approvals_routes.ROUTES), base_url="https://localhost:8080")
        body = {"kind": central.KIND, "request": {"definition": FORK_NAME}}

        def unverified(_request):
            raise ApprovalServiceError("unauthenticated")

        monkeypatch.setattr(approvals_routes, "resolve_human_approval_actor", unverified)
        with client:
            assert client.post("/api/approvals", json=body).status_code == 401
        monkeypatch.setattr(approvals_routes, "resolve_human_approval_actor", lambda _r: _actor())
        with client:
            created = client.post("/api/approvals", json=body)
    finally:
        attention_routes.configure_runtime(previous)
    assert created.status_code == 200, created.text
    payload = approvals.store.get_request(created.json()["id"]).payload
    assert payload["requester_ref"] == {"kind": "person", "id": ROOT.public_hex}
    assert payload["staged"]["key"] == FORK_KEY


# ── auto-r2lpw.7: an organization-scope audited definition deposits to the
# organization's own store ──────────────────────────────────────────


ORG_DEFINITION_NAME = "org.shared"


def _org_definition():
    return {**FORK_DEFINITION, "kind": "file", "scope": "organization"}


class _PerWriteStore:
    """The world's content store, opened for each write: an organization
    deposit seals through the world's sealer on the route's thread, and a
    SQLite handle does not cross threads (as ``PerReadStore`` for reads)."""

    def __init__(self, path):
        self.path = path

    def put_object(self, header, body):
        from tools.network.storagekit.store import ContentStore

        with ContentStore(self.path) as store:
            return store.put_object(header, body)


@pytest.fixture
def org_deposit_runtime(central_runtime):
    approvals, bridge, world = central_runtime
    original, world.content_store = world.content_store, _PerWriteStore(world._root / "content")
    try:
        yield approvals, bridge, world
    finally:
        world.content_store = original


def test_an_organization_scope_audited_definition_freezes_the_organization_set(org_store):
    _define(ORG_DEFINITION_NAME, _org_definition())
    approvals, _bridge, _runtime = _composition()
    record = approvals.create_from_principal(
        central.KIND, _org_principal(), {"definition": ORG_DEFINITION_NAME},
    )
    staged = record.payload["staged"]
    assert staged["set_id"] == ORG_VAULT_AUDITED_SET_ID
    assert staged["key"] == ORG_DEFINITION_NAME            # bare: the store is the org's
    assert staged["org"] == "autonomy"


def test_an_organization_scope_deposit_lands_in_the_organization_store(
        org_deposit_runtime, monkeypatch):
    approvals, bridge, _world = org_deposit_runtime
    approval_id, response = _defined_deposit(
        monkeypatch, approvals, bridge, ORG_DEFINITION_NAME, _org_definition(), "file-body")
    assert response.status_code == 201, response.text
    receipt = response.json()
    assert receipt["set_id"] == ORG_VAULT_AUDITED_SET_ID
    assert receipt["key"] == ORG_DEFINITION_NAME
    setting_id = receipt["setting_id"]

    org_layers = settings_ops.layers_for(ORG_VAULT_AUDITED_SET_ID, ORG_DEFINITION_NAME, org="autonomy")
    assert org_layers["base"]["id"] == setting_id
    assert "file-body" not in json.dumps(org_layers)
    personal = settings_ops.layers_for(ORG_VAULT_AUDITED_SET_ID, ORG_DEFINITION_NAME, org=None)
    assert not personal.get("base")

    # A row from another organization destination is not proof of THIS deposit.
    other = ops.add_setting(ORG_VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION,
                            "org.other", {"value": "irrelevant"}, org="autonomy")
    with pytest.raises(ApprovalServiceError, match="invalid_decision"):
        approvals.decide(approval_id, _actor(), outcome="granted",
                         decision={"setting_id": other})
    # The grant is accepted against the organization destination it froze.
    resolution = approvals.decide(
        approval_id, _actor(), outcome="granted", decision={"setting_id": setting_id})
    assert resolution.payload["decision"]["set_id"] == ORG_VAULT_AUDITED_SET_ID


# ── auto-r2lpw.10: organization-scope secured definitions and audiences ────


GROUP = "9" * 64
PRIVATE_GROUP = "7" * 64


def _in_release(monkeypatch):
    """The requesting session was launched from a workspace of the private
    group named "release" (graph://912cc9da-fb3, ruling Q3: the one group an
    organization session is told of). Returns the member's augmented fold."""
    fold = _private_view(monkeypatch)
    _launched_from(monkeypatch, PRIVATE_GROUP)
    return fold


@pytest.mark.parametrize("audience,group", [("organization", None),
                                            ("release", PRIVATE_GROUP)])
def test_an_organization_secured_definition_freezes_its_audience(org_store, monkeypatch,
                                                                 audience, group):
    fold = _in_release(monkeypatch)
    _define("cosign-release-key", {**FORK_DEFINITION, "kind": "file", "scope": "organization",
                                   "tier": "secured", "audience": audience})
    approvals, _bridge, _runtime = _composition()
    record = approvals.create_from_principal(central.KIND, _org_principal(),
                                             {"definition": "cosign-release-key"})
    staged, review = record.payload["staged"], record.payload["safe_review"]
    assert staged["set_id"] == ORG_VAULT_SECURED_SET_ID and staged["org"] == "autonomy"
    assert staged.get("group_id") == group
    # The browser mints the audience's first generation in the deposit's unlock.
    assert review["org"] == "autonomy" and review["audience_id"] == (group or fold.genesis_id)


def test_a_sealed_write_awaiting_the_persona_freezes_its_organization_destination(org_store):
    approvals, _bridge, _runtime = _composition()
    sign = central._PERSONA_SIGNATURE.set(True)
    where = central._PERSONA_DESTINATION.set({"org": "autonomy", "set_id": ORG_VAULT_SECURED_SET_ID,
                                              "key": "scale.ssh", "group_id": GROUP})
    try:
        record = approvals.create_from_principal(central.KIND, _org_principal(), {
            "name": "scale.ssh", "tier": "secured",
            "description": central.PERSONA_SIGNATURE_DESCRIPTION, "replace": False})
    finally:
        central._PERSONA_DESTINATION.reset(where)
        central._PERSONA_SIGNATURE.reset(sign)
    destination = central.frozen_destination(record.payload)
    assert (destination["org"], destination["set_id"], destination["key"],
            destination["group_id"]) == ("autonomy", ORG_VAULT_SECURED_SET_ID, "scale.ssh", GROUP)


def test_a_session_outside_the_group_cannot_deposit_to_a_definitions_group(org_store,
                                                                          monkeypatch):
    """Ruling Q3 and D1: a session launched from an organization workspace is
    told of no group, so an organization definition whose audience names
    the private group "release" is refused as naming no group at all."""
    _private_view(monkeypatch)
    _launched_from(monkeypatch, None)
    _define("cosign-release-key", {**FORK_DEFINITION, "kind": "file", "scope": "organization",
                                   "tier": "secured", "audience": "release"})
    approvals, _bridge, _runtime = _composition()
    with pytest.raises(ApprovalServiceError, match="invalid_request") as info:
        approvals.create_from_principal(central.KIND, _org_principal(),
                                        {"definition": "cosign-release-key"})
    assert "no secret group" in str(info.value.__cause__)


def test_an_organization_secured_deposit_seals_to_its_group(central_runtime, monkeypatch):
    approvals, bridge, _world = central_runtime
    _in_release(monkeypatch)
    written = []
    monkeypatch.setattr(vault_routes.settings_ops, "write_by_key",
                        lambda *a, **k: written.append((a[0], a[2], k)) or "setting-new")
    _define("cosign-release-key", {**FORK_DEFINITION, "kind": "file", "scope": "organization",
                                   "tier": "secured", "audience": "release"})
    approval_id = bridge.create(central.KIND, _org_principal(), {"definition": "cosign-release-key"})
    with _deposit_client(monkeypatch) as client:
        response = client.post(f"/api/vault/deposit/{approval_id}", json={"value": "key-bytes"})
    assert response.status_code == 201, response.text
    [(set_id, key, kwargs)] = written
    assert (set_id, key) == (ORG_VAULT_SECURED_SET_ID, "cosign-release-key")
    assert kwargs["org"] == "autonomy" and kwargs["vault_group_id"] == PRIVATE_GROUP
    assert kwargs["vault_policy_class_id"] is None     # the audience's class, not personal-root


_NO_LAYER = ("audience has no secured layer yet: deposit this secret once through Central, "
             "which mints it in your browser, or ask a member to")


@pytest.mark.parametrize("stage", ["first seal", "persona seal"])
def test_a_deposit_to_an_audience_with_no_secured_layer_is_a_409_with_the_remedy(
        central_runtime, monkeypatch, stage):
    """The live harness's 500 (2026-11-01, alice node): the sealer refuses an
    audience with no valid generation, at the first seal or at the persona
    path's seal, and the deposit route answers as the CLI path does."""
    from tools.vault.key_sealer import VaultSealerNotReady

    approvals, bridge, _world = central_runtime
    _in_release(monkeypatch)

    def no_layer(*a, **k):
        raise VaultSealerNotReady(_NO_LAYER)

    if stage == "first seal":
        monkeypatch.setattr(vault_routes.settings_ops, "write_by_key", no_layer)
    else:
        def persona_required(*a, **k):
            raise vault_routes.settings_ops.SettingsSignerRefused(
                "autonomy", a[0], a[2], "signer_tier_persona_required")
        monkeypatch.setattr(vault_routes.settings_ops, "write_by_key", persona_required)
        monkeypatch.setattr(vault_routes.settings_ops, "prepare_persona_write", no_layer)
    _define("cosign-release-key", {**FORK_DEFINITION, "kind": "file", "scope": "organization",
                                   "tier": "secured", "audience": "release"})
    approval_id = bridge.create(central.KIND, _org_principal(), {"definition": "cosign-release-key"})
    with _deposit_client(monkeypatch) as client:
        response = client.post(f"/api/vault/deposit/{approval_id}", json={"value": "key-bytes"})
    assert response.status_code == 409, response.text
    assert response.json() == {"error": _NO_LAYER}


@pytest.mark.parametrize("access", ["dashboard", "session"])
def test_a_central_deposit_stores_the_definitions_access_on_the_secret(
        org_deposit_runtime, monkeypatch, access):
    """The live harness (2026-11-01, proof b): a deposit from an
    access="dashboard" definition was stored with access "all" and delivered
    into a session. The registry schema defines the field as "The access
    stored on the secret at deposit" (vault_definition.py), so the deposit
    route stores the frozen definition's access in the row it seals."""
    from tools.vault.personal_object import row_access

    approvals, bridge, _world = org_deposit_runtime
    name = f"access-{access}"
    approval_id, response = _defined_deposit(
        monkeypatch, approvals, bridge, name, {**_org_definition(), "access": access}, "file-body")
    assert response.status_code == 201, response.text
    base = settings_ops.layers_for(ORG_VAULT_AUDITED_SET_ID, name, org="autonomy")["base"]
    payload = base["payload"]
    assert row_access(json.loads(payload) if isinstance(payload, str) and payload.startswith('"')
                      else payload) == access


# ── auto-no904 (B4): definitions and deposits inside a private group ──────
#
# A private group exists only in the member's private view, so these stub
# that view (its augmented fold and its live rows); the rows themselves, and
# the deposit validation over a really deposited row, are exercised for real
# in tools/vault/tests/test_private_group_content.py.


def _private_view(monkeypatch, *, definition=None, row=None):
    from types import SimpleNamespace

    fold = SimpleNamespace(genesis_id="c" * 64, groups={
        PRIVATE_GROUP: SimpleNamespace(charter=SimpleNamespace(name="release",
                                                               visibility="private"))})
    view = SimpleNamespace(seams=lambda: (fold, None, None))
    monkeypatch.setattr(settings_ops, "private_view", lambda org: view)
    monkeypatch.setattr(central, "organization_fold", lambda org: fold)

    def read_private(org, set_id, key, group_id=None):
        if set_id == DEFINITION_SET_ID and definition is not None and key == definition[0]:
            return SimpleNamespace(payload=dict(definition[1]), group_id=PRIVATE_GROUP)
        return row if set_id != DEFINITION_SET_ID else None

    monkeypatch.setattr(settings_ops, "read_private", read_private)
    return fold


def _launched_from(monkeypatch, group):
    """The requesting session ``auto-real`` was launched from a workspace
    living in private *group* (None: an organization workspace). An
    organization session is told of no private group but that one
    (graph://912cc9da-fb3, ruling Q3)."""
    from tools.dashboard.dao import dashboard_db

    monkeypatch.setattr(dashboard_db, "get_session",
                        lambda name: {"project": "release-ws"} if name == "auto-real" else None)
    monkeypatch.setattr(api_auth, "workspace_group",
                        lambda workspace: group if workspace == "release-ws" else None)


def test_a_definition_inside_a_private_group_freezes_that_group(org_store, monkeypatch):
    fold = _private_view(monkeypatch, definition=("cosign-release-key", {
        **FORK_DEFINITION, "kind": "file", "scope": "organization", "tier": "secured",
        "audience": "organization"}))
    _launched_from(monkeypatch, PRIVATE_GROUP)
    approvals, _bridge, _runtime = _composition()
    record = approvals.create_from_principal(central.KIND, _org_principal(),
                                             {"definition": "cosign-release-key"})
    staged, review = record.payload["staged"], record.payload["safe_review"]
    assert staged["set_id"] == ORG_VAULT_SECURED_SET_ID and staged["org"] == "autonomy"
    assert staged["group_id"] == PRIVATE_GROUP
    # Its first secured deposit mints the group's layer in the depositor's browser.
    assert review["audience_id"] == PRIVATE_GROUP != fold.genesis_id


def test_the_dialog_names_the_private_groups_name_and_the_organization(org_store, monkeypatch):
    """The Group field reads the group's name from the member's private view,
    and the Organization field the organization's display name."""
    from tools.dashboard import org_identity

    fold = _private_view(monkeypatch, definition=("cosign-release-key", {
        **FORK_DEFINITION, "kind": "file", "scope": "organization", "tier": "secured",
        "audience": "organization"}))
    fold.groups[PRIVATE_GROUP].charter.name = "release-signers"
    _launched_from(monkeypatch, PRIVATE_GROUP)
    monkeypatch.setattr(org_identity, "resolve_org_identity",
                        lambda org: {"name": "Autonomy Network"} if org == "autonomy" else {})
    approvals, _bridge, _runtime = _composition()
    review = approvals.create_from_principal(
        central.KIND, _org_principal(), {"definition": "cosign-release-key"}).payload["safe_review"]
    assert review["group_name"] == "release-signers"
    assert review["organization_name"] == "Autonomy Network"
    assert review["friendly_name"] == FORK_DEFINITION["title"]


def test_an_organization_wide_secret_names_no_group(org_store, monkeypatch):
    _define("cosign-release-key", {**FORK_DEFINITION, "kind": "file", "scope": "organization"})
    approvals, _bridge, _runtime = _composition()
    review = approvals.create_from_principal(
        central.KIND, _org_principal(), {"definition": "cosign-release-key"}).payload["safe_review"]
    assert "group_name" not in review


def test_a_name_defined_in_the_organization_and_a_private_group_is_refused(org_store,
                                                                          monkeypatch):
    _define("cosign-release-key", {**FORK_DEFINITION, "kind": "file", "scope": "organization"})
    _private_view(monkeypatch, definition=("cosign-release-key", {
        **FORK_DEFINITION, "kind": "file", "scope": "organization"}))
    _launched_from(monkeypatch, PRIVATE_GROUP)
    approvals, _bridge, _runtime = _composition()
    with pytest.raises(ApprovalServiceError, match="invalid_request") as info:
        approvals.create_from_principal(central.KIND, _org_principal(),
                                        {"definition": "cosign-release-key"})
    assert "defined in the organization and in a private group" in str(info.value.__cause__)


def test_a_session_outside_the_group_is_told_nothing_of_its_definition(org_store, monkeypatch):
    """Ruling Q3: a session launched from an organization workspace asking
    for a private group's defined name is refused exactly as for a name
    nobody defined; nothing is frozen to the group."""
    _private_view(monkeypatch, definition=("cosign-release-key", {
        **FORK_DEFINITION, "kind": "file", "scope": "organization", "tier": "secured"}))
    _launched_from(monkeypatch, None)
    approvals, _bridge, _runtime = _composition()
    causes = []
    for name in ("cosign-release-key", "nobody-defined-this"):
        with pytest.raises(ApprovalServiceError, match="invalid_request") as info:
            approvals.create_from_principal(central.KIND, _org_principal(), {"definition": name})
        causes.append(str(info.value.__cause__).replace(name, "X"))
    assert causes[0] == causes[1]
