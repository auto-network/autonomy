"""``branch_fetch``: one named session may fetch other machines' branches.

Finished code lands on Home, and much of it is written on another machine.
Fetching a branch across the fleet needed the operator's own authority, so the
agent that lands code had to be a host terminal. This grant gives an ordinary
session that one ability and nothing else (the operator's decision,
2026-12-23, "an agent without full access does the job"):

- read-only: ``GET /api/worktrees/<session>@<machine>/<repo>/bundle``;
- the ``autonomy`` repository only, the one repository that is landed;
- only sessions of the requesting session's own organization. The forward is
  organization-scoped (graph://ed11c7dc-c52), so the far machine checks it;
- until the session ends, or the operator takes it back.

The granted approval is the grant; nothing is copied from it. It is looked up
on the calling machine at each fetch, before anything is forwarded.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from tools.dashboard import api_auth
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
from tools.dashboard.approval_service import ApprovalRequestRefused, ApprovalStatus
from tools.dashboard.mailbox_central import _requesting_session
from tools.graph.schemas.branch_fetch import (
    BRANCH_FETCH_ENDED_REVISION,
    BRANCH_FETCH_ENDED_SET_ID,
)

KIND = "branch_fetch"
APPLICATION_SCOPE = "worktrees"
RENDERER_ID = "approval.branch_fetch.review"
CONSUMER_ID = "branch_fetch.standing.v1"
REPO = "autonomy"


def _planner(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
    if body:
        raise ApprovalRequestRefused("branch_fetch carries nothing: what it grants is fixed")
    if context.requester_principal_kind != api_auth.ApiPrincipalKind.ORG_SESSION.value \
            or not context.requester_org:
        raise ApprovalRequestRefused("only an organization's session asks to fetch branches")
    try:
        session = _requesting_session(context)
    except ValueError as exc:
        raise ApprovalRequestRefused(str(exc)) from None
    frozen = {"session": session, "org": context.requester_org, "repo": REPO}
    return ApprovalRequestPlan(
        subject_ref=f"branch-fetch:{context.approval_id}",
        safe_review={"title": "Read finished code from your other machines",
                     "requester_label": context.requester_ref.get("label") or session, **frozen},
        request=frozen,
    )


def _validate_decision(_context, _request, decision, _is_grant) -> dict[str, Any]:
    if decision:
        raise ValueError("branch_fetch decisions carry no payload")
    return {}


def build_approval_runtime() -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=_planner,
        decision_validator=_validate_decision,
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda approval_id, _request, _decision: f"branch-fetch:{approval_id}",
    )


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    review = status.request.payload.get("safe_review") or {}
    return ("Read finished code from your other machines",
            f"{review.get('requester_label') or 'A session'} · {review.get('repo') or '?'}, read-only")


def _granted(status: ApprovalStatus) -> bool:
    return (status.request.payload.get("kind") == KIND and status.resolution is not None
            and status.resolution.payload.get("outcome") == "granted")


def build_http_adapter() -> ApprovalHttpKindAdapter:
    def project_request(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        request = payload.get("request")
        if not isinstance(request, Mapping):
            raise RuntimeError("branch_fetch request is unavailable")
        return {"repo": request.get("repo"), "org": request.get("org")}

    def map_decision(body: Mapping[str, Any]) -> CanonicalLegacyDecision:
        if body == {"approved": False}:
            return CanonicalLegacyDecision("declined", {})
        raise ApprovalHttpBridgeError("invalid_decision")

    def project_result(status: ApprovalStatus) -> Mapping[str, Any] | None:
        return {"approved": True, "execution": {"ok": True}} if _granted(status) else None

    return ApprovalHttpKindAdapter(kind=KIND, request_projector=project_request,
                                   result_projector=project_result,
                                   legacy_decision_mapper=map_decision)


# ── the grant in use ────────────────────────────────────────────────────────


def _taken_back() -> set[str]:
    from tools.graph import settings_ops

    return set(settings_ops.read_set(BRANCH_FETCH_ENDED_SET_ID, org="personal", peers=[]).to_dict())


def _session_live(session: str) -> bool:
    from tools.dashboard.dao import dashboard_db

    row = dashboard_db.get_session(session)
    return bool(row and row.get("is_live"))


def _grants(session: str) -> list[ApprovalStatus]:
    """*session*'s grants that the operator has not taken back."""
    from tools.dashboard import attention_routes

    ended = _taken_back()
    return [status for status in attention_routes.approval_runtime().approvals.list_statuses()
            if _granted(status) and status.request.approval_id not in ended
            and (status.request.payload.get("request") or {}).get("session") == session]


def operator_result(status: ApprovalStatus) -> dict[str, Any] | None:
    """Whether a decided grant still stands, for the operator's review; None
    before the decision and for a declined one. A session this machine does
    not know runs on another of the operator's machines."""
    from tools.dashboard.dao import dashboard_db

    if not _granted(status):
        return None
    row = dashboard_db.get_session(status.request.payload["request"]["session"])
    ended = status.request.approval_id in _taken_back() or (row is not None and not row.get("is_live"))
    return {"state": "ended" if ended else "standing"}


def allows(session: str, org: str, repo: str) -> bool:
    """Whether *session* of *org* holds a standing grant for *repo*."""
    if repo != REPO or not session or not org or not _session_live(session):
        return False
    wanted = {"session": session, "org": org, "repo": repo}
    return any(dict(status.request.payload["request"]) == wanted for status in _grants(session))


def forward_guard(request):
    """The bundle route's check before it forwards for an organization's
    session: a standing grant. The operator's own calls pass."""
    from starlette.responses import JSONResponse

    principal = api_auth.principal_from_request(request)
    if principal.global_authority or not principal.org_bound:
        return None         # authorize_forward decides these
    repo = request.path_params.get("repo") or ""
    if allows(principal.subject or "", principal.org or "", repo):
        return None
    return JSONResponse(
        {"error": "this session may not fetch branches from another machine; it asks the "
                  "operator with POST /api/approvals {\"kind\": \"branch_fetch\"}"},
        status_code=403)


def take_back(session: str) -> int:
    """End *session*'s grants now. Returns how many ended."""
    from datetime import datetime, timezone

    from tools.graph import settings_ops

    grants = _grants(session)
    for status in grants:
        settings_ops.upsert_by_key(
            BRANCH_FETCH_ENDED_SET_ID, BRANCH_FETCH_ENDED_REVISION, status.request.approval_id,
            {"session": session, "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
            org="personal")
    return len(grants)
