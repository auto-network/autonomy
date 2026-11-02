"""Settings-native ``org_create``: a session asks to create an organization;
the operator approves it, and the approval runs the one creation path.

``graph org create <slug>`` queues this approval (operator, 2026-10-26: the
command "pops in approval, and then the approval does the signing ceremony
to create the organization"). There is one way an organization is created --
``createOrganization`` in ceremony/founding.js, the same function onboarding
and the Welcome page call -- and this kind only orders it behind Central:

- The request freezes the slug, type and identity the session asked for and
  the stable org id this Dashboard mints for it now. Nothing is created
  before the Grant.
- The operator's dialog (org-create-central-approval.js) records the Grant
  first, then calls ``createOrganization`` with the frozen fields: store,
  personal-root ceremony, sealed org root, founding, storage delegate,
  registration. A decline anywhere means nothing exists.
- The authority is the personal-root ceremony the creation path runs in the
  operator's browser. The Grant names the ONE machine that founds: the
  deciding Dashboard stamps its own opaque destination into the decision,
  and only that Dashboard accepts a founding under the frozen id
  (``authorize_founding``, called by POST /api/orgs). Every other machine
  shows the approval as founded elsewhere; the organization reaches it by
  fleet sync. One Grant founds at most one organization, fleet-wide.
  Residual (review of a5ee735d4): two Dashboards that each record a Grant
  for the same pending request before either Grant has synced to the other
  each name themselves as the founder, and both foundings pass locally --
  two ledgers under one org id. Central's first-writer-wins is per store;
  closing this needs the founding to wait for the canonical resolution.
- The result is read back, not executed: on the requester's machine the
  approval answers once the organization is there under the frozen id with
  its founding ledger (org_ops.founding_result) -- created on this machine,
  or on whichever dashboard approved it and delivered by fleet sync.

Mirrors serve_publish_central.py (planner, inbox text, desk, HTTP adapter).
"""

from __future__ import annotations

import json
import base64
import hashlib
import hmac
from collections.abc import Mapping
from typing import Any, Callable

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
    ApprovalServiceError,
    ApprovalStatus,
    resolve_personal_root_public_key,
)
from tools.graph import org_ops

KIND = "org_create"
APPLICATION_SCOPE = "organizations"
RENDERER_ID = "approval.org_create.review"
CONSUMER_ID = "org_create.read_back.v1"
_REQUEST_FIELDS = {"slug", "type", "identity"}
#: The identity rides in the review (the operator's dialog hands it to the
#: creation path), whose record is bounded at 8 KiB in all.
MAX_IDENTITY_BYTES = 6144

#: Operator-facing states (review.application_result.state).
AWAITING = "awaiting"
FOUNDED = "founded"
ELSEWHERE = "elsewhere"
_DESTINATION_DOMAIN = b"dashboard.organizations.org-create-founder.v1"


class OrgCreateRefused(ValueError):
    """A founding under an approval's frozen id that the approval does not
    authorize on this machine."""


def result_destination_id(secret: bytes | None = None) -> str:
    """This Dashboard's opaque identity as the machine that founds."""
    if secret is None:
        from tools.dashboard import unlock_routes
        secret = unlock_routes._session_secret()
    if not isinstance(secret, bytes) or len(secret) < 32:
        raise ValueError("Dashboard session secret is unavailable")
    digest = hmac.new(secret, _DESTINATION_DOMAIN, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def _new_org_id() -> str:
    # The generator create_org uses when it mints the id itself.
    from tools.graph.db import _uuid7
    return _uuid7()


def build_request_planner(
    *,
    root_resolver: Callable[[], str] = resolve_personal_root_public_key,
    org_id_factory: Callable[[], str] = _new_org_id,
):
    def planner(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
        if not isinstance(body, Mapping) or "slug" not in body or not set(body) <= _REQUEST_FIELDS:
            raise ApprovalRequestRefused("org_create carries slug, optionally type and identity")
        slug = body["slug"]
        if not isinstance(slug, str):
            raise ApprovalRequestRefused("slug must be a string")
        try:
            org_ops._validate_slug(slug)
        except org_ops.OrgError as exc:
            raise ApprovalRequestRefused(str(exc)) from None
        type_ = body.get("type", "shared")
        if type_ != "shared":
            # personal is the operator's own store; followed is a read-only
            # mirror of another organization. Only a shared one is founded.
            raise ApprovalRequestRefused("type must be shared")
        identity = body.get("identity")
        if identity is not None:
            if not isinstance(identity, Mapping):
                raise ApprovalRequestRefused("identity must be an autonomy.org#1 object")
            identity = dict(identity)
            if len(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()) \
                    > MAX_IDENTITY_BYTES:
                raise ApprovalRequestRefused(
                    f"identity exceeds {MAX_IDENTITY_BYTES} bytes (an icon must be small)")
            try:
                org_ops.schemas.validate_payload(
                    org_ops.ORG_IDENTITY_SET_ID, org_ops.ORG_IDENTITY_REVISION, identity)
            except org_ops.SchemaValidationError as exc:
                # The store would drop it silently; the requester is told.
                raise ApprovalRequestRefused(f"identity is not valid: {exc}") from None
        if org_ops.get_org(slug) is not None:
            raise ApprovalRequestRefused(f"an organization named {slug!r} already exists")
        try:
            root_resolver()
        except ApprovalServiceError:
            raise ApprovalRequestRefused(
                "no personal identity is enrolled; create one before creating an "
                "organization") from None
        org_id = org_id_factory()
        frozen: dict[str, Any] = {"slug": slug, "type": type_, "org_id": org_id}
        if identity is not None:
            frozen["identity"] = identity
        label = context.requester_ref.get("label") or "A session"
        name = (identity or {}).get("name") or slug
        review = {
            "title": "Create a new organization",
            "detail": f"{label} asks to create the organization {name}. You become its founding owner.",
            "requester_label": label,
            "name": name,
            "slug": slug,
            "type": type_,
            "org_id": org_id,
        }
        if identity is not None:
            review["identity"] = identity
        return ApprovalRequestPlan(
            subject_ref=f"org-create:{org_id}",
            safe_review=review,
            request=frozen,
        )

    return planner


def build_decision_validator(destination_resolver: Callable[[], str] = result_destination_id):
    def validate(_context, _request, decision, is_grant) -> dict[str, Any]:
        # The operator sends nothing: the creation's own root ceremony is the
        # authority. A Grant is stamped, by the Dashboard that records it,
        # with the one machine that may found it -- this one.
        if decision:
            raise ValueError("org_create decisions carry no payload")
        if not is_grant:
            return {}
        founder = destination_resolver()
        if not isinstance(founder, str) or len(founder) != 43:
            raise ValueError("this Dashboard cannot found organizations right now")
        return {"founding_machine": founder}

    return validate


def build_approval_runtime(
    *, destination_resolver: Callable[[], str] = result_destination_id, **planner_options,
) -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=build_request_planner(**planner_options),
        decision_validator=build_decision_validator(destination_resolver),
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda _approval_id, request, _decision: (
            f"org-create:{request['request']['org_id']}"
        ),
    )


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    """The inbox's title and summary for one approval of this kind."""
    review = status.request.payload.get("safe_review") or {}
    return "Create a new organization", (
        f"{review.get('requester_label') or 'A session'} → {review.get('name') or '?'} "
        f"({review.get('slug') or '?'})")


class OrgCreateDesk:
    """Reads a granted organization back from this machine's stores, and
    decides whether this machine may found it."""

    def __init__(
        self,
        *,
        approvals: Any = None,
        founding_result: Callable[[str, str], Any] = org_ops.founding_result,
        destination_resolver: Callable[[], str] = result_destination_id,
    ) -> None:
        self.approvals = approvals
        self._founding_result = founding_result
        self._destination_resolver = destination_resolver

    def _founds_here(self, status: ApprovalStatus) -> bool:
        decision = (status.resolution.payload.get("decision") or {}) if status.resolution else {}
        founder = decision.get("founding_machine")
        try:
            ours = self._destination_resolver()
        except Exception:
            return False
        return isinstance(founder, str) and hmac.compare_digest(founder, ours)

    def authorize_founding(self, approval_id: Any, slug: Any, org_id: Any,
                           type_: Any, identity: Any) -> None:
        """Refuse a store under *org_id* unless approval *approval_id* is a
        granted org_create for exactly this organization, founded HERE.
        POST /api/orgs calls this for every request that names an org_id."""
        try:
            status = self.approvals.status(str(approval_id))
        except Exception:
            raise OrgCreateRefused("no such organization approval") from None
        request = status.request.payload.get("request") or {}
        resolution = status.resolution
        if status.request.payload.get("kind") != KIND or resolution is None \
                or resolution.payload.get("outcome") != "granted":
            raise OrgCreateRefused("the organization approval is not granted")
        if (request.get("org_id"), request.get("slug"), request.get("type"),
                request.get("identity")) != (org_id, slug, type_, identity):
            raise OrgCreateRefused("the request differs from the approved organization")
        if not self._founds_here(status):
            raise OrgCreateRefused("this organization is founded on another machine")

    def founded(self, status: ApprovalStatus) -> dict | None:
        """The OrgCeremonyResult dict once the granted organization is here."""
        resolution = status.resolution
        if resolution is None or resolution.payload.get("outcome") != "granted":
            return None
        request = status.request.payload.get("request") or {}
        result = self._founding_result(request.get("slug"), request.get("org_id"))
        return result.to_dict() if result is not None else None

    def operator_result(self, status: ApprovalStatus) -> dict | None:
        resolution = status.resolution
        if resolution is None or resolution.payload.get("outcome") != "granted":
            return None
        if self.founded(status) is not None:
            return {"state": FOUNDED}
        # Only the machine that recorded the Grant founds it (and may retry a
        # founding that failed there); everywhere else it arrives by sync.
        return {"state": AWAITING if self._founds_here(status) else ELSEWHERE}

    def requester_result(self, status: ApprovalStatus) -> dict | None:
        founded = self.founded(status)
        if founded is None:
            return None
        return {"approved": True, "execution": {"ok": True, **founded}}


def build_http_adapter(desk: OrgCreateDesk) -> ApprovalHttpKindAdapter:
    def project_request(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        request = payload.get("request")
        if not isinstance(request, Mapping):
            raise RuntimeError("org_create request is unavailable")
        return {k: request[k] for k in ("slug", "type", "org_id") if k in request}

    def map_decision(body: Mapping[str, Any]) -> CanonicalLegacyDecision:
        # Creation runs in the operator's dialog; only a decline can be
        # expressed without it.
        if body == {"approved": False}:
            return CanonicalLegacyDecision("declined", {})
        raise ApprovalHttpBridgeError("invalid_decision")

    return ApprovalHttpKindAdapter(kind=KIND, request_projector=project_request,
                                   result_projector=desk.requester_result,
                                   legacy_decision_mapper=map_decision)


__all__ = [
    "APPLICATION_SCOPE", "AWAITING", "CONSUMER_ID", "ELSEWHERE", "FOUNDED", "KIND",
    "OrgCreateDesk", "OrgCreateRefused", "RENDERER_ID", "build_approval_runtime",
    "build_http_adapter", "inbox_text", "result_destination_id",
]
