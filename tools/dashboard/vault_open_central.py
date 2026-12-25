"""Settings-native ``vault_open`` approval: release one secured Setting.

A session asks for one secured vault Setting (``graph vault read`` posts
``{"kind": "vault_open", "request": {set_id, key, ttl_seconds}}`` to
/api/approvals; the bridge routes the claimed kind here). The operator reviews
it in the Central inbox and grants it with the Setting's own factor ceremony.

The content key never rides Central. A Central resolution is a personal
Setting that replicates to every personal machine, so the decision is ``{}``
for grant and decline alike (auto-fkhq0.27, design checkpoint 2026-09-28).
The operator's browser runs the ceremony, holds the unwrapped content key
(CEK) in memory, records the Grant, and then posts the CEK to this Dashboard's
delivery endpoint (:class:`VaultOpenDelivery`). The endpoint opens the frozen
revision, writes the value only into the requesting session's private ramfs,
and records the value-free vault audit row as the receipt. Nothing here stores,
logs or echoes the CEK.

- The operator approves from any machine. The machine the requesting session
  runs on (its frozen ``result_destination_id``) always does the delivery.
  Approved there, it opens with the CEK as before. Approved on another machine,
  that machine opens the revision, seals the value to the request's one-time
  reply key, and the sealed value rides the Grant; the requesting machine,
  which alone holds the reply key in memory, opens it and delivers.
- A Grant is deliverable while the requesting session is live. An
  interrupted delivery (Grant without receipt) is redelivered only by
  repeating the factor ceremony; no key material persists and nothing
  resumes on its own.
- The requester's result stays null until the receipt exists.

Mirrors mailbox_central.py (planner, inbox text, HTTP adapter,
coordinator).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import threading
from collections.abc import Mapping
from typing import Any, Callable

from tools.dashboard import api_auth
from tools.dashboard import vault_open_approvals as vault
from tools.dashboard.approval_http_bridge import (
    ApprovalHttpBridgeError,
    ApprovalHttpKindAdapter,
    CanonicalLegacyDecision,
)
from tools.dashboard.approval_kind_registry import (
    ApprovalKindRuntime,
    ApprovalPlanningContext,
    ApprovalRequestPlan,
)
from tools.dashboard.approval_service import (
    ApprovalRequestRefused,
    ApprovalService,
    ApprovalServiceError,
    ApprovalStatus,
)
from tools.dashboard.dashboard_access_central import (
    DashboardAccessCoordinator,
    _bounded_approval_id,
)
from tools.dashboard.mailbox_central import _requesting_session

logger = logging.getLogger(__name__)

KIND = "vault_open"
APPLICATION_SCOPE = "vault"
RENDERER_ID = "approval.vault_open.review"
CONSUMER_ID = "vault_open.local_delivery.v1"
_DESTINATION_DOMAIN = b"dashboard.vault.open-delivery-destination.v1"
_REQUEST_FIELDS = {"set_id", "key", "ttl_seconds", "deliver_to"}
_HEX = frozenset("0123456789abcdef")
#: A sealed value on a Grant, base64. Vault values are small; this bounds the
#: replicated resolution row.
MAX_SEALED_B64 = 65536

#: One-time reply keys of requests this Dashboard filed, by approval id.
#: Memory only: a restart loses them, and the operator repeats the ceremony.
_REPLY_KEYS: dict[str, str] = {}
_REPLY_LOCK = threading.Lock()


def _new_reply_key(approval_id: str) -> str:
    import os
    from tools.network.idkit import sealing
    private, public = sealing.derive_encapsulation_keypair(
        os.urandom(32), "autonomy/vault-open/reply-key/v1")
    with _REPLY_LOCK:
        _REPLY_KEYS[approval_id] = private
    return public


def _take_reply_key(approval_id: str) -> str | None:
    with _REPLY_LOCK:
        return _REPLY_KEYS.pop(approval_id, None)

#: Operator-facing delivery states (review.application_result.state).
PENDING = "pending"
AWAITING = "awaiting_delivery"
DELIVERED = "delivered"
FAILED = "delivery_failed"
SESSION_GONE = "session_gone"
ELSEWHERE = "elsewhere"


class VaultOpenDeliveryError(RuntimeError):
    """A bounded delivery refusal. ``code`` is the whole public message."""

    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def result_destination_id(secret: bytes | None = None) -> str:
    """This Dashboard's opaque identity as the machine that delivers."""
    if secret is None:
        from tools.dashboard import unlock_routes
        secret = unlock_routes._session_secret()
    if not isinstance(secret, bytes) or len(secret) < 32:
        raise ValueError("Dashboard session secret is unavailable")
    digest = hmac.new(secret, _DESTINATION_DOMAIN, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


#: What a request says of a computer nobody has named. It may be read on
#: another one, so never "this computer".
UNNAMED = "an unnamed computer"


def _given_name() -> str:
    """The name its person gave this machine, or ''."""
    try:
        from tools.network import fleet_machine_profile, machine_boot
        machine = machine_boot.machine_id(org="machine")
        if machine:
            return str(fleet_machine_profile.names().get(machine) or "")[:80]
    except Exception:
        logger.debug("vault_open: machine name unavailable", exc_info=True)
    return ""


def _host_name() -> str:
    import socket
    return (socket.gethostname() or "this machine")[:80]


def this_machine_label() -> str:
    """The name the review shows for the machine that can deliver. For people
    only: two unnamed machines say the same."""
    return _given_name() or UNNAMED


def this_machine_itself() -> str:
    """What tells this machine from another, in an address or a comparison:
    its given name, else its host name. In a container that is the container's
    id, so nothing to show (:func:`as_shown`)."""
    return _given_name() or _host_name()


def as_shown(itself: str) -> str:
    """:func:`this_machine_itself` for people."""
    return UNNAMED if itself == _host_name() and itself != _given_name() else itself


#: Each approval's title, a fixed string per action (operator, 2026-11-02).
TITLE = "Release secret into session?"
BROWSER_TITLE = "Allow agent browser to access browser logins"


def title_for(review: Mapping[str, Any]) -> str:
    return BROWSER_TITLE if review.get("deliver_to") == "browser" else TITLE


def _named(request: Mapping[str, Any], own: Any) -> Any:
    """What the requesting session reads as the thing it asked for: its own
    name, and for the browser's sign-in store what it is, not its address."""
    return "browser sign-ins" if request.get("deliver_to") == "browser" else own


def _field_names(staged: Mapping[str, Any], key: str) -> dict[str, str]:
    """What the dialog's fields show beside the frozen target: the
    registry's friendly name for the secret and the organization's name.
    Either is omitted when it cannot be read."""
    shown: dict[str, str] = {}
    org = staged.get("org")
    if not isinstance(org, str) or not org or org in ("personal", "local"):
        return shown
    from tools.dashboard.vault_seal_central import organization_name

    if (name := organization_name(org)):
        shown["organization_name"] = name
    try:
        from tools.graph.schemas.vault_definition import read_definition

        definition = read_definition(org, key.rsplit(":", 1)[-1],
                                     private=staged.get("group_id") or False)
    except Exception:  # noqa: BLE001 - undefined, ambiguous or unreadable: omitted
        definition = None
    title = (definition or {}).get("title")
    if isinstance(title, str) and title:
        shown["friendly_name"] = title[:200]
    return shown


def _principal(context: ApprovalPlanningContext) -> api_auth.ApiPrincipal:
    session = _requesting_session(context)
    kind = api_auth.ApiPrincipalKind(context.requester_principal_kind)
    return api_auth.ApiPrincipal(
        kind, subject=session,
        org=context.requester_org if kind is api_auth.ApiPrincipalKind.ORG_SESSION else None,
    )


def build_request_planner(
    *,
    destination_resolver: Callable[[], str] = result_destination_id,
    machine_label: Callable[[], str] = this_machine_label,
    freeze: Callable[[api_auth.ApiPrincipal, dict], tuple[dict, dict]] = vault.freeze_request,
):
    def plan(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
        if not isinstance(body, Mapping) or not set(body) <= _REQUEST_FIELDS:
            raise ApprovalRequestRefused("vault_open accepts only set_id, key, ttl_seconds and deliver_to")
        principal = _principal(context)
        request, staged = freeze(
            principal, dict(body),
            **({"operator_org": context.operator_org} if context.operator_org else {}))
        destination = destination_resolver()
        if not isinstance(destination, str) or len(destination) != 43:
            raise ApprovalRequestRefused("this Dashboard cannot deliver a vault release right now")
        click = vault.is_click(staged)
        if not click:
            # Only a factor release can be approved on another machine and
            # sealed back; a click release is opened where it was asked.
            request = {**request, "reply_pub": _new_reply_key(context.approval_id)}
        machine = machine_label()
        label = context.requester_ref.get("label") or principal.subject
        deliver_to = request.get("deliver_to", "session")
        return ApprovalRequestPlan(
            subject_ref=f"vault-open:{context.approval_id}",
            safe_review={
                "title": title_for({"deliver_to": deliver_to}),
                "detail": (f"{label} wants {request['target']}, delivered to it on {machine}."
                           if deliver_to == "session" else
                           f"{label} wants its browser sign-ins on {machine}. The shared "
                           "browser uses them for that session only; the session never "
                           "sees them."),
                "requester_label": label,
                "target": request["target"],
                "access": request["access"],
                "ttl_seconds": request["ttl_seconds"],
                "machine_label": machine,
                # The review words a browser sign-in differently: the session
                # never receives the value, so no copy can outlive it.
                "deliver_to": deliver_to,
                # Approved by a click, with no factor (auto-r2lpw.20).
                **({"mode": vault.CLICK} if click else {}),
                **_field_names(staged, str((request.get("setting") or {}).get("key") or "")),
            },
            request=request,
            staged={**staged, "result_destination_id": destination, "machine_label": machine},
        )

    return plan


def _validate_decision(_context, approval, decision, is_grant) -> dict[str, Any]:
    # The CEK never rides a replicated Central resolution. A Grant made on the
    # requesting machine carries nothing; one made elsewhere carries only the
    # value sealed to the request's one-time reply key. A click release has
    # no reply key, so it carries nothing at all.
    if not decision:
        return {}
    if isinstance(approval, Mapping) and vault.is_click(approval.get("staged")):
        raise ValueError("vault_open click decisions carry no payload")
    sealed = decision.get("sealed_value")
    if (is_grant and set(decision) == {"sealed_value"} and isinstance(sealed, str)
            and 0 < len(sealed) <= MAX_SEALED_B64):
        base64.b64decode(sealed, validate=True)
        return {"sealed_value": sealed}
    raise ValueError("vault_open decisions carry no payload but a sealed value")


def build_approval_runtime(**planner_options) -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=build_request_planner(**planner_options),
        decision_validator=_validate_decision,
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda approval_id, _request, _decision: f"vault-open:{approval_id}",
    )


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    """The inbox's title and summary for one approval of this kind."""
    review = status.request.payload.get("safe_review") or {}
    return title_for(review), (f"{review.get('requester_label') or 'A session'} wants "
                               f"{review.get('friendly_name') or review.get('target') or '?'}")


def _session_live(session: str | None) -> bool:
    if not isinstance(session, str) or not session:
        return False
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.session_lifecycle_worker import derive_lifecycle_state
    row = dashboard_db.get_session(session)
    return row is not None and derive_lifecycle_state(row) == "ACTIVE"


def _audit_row(approval_id: str) -> dict | None:
    from tools.dashboard.dao import vault_audit
    return vault_audit.get(approval_id)


def _notify(session: str | None, approval_id: str, *, status: str, summary: str, body: str) -> None:
    """Wake the requesting session (deduped by id). Never carries the value."""
    if not isinstance(session, str) or not session:
        return
    try:
        from tools.dashboard import session_notify
        session_notify.deliver_task_notification_sync(
            session, f"vault-open:{approval_id}", kind="vault-open", status=status,
            summary=summary, body=body,
        )
    except Exception:
        logger.warning("vault_open: requester wake failed for %s", approval_id)


class VaultOpenDelivery:
    """The accepting machine's delivery of a granted release, and its state."""

    _lock = threading.Lock()

    def __init__(
        self,
        *,
        approvals: ApprovalService,
        destination_resolver: Callable[[], str] = result_destination_id,
        session_live: Callable[[str | None], bool] = _session_live,
        audit_row: Callable[[str], dict | None] = _audit_row,
        deliver: Callable[[str, dict, dict, bytearray], dict] = vault.open_and_deliver,
        ceremony: Callable[[dict, dict], dict] = vault.ceremony_for,
        notify: Callable[..., None] = _notify,
        open_and_seal: Callable[[str, dict, dict, bytearray], bytes] = vault.open_and_seal,
        open_sealed: Callable[[str, dict, dict, bytes, str], dict] = vault.open_sealed_and_deliver,
        deliver_click: Callable[[str, dict, dict], dict] = vault.deliver_click,
    ) -> None:
        self.approvals = approvals
        self._destination_resolver = destination_resolver
        self._session_live = session_live
        self._audit_row = audit_row
        self._deliver = deliver
        self._ceremony = ceremony
        self._notify = notify
        self._open_and_seal = open_and_seal
        self._open_sealed = open_sealed
        self._deliver_click = deliver_click

    # ── state ───────────────────────────────────────────────────────────

    def _here(self, payload: Mapping[str, Any]) -> bool:
        staged = payload.get("staged")
        destination = staged.get("result_destination_id") if isinstance(staged, Mapping) else None
        try:
            ours = self._destination_resolver()
        except Exception:
            return False
        return isinstance(destination, str) and hmac.compare_digest(destination, ours)

    def state(self, status: ApprovalStatus) -> str:
        payload = status.request.payload
        if payload.get("kind") != KIND:
            raise ValueError("not a vault_open approval")
        resolution = status.resolution
        if resolution is None:
            return PENDING
        if resolution.payload.get("outcome") != "granted":
            return str(resolution.payload.get("outcome"))
        row = self._audit_row(status.request.approval_id)
        if row is not None:
            return FAILED if row.get("shred_reason") == "delivery_failed" else DELIVERED
        if not self._here(payload):
            return ELSEWHERE
        requester = (payload.get("request") or {}).get("requester") or {}
        if not self._session_live(requester.get("session")):
            return SESSION_GONE
        return AWAITING

    @staticmethod
    def _receipt(row: Mapping[str, Any], request: Mapping[str, Any]) -> dict:
        return {"release_id": row["id"],
                "delivery": "session-ramfs" if request.get("deliver_to", "session") == "session"
                else "capability",
                "path": row["container_path"],
                "ttl_seconds": int(request.get("ttl_seconds") or 0)}

    def operator_result(self, status: ApprovalStatus) -> dict:
        """review.application_result for the Central renderer."""
        payload = status.request.payload
        state = self.state(status)
        result: dict[str, Any] = {
            "state": state,
            "machine_label": (payload.get("staged") or {}).get("machine_label") or "",
            # Approved here, the browser grants and then delivers; approved
            # elsewhere, it seals first and the sealed value rides the Grant.
            "seal": not self._here(payload),
        }
        if state == DELIVERED:
            row = self._audit_row(status.request.approval_id) or {}
            result["path"] = row.get("container_path", "")
        return result

    def requester_result(self, status: ApprovalStatus) -> dict | None:
        """The requester's envelope result: null until the receipt exists."""
        state = self.state(status)
        request = status.request.payload.get("request") or {}
        if state == DELIVERED:
            row = self._audit_row(status.request.approval_id) or {}
            return {"approved": True, "execution": {"ok": True, "receipt": self._receipt(row, request)}}
        if state == FAILED:
            return {"approved": True, "execution": {
                "ok": False, "error": "the release could not be written to the session"}}
        if state == SESSION_GONE:
            return {"approved": True, "execution": {
                "ok": False, "error": "the session ended before the release was delivered"}}
        return None

    # ── operator actions ─────────────────────────────────────────────────

    def _approval(self, approval_id: Any) -> ApprovalStatus:
        try:
            status = self.approvals.status(_bounded_approval_id(approval_id))
        except (ApprovalServiceError, ValueError):
            raise VaultOpenDeliveryError("not_found") from None
        if status.request.payload.get("kind") != KIND:
            raise VaultOpenDeliveryError("not_found")
        return status

    def bootstrap(self, approval_id: Any) -> dict:
        """The factor ceremony and open bundle, for the accepting machine's
        operator, while the request is pending or granted and undelivered."""
        status = self._approval(approval_id)
        state = self.state(status)
        payload = status.request.payload
        if state not in (PENDING, AWAITING) or vault.is_click(payload.get("staged")):
            raise VaultOpenDeliveryError("not_actionable")
        try:
            return self._ceremony(payload["request"], payload["staged"])
        except Exception:
            raise VaultOpenDeliveryError("binding_drift") from None

    def deliver(self, approval_id: Any, body: Any) -> dict:
        """Open the granted revision with the operator's CEK and deliver it.

        Every refusal is a fixed code. The body is never interpolated into an
        error or a log line, and the CEK is zeroed before this returns.
        """
        if not isinstance(body, Mapping) or set(body) != {"content_key"}:
            raise VaultOpenDeliveryError("invalid_request")
        raw = body.get("content_key")
        if not isinstance(raw, str) or len(raw) != 64 or not set(raw) <= _HEX:
            raise VaultOpenDeliveryError("invalid_request")
        content_key = bytearray.fromhex(raw)
        try:
            status = self._approval(approval_id)
            approval_id = status.request.approval_id
            payload = status.request.payload
            if vault.is_click(payload.get("staged")):
                raise VaultOpenDeliveryError("not_actionable")
            with self._lock:
                state = self.state(status)
                if state == PENDING and not self._here(payload):
                    return {"sealed_value": self._seal(approval_id, payload, content_key)}
                if state == DELIVERED:
                    row = self._audit_row(approval_id) or {}
                    return {"receipt": self._receipt(row, payload.get("request") or {})}
                if state == ELSEWHERE:
                    raise VaultOpenDeliveryError("elsewhere")
                if state == SESSION_GONE:
                    raise VaultOpenDeliveryError("session_gone")
                if state == FAILED:
                    raise VaultOpenDeliveryError("delivery_failed")
                if state != AWAITING:
                    raise VaultOpenDeliveryError("not_actionable")
                request = payload["request"]
                try:
                    vault.assert_frozen(request, payload["staged"])
                except Exception:
                    raise VaultOpenDeliveryError("binding_drift") from None
                try:
                    receipt = self._deliver(approval_id, request, payload["staged"], content_key)
                except VaultOpenDeliveryError:
                    raise
                except Exception as exc:
                    # Never the exception's text: it may quote the request body.
                    if self._audit_row(approval_id) is not None:
                        logger.warning("vault_open: delivery into the session failed for %s (%s)",
                                       approval_id, type(exc).__name__)
                        raise VaultOpenDeliveryError("delivery_failed") from None
                    logger.info("vault_open: the content key did not open %s (%s)",
                                approval_id, type(exc).__name__)
                    raise VaultOpenDeliveryError("open_failed") from None
            self._notify_released(approval_id, request, receipt)
            return {"receipt": dict(receipt)}
        finally:
            content_key[:] = b"\x00" * len(content_key)

    def _seal(self, approval_id: str, payload: Mapping[str, Any], content_key: bytearray) -> str:
        request = payload["request"]
        if not isinstance(request.get("reply_pub"), str):
            raise VaultOpenDeliveryError("elsewhere")
        try:
            sealed = self._open_and_seal(approval_id, request, payload["staged"], content_key)
        except Exception as exc:
            logger.info("vault_open: the content key did not open %s (%s)",
                        approval_id, type(exc).__name__)
            raise VaultOpenDeliveryError("open_failed") from None
        return base64.b64encode(sealed).decode("ascii")

    def deliver_sealed(self, status: ApprovalStatus) -> None:
        """On the requesting machine: deliver a Grant that carries a sealed value."""
        approval_id = status.request.approval_id
        payload = status.request.payload
        sealed = ((status.resolution.payload if status.resolution else {})
                  .get("decision") or {}).get("sealed_value")
        if not isinstance(sealed, str):
            return
        with self._lock:
            if self.state(status) != AWAITING:
                return
            reply_private = _take_reply_key(approval_id)
            if reply_private is None:
                # Restarted since the request: the operator repeats the ceremony here.
                logger.info("vault_open: no reply key for %s", approval_id)
                return
            request = payload["request"]
            try:
                receipt = self._open_sealed(approval_id, request, payload["staged"],
                                            base64.b64decode(sealed), reply_private)
            except Exception as exc:
                logger.warning("vault_open: sealed delivery failed for %s (%s)",
                               approval_id, type(exc).__name__)
                return
        self._notify_released(approval_id, request, receipt)

    def deliver_granted_click(self, status: ApprovalStatus) -> None:
        """On the requesting machine: deliver a granted click release with
        this dashboard's own key. A failure after the audit row is terminal
        (delivery_failed)."""
        approval_id = status.request.approval_id
        payload = status.request.payload
        with self._lock:
            if self.state(status) != AWAITING:
                return
            request = payload["request"]
            receipt = self._deliver_click(approval_id, request, payload["staged"])
        self._notify_released(approval_id, request, receipt)

    def _notify_released(self, approval_id: str, request: Mapping[str, Any], receipt: Mapping) -> None:
        name = _named(request, (request.get("setting") or {}).get("key") or "secret")
        self._notify(
            (request.get("requester") or {}).get("session"), approval_id,
            status="released", summary=f"Vault secret released: {name}",
            body=(f"The approved secret is at {receipt.get('path')}. It was written when "
                  "the operator approved it, so its TTL clock has started."
                  if request.get("deliver_to", "session") == "session" else
                  "The browser capability now holds it for your browser sign-ins. "
                  "You never receive the value; it is dropped when this session ends."),
        )


def build_http_adapter(
    delivery: VaultOpenDelivery,
    *,
    reconcile: Callable[[str], ApprovalStatus | None] | None = None,
) -> ApprovalHttpKindAdapter:
    def project_request(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        request = payload.get("request")
        if not isinstance(request, Mapping):
            raise RuntimeError("vault_open request is unavailable")
        return {"target": _named(request, request.get("target")), "ttl_seconds": request.get("ttl_seconds")}

    def map_decision(body: Mapping[str, Any]) -> CanonicalLegacyDecision:
        # The legacy decision route carried the CEK; it is not accepted here.
        if body == {"approved": False}:
            return CanonicalLegacyDecision("declined", {})
        raise ApprovalHttpBridgeError("invalid_decision")

    def project_result(status: ApprovalStatus) -> Mapping[str, Any] | None:
        if reconcile is not None:
            refreshed = reconcile(status.request.approval_id)
            if refreshed is not None:
                status = refreshed
        return delivery.requester_result(status)

    return ApprovalHttpKindAdapter(kind=KIND, request_projector=project_request,
                                   result_projector=project_result,
                                   legacy_decision_mapper=map_decision)


class VaultOpenCoordinator(DashboardAccessCoordinator):
    """On the requesting machine: delivers a Grant that arrives with a sealed
    value, and tells the session when its request is declined or expired."""

    def __init__(self, *, delivery: VaultOpenDelivery, **kwargs) -> None:
        super().__init__(consumer=delivery, **kwargs)
        self.delivery = delivery

    def reconcile_exact(self, approval_id: str) -> ApprovalStatus | None:
        try:
            status = self.approvals.status(_bounded_approval_id(approval_id))
        except ApprovalServiceError as exc:
            if exc.code == "not_found":
                return None
            raise
        payload = status.request.payload
        if payload.get("kind") != KIND:
            return None
        resolution = status.resolution
        if resolution is not None and resolution.payload.get("outcome") == "granted" \
                and self.delivery._here(payload):
            if vault.is_click(payload.get("staged")):
                self.delivery.deliver_granted_click(status)
            else:
                self.delivery.deliver_sealed(status)
            return self.approvals.status(status.request.approval_id)
        if resolution is not None and resolution.payload.get("outcome") in ("declined", "expired") \
                and self.delivery._here(payload):
            request = payload.get("request") or {}
            name = _named(request, (request.get("setting") or {}).get("key") or "secret")
            outcome = resolution.payload["outcome"]
            self.delivery._notify(
                (request.get("requester") or {}).get("session"), status.request.approval_id,
                status="declined",
                summary=f"Vault secret release {outcome}: {name}",
                body="The release was not approved. Re-run the read to ask again.",
            )
        return status


__all__ = [
    "APPLICATION_SCOPE", "CONSUMER_ID", "KIND", "RENDERER_ID",
    "VaultOpenCoordinator", "VaultOpenDelivery", "VaultOpenDeliveryError",
    "build_approval_runtime", "inbox_text", "build_http_adapter",
    "result_destination_id", "this_machine_label",
    "this_machine_itself", "as_shown", ]
