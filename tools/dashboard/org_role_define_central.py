"""Settings-native ``org_role_define``: a session asks the operator to define a
role in an organization, or a new version of one; the operator's approval
runs the one role ceremony there is (ceremony/org-role.js ``defineRole``,
which the Members screen's role editor also calls), and the session reads
the defined role back (auto-1gcbp).

The operator's rulings of 2026-11-24 (session auto-1025-230841, bead
auto-te5go) set this: a wrongly defined role is repaired explicitly from a
host terminal, never by code at sign-in, and "we would need to add a new
approval type to be able to run this through Central if it's gonna be
triggered from a CLI command". It mirrors org_invite_central.py:

- The request is {org_slug, name, scope_set, claim_requires,
  approver_threshold, new_version}. The organization is settled by
  approval_org.settle_org. The planner refuses, before anything reaches
  Central, what the role editor and the ledger would not accept: an
  organization with no ledger here, a malformed name, a scope the scope
  catalog does not know, a claim_requires or threshold the editor would not
  send, a new role whose name exists, and a new version of a role that does
  not exist. It freezes the version the dialog signs: 1 for a new role, the
  current version + 1 for a new version.
- The operator's dialog (org-role-define-central-approval.js) unlocks, runs
  defineRole pinned to that version, and records the Grant only after the
  definition is on the ledger. A decline defines nothing.
- The result is read back, not executed: once the ledger's winning
  definition of that name is at the frozen version with the requested
  joining rule and a scope set containing the requested scopes, the
  session's wait answers with it. Containing, not equal: defineRole may add
  the member baseline every content-granting role carries (auto-te5go), which this request
  does not name.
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

KIND = "org_role_define"
APPLICATION_SCOPE = "organizations"
RENDERER_ID = "approval.org_role_define.review"
CONSUMER_ID = "org_role_define.read_back.v1"
#: Besides ``org_slug`` (approval_org.settle_org).
_REQUIRED_FIELDS = {"name"}
_OPTIONAL_FIELDS = {"scope_set", "claim_requires", "approver_threshold", "new_version"}
_SHAPE = ("org_role_define carries org_slug, name, and optionally scope_set, "
          "claim_requires, approver_threshold and new_version")
#: The ledger's role name (events._require_role_name): lowercase letters,
#: digits, '.', '_', '-', at most 64. The ceremony also requires a letter or
#: digit first (org-role.js requireName); both hold here.
_ROLE_NAME = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
#: The role editor's joining choices (org-membership.js roleFormHtml), the
#: ledger's CLAIM_REQUIRES.
CLAIM_REQUIRES = ("admin-ack", "sponsor", "self")
#: The editor's default, and defineRole's.
DEFAULT_CLAIM_REQUIRES = "admin-ack"
#: The ledger's MAX_APPROVALS: a larger threshold fails the event's schema.
MAX_THRESHOLD = 16

#: Operator-facing states (review.application_result.state).
AWAITING = "awaiting"
DEFINED = "defined"
#: The role reached or passed the frozen version with another definition
#: (defined elsewhere since the request): this request can no longer be run.
SUPERSEDED = "superseded"


def _org_facts(slug: str) -> dict:
    """``{genesis_id, roles: {name: {version, scope_set, claim_requires,
    approver_threshold}}}``, or ApprovalRequestRefused."""
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    path = org_ledger_db_path(slug)
    if not path.exists():
        raise ApprovalRequestRefused(f"{slug!r} has no founded authority ledger on this machine")
    with LedgerStore(path) as store:
        state = store.fold(now=int(time.time() * 1000))
        return {"genesis_id": store.ledger.genesis_id,
                "roles": {name: _role_view(d) for name, d in state.role_defs.items()}}


def _role_view(definition: Any) -> dict:
    return {"version": definition.version, "scope_set": sorted(definition.scope_set),
            "claim_requires": definition.claim_requires,
            "approver_threshold": definition.approver_threshold,
            "event_id": definition.event_id}


def _current_role(slug: str, name: str) -> dict | None:
    """The ledger's winning definition of *name* in *slug* now, or None."""
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    path = org_ledger_db_path(slug)
    if not path.exists():
        return None
    with LedgerStore(path) as store:
        found = store.fold(now=int(time.time() * 1000)).role_defs.get(name)
    return _role_view(found) if found is not None else None


def _org_name(slug: str) -> str:
    """The organization's display name (its identity Setting), or its slug."""
    from tools.graph import org_ops

    try:
        shown = org_ops.show_org(slug) or {}
    except Exception:
        return slug
    return ((shown.get("identity") or {}).get("payload") or {}).get("name") or slug


def _scope_words(scope: str) -> dict:
    from tools.dashboard.scope_catalog import describe_scope

    found = describe_scope(scope)
    if found.get("unknown"):
        return {"scope": scope, "label": scope, "sentence": ""}
    return {"scope": scope, "label": found["label"], "sentence": found["sentence"]}


def _storage_prefixes() -> tuple[str, ...]:
    """The two storage-domain scope families, as storagekit builds them."""
    from tools.network.storagekit.acceptance import scope_storage_advance, scope_storage_grant

    probe = "0" * 64
    return tuple(build(probe)[:-len(probe)] for build in (scope_storage_advance, scope_storage_grant))


def _is_baseline_scope(scope: str, described: Mapping[str, Any]) -> bool:
    """A member-baseline scope of ANY domain: the catalog says so
    (``baseline``), or it is one of the two storage-domain families."""
    return bool(described.get("baseline")) or scope.startswith(_storage_prefixes())


def _scopes(value: Any) -> list[str]:
    from tools.dashboard.scope_catalog import describe_scope
    from tools.network.ledger.errors import SchemaError
    from tools.network.ledger.scopes import validate_scope_list

    if value is None:
        return []
    if not isinstance(value, list):
        raise ApprovalRequestRefused("scope_set must be a list of scopes")
    try:
        validate_scope_list(value, "scope_set", allow_empty=True)
    except SchemaError as exc:
        raise ApprovalRequestRefused(str(exc)) from None
    # The member baseline (any domain's storage scopes) is never the
    # requester's to name: defineRole adds the organization's own, and a
    # foreign domain's would grant writes the role cannot be meant to hold.
    baseline = sorted({s for s in value if _is_baseline_scope(s, describe_scope(s))})
    if baseline:
        raise ApprovalRequestRefused(
            "a role request does not name storage scopes (" + ", ".join(baseline)
            + "): the member baseline is added by the role ceremony itself")
    unknown = sorted({s for s in value if describe_scope(s).get("unknown")})
    if unknown:
        raise ApprovalRequestRefused(
            "the scope catalog does not know " + ", ".join(unknown)
            + " (only scopes something enforces can be granted; see tools/dashboard/scope_catalog.py)")
    return sorted(set(value))


def member_baseline(genesis_id: str) -> list[str]:
    """The member baseline every content-granting role carries (auto-te5go):
    the two storage scopes of the organization's content domain. defineRole
    adds them; this request never names them."""
    from tools.network.ledger.projections import organization_content_domain_id
    from tools.network.storagekit.delegate import storage_delegate_scopes

    return storage_delegate_scopes(organization_content_domain_id(genesis_id))


def lost_scopes(old: list[str], new: list[str], baseline: list[str] = ()) -> list[str]:
    """What a new version with *new* takes from holders of *old*: the
    scopes of *old* no pattern of *new* covers (org-membership.js
    lostScopes). The member baseline is never lost: defineRole carries it
    into every content-granting version."""
    from tools.network.ledger.scopes import pattern_covers

    return [scope for scope in old
            if scope not in baseline and not any(pattern_covers(p, scope) for p in new)]


def build_request_planner(*, org_facts: Callable[[str], dict] = _org_facts):
    def planner(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
        if not isinstance(body, Mapping):
            raise ApprovalRequestRefused(_SHAPE)
        try:
            slug, rest = settle_org(context, body)
        except ValueError as exc:
            raise ApprovalRequestRefused(str(exc)) from None
        if not _REQUIRED_FIELDS <= set(rest) <= _REQUIRED_FIELDS | _OPTIONAL_FIELDS:
            raise ApprovalRequestRefused(_SHAPE)
        name = rest["name"]
        if not isinstance(name, str) or not _ROLE_NAME.match(name):
            raise ApprovalRequestRefused(
                "name must be a role name: 1-64 lowercase letters, digits, '.', '_' or '-', "
                "starting with a letter or digit")
        scopes = _scopes(rest.get("scope_set"))
        requires = rest.get("claim_requires", DEFAULT_CLAIM_REQUIRES)
        if requires not in CLAIM_REQUIRES:
            raise ApprovalRequestRefused("claim_requires must be one of " + ", ".join(CLAIM_REQUIRES))
        threshold = rest.get("approver_threshold")
        if threshold is not None and requires != "admin-ack":
            raise ApprovalRequestRefused("approver_threshold applies only to admin-ack roles")
        if requires == "admin-ack":
            threshold = 1 if threshold is None else threshold
            if isinstance(threshold, bool) or not isinstance(threshold, int) \
                    or not 1 <= threshold <= MAX_THRESHOLD:
                raise ApprovalRequestRefused(
                    f"approver_threshold must be a whole number from 1 to {MAX_THRESHOLD}")
        new_version = rest.get("new_version", False)
        if not isinstance(new_version, bool):
            raise ApprovalRequestRefused("new_version must be true or false")
        facts = org_facts(slug)
        current = facts["roles"].get(name)
        if new_version and current is None:
            raise ApprovalRequestRefused(
                f"{slug!r} defines no role {name!r}, so there is no version to replace; "
                "define it without --new-version")
        if not new_version and current is not None:
            raise ApprovalRequestRefused(
                f"{slug!r} already defines {name!r} (version {current['version']}); "
                "ask for a new version with --new-version")
        version = current["version"] + 1 if current else 1
        base_version = current["version"] if current else None
        baseline = member_baseline(facts["genesis_id"])
        removes = lost_scopes(current["scope_set"], scopes, baseline) if current else []
        # What the role can do once defined: the requested scopes and the
        # baseline defineRole adds (every role this command defines grants
        # organization content).
        can = sorted(set(scopes) | set(baseline))
        frozen = {"slug": slug, "genesis_id": facts["genesis_id"], "name": name,
                  "scope_set": scopes, "claim_requires": requires,
                  "approver_threshold": threshold, "version": version,
                  "base_version": base_version}
        requester = context.requester_ref.get("label") or "A session"
        org_name = _org_name(slug)
        review = {
            "title": "New role version" if current else "Define a role",
            "detail": (f"Version {version} of {name} in {org_name}" if current
                       else f"Define {name} in {org_name}") + f", requested by {requester}.",
            "requester_label": requester,
            "org": slug,
            "org_name": org_name,
            "name": name,
            "version": version,
            "base_version": base_version,
            "scopes": [_scope_words(s) for s in can],
            "claim_requires": requires,
            "approver_threshold": threshold,
            "removes": [_scope_words(s) for s in removes],
            # What the dialog's ceremony needs; not shown.
            "scope_set": scopes,
        }
        return ApprovalRequestPlan(subject_ref=f"org-role:{slug}:{name}:{version}",
                                   safe_review=review, request=frozen)

    return planner


def _decision_validator(_context, _request, decision, _is_grant) -> dict[str, Any]:
    # The operator sends nothing: the role ceremony in the operator's
    # browser, signed with the organization root, is the authority.
    if decision:
        raise ValueError("org_role_define decisions carry no payload")
    return {}


def build_approval_runtime(**planner_options) -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=build_request_planner(**planner_options),
        decision_validator=_decision_validator,
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda _approval_id, request, _decision: (
            f"org-role:{request['request']['slug']}:{request['request']['name']}:"
            f"{request['request']['version']}"
        ),
    )


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    """The inbox's title and summary for one approval of this kind."""
    review = status.request.payload.get("safe_review") or {}
    title = "New role version" if review.get("base_version") else "Define a role"
    return title, (
        f"{review.get('requester_label') or 'A session'} → {review.get('name') or '?'} "
        f"v{review.get('version') or '?'} in {review.get('org_name') or review.get('org') or '?'}")


def matches(request: Mapping[str, Any], current: Mapping[str, Any] | None) -> bool:
    """Whether *current* is the definition *request* asked for."""
    if not current or current.get("version") != request.get("version"):
        return False
    if current.get("claim_requires") != request.get("claim_requires"):
        return False
    if request.get("claim_requires") == "admin-ack" \
            and current.get("approver_threshold") != request.get("approver_threshold"):
        return False
    return set(request.get("scope_set") or ()) <= set(current.get("scope_set") or ())


class OrgRoleDefineDesk:
    """Reads a granted role definition back from this machine's ledger."""

    def __init__(self, *, approvals: Any = None,
                 current_role: Callable[[str, str], dict | None] = _current_role) -> None:
        self.approvals = approvals
        self._current_role = current_role

    def _state(self, status: ApprovalStatus) -> tuple[str | None, dict | None]:
        request = status.request.payload.get("request") or {}
        current = self._current_role(request.get("slug"), request.get("name"))
        if matches(request, current):
            return DEFINED, current
        if current and current.get("version", 0) >= request.get("version", 0):
            return SUPERSEDED, current
        return None, current

    def operator_result(self, status: ApprovalStatus) -> dict | None:
        resolution = status.resolution
        if resolution is not None and resolution.payload.get("outcome") != "granted":
            return None
        state, _current = self._state(status)
        if resolution is None:
            # Undecided: the role was defined since (this request's ceremony
            # ran but its Grant was not recorded, or someone else signed the
            # version): the dialog must not sign again.
            return {"state": state} if state else None
        return {"state": state or AWAITING}

    def requester_result(self, status: ApprovalStatus) -> dict | None:
        resolution = status.resolution
        if resolution is None or resolution.payload.get("outcome") != "granted":
            return None
        state, current = self._state(status)
        request = status.request.payload.get("request") or {}
        if state == DEFINED:
            return {"approved": True, "execution": {
                "ok": True, "org": request.get("slug"), "name": request.get("name"),
                "version": current["version"], "event_id": current.get("event_id"),
                "scope_set": current["scope_set"], "claim_requires": current["claim_requires"],
                "approver_threshold": current.get("approver_threshold")}}
        if state == SUPERSEDED:
            return {"approved": True, "execution": {
                "ok": False, "error": (
                    f"{request.get('name')!r} reached version {current['version']} with a "
                    "different definition; this request's version was not signed")}}
        return None


def build_http_adapter(desk: OrgRoleDefineDesk) -> ApprovalHttpKindAdapter:
    def project_request(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        request = payload.get("request")
        if not isinstance(request, Mapping):
            raise RuntimeError("org_role_define request is unavailable")
        return {k: request[k] for k in ("slug", "name", "version", "scope_set", "claim_requires",
                                        "approver_threshold") if k in request}

    def map_decision(body: Mapping[str, Any]) -> CanonicalLegacyDecision:
        # The ceremony runs in the operator's dialog; only a decline can be
        # expressed without it.
        if body == {"approved": False}:
            return CanonicalLegacyDecision("declined", {})
        raise ApprovalHttpBridgeError("invalid_decision")

    return ApprovalHttpKindAdapter(kind=KIND, request_projector=project_request,
                                   result_projector=desk.requester_result,
                                   legacy_decision_mapper=map_decision)


__all__ = [
    "APPLICATION_SCOPE", "AWAITING", "CLAIM_REQUIRES", "CONSUMER_ID", "DEFINED", "KIND",
    "MAX_THRESHOLD", "OrgRoleDefineDesk", "RENDERER_ID", "SUPERSEDED", "build_approval_runtime",
    "build_http_adapter", "inbox_text", "lost_scopes", "matches", "member_baseline",
]
