"""auto-r2lpw.20: a session's read of an AUDITED secret whose access is
``dashboard`` becomes one click approval in Central (a click mode of
``vault_open``), never a refusal and never a passkey ceremony.

Through the real deliver route, the real ApprovalService (in-memory store)
and a real warm personal store: the request files exactly one pending
approval; Approve delivers the value into that one session with its audit
row; decline and expiry deliver nothing; the factor endpoints refuse a
click release; secret entries with access session or all, and secured
entries, behave as before."""

from __future__ import annotations

import secrets
from types import SimpleNamespace

import pytest

from tools.dashboard import (
    attention_routes,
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
from tools.dashboard.dao import dashboard_db, vault_audit
from tools.dashboard.tests.test_vault_operator_org_verbs import (  # noqa: F401 -- fixture
    CONTAINER,
    _vault_app,
    store,
)
from tools.graph import settings_ops
from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID, VAULT_SECURED_SET_ID
from tools.network.idkit import KeyPair

ROOT = KeyPair.generate()
HERE = "h" * 43
NOW = 10_000.0
GH = "github.click-test"
SESSION = CONTAINER.subject
OTHER = "auto-other-session"


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def world(monkeypatch, store):  # noqa: F811
    sessions = {SESSION: {"type": "container", "project": "autonomy-developer",
                          "label": "Click release requester"},
                OTHER: {"type": "container", "project": "autonomy-developer"}}
    monkeypatch.setattr(dashboard_db, "get_session", sessions.get)
    written: list = []
    monkeypatch.setattr(vault_release_delivery, "deliver_secret_file",
                        lambda container, filename, data, **_k: written.append(
                            (container, filename, bytes(data))))
    clock = Clock()
    run = secrets.token_hex(4)
    ids = iter(f"central-click-{run}-{n:04d}" for n in range(1, 99))
    approval_store = InMemoryApprovalStore()
    approvals = ApprovalService(
        registry=build_production_registry(runtimes={
            central.KIND: central.build_approval_runtime(
                destination_resolver=lambda: HERE, machine_label=lambda: "Home"),
        }),
        store=approval_store,
        personal_root_resolver=lambda: ROOT.public_hex,
        session_label_resolver=lambda subject: f"{subject} · Click release requester",
        clock=clock,
        id_factory=lambda: next(ids),
    )
    monkeypatch.setattr(attention_routes, "approval_runtime",
                        lambda: SimpleNamespace(approvals=approvals))
    notes: list = []
    delivery = central.VaultOpenDelivery(
        approvals=approvals, destination_resolver=lambda: HERE,
        session_live=lambda s: s in sessions,
        notify=lambda session, approval_id, **spec: notes.append((session, approval_id, spec)),
    )
    coordinator = central.VaultOpenCoordinator(delivery=delivery, approvals=approvals)
    return SimpleNamespace(approvals=approvals, filed=approval_store._requests, delivery=delivery, coordinator=coordinator,
                           clock=clock, written=written, notes=notes,
                           client=_vault_app(monkeypatch, CONTAINER, None))


def _seal(access, key=GH, value="ghp_CLICK_SECRET"):
    settings_ops.write_by_key(VAULT_AUDITED_SET_ID, 1, key, {"value": value},
                              org=None, vault_access=access)
    return value


def _deliver(world, key=GH):
    return world.client.post(f"/api/vault/credential/{VAULT_AUDITED_SET_ID}/{key}/deliver",
                             json={})


def _actor():
    return HumanApprovalActor._verified(ROOT.public_hex)


def _requested(world):
    value = _seal("dashboard")
    r = _deliver(world)
    assert r.status_code == 202, r.text
    body = r.json()
    assert value not in r.text
    return body["approval_id"], value, body


# ── the request ──────────────────────────────────────────────────────────


def test_a_dashboard_only_read_files_exactly_one_click_approval(world):
    approval_id, _value, body = _requested(world)
    assert body["pending"] is True
    assert body["path"] == f"/run/secrets/{GH}"
    status = world.approvals.status(approval_id)
    payload = status.request.payload
    assert payload["kind"] == central.KIND
    assert status.resolution is None
    assert vault_open_approvals.is_click(payload["staged"])
    assert payload["safe_review"]["mode"] == vault_open_approvals.CLICK
    assert payload["request"]["requester"]["session"] == SESSION
    # Nothing is delivered and no audit row exists before the operator decides.
    assert world.written == []
    assert vault_audit.get(approval_id) is None
    assert world.delivery.state(status) == central.PENDING
    assert world.delivery.requester_result(status) is None
    assert list(world.filed) == [approval_id]


def test_a_click_release_has_no_factor_ceremony(world):
    approval_id, _value, _body = _requested(world)
    payload = world.approvals.status(approval_id).request.payload
    assert "reply_pub" not in payload["request"]
    assert not {"class_id", "gen_id", "factor_digest"} & set(payload["staged"])
    with pytest.raises(central.VaultOpenDeliveryError) as exc:
        world.delivery.bootstrap(approval_id)
    assert exc.value.code == "not_actionable"
    with pytest.raises(central.VaultOpenDeliveryError) as exc:
        world.delivery.deliver(approval_id, {"content_key": "00" * 32})
    assert exc.value.code == "not_actionable"
    with pytest.raises(Exception):
        world.approvals.decide(approval_id, _actor(), outcome="granted",
                               decision={"sealed_value": "AAAA"})


# ── the decision ─────────────────────────────────────────────────────────


def test_approve_delivers_into_that_session_only_with_an_audit_row(world):
    approval_id, value, _body = _requested(world)
    world.approvals.decide(approval_id, _actor(), outcome="granted", decision={})
    status = world.coordinator.reconcile_exact(approval_id)
    assert world.written == [(SESSION, GH, value.encode())]
    row = vault_audit.get(approval_id)
    assert row is not None and row["session"] == SESSION
    assert row["container_path"] == f"/run/secrets/{GH}"
    assert world.delivery.state(status) == central.DELIVERED
    result = world.delivery.requester_result(status)
    assert result["approved"] is True and result["execution"]["ok"] is True
    assert result["execution"]["receipt"]["path"] == f"/run/secrets/{GH}"
    assert world.notes[-1][0:2] == (SESSION, approval_id)
    assert world.notes[-1][2]["status"] == "released"
    # Once: a later reconcile writes nothing again.
    world.coordinator.reconcile_exact(approval_id)
    assert len(world.written) == 1
    # The value is nowhere in Central or the audit row.
    resolution = world.approvals.status(approval_id).resolution.payload
    assert value not in repr((status.request.payload, resolution, row))


def test_decline_delivers_nothing(world):
    approval_id, _value, _body = _requested(world)
    world.approvals.decide(approval_id, _actor(), outcome="declined", decision={})
    status = world.coordinator.reconcile_exact(approval_id)
    assert world.written == []
    assert vault_audit.get(approval_id) is None
    assert world.delivery.requester_result(status) is None
    assert world.notes[-1][2]["status"] == "declined"


def test_expiry_delivers_nothing(world):
    approval_id, _value, _body = _requested(world)
    world.clock.t = NOW + 3600
    status = world.coordinator.reconcile_exact(approval_id)
    assert status.resolution is not None
    assert status.resolution.payload["outcome"] == "expired"
    assert world.written == []
    assert vault_audit.get(approval_id) is None


# ── unchanged ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("access", ["session", "all"])
def test_session_and_all_entries_are_delivered_at_once_without_approval(world, access):
    value = _seal(access)
    r = _deliver(world)
    assert r.status_code == 200, r.text
    assert r.json()["path"] == f"/run/secrets/{GH}"
    assert world.written == [(SESSION, GH, value.encode())]
    assert world.filed == {}


def test_a_secured_entry_is_still_released_only_through_its_ceremony(world):
    r = world.client.post(f"/api/vault/credential/{VAULT_SECURED_SET_ID}/k/deliver", json={})
    assert r.status_code == 400 and "ceremony" in r.json()["error"]
    assert world.filed == {} and world.written == []


def test_an_audited_entry_that_needs_no_approval_cannot_be_filed_as_one(world):
    _seal("session")
    with pytest.raises(ValueError, match="without approval"):
        vault_open_approvals.freeze_request(
            CONTAINER, {"set_id": VAULT_AUDITED_SET_ID, "key": GH})
    with pytest.raises(ApprovalServiceError):
        world.approvals.create_from_principal(
            central.KIND, CONTAINER, {"set_id": VAULT_AUDITED_SET_ID, "key": GH})
    assert world.filed == {}


# ── what the shared browser types ────────────────────────────────────────


def test_what_the_browser_keeps_for_a_sign_in_a_session_has_to_ask_for(world, caplog):
    from tools.dashboard.plugins.browser import logins

    value = "typed only on the site"
    logins.store_secret("knew", value)                      # a passkey it made; a password: test_vault_seal_central
    assert logins.read_password("knew") == value and logins.read_password("knothing") is None
    asked = _deliver(world, "knew")
    assert asked.status_code == 202 and asked.json()["pending"] is True
    assert world.written == [] and value not in asked.text and value not in caplog.text
