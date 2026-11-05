"""Settings-native ``shared_folder_commit``: a commit that sends more than
100,000,000 bytes waits for the operator (graph://0fba493b-78d v8,
requirement 3 and component 3 step 2).

The session confirms its prepared commit; the host opens this approval as
the session's request. The planner freezes what the host measured, never
what the body claims: the body names only the folder and the commit id, and
the size, the files and the generations come from the host's own prepared
commit. The host waits for the decision and, on a grant, publishes; on a
decline the prepared commit is dropped. Grant and decline carry nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from tools.dashboard.approval_kind_registry import (
    ApprovalKindRuntime,
    ApprovalPlanningContext,
    ApprovalRequestPlan,
)
from tools.dashboard.approval_org import settle_org
from tools.dashboard.approval_service import ApprovalRequestRefused, ApprovalStatus
from tools.dashboard.mailbox_central import _requesting_session

KIND = "shared_folder_commit"
APPLICATION_SCOPE = "shared_folders"
RENDERER_ID = "approval.shared_folder_commit.review"
CONSUMER_ID = "shared_folder_commit.local_publish.v1"
_FIELDS = {"commit_id", "folder", "org_slug"}


def _plan(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
    from tools.dashboard import shared_folder_host
    from tools.dashboard.shared_folder_host import COMMIT_APPROVAL_BYTES

    if not isinstance(body, Mapping) or not {"commit_id", "folder"} <= set(body) <= _FIELDS:
        raise ValueError("shared_folder_commit carries folder and commit_id")
    session = _requesting_session(context)
    org, body = settle_org(context, body)
    host = shared_folder_host.host()
    holding = host.holding(org, body["folder"], session) if host else None
    commit = holding.commit if holding else None
    if commit is None or commit.commit_id != body["commit_id"] or commit.state != "prepared":
        raise ValueError("no such prepared commit on this machine")
    if commit.delta_bytes <= COMMIT_APPROVAL_BYTES:
        raise ValueError("this commit is within the limit and needs no approval")
    frozen = {
        "org": org, "folder": body["folder"], "session": session,
        "commit_id": commit.commit_id, "parent_generation": holding.base_generation,
        "new_generation": holding.base_generation + 1,
        "commit_bytes": commit.delta_bytes, "limit_bytes": COMMIT_APPROVAL_BYTES,
        "folder_bytes": commit.folder_bytes, "delta_sha256": commit.delta_sha256,
        "changed_files": len(commit.changed), "deleted_files": len(commit.deleted),
        "files": commit.changed[:20],
    }
    review = {
        "title": "Commit a large change to a shared folder",
        "requester_label": context.requester_ref.get("label") or session,
        **frozen,
    }
    return ApprovalRequestPlan(
        subject_ref=f"shared-folder-commit:{context.approval_id}",
        safe_review=review,
        request=frozen,
    )


def _planner(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
    try:
        return _plan(context, body)
    except ApprovalRequestRefused:
        raise
    except ValueError as exc:
        raise ApprovalRequestRefused(str(exc)) from None


def _validate_decision(_context, _request, decision, _is_grant) -> dict[str, Any]:
    if decision:
        raise ValueError("shared_folder_commit decisions carry no payload")
    return {}


def build_approval_runtime() -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=_planner,
        decision_validator=_validate_decision,
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda approval_id, _request, _decision: f"shared-folder-commit:{approval_id}",
    )


def _megabytes(n: Any) -> str:
    try:
        return f"{int(n) / 1_000_000:.1f} MB"
    except (TypeError, ValueError):
        return "?"


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    review = status.request.payload.get("safe_review") or {}
    return "Commit to a shared folder", (
        f"{review.get('requester_label') or 'A session'} → {review.get('folder') or '?'}: "
        f"{_megabytes(review.get('commit_bytes'))} (limit {_megabytes(review.get('limit_bytes'))})")
