"""Request identity and trusted graph scope for the dashboard API.

This module is the common authentication boundary for ``/api`` requests.  It
classifies credentials once, records the resulting principal on the ASGI
request state, and binds the graph ops context to a scope that credential is
allowed to select:

* a dashboard cookie is the local operator and may select any org;
* an org-stamped session bearer is an agent and is forced to its token org;
* a positively identified org-less host bearer is a local operator session;
* route-scoped service bearers classify only on their registered API routes;
* missing or unrecognised credentials remain compatibility traffic for now.

The middleware deliberately does not reject compatibility traffic.  Route
policy enforcement can therefore be migrated without breaking the existing
API surface, while every migrated handler already consumes the final principal
and trusted-scope representation.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum
import logging
import re
from typing import Callable
from urllib.parse import urlsplit

from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse

from tools.dashboard import cookies
from tools.dashboard.log_throttle import StateChangeLogger


logger = logging.getLogger(__name__)
# A refused caller usually keeps calling (a poller on an org-bound token, a
# stale tab). One line when a (policy, method, path) starts being refused,
# then a count once a minute — not one line per attempt.
_refusals = StateChangeLogger(
    interval_s=60.0,
    summary="api_authz_refused: {keys} distinct policy/route(s) still refused "
            "({repeats} attempt(s) in the last {interval:.0f}s)",
)


class ApiPrincipalKind(str, Enum):
    """The authenticated identity class established for an API request."""

    OPERATOR_COOKIE = "operator_cookie"
    LOCAL_SESSION = "local_session"
    ORG_SESSION = "org_session"
    #: A machine-scoped service credential (the ChatGPT MCP relay). Authenticated,
    #: but deliberately BELOW local: no organization and no dashboard authority.
    #: Produced only on the routes that credential is scoped to, so its entire
    #: reach is those routes — everywhere else the same token does not classify
    #: here and fails to authenticate.
    MCP_SERVICE = "mcp_service"
    #: An operator-approved external service credential. It classifies only
    #: when a stored exact method/path capability matches the current request.
    EXTERNAL_SERVICE = "external_service"
    COMPATIBILITY = "compatibility"
    #: A request another of THIS operator's roster machines forwarded through
    #: the remote API (remote_api): the operator acting from that machine.
    REMOTE_MACHINE = "remote_machine"
    #: A request a confirmed member of an organization forwarded through the
    #: remote API: bound to that organization, never global.
    REMOTE_MEMBER = "remote_member"


@dataclass(frozen=True, slots=True)
class ApiPrincipal:
    """Identity and authority established at the API boundary."""

    kind: ApiPrincipalKind
    subject: str | None = None
    org: str | None = None
    persona_id: str | None = None
    auth_error_status: int | None = None
    api_capabilities: tuple[tuple[str, str], ...] = ()
    application_scope: str | None = None
    resource_audience: str | None = None
    source_approval_id: str | None = None

    @property
    def authenticated(self) -> bool:
        return self.kind is not ApiPrincipalKind.COMPATIBILITY

    @property
    def global_authority(self) -> bool:
        return self.kind in {
            ApiPrincipalKind.OPERATOR_COOKIE,
            ApiPrincipalKind.LOCAL_SESSION,
            ApiPrincipalKind.REMOTE_MACHINE,
        }

    @property
    def org_bound(self) -> bool:
        return self.kind in (ApiPrincipalKind.ORG_SESSION, ApiPrincipalKind.REMOTE_MEMBER)

    def allows_api(self, method: str, path: str) -> bool:
        """Whether a scoped external principal allows this exact API call."""
        return (method.upper(), path) in self.api_capabilities


COMPATIBILITY_PRINCIPAL = ApiPrincipal(ApiPrincipalKind.COMPATIBILITY)


def principal_from_request(request: Request) -> ApiPrincipal:
    """Return the middleware-established API principal.

    The fallback keeps direct handler unit tests and non-HTTP callers honest:
    absence means compatibility traffic, never implicit operator authority.
    """

    return getattr(request.state, "api_principal", COMPATIBILITY_PRINCIPAL)


def organization_scope_from_request(request: Request) -> str | None:
    """Return the middleware-approved organization for this API request.

    This is the trusted scope to pass into organization-homed Settings calls.
    For an organization session it always comes from the bearer, even when the
    caller supplies a conflicting ``X-Graph-Org`` header.  For a dashboard
    operator or local host session it is the explicit organization selection,
    when one was supplied.  ``None`` means that no organization was selected;
    handlers whose data requires an organization should reject that request.

    Route handlers must use this helper instead of re-parsing headers, query
    parameters, or request bodies.  Those values are inputs to the identity
    middleware, not independent sources of authority.

    A session goes on running when the person leaves its organization. Asking
    for notes and whatever else lies in that store, it is told so
    (``OrganizationLeft``, which the application answers with a 409), instead
    of each route failing in its own way on the missing file.
    """

    org = getattr(request.state, "api_organization", None)
    if org and request.scope.get("path", "").startswith("/api/graph/") and principal_from_request(request).org_bound:
        from tools.graph.db import refuse_left

        refuse_left(org)
    return org


def caller_org_scope_hides(request: Request, resource_org: str | None) -> bool:
    """Standard org-scoped-resource visibility check: True when this caller must
    NOT see a resource owned by ``resource_org``.

    The canonical predicate for any ``/api`` resource that carries an owning org
    (a design, a session, …). Invariant 1: the token's org is authoritative and
    un-widenable, so an org-bound caller (an org session bearer) sees only its
    own org; a resource whose org is unresolvable (``None``) is hidden from it,
    since an org caller cannot distinguish that from cross-org. A global-authority
    caller (the operator cookie or a local host token) sees every org.

    Authentication is a separate gate (:func:`require_authenticated_api_caller`
    or the default-deny wrap); this only decides org visibility for an already
    authenticated caller, and never judges compatibility traffic (which the gate
    governs) — a compatibility principal is not org-bound, so this returns False.

    Callers return their route-native not-found (404) when this is True, so a
    cross-org resource is byte-indistinguishable from a nonexistent one — a 403
    would confirm the resource exists in another org.
    """
    principal = principal_from_request(request)
    if not principal.org_bound:
        return False
    return not (resource_org and principal.org and resource_org == principal.org)


def settings_scope_from_request(request: Request) -> object:
    """The org scope for an organization-homed Settings call.

    Exactly :func:`organization_scope_from_request`, except that when no org is
    selected it returns the ``CALLER_ORG`` sentinel instead of ``None``. A
    Settings public-API call must be scoped (auto-cfb8u); ``None`` would land
    the row in the scopeless DB while header-carrying readers see nothing
    (graph://53f7412f-51e). The sentinel opts the call into the env-cascade
    resolver (per-request contextvar → ``GRAPH_ORG`` → scopeless default),
    which is the correct default for a caller that named no org.

    This is the common-core replacement for the former per-module
    ``_settings_caller_org``; a handler must call this, never re-derive the org
    from headers.
    """
    from tools.graph import settings_ops
    return organization_scope_from_request(request) or settings_ops.CALLER_ORG


def resolve_scoped_org(
    requested_org: str | None, *, request: Request,
) -> tuple[object | None, JSONResponse | None]:
    """Resolve the org a cross-org-sensitive route acts on, refusing a widening.

    The network/sign-key pattern (auto-h4kzx, invariant 1). An org-bound caller
    (an org session bearer) IS its org: an explicit ``requested_org`` (``?org=``
    or a body field) is honored only when it names that same org; any other
    value is a cross-org attempt and returns ``(None, 403)`` — nothing the
    request carries can widen the token. A caller with no org-bound token is the
    local operator, who holds every org's key: its ``requested_org`` is a
    SELECTION of which org to act on, not an escalation, defaulting to the
    ``CALLER_ORG`` env-cascade sentinel when absent.

    Returns ``(org, None)`` on success or ``(None, JSONResponse)`` (403) on a
    cross-org attempt — so a route can ``org, refusal = resolve_scoped_org(...)``
    and return ``refusal`` if set. This is the common-core replacement for the
    former per-module ``_scoped_org``; the scope comes from the middleware-
    established principal, never from a re-read of the header here.
    """
    principal = principal_from_request(request)
    if principal.org_bound:
        if requested_org and requested_org != principal.org:
            return None, JSONResponse(
                {"error": "cross-org access to another org's resource is not "
                          "permitted"},
                status_code=403,
            )
        return principal.org, None
    from tools.graph import settings_ops
    return (requested_org or settings_ops.CALLER_ORG), None


def require_authenticated_api_caller(request: Request) -> JSONResponse | None:
    """Refuse an API caller that presents no credential at all.

    Invariant 4 of the org-scope lockdown (graph://f42db05f-7ca): "Every
    registered ``/api`` route rejects a no-credential request unless on an
    explicit public allowlist."  A CREDENTIAL, not the operator's — which is
    the distinction this function exists to make.

    Use this, not :func:`require_global_api_authority`, on a surface every
    authenticated caller legitimately uses.  An earlier guard on the generic
    Settings readers demanded global authority and 401'd every agent on the
    fleet, because agents read Settings constantly as normal operation and
    hold an ORG bearer, never the operator's.  "Only the operator reads
    arbitrary Settings" was simply false.

    What the caller may then READ is a separate question answered elsewhere:
    the token forces the org (invariant 1), and a schema's ``@home`` plus its
    ``@publication_band`` decide whether a row is reachable at all — six
    secret-bearing sets are pinned ``max=raw`` and so are structurally never
    read-through-able.  That is why this guard needs no list of secret sets:
    a new one is protected by declaring its band, not by someone remembering
    to edit a constant here.

    ``None`` means authorized.  Only compatibility traffic is refused, with
    401; every authenticated principal passes, including an org-bound one.

    Like the global guard, this stands down while the human gate is
    deliberately open — refusing a caller the gate has just admitted
    contradicts it, and the gate is what decides whether this dashboard is
    open at all.
    """
    principal = principal_from_request(request)
    if principal.authenticated:
        return None
    from tools.dashboard import unlock_routes
    if not unlock_routes.gate_enforced():
        return None
    _refusals.emit(
        logger, logging.WARNING,
        ("authenticated", request.method, request.url.path), "refused",
        "api_authz_refused policy=authenticated method=%s path=%s",
        request.method, request.url.path,
    )
    return JSONResponse({"error": "authentication required"}, status_code=401)


def require_global_api_authority(request: Request) -> JSONResponse | None:
    """Refuse an API caller that lacks global operator authority.

    This is the final route-level guard for operations that belong to the
    local operator rather than to any organization.  It consumes only the
    identity established by :class:`ApiIdentityMiddleware`: handlers must not
    re-parse cookies, bearers, or caller-controlled organization selectors.

    ``None`` means authorized.  Compatibility traffic receives 401;
    authenticated organization sessions receive 403.  The distinction lets a
    legitimate agent see that its credential is valid but deliberately too
    narrow, while missing or unrecognized credentials gain no authority.

    One exception, and it is not a weakening.  While
    :func:`~tools.dashboard.unlock_routes.gate_enforced` is false —
    ``DASHBOARD_AUTH`` set to a disabling value, or nothing enrolled yet —
    :class:`~tools.dashboard.unlock_routes.HumanGateMiddleware` admits the
    browser WITHOUT a session cookie.  The operator's own requests then arrive
    as compatibility traffic, and refusing them here would contradict the gate
    that just let them in.  Refusing also protects nothing: the gate is open,
    so the same browser reaches the underlying stores through every ungated
    route regardless.

    Both halves are states a real deployment sits in.  The switch is the
    recovery path for a dashboard whose unlock is broken, and a guard that
    fails there fails exactly when it is being relied on.  Unenrolled is every
    dashboard that has not set up a passkey — including one that never will.

    It applies to compatibility traffic ONLY.  An org-bound agent is positively
    identified and deliberately narrow; the state of the HUMAN gate says nothing
    about it, so its 403 stands.
    """

    principal = principal_from_request(request)
    if principal.global_authority:
        return None
    if principal.org_bound:
        _refusals.emit(
            logger, logging.WARNING,
            ("global_operator", request.method, request.url.path, principal.org),
            "refused",
            "api_authz_refused policy=global_operator method=%s path=%s "
            "caller=%s caller_org=%s",
            request.method,
            request.url.path,
            principal.subject,
            principal.org,
        )
        return JSONResponse(
            {"error": "global operator authority required"},
            status_code=403,
        )
    # Imported here, not at module scope: unlock_routes pulls in the identity
    # and network route modules, which import this one back.
    from tools.dashboard import unlock_routes
    if not unlock_routes.gate_enforced():
        return None
    return JSONResponse({"error": "authentication required"}, status_code=401)


def sees_private_groups(request: Request) -> bool:
    """Whether this caller may be told anything derived from this
    dashboard's private view of an organization: the member's private
    groups, their workspaces, secrets and definitions
    (graph://912cc9da-fb3; coordinator ruling Q3, 2026-11-02).

    Only the member does: the operator, or the member's own host session
    (global authority). An organization session is an ordinary session of
    the organization, not a member of any group (attacker class D, in
    scope by the operator 2026-11-01), so it is told nothing of a private
    group, not even that one exists."""
    return principal_from_request(request).global_authority


def launching_workspace(request: Request) -> str | None:
    """The workspace an organization session caller was launched from
    (``tmux_sessions.project``), or None for any other caller."""
    principal = principal_from_request(request)
    if principal.kind is not ApiPrincipalKind.ORG_SESSION or not principal.subject:
        return None
    from tools.dashboard.dao import dashboard_db
    try:
        row = dashboard_db.get_session(principal.subject)
    except Exception:  # noqa: BLE001 — no record: no launching workspace
        return None
    return (row or {}).get("project") or None


def workspace_group(workspace_id: str | None) -> str | None:
    """The private group workspace *workspace_id* lives in, as this
    dashboard composes it, or None (an organization workspace, or none)."""
    if not workspace_id:
        return None
    from agents import workspace_settings
    try:
        workspace = workspace_settings.load_workspaces().get(workspace_id)
    except Exception:  # noqa: BLE001 — no workspace: no group
        return None
    return getattr(workspace, "audience", None)


def launching_group(request: Request) -> str | None:
    """The private group an organization session caller's launching
    workspace lives in: the one group whose secrets its launch carries and
    whose primer it reads, so the one it may name (ruling Q3)."""
    return workspace_group(launching_workspace(request))


def may_start(request: Request | None, workspace) -> bool:
    """Whether the caller of *request* may start *workspace*. Every route that
    starts a workspace asks this, or :func:`may_start_again`, and answers a
    refusal as it answers a name that does not exist."""
    return _admitted(request, getattr(workspace, "audience", None))


def may_start_again(request: Request | None, session: dict | None) -> bool:
    """:func:`may_start` for the workspace that *session*, a row, ran in."""
    project = (session or {}).get("project")
    if not _admitted(request, workspace_group(project)):
        return False
    # Two organizations with a workspace of that id: the look above knows
    # neither, so its own organization's is asked too.
    try:
        workspace = workspace_of(session) if project else None
    except Exception:  # noqa: BLE001
        # Whose it is can't be told now, and a moment later it can: only the
        # operator, who may start every one, is let through.
        return request is not None and principal_from_request(request).global_authority
    return may_start(request, workspace)


class WorkspaceUnread(RuntimeError):
    """A session's workspace can't be read just now, which says nothing about
    whether it is here: wait, or say so, and never call it gone."""

    def __init__(self) -> None:
        super().__init__("Its workspace can't be read just now. Try again in a moment.")


def workspace_of(session: dict):
    """The workspace that *session*, a row, ran in, in its own organization,
    or None when it isn't here. Another organization can have one of the same
    id, so the organization it was first launched for is asked, never a guess.
    That one is here as long as its store is (a person's own space always);
    :class:`WorkspaceUnread` when the store is here and can't be read."""
    from agents import workspace_settings
    from tools.dashboard.dao import auth_db, dashboard_db
    from tools.graph import org_ops

    project = session.get("project") or ""
    org = ((dashboard_db.launch_choices(session) or {}).get("workspace_org")
           or auth_db.first_org_for_session(session.get("tmux_name") or ""))
    try:
        if org and org != "personal" and not org_ops.store_is_here(org):
            return None  # it has left this computer, and another one's isn't it
        return workspace_settings.get_workspace(project, **({"org": org} if org else {}))
    except KeyError:
        return None
    except (*org_ops.STORE_UNREAD, workspace_settings.TrustUnknown) as exc:
        raise WorkspaceUnread from exc


def _admitted(request: Request | None, group_id: str | None) -> bool:
    """The rule itself: a private group's workspace is for the operator and for
    sessions of that group's own workspaces; for the server's own runs, which
    have no request, it is never."""
    return group_id is None or (request is not None and (
        principal_from_request(request).global_authority or launching_group(request) == group_id))


BearerAuthenticator = Callable[[Request], tuple[tuple[str, str | None] | None, object | None]]
CookieVerifier = Callable[[str | None], dict | None]
#: Resolves a machine-scoped service credential to its principal, or ``None`` if
#: the request is not a valid service call. The implementation owns the route
#: scoping: it returns a principal ONLY on the routes the credential is allowed
#: to reach, so a service token classifies as authenticated only there.
ServiceAuthenticator = Callable[[Request], "ApiPrincipal | None"]


def _address(netloc: str) -> str:
    """Name and port as a browser writes them: lower case, no usual port."""
    netloc = netloc.strip().lower()
    for port in (":443", ":80"):
        netloc = netloc.removesuffix(port)
    return netloc


def sent_from_own_address(headers) -> bool:
    """Was this sent by a page of the dashboard's own address, name and port?

    A browser says it in ``Sec-Fetch-Site``, which no page and no proxy on the
    way sets. Without it ``Origin`` decides: it must name the Host asked for,
    or the one the gateway in front was asked for. A browser sends one of the
    two with everything that changes something, so neither means it is no
    browser: ``graph session-auth`` and its cookie file.
    """
    said = (headers.get("sec-fetch-site") or "").strip().lower()
    if said:
        return said in ("same-origin", "none")
    origin = headers.get("origin")
    if not origin:
        return True
    asked = {_address(headers.get("host") or ""),
             _address((headers.get("x-forwarded-host") or "").split(",")[0])} - {""}
    return _address(urlsplit(origin).netloc) in asked


def _needs_own_address(scope, headers) -> bool:
    """What a sign-in counts for only from the dashboard's own address: all
    that changes something, live connections, and the API. Opening a page or a
    file by a link from anywhere is none of these."""
    if scope["type"] == "websocket" or scope["method"] not in ("GET", "HEAD", "OPTIONS"):
        return True
    return scope.get("path", "").startswith("/api/") \
        and (headers.get("sec-fetch-mode") or "").strip().lower() != "navigate"


def _not_this_sessions(own: str | None, asked: str) -> str:
    """What a caller bound to *own* is told when it asks for *asked*. Its own
    organization by its name; the other only as it was asked for, since a name
    would say that it is on this computer."""
    from tools.dashboard.org_identity import PERSONAL_SLUG, resolve_org_identity

    def space(slug: str | None, name: str) -> str:
        return "your own space" if slug == PERSONAL_SLUG else name

    name = own or "another organization"
    if own and own != PERSONAL_SLUG:
        try:
            name = str(resolve_org_identity(own).get("name") or own)
        except Exception:  # noqa: BLE001 — the refusal stands without the name
            pass
    here = space(own, name)
    there = space(asked, asked if re.fullmatch(r"[\w.-]{1,64}", asked) else "that organization")
    return f"This session belongs to {here}, not to {there}. Start a session in {there} for this."


class ApiIdentityMiddleware:
    """Classify API callers and bind their trusted graph scope.

    Valid bearer credentials take precedence over cookies so an org-bound
    agent cannot gain the cookie's wider authority when both happen to be
    present.  Invalid or non-session bearers may still belong to a delegated
    endpoint (for example MCP), so this compatibility stage records the failed
    primary-auth result and lets the endpoint-specific verifier decide.
    """

    def __init__(
        self,
        app,
        *,
        authenticate_bearer: BearerAuthenticator,
        verify_cookie: CookieVerifier,
        cookie_name: str,
        authenticate_service: ServiceAuthenticator | None = None,
    ):
        self.app = app
        self.authenticate_bearer = authenticate_bearer
        self.verify_cookie = verify_cookie
        self.cookie_name = cookie_name
        self.authenticate_service = authenticate_service

    def _signed_in_elsewhere(self, connection) -> bool:
        if sent_from_own_address(connection.headers):
            return False
        try:
            return cookies.ours(connection.headers, self.cookie_name, self.verify_cookie) is not None
        except Exception:
            return False

    async def __call__(self, scope, receive, send):
        if scope["type"] == "websocket" and self._signed_in_elsewhere(HTTPConnection(scope)):
            await send({"type": "websocket.close", "code": 4403})
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        from tools.graph import ops as graph_ops
        from tools.graph.db import FollowedOrgReadOnly

        request = Request(scope, receive=receive)
        header_org = request.headers.get("x-graph-org") or None
        principal, effective_org = self._classify(request, header_org)

        # By the cookie itself: outside /api a signed-in request is classified
        # as compatibility traffic. A session that proved itself isn't meant.
        if principal.kind in (ApiPrincipalKind.OPERATOR_COOKIE, ApiPrincipalKind.COMPATIBILITY) \
                and _needs_own_address(scope, request.headers) \
                and self._signed_in_elsewhere(request):
            logger.warning("refused %s %s: not sent from the dashboard's own address",
                           request.method, scope.get("path"))
            refusal = JSONResponse(
                {"error": "a sign-in counts only from the dashboard's own address"},
                status_code=403)
            await refusal(scope, receive, send)
            return

        if principal.org_bound and header_org and header_org != principal.org:
            # The mismatch REFUSE (auto-lbwzr / auto-h4kzx). An org-bound caller
            # PROVES org A with its bearer; a conflicting ``X-Graph-Org: B``
            # cannot widen or redirect that — the token is authoritative and
            # un-widenable — and an org caller has no legitimate reason to name
            # another org. So the conflict is a spoof attempt or a client bug,
            # refused LOUDLY rather than silently scoped to the token's org.
            # Nothing in production sends a bearer with a conflicting header:
            # the graph CLI sends the bearer alone, the operator's browser uses
            # the cookie (not org-bound), and org-scoped handlers (e.g. session
            # resume) resolve from the trusted principal + server-side facts,
            # never the header. A MATCHING or absent header is fine; a non-org
            # caller selects via the header and has no bearer org to conflict
            # with, so this never reaches it.
            refusal = JSONResponse(
                {"error": await asyncio.to_thread(_not_this_sessions, principal.org, header_org),
                 "refusal": "organization-mismatch"},
                status_code=403,
            )
            await refusal(scope, receive, send)
            return

        request_state = scope.setdefault("state", {})
        request_state["api_principal"] = principal
        request_state["api_organization"] = effective_org
        try:
            token = graph_ops.set_caller_org(effective_org)
        except FollowedOrgReadOnly as exc:
            # A followed mirror is another organization's public surface
            # (read-only, filled only by the follow loop); a request cannot be
            # scoped to it (graph://5f2f5a49-00d §10.4). Refused as the typed
            # answer it is, never an unhandled exception: a stale default or a
            # switcher offering the mirror must read the reason, not a 500.
            refusal = JSONResponse(
                {"error": f"organization {exc.slug!r} is a followed mirror "
                          "(read-only); a request cannot be scoped to it",
                 "code": "followed_org_read_only", "org": exc.slug},
                status_code=403,
            )
            await refusal(scope, receive, send)
            return
        # Everybody but the operator's own page reads as an agent. A command on
        # the host sends no credential and is compatibility traffic, so what
        # can't be told apart gets the label too. A page before its person has
        # signed in (the first set-up, or sign-in switched off) is told apart by
        # the browser's own mark on a page's request to its own dashboard.
        page = principal.kind in (
            ApiPrincipalKind.OPERATOR_COOKIE, ApiPrincipalKind.REMOTE_MACHINE) or (
            principal.kind is ApiPrincipalKind.COMPATIBILITY
            and "authorization" not in request.headers
            and request.headers.get("sec-fetch-site") == "same-origin")
        agent = request.url.path.startswith("/api/") and not page
        try:
            with graph_ops.agent_reading(agent):
                await self.app(scope, receive, send)
        finally:
            graph_ops.reset_caller_org(token)

    def _classify(
        self, request: Request, header_org: str | None,
    ) -> tuple[ApiPrincipal, str | None]:
        path = request.url.path

        # A request dispatched in-process by the remote API: the caller is the
        # one its handshake proved, set under a scope key no HTTP request can
        # carry (remote_api.SCOPE_KEY). Only decorated routes are dispatched.
        from tools.dashboard import remote_api

        caller = request.scope.get(remote_api.SCOPE_KEY)
        if caller is not None:
            if caller.kind == remote_api.FLEET and caller.org:
                # A fleet machine forwarding for an organization-bound caller
                # of its own: limited to that organization, never global
                # (decision graph://ed11c7dc-c52).
                return ApiPrincipal(ApiPrincipalKind.REMOTE_MEMBER, subject=caller.machine_pub,
                                    org=caller.org), caller.org
            if caller.kind == remote_api.FLEET:
                return ApiPrincipal(ApiPrincipalKind.REMOTE_MACHINE,
                                    subject=caller.machine_pub), header_org
            return ApiPrincipal(ApiPrincipalKind.REMOTE_MEMBER, subject=caller.machine_pub,
                                org=caller.org, persona_id=caller.persona), caller.org

        # Non-API requests keep the existing selection semantics.  The human
        # gate remains their authentication boundary.
        if not path.startswith("/api/"):
            return COMPATIBILITY_PRINCIPAL, header_org

        # A machine-scoped service credential is checked first, but the verifier
        # itself decides whether this request is on a route that credential may
        # reach — so it authenticates ONLY there and carries no org (it never
        # sets an effective scope).  Off its routes it returns None and the
        # ordinary bearer/cookie path runs, where a service token is not a valid
        # session token and so does not authenticate.
        if self.authenticate_service is not None:
            try:
                service_principal = self.authenticate_service(request)
            except Exception:
                logger.warning(
                    "API service-token classification failed; continuing "
                    "through ordinary authentication",
                    exc_info=True,
                )
                service_principal = None
            if service_principal is not None:
                # A service credential carries no organization scope: return None
                # rather than the client-supplied header, so a token holder can
                # never select a scope via X-Graph-Org.
                return service_principal, None

        authorization = request.headers.get("authorization", "")
        bearer_error_status: int | None = None
        # A session call a host service relayed from a VM (session_relay):
        # no bearer, but the session authenticator resolves it exactly as it
        # would that session's token (graph://11b8d0f1-4b0 §10.5).
        from tools.dashboard import session_relay
        relayed = session_relay.from_scope(request.scope) is not None
        if authorization or relayed:
            try:
                identity, error = self.authenticate_bearer(request)
            except Exception:
                logger.warning(
                    "API session-bearer classification failed; continuing "
                    "through compatibility authentication",
                    exc_info=True,
                )
                identity, error = None, None
            if identity is not None and error is None:
                session, org = identity
                from tools.graph.org_ops import local_persona_pub
                persona_id = local_persona_pub()
                if org is None:
                    return (
                        ApiPrincipal(ApiPrincipalKind.LOCAL_SESSION, subject=session, persona_id=persona_id),
                        header_org,
                    )
                return (
                    ApiPrincipal(
                        ApiPrincipalKind.ORG_SESSION,
                        subject=session,
                        org=org,
                        persona_id=persona_id,
                    ),
                    org,
                )
            bearer_error_status = getattr(error, "status_code", None)

        try:
            cookie_payload = cookies.ours(
                request.headers, self.cookie_name, self.verify_cookie)
        except Exception:
            logger.warning(
                "API dashboard-cookie classification failed; continuing "
                "as compatibility traffic",
                exc_info=True,
            )
            cookie_payload = None
        if cookie_payload is not None:
            from tools.graph.org_ops import local_persona_pub
            return (
                ApiPrincipal(
                    ApiPrincipalKind.OPERATOR_COOKIE,
                    subject=cookie_payload.get("sid"),
                    persona_id=local_persona_pub(),
                ),
                header_org,
            )

        # Compatibility is intentionally availability-preserving.  Until the
        # route policy inventory is complete, keep the legacy header scope for
        # callers that have no primary credential or use another endpoint's
        # delegated bearer.  They never receive authenticated authority.
        return (
            ApiPrincipal(
                ApiPrincipalKind.COMPATIBILITY,
                auth_error_status=bearer_error_status,
            ),
            header_org,
        )
