"""Settings-native ``org_join_request``: somebody asks to join an organization.

The request itself is a staged claim on the computer that answered the
newcomer, and it is approved on the organization's members page
(claim_service, org-membership.js). This only makes it heard: one item in
Central, which every computer of the person holds and pushes, saying who asks
and leading to that page. Nothing is decided through it, so it takes neither
a Grant nor a Decline. It is withdrawn when the request is settled.

An internal producer, like fleet_enrollment_approvals.py; it is raised where
that one is, by the process that serves the invitation's channel.
"""

from __future__ import annotations

import logging
import time
import unicodedata
from typing import Any

from tools.dashboard.approval_http_bridge import central_stable_approval_id
from tools.dashboard.approval_kind_registry import (
    ApprovalKindRuntime,
    ApprovalPlanningContext,
    ApprovalRequestPlan,
    RegisteredApprovalProducer,
)
from tools.dashboard.approval_service import ApprovalServiceError, ApprovalStatus

logger = logging.getLogger(__name__)

KIND = "org_join_request"
APPLICATION_SCOPE = "organizations"
RENDERER_ID = "approval.org_join_request.review"
CONSUMER_ID = "org_join_request.members_page.v1"
PRODUCER = RegisteredApprovalProducer(
    "org_join.request", "Join requests", frozenset({KIND}), True)

#: Items one invitation may have waiting at once. Whoever holds a link can ask
#: under any number of names; the rest stand on the members page and in its
#: count, without a pop-up each.
MAX_WAITING = 3

_FIELDS = {"genesis_id", "claim_key", "invite_ref", "persona_pub", "name",
           "organization_name", "invited_by", "role", "deadline"}


def _runtime():
    from tools.dashboard.attention_routes import approval_runtime

    return approval_runtime()


def _text(value: Any, limit: int = 120) -> str:
    """One short line of what somebody else wrote. Control and direction
    characters go: a right-to-left mark turns the sentence around it."""
    if not isinstance(value, str):
        return ""
    shown = "".join(" " if c.isspace() else c for c in value
                    if c.isspace() or not unicodedata.category(c).startswith("C"))
    return " ".join(shown.split())[:limit]


def _local_slug(genesis_id: str) -> str | None:
    """This computer's own short name for the organization, from its stores:
    also before its keys are here, when it has no channel yet."""
    from tools.dashboard.member_message_client import genesis_of
    from tools.graph import org_ops

    return next((ref.slug for ref in org_ops.list_orgs()
                 if ref.type != "followed" and genesis_of(ref.slug) == genesis_id), None)


def _plan(context: ApprovalPlanningContext, body: Any) -> ApprovalRequestPlan:
    if context.producer_id != PRODUCER.producer_id:
        raise ValueError("a join request is raised only where the newcomer was answered")
    if not isinstance(body, dict) or set(body) != _FIELDS:
        raise ValueError("a join request names who asks, for which organization, and who invited them")
    return ApprovalRequestPlan(
        subject_ref="org-join:" + body["claim_key"],
        request={key: body[key] for key in ("genesis_id", "claim_key", "invite_ref", "persona_pub")},
        safe_review={
            "title": f"{body['name']} wants to join {body['organization_name']}",
            "detail": (f"Invited by {body['invited_by']}." if body["invited_by"]
                       else "Came with an invitation link."),
            **{key: body[key] for key in ("name", "organization_name", "invited_by", "role")},
        },
        trusted_source_expires_at=body["deadline"],
    )


def _validate_decision(_context, _request, _decision, _is_grant) -> dict[str, Any]:
    raise ValueError("a join request is approved on the organization's members page")


def build_approval_runtime() -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=_plan,
        decision_validator=_validate_decision,
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda approval_id, _request, _decision: f"org-join:{approval_id}",
    )


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    review = status.request.payload.get("safe_review") or {}
    return review.get("title") or "Somebody wants to join", review.get("detail")


def _facts(org: str, claim: Any) -> dict:
    from tools.dashboard.org_identity import resolve_org_identity
    from tools.dashboard.org_membership_routes import _member_profiles
    from tools.dashboard.claim_service import _open
    from tools.network.clock import PENDING_CLAIM_TTL_MS

    invite_ref, persona = claim.payload["invite_ref"], claim.payload["persona_pub"]
    with _open(org) as store:
        invite = store.get(invite_ref)
        genesis_id = store.ledger.genesis_id
        claim_key = store.claim_key(invite_ref, persona)
    profile = claim.payload.get("profile") if isinstance(claim.payload.get("profile"), dict) else {}
    sponsor = _member_profiles(org).get(invite.payload.get("sponsor")) or {}
    return {
        "genesis_id": genesis_id, "claim_key": claim_key,
        "invite_ref": invite_ref, "persona_pub": persona,
        # The newcomer's own words about themselves, shortened.
        "name": _text(profile.get("display_name")) or "Somebody",
        "organization_name": _text(resolve_org_identity(org).get("name")) or org,
        "invited_by": _text(sponsor.get("display_name")),
        "role": _text(invite.payload.get("granted_role"), 64),
        "deadline": time.time() + PENDING_CLAIM_TTL_MS / 1000,
    }


def _waiting(approvals) -> list[ApprovalStatus]:
    return [s for s in approvals.list_statuses()
            if s.resolution is None and s.request.payload.get("kind") == KIND]


def announce(org: str, claim: Any) -> None:
    """Raise the item for a request that was just staged. The request stands
    whether or not this succeeds: a failure is logged, never the newcomer's."""
    try:
        # One item for one signed request, however often it is submitted.
        approval_id = central_stable_approval_id(KIND, claim.event_id)
        approvals = _runtime().approvals
        waiting = [s for s in _waiting(approvals)
                   if s.request.payload["request"]["invite_ref"] == claim.payload["invite_ref"]]
        if approvals.store.get_request(approval_id) is None and len(waiting) < MAX_WAITING:
            approvals.create_from_producer(
                KIND, PRODUCER, _facts(org, claim), source_approval_id=approval_id)
    except Exception:
        logger.warning("join request for %s could not be announced", org, exc_info=True)


def settle(org: str) -> None:
    """Withdraw the items of *org*'s requests that are decided: the person is
    in, or the invitation can let nobody in any more. The items of all the
    person's computers are here, so the one that decides clears them all."""
    try:
        from tools.dashboard.claim_service import _ENDED_INVITES, _open

        approvals = _runtime().approvals
        waiting = _waiting(approvals)
        if not waiting:
            return
        with _open(org) as store:
            genesis_id = store.ledger.genesis_id
            state = store.fold(now=int(time.time() * 1000))
        for status in waiting:
            asked = status.request.payload["request"]
            if asked.get("genesis_id") != genesis_id:
                continue
            if (asked["persona_pub"] in state.members
                    or state.invites.get(asked["invite_ref"]) in _ENDED_INVITES):
                try:
                    approvals.cancel_from_producer(status.request.approval_id, PRODUCER)
                except ApprovalServiceError:
                    pass        # expired or withdrawn in the same moment
    except Exception:
        logger.warning("join requests of %s could not be settled", org, exc_info=True)


def operator_result(status: ApprovalStatus) -> dict:
    """What the item says when it is opened. Another member may have let the
    person in since: looked up now, and withdrawn if so. *organization* is
    THIS computer's own short name for it: two computers of one person can
    name the same organization differently, so the item carries only its
    identity."""
    if status.resolution is not None:
        return {"state": "settled"}
    slug = _local_slug(status.request.payload["request"]["genesis_id"])
    if not slug:
        return {"state": "not-here"}
    settle(slug)
    fresh = _runtime().approvals.status(status.request.approval_id)
    return {"state": "waiting" if fresh.resolution is None else "settled", "organization": slug}


__all__ = ["APPLICATION_SCOPE", "CONSUMER_ID", "KIND", "PRODUCER", "RENDERER_ID",
           "announce", "build_approval_runtime", "inbox_text",
           "operator_result", "settle"]
