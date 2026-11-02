"""Settings-native ``serve_publish``: an agent session asks to publish a serve
link; the operator approves it.

A session may create and control the serve links that target itself with its
own bearer (network_routes, 316085c34). The acts that make something reachable
from outside, or change what a public name points at, now wait for the
operator (operator, 2026-10-16: "a central approval going for these actions so
a session can initiate the action but I get to approve it"):

- REQUIRES APPROVAL: creating a link (reserve + bind + activate); pointing an
  existing link at a different target (another session, or another port);
  any change that widens a link's access mode (personal < oidc < public).
- NO APPROVAL, for a link already bound to the session itself: refresh,
  check, status, pause and release, unbinding, re-activating, and narrowing
  access. The operator's own global authority path is unchanged.

The route (network_routes._reserve_for_session / put_service_target) proves
the session's port is live, then opens the approval here; the requester gets
202 with the approval id and polls GET /api/approvals/<id>?wait= through the
bridge, as every other session-requested kind does.

- The frozen request is exactly what the operator reviewed: hostname, port,
  access mode, requesting session, and the link's CURRENT target (if any).
  One open approval exists per exact request: a session re-asking while one
  is pending converges on it; after a decline a new request may be opened.
- Applied once, on the accepting machine only (the session's container is
  only inspectable there), when the Grant reaches it: the machine-homed
  ``autonomy.machine.serve-publish`` row is claimed before the write and
  completed after. A claim left by a stopped process becomes ``unknown`` and
  is not retried; the session asks again. If the link no longer points where
  it did when reviewed, the Grant fails instead of re-pointing something the
  operator did not see.
- Operator-session authority: grant and decline carry ``{}``.

Mirrors mailbox_central.py (planner, inbox text, journal, HTTP adapter,
coordinator); the publication engine is service_publication.py.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable

from tools.dashboard import api_auth
from tools.dashboard import service_publication as publication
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
from tools.dashboard.approval_org import settle_org
from tools.dashboard.approval_service import (
    ApprovalRequestRefused,
    ApprovalService,
    ApprovalServiceError,
    ApprovalStatus,
    canonical_session_requester_id,
)
from tools.dashboard.dashboard_access_central import (
    DashboardAccessCoordinator,
    _bounded_approval_id,
)
from tools.dashboard.mailbox_central import _requesting_session
from tools.dashboard.service_publication import ServicePublicationError
from tools.dashboard.vault_open_central import this_machine_label
from tools.graph import settings_ops
from tools.graph.schemas.serve_publish import SERVE_PUBLISH_REVISION, SERVE_PUBLISH_SET_ID

logger = logging.getLogger(__name__)

KIND = "serve_publish"
APPLICATION_SCOPE = "links"
RENDERER_ID = "approval.serve_publish.review"
CONSUMER_ID = "serve_publish.local_publication.v1"
_DESTINATION_DOMAIN = b"dashboard.links.serve-publish-destination.v1"
_REQUEST_FIELDS = {"app_label", "zone", "port", "access_mode", "org_slug", "reservation_id"}

#: Wider access is a larger rank; a change to a larger rank needs approval.
ACCESS_RANK = {"personal": 0, "oidc": 1, "public": 2}

CREATE = "create"
REPOINT = "repoint"
WIDEN = "widen"
NONE = "none"

#: Operator-facing states (review.application_result.state).
PENDING = "pending"
ELSEWHERE = "elsewhere"
AWAITING = "awaiting_publication"
APPLIED = "applied"
FAILED = "failed"
UNKNOWN = "unknown"


def result_destination_id(secret: bytes | None = None) -> str:
    """This Dashboard's opaque identity as the machine that publishes."""
    if secret is None:
        from tools.dashboard import unlock_routes
        secret = unlock_routes._session_secret()
    if not isinstance(secret, bytes) or len(secret) < 32:
        raise ValueError("Dashboard session secret is unavailable")
    digest = hmac.new(secret, _DESTINATION_DOMAIN, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


@dataclass(frozen=True, slots=True)
class PublicationPlan:
    """What publishing ``app_label`` for ``session`` would change, read from
    the organization's reservation and target rows now."""

    org: str
    session: str
    app_label: str
    zone: str | None
    port: int
    access_mode: str
    reservation_id: str
    hostname: str
    #: The link's bound target today: {session_id, port, access_mode,
    #: machine_id}, or None when the name is free or unbound.
    current: dict | None
    change: str
    #: Whether the name is reserved (a live reservation row) today.
    reserved: bool = False

    @property
    def needs_approval(self) -> bool:
        return self.change in (CREATE, REPOINT, WIDEN)

    @property
    def origin(self) -> str:
        return f"https://{self.hostname}"

    def frozen(self) -> dict:
        """The exact request the operator reviews and the Grant applies."""
        request = {
            "org": self.org, "session": self.session, "app_label": self.app_label,
            "port": self.port, "access_mode": self.access_mode,
            "reservation_id": self.reservation_id, "hostname": self.hostname,
            "change": self.change, "reserved": self.reserved,
        }
        if self.zone:
            request["zone"] = self.zone
        if self.current is not None:
            request["current_target"] = dict(self.current)
        return request


def _current_target(org: str, key: str) -> dict | None:
    member = publication._target_member_by_key(org, key)
    payload = getattr(member, "payload", None)
    if not isinstance(payload, dict):
        return None
    return {
        "kind": payload.get("kind", publication.SESSION_TARGET_KIND),
        "session_id": payload.get("session_id"),
        "machine_id": payload.get("machine_id"),
        "port": payload.get("port"),
        "access_mode": payload.get("access_mode", "public"),
    }


def _live_reservation(org: str, reservation_id: object):
    """The live reservation row under *reservation_id*, or a refusal."""
    try:
        publication.validate_reservation_key(reservation_id)
    except Exception as exc:
        raise ServicePublicationError("invalid_reservation_id", 400) from exc
    member = publication._member_by_key(org, reservation_id)
    if member is None or member.payload.get("state") == "released":
        raise ServicePublicationError("reservation_not_found", 404)
    return member


def plan_publication(
    org: str, session: str, app_label: object, zone: object, port: object,
    access_mode: object = None, *, reservation_id: str | None = None,
) -> PublicationPlan:
    """Resolve the request against the organization's rows; raises
    ServicePublicationError with the route's own codes on bad input.

    By name (``reservation_id`` None): the key is derived as reserve_origin
    derives it, so a free name can be planned. By id: the plan is the
    addressed reservation's, read from its own row; nothing is re-derived
    and the persona ledger is not consulted."""
    port = publication._validate_port(port)
    if reservation_id is not None:
        existing = _live_reservation(org, reservation_id)
        payload = existing.payload
        if app_label is not None and app_label != payload.get("app_label"):
            raise ServicePublicationError("reservation_mismatch", 400,
                                          "app_label does not name the addressed reservation")
        key, live = reservation_id, True
        app_label, zone = payload["app_label"], payload.get("zone")
        hostname = publication.reservation_hostname_from_payload(payload)
    else:
        try:
            app_label = publication.validate_app_label(app_label)
        except ValueError as exc:
            raise ServicePublicationError("invalid_app_label", 400) from exc
        if zone is not None:
            try:
                zone = publication.validate_zone(zone)
            except ValueError as exc:
                raise ServicePublicationError("zone_invalid", 400, str(exc)) from exc
            if publication.active_zone(org, zone) is None:
                raise ServicePublicationError("zone_not_claimed", 409)
        persona_pub, display_name = publication._persona_for_org(org)
        if zone is not None:
            key = publication.zone_reservation_key(zone, app_label)
        else:
            key = publication.reservation_key(persona_pub, app_label)
        existing = publication._member_by_key(org, key)
        live = existing is not None and existing.payload.get("state") != "released"
        if live:
            hostname = publication.reservation_hostname_from_payload(existing.payload)
        elif zone is not None:
            hostname = f"{app_label}.{zone}"
        else:
            label = publication.bound_persona_label(org, persona_pub) \
                or publication.normalize_persona_label(display_name, persona_pub)
            hostname = f"{app_label}.{label}.{publication.SERVE_BASE_DOMAIN}"
    current = _current_target(org, key) if live else None
    if access_mode is None:
        if current is not None:
            access_mode = current["access_mode"]
        else:
            from tools.dashboard import service_auth
            access_mode = service_auth.configuration(org)["default_access"]
    if access_mode not in ACCESS_RANK:
        raise ServicePublicationError("invalid_access_mode", 400)
    if current is None:
        change = CREATE
    elif (current["kind"] != publication.SESSION_TARGET_KIND
            or current["session_id"] != session
            or current["machine_id"] != publication._read_local_machine_id()
            or current["port"] != port):
        change = REPOINT
    elif ACCESS_RANK[access_mode] > ACCESS_RANK[current["access_mode"]]:
        change = WIDEN
    else:
        change = NONE
    return PublicationPlan(org=org, session=session, app_label=app_label, zone=zone,
                           port=port, access_mode=str(access_mode), reservation_id=key,
                           hostname=hostname, current=current, change=change, reserved=live)


def plan_for_reservation(
    org: str, session: str, reservation_id: object, port: object, access_mode: object = None,
) -> PublicationPlan:
    """The plan for re-binding the addressed reservation (PUT service-targets)."""
    return plan_publication(org, session, None, None, port, access_mode,
                            reservation_id=str(reservation_id))


def _plan_frozen(plan: Callable[..., PublicationPlan], request: Mapping[str, Any]) -> PublicationPlan:
    """Plan the frozen request as it stands now: against its key while that
    reservation is live, by name once the name must be reserved first."""
    org, key = request["org"], request["reservation_id"]
    member = publication._member_by_key(org, key)
    if member is not None and member.payload.get("state") != "released":
        return plan(org, request["session"], request["app_label"], None, request["port"],
                    request["access_mode"], reservation_id=key)
    return plan(org, request["session"], request["app_label"], request.get("zone"),
                request["port"], request["access_mode"])


#: The approval's title for each change, as the operator wrote them.
TITLES = {"create": "Publish a link", "repoint": "Re-point a link", "widen": "Widen access to a link"}


def title_for(change: Any) -> str:
    return TITLES.get(change, TITLES["create"])


def _describe(plan: PublicationPlan, label: str) -> str:
    text = (f"{label} wants to publish {plan.origin} to its port {plan.port} "
            f"({plan.access_mode}).")
    current = plan.current
    if current is not None:
        where = current.get("session_id") or current.get("kind") or "another target"
        text += f" It currently points at {where}, port {current.get('port')} ({current.get('access_mode')})."
    elif plan.reserved:
        text += " The name is reserved but bound to nothing."
    return text


def build_request_planner(
    *,
    destination_resolver: Callable[[], str] = result_destination_id,
    machine_label: Callable[[], str] = this_machine_label,
    plan: Callable[..., PublicationPlan] = plan_publication,
):
    def planner(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
        try:
            return _plan(context, body)
        except ApprovalRequestRefused:
            raise
        except ServicePublicationError as exc:
            raise ApprovalRequestRefused(exc.detail or exc.code) from None
        except ValueError as exc:
            raise ApprovalRequestRefused(str(exc)) from None

    def _plan(context: ApprovalPlanningContext, body: Mapping[str, Any]) -> ApprovalRequestPlan:
        if not isinstance(body, Mapping) or not {"app_label", "port"} <= set(body) <= _REQUEST_FIELDS:
            raise ValueError("serve_publish carries app_label and port, optionally zone, "
                             "access_mode and org_slug")
        session = _requesting_session(context)
        org, body = settle_org(context, body)
        resolved = plan(org, session, body.get("app_label"), body.get("zone"),
                        body.get("port"), body.get("access_mode"),
                        reservation_id=body.get("reservation_id"))
        if not resolved.needs_approval:
            raise ValueError("this change needs no approval; the session may make it directly")
        destination = destination_resolver()
        if not isinstance(destination, str) or len(destination) != 43:
            raise ValueError("this Dashboard cannot publish right now")
        machine = machine_label()
        label = context.requester_ref.get("label") or session
        frozen = resolved.frozen()
        review = {
            "title": title_for(resolved.change),
            "detail": _describe(resolved, label),
            "requester_label": label,
            "machine_label": machine,
            **{k: v for k, v in frozen.items() if k != "reservation_id"},
            "origin": resolved.origin,
        }
        return ApprovalRequestPlan(
            subject_ref=f"serve-publish:{context.approval_id}",
            safe_review=review,
            request=frozen,
            staged={"result_destination_id": destination, "machine_label": machine},
        )

    return planner


def _validate_decision(_context, _request, decision, _is_grant) -> dict[str, Any]:
    # Operator-session authority: the decision itself carries nothing.
    if decision:
        raise ValueError("serve_publish decisions carry no payload")
    return {}


def build_approval_runtime(**planner_options) -> ApprovalKindRuntime:
    return ApprovalKindRuntime(
        request_planner=build_request_planner(**planner_options),
        decision_validator=_validate_decision,
        resolution_consumer_id=CONSUMER_ID,
        result_ref_builder=lambda approval_id, _request, _decision: f"serve-publish:{approval_id}",
    )


def inbox_text(status: ApprovalStatus) -> tuple[str, str | None]:
    """The inbox's title and summary for one approval of this kind."""
    review = status.request.payload.get("safe_review") or {}
    return title_for(review.get("change")), (
        f"{review.get('requester_label') or 'A session'} → {review.get('origin') or '?'} "
        f"(port {review.get('port') or '?'}, {review.get('access_mode') or '?'})")


def _journal(approval_id: str) -> dict | None:
    row = settings_ops.read_set_key(SERVE_PUBLISH_SET_ID, approval_id, org="machine", peers=[])
    payload = (row or {}).get("payload")
    return dict(payload) if isinstance(payload, dict) else None


def _record(approval_id: str, payload: dict) -> None:
    settings_ops.write_by_key(SERVE_PUBLISH_SET_ID, SERVE_PUBLISH_REVISION, approval_id,
                              {k: v for k, v in payload.items() if v is not None},
                              org="machine")


async def _publish(request: Mapping[str, Any]) -> dict:
    """Bind and activate exactly the frozen request, under its frozen key;
    the name is reserved first only when no live reservation holds it."""
    org, session, key = request["org"], request["session"], request["reservation_id"]
    await publication._validated_live_target(org, session, request["port"])
    member = publication._member_by_key(org, key)
    if member is not None and member.payload.get("state") != "released":
        reservation = publication.reservation_projection(key, member.payload)
    else:
        reservation, _created = publication.reserve_origin(org, request["app_label"],
                                                           request.get("zone"))
        if reservation["reservation_id"] != key:
            raise ServicePublicationError(
                "reservation_mismatch", 409,
                "the name now reserves under a different key than was reviewed")
    target, _bound = await publication.bind_service_target(
        org, key, session, request["port"], access_mode=request["access_mode"])
    if reservation.get("state") != "active":
        reservation, _changed = publication.transition_reservation(org, key, "active")
    return {"reservation": reservation, "target": target}


def _reconcile_serving(org: str) -> None:
    """The route schedules the connector reconcile as a background task; here
    there is no event loop to keep one on, so a daemon thread carries it."""
    from tools.dashboard.link_serving_supervisor import reconcile_after_publication
    threading.Thread(target=reconcile_after_publication, args=(org,), daemon=True).start()


class ServePublishDesk:
    """Opens the approval for a session's request, and applies a granted one
    once, on the machine that accepted it."""

    _lock = threading.Lock()
    # Publications running in this process; a "claimed" row not in flight
    # here was left by a stopped process.
    _inflight: set = set()

    def __init__(
        self,
        *,
        approvals: ApprovalService,
        destination_resolver: Callable[[], str] = result_destination_id,
        plan: Callable[..., PublicationPlan] = plan_publication,
        publish: Callable[[Mapping[str, Any]], Any] = _publish,
        after_publish: Callable[[str], None] = _reconcile_serving,
        journal: Callable[[str], dict | None] = _journal,
        record: Callable[[str, dict], None] = _record,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.approvals = approvals
        self._destination_resolver = destination_resolver
        self._plan = plan
        self._publish = publish
        self._after_publish = after_publish
        self._journal = journal
        self._record = record
        self._clock = clock

    # ── the request ──

    def open(self, principal: api_auth.ApiPrincipal, body: Mapping[str, Any]) -> str:
        """The approval id for this exact request: the one already open for
        it, else a new one. Raises ApprovalServiceError as the service does."""
        requester_id = canonical_session_requester_id(principal)
        org = principal.org or body.get("org_slug")
        frozen = self._plan(org, principal.subject, body.get("app_label"), body.get("zone"),
                            body.get("port"), body.get("access_mode"),
                            reservation_id=body.get("reservation_id")).frozen()
        for status in self.approvals.list_statuses():
            payload = status.request.payload
            if (payload.get("kind") == KIND and status.resolution is None
                    and (payload.get("requester_ref") or {}).get("id") == requester_id
                    and payload.get("request") == frozen):
                return status.request.approval_id
        return self.approvals.create_from_principal(KIND, principal, dict(body)).approval_id

    # ── the state ──

    def _here(self, payload: Mapping[str, Any]) -> bool:
        staged = payload.get("staged")
        destination = staged.get("result_destination_id") if isinstance(staged, Mapping) else None
        try:
            ours = self._destination_resolver()
        except Exception:
            return False
        return isinstance(destination, str) and hmac.compare_digest(destination, ours)

    def state(self, status: ApprovalStatus) -> tuple[str, dict]:
        payload = status.request.payload
        if payload.get("kind") != KIND:
            raise ValueError("not a serve_publish approval")
        resolution = status.resolution
        if resolution is None:
            # Any of the operator's dashboards decides; the session's machine publishes.
            return PENDING, {}
        if resolution.payload.get("outcome") != "granted":
            return str(resolution.payload.get("outcome")), {}
        if not self._here(payload):
            return ELSEWHERE, {}
        row = self._journal(status.request.approval_id)
        if row is not None and row.get("state") in (APPLIED, FAILED, UNKNOWN):
            return row["state"], row
        return AWAITING, row or {}

    def operator_result(self, status: ApprovalStatus) -> dict:
        state, row = self.state(status)
        result: dict[str, Any] = {
            "state": state,
            "machine_label": (status.request.payload.get("staged") or {}).get("machine_label") or "",
        }
        if row.get("error"):
            result["reason"] = str(row["error"])[:500]
        if state == APPLIED and isinstance(row.get("result"), dict):
            result["origin"] = (row["result"].get("reservation") or {}).get("origin", "")
        return result

    def requester_result(self, status: ApprovalStatus) -> dict | None:
        state, row = self.state(status)
        if state == APPLIED:
            return {"approved": True, "execution": {"ok": True, **(row.get("result") or {})}}
        if state in (FAILED, UNKNOWN):
            return {"approved": True, "execution": {"ok": False, "error": row.get("error") or state}}
        return None

    # ── the publication ──

    def materialize(self, status: ApprovalStatus) -> bool:
        payload = status.request.payload
        resolution = status.resolution
        if payload.get("kind") != KIND or resolution is None \
                or resolution.payload.get("outcome") != "granted" or not self._here(payload):
            return False
        approval_id = status.request.approval_id
        request = payload["request"]
        with self._lock:
            if approval_id in self._inflight:
                return True
            existing = self._journal(approval_id)
            if existing is not None:
                if existing.get("state") == "claimed":
                    # The process stopped between the claim and the outcome.
                    # The session asks again; nothing is retried here.
                    self._record(approval_id, {**existing, "state": UNKNOWN,
                                               "finished_at": self._clock(),
                                               "error": "publishing was interrupted; "
                                                        "ask again"})
                return True
            self._record(approval_id, {"state": "claimed", "claimed_at": self._clock()})
            self._inflight.add(approval_id)
        outcome: dict[str, Any]
        try:
            now = _plan_frozen(self._plan, request)
            if now.reservation_id != request["reservation_id"] \
                    or now.current != request.get("current_target"):
                raise ServicePublicationError(
                    "link_changed", 409,
                    "the link no longer points where it did when it was reviewed")
            result = asyncio.run(self._publish(request))
            outcome = {"state": APPLIED, "result": result}
        except ServicePublicationError as exc:
            outcome = {"state": FAILED, "error": exc.detail or exc.code}
        except Exception as exc:  # never leave a claim without an outcome
            logger.warning("serve_publish: %s failed (%s)", approval_id, type(exc).__name__)
            outcome = {"state": FAILED, "error": type(exc).__name__}
        with self._lock:
            try:
                claim = self._journal(approval_id) or {}
                self._record(approval_id, {**claim, **outcome, "finished_at": self._clock()})
            finally:
                self._inflight.discard(approval_id)
        if outcome["state"] == APPLIED:
            try:
                self._after_publish(request["org"])
            except Exception:
                logger.warning("serve_publish: serving reconcile not scheduled", exc_info=True)
        return True


def build_http_adapter(
    desk: ServePublishDesk,
    *,
    reconcile: Callable[[str], ApprovalStatus | None] | None = None,
) -> ApprovalHttpKindAdapter:
    def project_request(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        request = payload.get("request")
        if not isinstance(request, Mapping):
            raise RuntimeError("serve_publish request is unavailable")
        return {k: request[k] for k in ("app_label", "zone", "port", "access_mode",
                                        "hostname", "change") if k in request}

    def map_decision(body: Mapping[str, Any]) -> CanonicalLegacyDecision:
        if body == {"approved": False}:
            return CanonicalLegacyDecision("declined", {})
        if body == {"approved": True}:
            return CanonicalLegacyDecision("granted", {})
        raise ApprovalHttpBridgeError("invalid_decision")

    def project_result(status: ApprovalStatus) -> Mapping[str, Any] | None:
        if reconcile is not None:
            refreshed = reconcile(status.request.approval_id)
            if refreshed is not None:
                status = refreshed
        return desk.requester_result(status)

    return ApprovalHttpKindAdapter(kind=KIND, request_projector=project_request,
                                   result_projector=project_result,
                                   legacy_decision_mapper=map_decision)


class ServePublishCoordinator(DashboardAccessCoordinator):
    """Publishes a granted ``serve_publish`` on the accepting machine when its
    decision arrives."""

    def __init__(self, *, desk: ServePublishDesk, **kwargs) -> None:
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
    "ACCESS_RANK", "APPLICATION_SCOPE", "CONSUMER_ID", "KIND", "RENDERER_ID",
    "PublicationPlan", "ServePublishCoordinator", "ServePublishDesk",
    "build_approval_runtime", "build_http_adapter", "inbox_text",
    "plan_for_reservation", "plan_publication", "result_destination_id",
]
