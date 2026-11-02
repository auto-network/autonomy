"""Settings-native ``passkey_gate_enrollment``: trust a first-use gate passkey.

A Personal service's sign-in page lets a device without a gate passkey
register one (operator, 2026-10-29: "trust on first use by issuing a central
approval when you first auth to accept the credential"). The gate helper
verifies the registration and hands it to the dashboard, which holds it as
pending in the gate record (passkey_gate.register_pending) and opens this
approval. The review names the address it was registered at, the device's
browser and the network address it came from, so the operator approves only
their own. A Grant makes it a gate credential; a decline or expiry forgets
it. Nothing pending ever signs in.

The decision carries nothing: an unlocked operator session is the authority,
as for the other operator-session kinds. The gate record is personal-homed,
so the decision is applied wherever it arrives; applying it twice is a no-op.

Mirrors external_service_approvals.py (an internal producer) and
serve_publish_central.py (a coordinator that acts when the decision lands).
"""

from __future__ import annotations

from typing import Any

from tools.dashboard.approval_kind_registry import (
    ApprovalKindRuntime,
    ApprovalPlanningContext,
    ApprovalRequestPlan,
    RegisteredApprovalProducer,
)
from tools.dashboard.approval_service import ApprovalServiceError, ApprovalStatus
from tools.dashboard.dashboard_access_central import DashboardAccessCoordinator, _bounded_approval_id
from tools.dashboard.vault_open_central import this_machine_label

KIND = "passkey_gate_enrollment"
APPLICATION_SCOPE = "remote_access"
RENDERER_ID = "approval.passkey_gate_enrollment.review"
CONSUMER_ID = "passkey_gate_enrollment.gate_record.v1"
PRODUCER = RegisteredApprovalProducer("passkey_gate.first_use", "Passkey gate", frozenset({KIND}))

_FIELDS = {"credential_id", "match_code", "host", "user_agent", "machine_label"}

#: Operator-facing states (review.application_result.state).
PENDING = "pending"
TRUSTED = "trusted"
GONE = "gone"


def _bounded(value: Any, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def request_body(credential_id: str, host: str, user_agent: Any) -> dict:
    """The producer's request: what the operator needs to recognise the
    device. The match code is the one the registering page shows; no network
    address is carried, since every visitor arrives from the relay connector."""
    from tools.network.passkey_gate import match_code

    return {
        "credential_id": _bounded(credential_id, 128),
        "match_code": match_code(credential_id),
        "host": _bounded(host, 253),
        "user_agent": _bounded(user_agent, 300),
        "machine_label": this_machine_label(),
    }


def _account_name() -> str | None:
    """The member's own name, shown as the account the passkey would open;
    absent when it cannot be read."""
    try:
        from tools.dashboard.vault_seal_central import operator_display_name

        name = operator_display_name()
    except Exception:  # noqa: BLE001 - the review simply omits it
        return None
    return name[:200] if isinstance(name, str) and name.strip() else None


def _plan(context: ApprovalPlanningContext, body: Any) -> ApprovalRequestPlan:
    if context.producer_id != PRODUCER.producer_id:
        raise ValueError("a first-use passkey is opened only by the passkey gate")
    if not isinstance(body, dict) or set(body) != _FIELDS:
        raise ValueError("a first-use passkey carries credential_id, match_code, host, user_agent, machine_label")
    if not body["credential_id"] or not body["host"]:
        raise ValueError("a first-use passkey names its credential and host")
    review = {
        "title": "Trust a new passkey",
        "detail": (f"A device registered a new passkey at {body['host']}. Approve it only if you "
                   f"just did this yourself and your device shows the code {body['match_code']}."),
        # The credential id stays in the request: a review never names a credential.
        **{name: body[name] for name in ("match_code", "host", "user_agent", "machine_label")},
    }
    account = _account_name()
    if account:
        review["account_name"] = account
    return ApprovalRequestPlan(
        subject_ref=f"passkey-gate:{context.approval_id}",
        safe_review=review,
        request=dict(body),
    )


def _validate_decision(_context, _request, decision, _is_grant) -> dict[str, Any]:
    if decision:
        raise ValueError("a passkey decision carries no payload")
    return {}


def build_approval_runtime() -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=_plan,
        decision_validator=_validate_decision,
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda approval_id, _request, _decision: f"passkey-gate:{approval_id}",
    )


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    review = status.request.payload.get("safe_review") or {}
    return "Trust a new passkey", f"{review.get('host') or '?'} · code {review.get('match_code') or '?'}"


class PasskeyGateDesk:
    """Applies decisions to the gate record and reports them to Central."""

    def __init__(self, *, approvals: Any = None) -> None:
        self.approvals = approvals

    def materialize(self, status: ApprovalStatus) -> None:
        from tools.dashboard import passkey_gate

        resolution = status.resolution
        if resolution is None:
            return
        passkey_gate.apply_decision(status.request.approval_id,
                                    resolution.payload.get("outcome") == "granted")

    def operator_result(self, status: ApprovalStatus) -> dict:
        from tools.dashboard import passkey_gate

        state = passkey_gate.pending_state(status.request.approval_id)
        return {"state": {"pending": PENDING, "trusted": TRUSTED}.get(state, GONE)}


class PasskeyGateCoordinator(DashboardAccessCoordinator):
    """Applies a decided first-use passkey when its decision arrives."""

    def __init__(self, *, desk: PasskeyGateDesk, **kwargs) -> None:
        super().__init__(consumer=None, **kwargs)
        self.desk = desk

    def reconcile_exact(self, approval_id: str) -> ApprovalStatus | None:
        try:
            status = self.approvals.status(_bounded_approval_id(approval_id))
        except ApprovalServiceError as exc:
            if exc.code == "not_found":
                return None
            raise
        if status.request.payload.get("kind") != KIND:
            return None
        if status.resolution is not None:
            self.desk.materialize(status)
        return status


__all__ = [
    "APPLICATION_SCOPE", "CONSUMER_ID", "KIND", "PRODUCER", "RENDERER_ID",
    "PasskeyGateCoordinator", "PasskeyGateDesk", "build_approval_runtime",
    "inbox_text", "request_body",
]
