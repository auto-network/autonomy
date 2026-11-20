"""Settings-native ``org_invite``: a session asks the operator to invite a host
into an organization; the operator's approval runs the Membership screen's
own invite, and the session receives the host's invitation code
(auto-yhsbs.10).

A host joins with its own key (decision note graph://d8214670-eb6; the
operator's ruling of 2026-11-20): the invitation names the host's persona
public key, so its claim admits with no second approval and there is no
bearer anywhere. Mirrors org_create_central.py:

- The request is {org_slug, label, invitee_pub}: hosts only, so the role
  (host) is the kind's, never the requester's. The organization is settled by
  approval_org.settle_org: an organization session invites only into its own.
  It freezes the organization (slug, its genesis uuid -- the join link's
  publish target --, its auto.network binding's org_uuid -- the code's org,
  as the relay's handshake names it --, genesis id), that role, the host's
  label, its persona key, and whether the organization still needs the host
  role defined (the dialog then defines it first, in the same ceremony, from
  the one fixed definition). Nothing is signed before the Grant.
- The operator's dialog (org-invite-central-approval.js) records the Grant
  first, then runs the one invite there is -- ceremony/org-invite-link.js,
  which the Membership screen also calls: mint the key-bound invitation and
  publish its org:join link in the same approval, one unlock. A decline means
  no invitation exists.
- The authority is the persona-root ceremony that signs the invitation and
  its link in the operator's browser; the Grant carries no payload.
- The result is read back, not executed: once the organization's ledger
  holds a live invitation for the frozen key, minted after the request, and
  its join link is published, the session's wait answers with the invitation
  event id and the code ``hostsvc join --invitation`` takes
  (tools.network.invitation.key_bound_invitation_code). Nothing is stored for
  it: the code is rebuilt from the ledger and the link's grant row, and it is
  not a secret (a key-bound invitation has no bearer).
"""

from __future__ import annotations

import re
import time
from collections.abc import Mapping
from typing import Any, Callable

from tools.dashboard.approval_http_bridge import (
    ApprovalHttpBridgeError,
    ApprovalHttpKindAdapter,
    CanonicalLegacyDecision,
)
from tools.dashboard.approval_org import settle_org
from tools.dashboard.approval_kind_registry import (
    ApprovalKindRuntime,
    ApprovalPlanningContext,
    ApprovalRequestPlan,
)
from tools.dashboard.approval_service import ApprovalRequestRefused, ApprovalStatus

KIND = "org_invite"
APPLICATION_SCOPE = "organizations"
RENDERER_ID = "approval.org_invite.review"
CONSUMER_ID = "org_invite.read_back.v1"
#: Besides ``org_slug``, which approval_org.settle_org takes: an organization
#: session invites only into its own organization (omitted means it); a local
#: session (a host terminal, the operator's own) names any this node holds.
_REQUEST_FIELDS = {"label", "invitee_pub"}
#: The one role this kind invites to (tools/fleet/hostsvc/join.py): a host,
#: whose key-bound claim admits with no second approval. Not a request field.
HOST_ROLE = "host"
#: The invitation's lifetime from the moment it is minted (auto-d5rtw): a
#: year, not the Membership screen's 7-day member default. Its org:join link
#: expires with it (link_approvals pins the link to the invitation), and that
#: link is how an admitted host that restarts catches up on the ledger
#: (auto-jydk0); at 7 days every later restart needed a new approval. A host
#: invitation is one use and claimable only by the named key, so the long
#: life exposes nothing before the claim; after it, the link serves only that
#: host's persona-signed bootstrap. Re-inviting renews it.
EXPIRY_DAYS = 365
_HEX64 = re.compile(r"^[0-9a-f]{64}$")

#: Operator-facing states (review.application_result.state).
AWAITING = "awaiting"
PUBLISHED = "published"
#: Undecided, and the host's key is already a member: nothing to invite.
JOINED = "joined"


def _org_facts(slug: str) -> dict:
    """``{org_uuid, registry_org_uuid, genesis_id, roles}``, or
    ApprovalRequestRefused.

    Two uuids, read from two places, because two checks need different ones:

    - ``org_uuid`` is the genesis event's org (the organization's local
      stable id). The join link's publish target must be this one:
      link_approvals._org_join_request compares it with the ledger, and the
      Membership screen publishes to it too.
    - ``registry_org_uuid`` is the org_uuid of the organization's
      auto.network binding. The invitation code carries this one, because
      the relay connector signs the link handshake with it
      (link_serving_supervisor._binding_org_uuid) and hostsvc join verifies
      the server hello and the bootstrap's binding against the code's org.
      A code carrying the genesis id fails SERVER_HELLO (A4.10, found live).
    """
    from tools.dashboard.link_serving_supervisor import _binding_org_uuid
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    path = org_ledger_db_path(slug)
    if not path.exists():
        raise ApprovalRequestRefused(f"{slug!r} has no founded authority ledger on this machine")
    registry_org_uuid = _binding_org_uuid(slug)
    if not registry_org_uuid:
        raise ApprovalRequestRefused(
            f"{slug!r} is not registered on auto.network yet, so a host cannot join it by a link")
    with LedgerStore(path) as store:
        genesis = store.get(store.ledger.genesis_id)
        state = store.fold(now=int(time.time() * 1000))
        member_keys = set(state.members) | {m.current_key for m in state.members.values()}
        return {"org_uuid": genesis.payload["org"], "registry_org_uuid": registry_org_uuid,
                "genesis_id": genesis.event_id, "roles": set(state.role_defs),
                "member_keys": member_keys}


def _org_name(slug: str) -> str:
    """The organization's display name (its identity Setting, as the
    Membership screen shows it), or its slug."""
    from tools.graph import org_ops

    try:
        shown = org_ops.show_org(slug) or {}
    except Exception:
        return slug
    return ((shown.get("identity") or {}).get("payload") or {}).get("name") or slug


def build_request_planner(*, org_facts: Callable[[str], dict] = _org_facts):
    def planner(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
        if not isinstance(body, Mapping):
            raise ApprovalRequestRefused("org_invite carries org_slug, label and invitee_pub")
        try:
            slug, rest = settle_org(context, body)
        except ValueError as exc:
            raise ApprovalRequestRefused(str(exc)) from None
        if set(rest) != _REQUEST_FIELDS:
            raise ApprovalRequestRefused("org_invite carries org_slug, label and invitee_pub")
        label, invitee = rest["label"], rest["invitee_pub"]
        role = HOST_ROLE
        if not isinstance(label, str) or not label.strip():
            raise ApprovalRequestRefused("label must name the host")
        if not isinstance(invitee, str) or not _HEX64.match(invitee):
            raise ApprovalRequestRefused(
                "invitee_pub must be the host's persona public key in that organization "
                "(64 lowercase hex, `hostsvc identity --org`)")
        facts = org_facts(slug)
        # A key that is already a member has joined: a second invitation
        # could admit no one and would only show as open (auto-f7brg).
        if invitee in facts.get("member_keys", ()):
            raise ApprovalRequestRefused(
                f"that host is already a member of {slug!r} (already a host here); "
                "there is nothing to invite")
        # An organization with no host role gets it defined in the same
        # ceremony, from the one fixed definition (ceremony/org-role.js
        # HOST_ROLE_DEFINITION), before the invitation is minted.
        define_host_role = role not in facts["roles"]
        frozen = {"slug": slug, "org_uuid": facts["org_uuid"],
                  "registry_org_uuid": facts["registry_org_uuid"], "genesis_id": facts["genesis_id"],
                  "role": role, "label": label.strip(), "invitee_pub": invitee,
                  "expiry_days": EXPIRY_DAYS, "define_host_role": define_host_role}
        requester = context.requester_ref.get("label") or "A session"
        org_name = _org_name(slug)
        review = {
            "title": "Invite a host",
            "detail": f"Invite {frozen['label']} as a host into {org_name}, requested by {requester}.",
            "requester_label": requester,
            "org": slug,
            "org_name": org_name,
            "role": role,
            "label": frozen["label"],
            "expiry_days": EXPIRY_DAYS,
            "define_host_role": define_host_role,
            # What the dialog's ceremony needs; not shown. The key is data the
            # agent read; the operator cannot verify it by eye, so no form of
            # it is on screen.
            "org_uuid": facts["org_uuid"],
            "genesis_id": facts["genesis_id"],
            "invitee_pub": invitee,
        }
        return ApprovalRequestPlan(subject_ref=f"org-invite:{slug}:{invitee}",
                                   safe_review=review, request=frozen)

    return planner


def _decision_validator(_context, _request, decision, _is_grant) -> dict[str, Any]:
    # The operator sends nothing: the invite's own persona-root ceremony in
    # the operator's browser is the authority.
    if decision:
        raise ValueError("org_invite decisions carry no payload")
    return {}


def build_approval_runtime(**planner_options) -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=build_request_planner(**planner_options),
        decision_validator=_decision_validator,
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda _approval_id, request, _decision: (
            f"org-invite:{request['request']['slug']}:{request['request']['invitee_pub']}"
        ),
    )


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    """The inbox's title and summary for one approval of this kind."""
    review = status.request.payload.get("safe_review") or {}
    return "Invite a host", (
        f"{review.get('requester_label') or 'A session'} → {review.get('label') or '?'} "
        f"into {review.get('org_name') or review.get('org') or '?'}")


def _invites_for(slug: str, invitee_pub: str, role: str, since_ms: int) -> list[str]:
    """Invitations in *slug*'s ledger to *role* bound to *invitee_pub*,
    minted at or after *since_ms*, still live or claimed, oldest first.

    Oldest first, and claimed counts: the answer is the invitation this
    approval minted, and it stays that one after the host joins through it.
    A later mint for the same key (a stray re-approval) never replaces it
    (auto-f7brg: the results of both SJC-3 approvals moved to a second,
    unusable invitation)."""
    from tools.network.ledger import LedgerStore, org_ledger_db_path
    from tools.network.ledger.fold import INVITE_CLAIMED, INVITE_LIVE

    path = org_ledger_db_path(slug)
    if not path.exists():
        return []
    with LedgerStore(path) as store:
        statuses = store.fold(now=int(time.time() * 1000)).invites
        found = [(event.hlc.ts, event.event_id) for event in store.events()
                 if event.type == "invite" and event.payload.get("invite_pub") == invitee_pub
                 and event.payload.get("granted_role") == role and event.hlc.ts >= since_ms
                 and statuses.get(event.event_id) in (INVITE_LIVE, INVITE_CLAIMED)]
    return [event_id for _ts, event_id in sorted(found)]


def _is_member(slug: str, key: str) -> bool:
    """Whether *key* is a member of *slug* now (its persona or current key)."""
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    path = org_ledger_db_path(slug)
    if not path.exists():
        return False
    with LedgerStore(path) as store:
        members = store.fold(now=int(time.time() * 1000)).members
    return key in members or any(m.current_key == key for m in members.values())


def _join_links(slug: str) -> dict:
    """invite_ref -> {url, channel_pub, ...}: the organization's published
    org:join grant rows, as the Membership screen reads them."""
    from tools.dashboard.org_membership_routes import _link_grants

    return _link_grants(slug)


class OrgInviteDesk:
    """Reads a granted invitation back from this machine's ledger and the
    organization's link grants."""

    def __init__(self, *, approvals: Any = None,
                 invites_for: Callable[..., list] = _invites_for,
                 join_links: Callable[[str], dict] = _join_links,
                 registry_org: Callable[[str], str | None] | None = None,
                 is_member: Callable[[str, str], bool] = _is_member) -> None:
        self.approvals = approvals
        self._invites_for = invites_for
        self._join_links = join_links
        self._registry_org = registry_org
        self._is_member = is_member

    def invitation(self, status: ApprovalStatus) -> dict | None:
        """``{invite_id, invitation}`` once the granted invitation is minted
        and its join link is published; None before."""
        from tools.network.invitation import key_bound_invitation_code

        resolution = status.resolution
        if resolution is None or resolution.payload.get("outcome") != "granted":
            return None
        request = status.request.payload.get("request") or {}
        since_ms = int(float(status.request.payload.get("created_at") or 0) * 1000)
        invites = self._invites_for(request.get("slug"), request.get("invitee_pub"),
                                    request.get("role"), since_ms)
        if not invites:
            return None
        # Frozen at request time; a request filed before it was frozen reads
        # the binding now, as the connector does.
        registry_org_uuid = request.get("registry_org_uuid") or self._binding_org(request.get("slug"))
        if not registry_org_uuid:
            return None
        links = self._join_links(request.get("slug"))
        for invite_id in invites:
            link = links.get(invite_id)
            if link and link.get("url") and link.get("channel_pub"):
                # The code names the organization as the relay's handshake
                # does: by its registry uuid, never the genesis id.
                return {"invite_id": invite_id, "invitation": key_bound_invitation_code(
                    registry_org_uuid, invite_id, link["url"], link["channel_pub"])}
        return None

    def _binding_org(self, slug: str | None) -> str | None:
        if self._registry_org is not None:
            return self._registry_org(slug)
        from tools.dashboard.link_serving_supervisor import _binding_org_uuid

        return _binding_org_uuid(slug)

    def operator_result(self, status: ApprovalStatus) -> dict | None:
        resolution = status.resolution
        if resolution is None:
            # Still undecided, but the host has joined since it was asked
            # (through another approval): the dialog must not mint again.
            request = status.request.payload.get("request") or {}
            if self._is_member(request.get("slug"), request.get("invitee_pub")):
                return {"state": JOINED}
            return None
        if resolution.payload.get("outcome") != "granted":
            return None
        return {"state": PUBLISHED if self.invitation(status) is not None else AWAITING}

    def requester_result(self, status: ApprovalStatus) -> dict | None:
        found = self.invitation(status)
        if found is None:
            return None
        return {"approved": True, "execution": {"ok": True, **found}}


def build_http_adapter(desk: OrgInviteDesk) -> ApprovalHttpKindAdapter:
    def project_request(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        request = payload.get("request")
        if not isinstance(request, Mapping):
            raise RuntimeError("org_invite request is unavailable")
        return {k: request[k] for k in ("slug", "label", "invitee_pub", "define_host_role")
                if k in request}

    def map_decision(body: Mapping[str, Any]) -> CanonicalLegacyDecision:
        # The invite runs in the operator's dialog; only a decline can be
        # expressed without it.
        if body == {"approved": False}:
            return CanonicalLegacyDecision("declined", {})
        raise ApprovalHttpBridgeError("invalid_decision")

    return ApprovalHttpKindAdapter(kind=KIND, request_projector=project_request,
                                   result_projector=desk.requester_result,
                                   legacy_decision_mapper=map_decision)


__all__ = [
    "APPLICATION_SCOPE", "AWAITING", "CONSUMER_ID", "EXPIRY_DAYS", "HOST_ROLE", "JOINED", "KIND",
    "OrgInviteDesk", "PUBLISHED", "RENDERER_ID", "build_approval_runtime",
    "build_http_adapter", "inbox_text",
]
