"""Remote API: a decorated dashboard route, callable on another machine
through one generic ``api`` operation (design graph://b76a496e-a2d; epic
auto-0ltyz).

A route opts in with ``@remote("fleet")``, ``@remote("org")`` or both, plus
the session rules the operator named (2026-09-30):

* ``session_field`` -- the path parameter or JSON body field holding the
  session. For an ``org`` caller, the session must exist here and belong to
  the caller's organization, else ``no-such-session``, and be the caller's
  own, else ``not-owner``: another person's session is never reached
  (session_visibility.whose), whatever the route does.
* ``check_is_runner`` -- for an ``org`` caller, this machine must have a live
  runner offer in the caller's organization, else ``runner-not-offered``.

A ``fleet`` caller (the operator's own machine) skips both.

A request names its target in ``X-Autonomy-Machine`` or the ``_machine``
query parameter. Absent, or naming this machine, the route runs here. Else
the decorated endpoint forwards ``{method, path, query, headers, body}`` as
the ``api`` op; the receiver matches the route, requires its marker and the
caller's kind, and dispatches through this app with the caller -- proved by
the handshake, never a request field -- in the ASGI scope (``SCOPE_KEY``),
where the identity middleware classifies it and the decorator enforces the
rules before the handler runs.
"""

from __future__ import annotations

import asyncio
import functools
import json
import math
import re
import logging
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode

from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Match

logger = logging.getLogger(__name__)

#: In-process only: an ASGI scope key no HTTP request can set.
SCOPE_KEY = "autonomy.remote_caller"
TARGET_HEADER = "x-autonomy-machine"
TARGET_PARAM = "_machine"
FLEET, ORG = "fleet", "org"
#: A host admitted to an organization (it holds the host role there:
#: org_authority.is_host). Its own kind of caller: every route refuses it
#: unless the route names it (auto-yhsbs.5, decision note d8214670-eb6 T5).
HOST = "host"
#: Request headers that cross; everything else stays on the caller.
REQUEST_HEADERS = ("content-type", "accept", "range")
#: Response headers that come back.
RESPONSE_HEADERS = ("content-type", "cache-control", "content-range",
                    "content-disposition", "x-worktrees")
#: What the far side reports back to the calling dashboard: the above, and
#: a dropbox item's receipt, which the caller checks before it relays it
#: (dropbox_routes._peer_file). A plain forward relays RESPONSE_HEADERS only.
CAPTURED_HEADERS = RESPONSE_HEADERS + ("x-autonomy-dropbox-id", "x-autonomy-sha256")
#: How long a forwarded request may take to START its response. The body
#: then streams for as long as the response lasts (a server-sent event
#: stream has no end of its own).
DISPATCH_TIMEOUT_S = 30.0
#: How long an app may wait for the NEXT piece of a request body that is
#: still arriving (auto-cmenl). The same budget as DISPATCH_TIMEOUT_S, applied
#: per wait: a long body that keeps arriving is never cut off; one that stops
#: for this long is refused (BODY_STALLED).
BODY_STALL_S = DISPATCH_TIMEOUT_S
#: The largest piece of a response body one reply message carries (below the
#: peer connection's 256 KiB record bound), and how many pieces wait for the
#: connection before the app is held back.
BODY_PIECE_BYTES = 192 * 1024
BODY_QUEUE_PIECES = 8
#: The largest request body a route takes unless its rule says otherwise
#: (``max_body``). A JSON route reads its body whole, so this bounds what a
#: remote caller can make this dashboard hold for one request; a route that
#: reads its body as a stream (an upload) declares ``max_body=None``.
MAX_BODY_BYTES = 180 * 1024

ROUTE_NOT_REMOTE = "route-not-remote"
SCOPE_REFUSED = "remote-scope-refused"
NO_SUCH_SESSION = "no-such-session"
#: A runtime route whose session's placement could not be read: refused,
#: never run here in its place (§7, no silent failure).
PLACEMENT_UNKNOWN = "placement-unknown"
RUNNER_NOT_OFFERED = "runner-not-offered"
NOT_OWNER = "not-owner"
BAD_REQUEST = "remote-request-malformed"
BODY_TOO_LARGE = "remote-body-too-large"
DISPATCH_TIMEOUT = "remote-dispatch-timeout"
#: The app waited for the next request-body piece longer than BODY_STALL_S
#: (auto-cmenl): the body stopped arriving.
BODY_STALLED = "remote-body-stalled"
DISPATCH_FAILED = "remote-dispatch-failed"
#: The far machine answered with one message, not a streamed response: it
#: predates streamed api replies (graph://9642ab99-bae T4).
REPLY_NOT_STREAMED = "remote-reply-not-streamed"


@dataclass(frozen=True)
class RemoteRule:
    kinds: tuple[str, ...]
    session_field: str | None = None
    check_is_runner: bool = False
    #: How a caller that addressed a session as ``name@machine`` sees the
    #: far route's reply: ``present(request, address, target, record,
    #: pieces) -> Response``. None relays it as it arrives.
    present: object = None
    #: Whether an organization-bound caller here may forward to a runner of
    #: its own organization (:func:`authorize_forward`). False keeps the
    #: route's forward to callers with global authority.
    org_bound_forward: bool = True
    #: The handler scopes everything it reads or does by the caller's
    #: organization (``caller_org_scope_hides``) and never reads a fleet
    #: caller as the operator, so an organization-scoped forward from a fleet
    #: machine may run it (decision graph://ed11c7dc-c52). Opt-in only: a
    #: route without it is the operator's, whatever else it admits. A route
    #: that also names a session (``session_field``) is checked against that
    #: session's organization in :func:`enforce`.
    org_scoped: bool = False
    #: ``guard(request) -> Response | None``, run on the CALLING machine
    #: before anything is forwarded. The decorator forwards before the
    #: handler runs, so a route whose own check must hold for a forwarded
    #: call too (the operator's same-origin mutation guard) names it here;
    #: the far side then knows the check ran where the caller is.
    forward_guard: object = None
    #: Bound on the request body in bytes (:data:`MAX_BODY_BYTES`); None for
    #: a route that reads its body as a stream and never holds it whole.
    max_body: int | None = MAX_BODY_BYTES
    #: A runtime route (graph://11b8d0f1-4b0 §10.1): for a microvm session it
    #: runs on the host whose service runs the session's VM
    #: (``tmux_route.runtime_host``), with no target named. False is a record
    #: route: it is answered here, where the session's record lives.
    runtime: bool = False
    #: ``runtime_forward(request, host) -> Response``: how a runtime route
    #: goes to its host when it also keeps something in the record here (a
    #: send's client_id). None forwards the request as it is.
    runtime_forward: object = None
    #: The route authorizes an ``org`` caller itself, against records its
    #: own process holds (a host service's session grants, auto-yhsbs.3), so
    #: :func:`enforce` applies only the kind check to it: no runner,
    #: session-record or owner lookup in a dashboard's database, which a
    #: host service does not have.
    self_authorizing: bool = False
    #: The route is the operator's and their organization's sessions', not
    #: another member's: a member gets a 404 with this text, the route's own
    #: for what isn't there. None leaves it open to members.
    missing_for_members: str | None = None


@dataclass(frozen=True)
class RemoteCaller:
    """Who the handshake proved: ``fleet`` (a roster machine of this
    operator) or ``org`` (a confirmed member persona of ``org``). A ``fleet``
    caller with an ``org`` is that machine forwarding for an
    organization-bound caller of its own (an agent's session bearer): it runs
    limited to that organization, never with the operator's authority
    (decision graph://ed11c7dc-c52)."""

    kind: str
    machine_pub: str
    persona: str | None = None
    org: str | None = None


def rule_of(endpoint) -> RemoteRule | None:
    return getattr(endpoint, "__remote__", None) if endpoint is not None else None


def _refuse(code: str, status: int, detail: str = "") -> JSONResponse:
    return JSONResponse({"error": detail or code, "refusal": code}, status_code=status)


# ── the caller's side ──────────────────────────────────────────────────────


def _local_pub() -> str | None:
    from tools.dashboard import session_presence

    local = session_presence.local_machine()
    return local.machine_pub if local else None


def _org_runner(named: str) -> dict | None:
    """A verified runner offer of another member in one of this machine's
    organizations whose serving key is *named* (full, or a unique prefix of
    8+ hex)."""
    from tools.dashboard import org_runners, org_sync_channels

    hits = []
    for slug, channel in org_sync_channels.provider()().items():
        for machine_pub, offer in org_runners._offers(slug, channel).items():
            if offer["persona_pub"] == channel.persona_pub:
                continue            # one's own computer: reached by its name in the fleet
            if machine_pub == named or (len(named) >= 8 and machine_pub.startswith(named)):
                hits.append({"org": slug, "persona_pub": offer["persona_pub"],
                             "machine_pub": machine_pub})
    return hits[0] if len(hits) == 1 else None


def resolve(named: str) -> tuple[str, object] | None:
    """Where a request naming *named* runs: None (this machine),
    ("fleet", machine_pub), ("org", runner target) or ("unknown", name)."""
    from tools.dashboard import session_control_client

    machine = session_control_client.resolve_machine(named)
    if machine is not None:
        return None if machine == _local_pub() else (FLEET, machine)
    runner = _org_runner(named)
    if runner is not None:
        return ORG, runner
    return "unknown", named


def name_run_here(address: str, rule: RemoteRule | None) -> str | None:
    """The session name a route runs with on THIS machine when its session
    field holds *address*, or None when the request goes to another machine.

    What :func:`remote`'s wrapper does with ``name@machine``, for a check made
    before it: a machine that resolves to this one, however it is written, is
    dropped and the route runs here with the bare name. A route with no *rule*
    never forwards."""
    name, _, machine = address.rpartition("@")
    if not name or not machine:
        return address
    if rule is not None and resolve(machine) is not None:
        return None
    return name


def target_of(request: Request) -> tuple[str, object] | None:
    """Where the request runs, from ``X-Autonomy-Machine`` or ``_machine``
    (see :func:`resolve`); None when it names nothing."""
    named = request.headers.get(TARGET_HEADER) or request.query_params.get(TARGET_PARAM)
    return resolve(named) if named else None


def scoped_fleet_allowed(rule: RemoteRule | None) -> bool:
    """Whether an organization-scoped forward from a fleet machine may run a
    route with *rule*: one that declared ``org_scoped`` (never a launch or
    runner route). Opt-in, so a handler that reads a fleet caller as the
    operator (the terminal, CrossTalk delivery, session create) is never
    reached this way by omission."""
    return (rule is not None and rule.org_scoped and ORG in rule.kinds
            and rule.org_bound_forward and not rule.check_is_runner)


def acting_org_for(request: Request, target: tuple[str, object]) -> str | None:
    """The organization a forward to a fleet machine is limited to: the
    caller's, when it is organization-bound; None for the operator."""
    from tools.dashboard import api_auth

    if target[0] != FLEET:
        return None
    principal = api_auth.principal_from_request(request)
    if principal.global_authority or not principal.org_bound:
        return None
    return principal.org or None


def authorize_forward(request: Request, target: tuple[str, object], *,
                      org_bound: bool = True,
                      rule: RemoteRule | None = None) -> Response | None:
    """Whether THIS caller may send the request to *target*, decided before
    anything is forwarded (auto-3s3gi). The receiver runs the route as this
    machine -- a fleet target with the operator's global authority, an org
    runner as this machine's member persona in that runner's organization --
    so the caller here must already hold that authority:

    * a fleet machine, or an unknown name: global operator authority;
    * an org runner: global authority, or an organization-bound principal of
      that runner's organization -- unless *org_bound* is False (a route whose
      forwarded body the runner would trust as this machine's member, such as
      a session launch's credentials), which needs global authority too.
    * a fleet machine, for an organization-bound principal: when the route
      (*rule*) admits a scoped forward (:func:`scoped_fleet_allowed`). The
      forward then carries the principal's organization and the far machine
      runs it limited to that organization (decision graph://ed11c7dc-c52).

    ``None`` means authorized; otherwise the same refusal the handler would
    give (401 for compatibility traffic, 403 for an org-bound caller)."""
    from tools.dashboard import api_auth

    kind, where = target
    principal = api_auth.principal_from_request(request)
    if principal.org_bound:
        from tools.dashboard import session_visibility as people
        if people.caller_person(principal) is not people.OPERATOR:
            # The far machine would take it for the operator's own.
            return _refuse(NOT_OWNER, 403, "a session started for another member acts on this machine only")
    if kind == ORG and org_bound:
        if principal.org_bound and principal.org and principal.org == where.get("org"):
            return None
    if kind == FLEET and acting_org_for(request, target) and scoped_fleet_allowed(rule):
        return None
    return api_auth.require_global_api_authority(request)


#: Reply content types a forwarded response may keep; any other becomes
#: application/octet-stream, so a remote machine cannot serve HTML or script
#: on this dashboard's origin. Raster images carry no script (SVG, which can,
#: is not among them), so a design's thumbnail renders from any machine.
SAFE_CONTENT_TYPES = ("application/json", "text/plain", "text/event-stream",
                      "application/octet-stream", "image/png", "image/jpeg", "image/webp")
#: Media that runs no script on this origin, shown as it is: a shared
#: screenshot is an image here as it is on its own machine.
PASSIVE_CONTENT_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp", "image/avif",
                         "application/pdf")
PASSIVE_PREFIXES = ("video/", "audio/")


#: A session's own files (api_session_output). THIS machine's CSP middleware
#: serves every response on these paths under a sandbox (but a PDF), so a
#: forwarded file there keeps its type: it can only ever run as an opaque
#: origin. The same pattern as server._SESSION_OUTPUT_PATH.
SESSION_OUTPUT_PATH = re.compile(r"^/api/session/[^/]+/output/")


def _reply_headers(headers, path: str = "") -> dict:
    """The remote reply's headers that may reach this origin: only
    RESPONSE_HEADERS, plus nosniff. Its content type stays when it is safe or
    passive media, or when *path* is a session file, which this machine's own
    middleware sandboxes; any other type becomes application/octet-stream, so
    a remote machine cannot serve HTML or script AS this dashboard's origin.
    What the remote says about its own sandbox decides nothing: this
    machine's middleware replaces every response's policy (review of 0015)."""
    out = {}
    session_file = bool(SESSION_OUTPUT_PATH.match(path or ""))
    for key, value in (headers or {}).items() if isinstance(headers, dict) else ():
        name = str(key).lower()
        if name not in RESPONSE_HEADERS:
            continue
        value = str(value)
        kind = value.split(";")[0].strip().lower()
        if name == "content-type" and not (
                kind in SAFE_CONTENT_TYPES or kind in PASSIVE_CONTENT_TYPES
                or kind.startswith(PASSIVE_PREFIXES) or session_file):
            value = "application/octet-stream"
        out[name] = value
    out["x-content-type-options"] = "nosniff"
    return out


async def call(target: tuple[str, object], method: str, path: str, *, query: str = "",
               body=None, headers: dict | None = None,
               timeout: float = DISPATCH_TIMEOUT_S + 5, acting_org: str | None = None):
    """Run *method* *path* on *target* through the ``api`` operation:
    ``(record, pieces)``, the reply record (``result: {status, headers}``,
    or a typed refusal) and the response body as it arrives (None on a
    refusal). *body* (bytes, or an async iterator of bytes) is the request
    body, streamed after the request as bounded chunks on its id, bounded
    only by the far route's ``max_body`` (graph://9642ab99-bae, streamed
    request bodies).
    The one way this machine calls a route on another."""
    from tools.dashboard import member_message_client, session_control_client

    kind, where = target
    if kind == "unknown":
        # resolve()'s, or a host the fold no longer lists
        # (fleet_machines.host_target): nothing is sent.
        _discard(body)
        return {"v": 1, "ok": False, "refusal": "unknown-machine", "at": "local",
                "detail": f"{where!r} is neither a machine of this fleet nor an "
                          "organization's runner or host"}, None
    payload = {"method": method, "path": path, "query": query,
               "headers": {k: v for k, v in (headers or {}).items() if k in REQUEST_HEADERS}}
    if acting_org and kind == FLEET:
        payload["acting_org"] = acting_org
    if body == b"":
        body = None
    send = (session_control_client.request_streamed if kind == FLEET
            else member_message_client.request_streamed)
    if body is None or isinstance(body, (bytes, bytearray, memoryview)):
        return await send(where, "api", payload, timeout=timeout, request_body=body)
    # A body that streams in (a launch bundle): the far side cannot answer
    # before it has it, so *timeout* is not a bound on the whole call
    # (auto-cmenl). The layers below wait without one, and this call
    # enforces *timeout* until the body is first pulled and BODY_STALL_S for
    # each piece while it is being pulled. After its last piece it sets no
    # deadline of its own (auto-rmwim): that moment is when the body reached
    # this machine's connector, which buffers it, not when the far side had
    # it. The far side bounds its own work and each piece's arrival with
    # typed replies (_StreamedResponse), and a lost connection is reply-lost.
    progress = _BodyProgress(body)
    task = asyncio.ensure_future(send(where, "api", payload, timeout=math.inf,
                                      request_body=progress.chunks()))
    return await progress.reply(task, timeout)


class _BodyProgress:
    """A streamed request body as the call sends it, and the call's
    deadlines read from its progress (auto-cmenl)."""

    def __init__(self, body):
        self._body = body
        self.began = time.monotonic()
        self.last: float | None = None      # when a piece was last pulled
        self.done_at: float | None = None   # when the body ended
        self.sent = 0
        self._changed = asyncio.Event()

    async def chunks(self):
        async for piece in self._body:
            self.last = time.monotonic()
            self.sent += len(piece)
            self._changed.set()
            yield piece
        self.done_at = time.monotonic()
        self._changed.set()

    async def reply(self, task, timeout: float):
        from tools.dashboard import session_control_client as scc
        from tools.network.relaykit.message_session import REPLY_TIMEOUT

        try:
            while not task.done():
                now = time.monotonic()
                if self.last is not None and self.done_at is None:
                    left = BODY_STALL_S - (now - self.last)
                    if left <= 0:
                        task.cancel()
                        return scc.refusal(
                            BODY_STALLED,
                            f"the request body stopped: no piece taken for {BODY_STALL_S:.0f}s "
                            f"({self.sent} bytes sent in {now - self.began:.1f}s)",
                            at="local"), None
                elif self.done_at is not None:
                    # Handed off whole: the far side's replies bound it now.
                    return await task
                else:
                    left = timeout - (now - self.began)
                    if left <= 0:
                        task.cancel()
                        return scc.refusal(
                            REPLY_TIMEOUT, f"no reply within {timeout:.0f}s before the body "
                            "was taken", at="local"), None
                self._changed.clear()
                changed = asyncio.ensure_future(self._changed.wait())
                try:
                    await asyncio.wait({task, changed}, timeout=left,
                                       return_when=asyncio.FIRST_COMPLETED)
                finally:
                    changed.cancel()
            return task.result()
        except asyncio.CancelledError:
            task.cancel()
            raise


async def call_json(target: tuple[str, object], method: str, path: str,
                    body: dict | None = None, *, query: str = "",
                    timeout: float = DISPATCH_TIMEOUT_S + 5,
                    acting_org: str | None = None):
    """:func:`call` for a JSON route whose reply this machine reads whole:
    ``(status, data, record)``; *status* is None when the call was refused,
    and *record* then names why."""
    raw = json.dumps(body).encode() if body is not None else b""
    record, pieces = await call(
        target, method, path, query=query, body=raw, timeout=timeout,
        headers={"content-type": "application/json"} if body is not None else None,
        acting_org=acting_org)
    if not record.get("ok") or pieces is None:
        if pieces is not None:
            await pieces.cancel()
        if record.get("ok"):
            record = {"v": 1, "ok": False, "refusal": REPLY_NOT_STREAMED, "at": "peer"}
        return None, None, record
    out = bytearray()
    async for piece, _end in pieces:
        out += piece
    try:
        data = json.loads(out) if out else None
    except ValueError:
        data = None
    return int((record.get("result") or {}).get("status") or 502), data, record


def refused_response(record: dict) -> JSONResponse:
    """A refused call as this machine's HTTP reply."""
    refusal = record.get("refusal")
    status = (404 if refusal in (ROUTE_NOT_REMOTE, NO_SUCH_SESSION)
              else 413 if refusal == BODY_TOO_LARGE else 502)
    return JSONResponse({"error": record.get("detail") or refusal,
                         "refusal": refusal, "at": record.get("at")}, status_code=status)


async def forward(request: Request, target: tuple[str, object], *,
                  present=None, address: str | None = None,
                  acting_org: str | None = None,
                  extra_query: dict | None = None) -> Response:
    """Run *request* on *target* and answer with its response as it
    arrives (or as *present* renders it, for a ``name@machine`` address)."""
    kind, where = target
    if kind == "unknown":
        detail = f"{where!r} is neither a machine of this fleet nor an organization's runner"
        if present is not None:
            return await present(request, address, target, {
                "v": 1, "ok": False, "refusal": "unknown-machine", "detail": detail,
                "at": "local"}, None)
        return _refuse("unknown-machine", 404, detail)
    query = [(k, v) for k, v in parse_qsl(request.url.query, keep_blank_values=True)
             if k != TARGET_PARAM and k not in (extra_query or {})]
    query += list((extra_query or {}).items())
    record, pieces = await call(target, request.method, request.url.path,
                                query=urlencode(query), body=_body_of(request),
                                headers=dict(request.headers), acting_org=acting_org)
    if present is not None:
        return await present(request, address, target, record, pieces)
    return await relayed_response(request, record, pieces)


async def relayed_response(request: Request, record: dict, pieces) -> Response:
    """The far machine's reply to *request* as this machine's: its status,
    the headers a forward keeps, and its body as it arrives; a refused call
    as its refusal. :func:`forward`'s own answer, for a *present* that maps
    some replies and passes the rest on as they are."""
    if not record.get("ok") or pieces is None:
        if pieces is not None:
            await pieces.cancel()
        return refused_response(record if not record.get("ok") else
                                {"refusal": REPLY_NOT_STREAMED, "at": "peer"})
    result = record.get("result") or {}
    headers = _reply_headers(result.get("headers"), request.url.path)
    ended = None
    if headers.get("content-type", "").startswith("text/event-stream"):
        # An open stream (a terminal) ends with the sign-in here, as this
        # machine's own do; the far machine does not know it.
        from tools.dashboard import unlock_routes

        sid = unlock_routes.request_sid(request)
        ended = lambda: unlock_routes.session_ended(sid)  # noqa: E731
    return _RelayedResponse(pieces, ended, status_code=int(result.get("status") or 502),
                            headers=headers)


def _body_of(request: Request):
    """The request's body as it arrives, or None when it has none: a
    request that may not carry one (GET, HEAD, OPTIONS) and declares none,
    or one that declares a length of zero."""
    length = request.headers.get("content-length")
    if length == "0" or (request.method in ("GET", "HEAD", "OPTIONS") and length is None
                         and "transfer-encoding" not in request.headers):
        return None
    return request.stream()


class _RelayedResponse(StreamingResponse):
    """The far machine's body relayed as it arrives. A caller already gone
    when the reply starts never has :func:`_relayed` begun, so its ``finally``
    does not run: the reply is cancelled here too, or a stream with no end
    stays open on the far machine."""

    def __init__(self, pieces, ended=None, **kwargs):
        super().__init__(_relayed(pieces, ended), **kwargs)
        self._relayed_pieces = pieces

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._relayed_pieces.cancel()


async def _relayed(pieces, ended=None):
    """The remote response's body, piece by piece as it arrives. If the
    caller goes away first, or has *ended* its sign-in, the reply is cancelled, and with it the app on
    the far machine."""
    try:
        async for piece, _end in pieces:
            if ended is not None and ended():
                return
            if piece:
                yield piece
    finally:
        await pieces.cancel()


class RemoteTargetGuard:
    """Refuses a remote target on anything but an ``@remote`` route. It fails
    closed: a named target with no decorated endpoint matched -- an
    undecorated route, a mounted plugin route, or no route at all -- is
    refused rather than run HERE."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and SCOPE_KEY not in scope and _names_target(scope):
            if rule_of(_matched_endpoint(scope)) is None:
                await _refuse(ROUTE_NOT_REMOTE, 404,
                              "this route cannot run on another machine")(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _names_target(scope) -> bool:
    for name, _value in scope.get("headers") or []:
        if name == TARGET_HEADER.encode():
            return True
    query = (scope.get("query_string") or b"").decode("latin-1")
    return any(key == TARGET_PARAM for key, _ in parse_qsl(query, keep_blank_values=True))


def _matched_endpoint(scope, routes=None):
    """The endpoint a request would reach, through Mounts; None if none."""
    if routes is None:
        routes = getattr(getattr(scope.get("app"), "router", None), "routes", None) or []
    for route in routes:
        try:
            match, child = route.matches(scope)
        except Exception:
            continue
        if match != Match.FULL:
            continue
        inner = getattr(route, "routes", None)
        if inner is not None and not hasattr(route, "endpoint"):
            return _matched_endpoint({**scope, **child}, inner)
        return getattr(route, "endpoint", None)
    return None


# ── the decorator ──────────────────────────────────────────────────────────


def _forward_guarded(rule: RemoteRule, request: Request) -> Response | None:
    """The route's own check, on the calling machine, before a forward."""
    return rule.forward_guard(request) if rule.forward_guard is not None else None


def remote(*kinds: str, session_field: str | None = None,
           check_is_runner: bool = False, present=None,
           org_bound_forward: bool = True, org_scoped: bool = False, forward_guard=None,
           max_body: int | None = MAX_BODY_BYTES, runtime: bool = False,
           runtime_forward=None, self_authorizing: bool = False,
           missing_for_members: str | None = None):
    if not kinds or any(k not in (FLEET, ORG, HOST) for k in kinds):
        raise ValueError("remote() takes 'fleet', 'org' and/or 'host'")
    if org_scoped and ORG not in kinds:
        raise ValueError("org_scoped needs the 'org' kind")
    if runtime and not session_field:
        raise ValueError("runtime needs session_field")
    if runtime_forward is not None and not runtime:
        raise ValueError("runtime_forward needs runtime")
    if self_authorizing and (ORG not in kinds or check_is_runner):
        raise ValueError("self_authorizing needs the 'org' kind and no dashboard checks")
    if missing_for_members is not None and not org_scoped:
        raise ValueError("missing_for_members needs org_scoped: who else would the 'org' kind be for?")
    rule = RemoteRule(tuple(kinds), session_field, check_is_runner, present,
                      org_bound_forward, org_scoped, forward_guard, max_body, runtime,
                      runtime_forward, self_authorizing, missing_for_members)

    def decorate(fn):
        @functools.wraps(fn)
        async def endpoint(request: Request):
            caller = (getattr(request, "scope", None) or {}).get(SCOPE_KEY)
            if caller is None:
                if not (hasattr(request, "headers") and hasattr(request, "query_params")):
                    return await fn(request)    # a direct call, not an HTTP request
                addressed = await _addressed(request, rule)
                if addressed is not None:
                    # ``name@machine``: the same route, run on that machine.
                    request, address, machine = addressed
                    target = await asyncio.to_thread(resolve, machine)
                    if target is None:
                        return await fn(request)
                    refused = (_forward_guarded(rule, request) or
                               authorize_forward(request, target,
                                                 org_bound=rule.org_bound_forward, rule=rule))
                    return refused if refused is not None else await forward(
                        request, target, present=rule.present, address=address,
                        acting_org=acting_org_for(request, target))
                target = await asyncio.to_thread(target_of, request)
                if target is not None:
                    refused = (_forward_guarded(rule, request) or
                               authorize_forward(request, target,
                                                 org_bound=rule.org_bound_forward, rule=rule))
                    return refused if refused is not None else await forward(
                        request, target, acting_org=acting_org_for(request, target))
                host = await _runtime_host(rule, request)
                if host is PLACEMENT_UNKNOWN:
                    return _refuse(PLACEMENT_UNKNOWN, 503,
                                   "where this session runs could not be read")
                if host is not None:
                    # The session's host, in its organization (auto-yhsbs.7).
                    target = await host_target(
                        host, await _session_name(request, rule.session_field))
                    refused = (_forward_guarded(rule, request) or
                               authorize_forward(request, target,
                                                 org_bound=rule.org_bound_forward, rule=rule))
                    if refused is not None:
                        return refused
                    if rule.runtime_forward is not None:
                        return await rule.runtime_forward(request, host)
                    return await forward(request, target,
                                         acting_org=acting_org_for(request, target))
                return await fn(request)
            refused = await enforce(rule, request, caller)
            if refused is not None:
                return refused
            host = await _runtime_host(rule, request)
            if host is PLACEMENT_UNKNOWN:
                return _refuse(PLACEMENT_UNKNOWN, 503,
                               "where this session runs could not be read")
            if host is not None:
                # Another machine reached this session here, where its record
                # is; it runs on its host. Checked here (enforce), it goes on
                # as this machine, limited as the caller was.
                if rule.runtime_forward is not None:
                    return await rule.runtime_forward(request, host)
                return await forward(request, await host_target(
                    host, await _session_name(request, rule.session_field)))
            return await fn(request)

        endpoint.__remote__ = rule
        return endpoint

    return decorate


async def host_target(host: str, session: str) -> tuple:
    """The call target of the microvm host *host* (its serving key) for the
    session *session*: in the session's organization
    (fleet_machines.session_host_target), never the personal fleet."""
    from tools.dashboard import fleet_machines

    return await asyncio.to_thread(fleet_machines.session_host_target, session, host)


async def _runtime_host(rule: RemoteRule, request: Request) -> str | None:
    """The host to run a runtime route on: the machine_pub of the host
    service running the named session's VM, None (a record route, a
    container session, a session this machine runs), or
    :data:`PLACEMENT_UNKNOWN` when the session's record could not be read."""
    if not rule.runtime:
        return None
    name = await _session_name(request, rule.session_field)
    if not name:
        return None
    from tools.dashboard import tmux_route

    try:
        return await asyncio.to_thread(tmux_route.runtime_host, name)
    except tmux_route.PlacementUnknown:
        return PLACEMENT_UNKNOWN


async def _addressed(request: Request, rule: RemoteRule):
    """``(request naming the bare session, address, machine)`` when the
    request's session field holds ``name@machine``, else None. The session
    field is a path parameter or a JSON body field; the request handed back
    names ``name`` there, so the route runs unchanged on either machine."""
    field = rule.session_field
    if not field:
        return None
    path_params = getattr(request, "path_params", None) or {}
    value = path_params.get(field)
    body = None
    if value is None:
        try:
            body = json.loads(await request.body() or b"{}")
        except ValueError:
            return None
        value = body.get(field) if isinstance(body, dict) else None
    if not isinstance(value, str) or "@" not in value:
        return None
    name, _, machine = value.rpartition("@")
    if not name or not machine:
        return None
    scope = dict(request.scope)
    if field in path_params:
        # The session is in the path: the body passes through as it arrives
        # (an upload of any size is never held here).
        scope["path_params"] = {**path_params, field: name}
        segments = scope["path"].split("/")
        scope["path"] = "/".join(name if seg == value else seg for seg in segments)
        scope["raw_path"] = scope["path"].encode("utf-8")
        return Request(scope, request.receive), value, machine
    body[field] = name
    raw_body = json.dumps(body).encode("utf-8")
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": raw_body, "more_body": False}
        return {"type": "http.disconnect"}

    return Request(scope, receive), value, machine


async def _session_name(request: Request, field: str) -> str | None:
    name = request.path_params.get(field)
    if name:
        return str(name)
    try:
        body = json.loads(await request.body() or b"{}")
    except ValueError:
        return None
    value = body.get(field) if isinstance(body, dict) else None
    return value if isinstance(value, str) and value else None


async def enforce(rule: RemoteRule, request: Request, caller: RemoteCaller) -> Response | None:
    """The one enforcement point, before the handler runs."""
    if caller.kind not in rule.kinds:
        return _refuse(SCOPE_REFUSED, 403, "this route is not open to this caller")
    if caller.kind == ORG and rule.missing_for_members is not None:
        return JSONResponse({"error": rule.missing_for_members}, status_code=404)
    if caller.kind == ORG and rule.self_authorizing:
        return None             # the route checks the caller against its own records
    if caller.kind == FLEET and caller.org is None:
        return None
    if caller.kind == FLEET:
        # A fleet machine forwarding for an organization-bound caller: only
        # routes that admit it, and only the operator's own sessions of that
        # organization. No runner check: this is the operator's own machine.
        if not scoped_fleet_allowed(rule):
            return _refuse(SCOPE_REFUSED, 403,
                           "this route is not open to an organization-scoped caller")
        if rule.session_field:
            from tools.dashboard import session_presence
            from tools.dashboard.dao import dashboard_db

            name = await _session_name(request, rule.session_field)
            row = await asyncio.to_thread(dashboard_db.get_session, name) if name else None
            if row is None or session_presence.session_org(row) != caller.org:
                return _refuse(NO_SUCH_SESSION, 404, name or "no session named")
            return await not_theirs(row, caller)
        return None
    if rule.check_is_runner:
        from tools.dashboard import org_runners

        if not await asyncio.to_thread(org_runners.offered_here, caller.org):
            return _refuse(RUNNER_NOT_OFFERED, 403,
                           "this machine does not offer itself to that organization")
    if rule.session_field:
        from tools.dashboard import session_presence
        from tools.dashboard.dao import dashboard_db

        name = await _session_name(request, rule.session_field)
        row = await asyncio.to_thread(dashboard_db.get_session, name) if name else None
        if row is None or session_presence.session_org(row) != caller.org:
            return _refuse(NO_SUCH_SESSION, 404, name or "no session named")
        return await not_theirs(row, caller)
    return None


async def not_theirs(row: dict, caller: RemoteCaller) -> Response | None:
    """A refusal when the session *row* is another person's than *caller*
    (session_visibility.whose). Every route that names a session asks."""
    from tools.dashboard import session_visibility as people

    def another() -> bool:
        return people.session_person(row, caller.org) != people.whose(caller.persona, caller.org)
    if await asyncio.to_thread(another):
        return _refuse(NOT_OWNER, 403, "this session is another member's")
    return None


# ── the receiver's side: the ``api`` op ────────────────────────────────────


def _discard(request_body) -> None:
    """Nothing will read *request_body* any more (the request was refused,
    or its route is over): what arrived and what is still arriving is
    dropped at the channel rather than held (RequestBody.discard)."""
    discard = getattr(request_body, "discard", None)
    if discard is not None:
        discard()


async def dispatch(app, payload: dict, caller: RemoteCaller, request_body=None):
    """Run one forwarded request through *app* as *caller*: a refusal record,
    or, once the app has started its response, that response streamed
    (:class:`_StreamedResponse`). *request_body* is the request's body as it
    arrives (message_session.RequestBody), fed to the app's ``receive``; a
    refused request's body is discarded as it arrives."""
    reply = await _dispatch(app, payload, caller, request_body)
    if isinstance(reply, dict):
        _discard(request_body)
    return reply


def forwarded_headers(raw) -> list[tuple[bytes, bytes]]:
    """The request headers a forwarded request carries into this app:
    :data:`REQUEST_HEADERS` only; everything else stays on the caller."""
    return [(k.lower().encode("latin-1"), str(v).encode("latin-1"))
            for k, v in (raw or {}).items()
            if isinstance(k, str) and k.lower() in REQUEST_HEADERS]


async def _dispatch(app, payload: dict, caller: RemoteCaller, request_body=None):
    from tools.dashboard import session_control_client as scc

    method, path = payload.get("method"), payload.get("path")
    if not isinstance(method, str) or not isinstance(path, str) or not path.startswith("/api/"):
        return scc.refusal(BAD_REQUEST, "method and an /api/ path are required")
    headers = forwarded_headers(payload.get("headers"))
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method.upper(), "scheme": "https", "path": path,
        "raw_path": path.encode("utf-8"), "root_path": "",
        "query_string": str(payload.get("query") or "").encode("latin-1"),
        "headers": headers + [(b"host", b"remote")], "client": ("remote", 0),
        "server": ("remote", 0), "app": app, SCOPE_KEY: caller,
    }
    endpoint = _matched_endpoint(scope)
    rule = rule_of(endpoint) if endpoint is not None else None
    if rule is None:
        return scc.refusal(ROUTE_NOT_REMOTE, f"{method} {path} cannot run remotely")
    if caller.kind not in rule.kinds:
        return scc.refusal(SCOPE_REFUSED, f"{method} {path} is not open to a {caller.kind} caller")
    if caller.kind == FLEET and caller.org and not scoped_fleet_allowed(rule):
        return scc.refusal(SCOPE_REFUSED,
                           f"{method} {path} is not open to an organization-scoped caller")

    reply = _StreamedResponse(app, scope, request_body, max_body=rule.max_body)
    refused = await reply.start()
    logger.info("remote api %s %s from %s %s -> %s", method, path, caller.kind,
                (caller.persona or caller.machine_pub)[:12],
                refused.get("refusal") if refused is not None else reply.status)
    return refused if refused is not None else reply


class _StreamedResponse:
    """One forwarded request's ASGI response, sent as it is produced: a
    chunked reply on the peer session (graph://9642ab99-bae T2, T4). The
    first message is the reply record ``{v, ok: true, result: {status,
    headers}}``; every later message is a bounded piece of the body, in
    order; the reply ends when the response does (``end``). It is a live
    reply: each piece is sent as soon as the app produces it, so a
    server-sent event reaches the caller at once. Cancelling it -- the caller
    went away -- cancels the app."""

    live = True

    def __init__(self, app, scope: dict, body=None, *, max_body: int | None = MAX_BODY_BYTES,
                 start_timeout: float | None | object = ...):
        """*body*: the request body, as an async iterator of chunks, or
        None for none. *max_body*: the most of it the app may be given
        (:class:`RemoteRule` ``max_body``); None for no bound.
        *start_timeout*: how long the app may take to start its response;
        None to wait as long as the caller does (a relayed session's long
        poll, session_relay)."""
        self._app, self._scope, self._body = app, scope, body
        self._max_body = max_body
        self._start_timeout = DISPATCH_TIMEOUT_S if start_timeout is ... else start_timeout
        #: Set once the body passed *max_body*: the request is refused
        #: whatever the app then does with the error.
        self._too_large = False
        self._started: asyncio.Future | None = None
        #: Body pieces in order; None marks the end, an exception a failure.
        self._pieces: asyncio.Queue = asyncio.Queue(maxsize=BODY_QUEUE_PIECES)
        self._gone = asyncio.Event()
        self._task: asyncio.Task | None = None
        #: The start deadline's clock (auto-cmenl): DISPATCH_TIMEOUT_S counts
        #: only the time the app is NOT waiting for a body piece; a wait for
        #: one counts against BODY_STALL_S instead. So an upload that keeps
        #: arriving is never cut off, and the app's own work is still bounded.
        self._busy = 0.0
        self._busy_since = 0.0
        self._waiting_since: float | None = None
        self._changed = asyncio.Event()
        self._received = 0
        self.status = 500
        self.headers: dict = {}

    async def start(self) -> dict | None:
        """Run the app until it starts its response; None when it has, a
        refusal record when it failed or did not start in time."""
        from tools.dashboard import session_control_client as scc

        self._started = asyncio.get_running_loop().create_future()
        began = self._busy_since = time.monotonic()
        self._task = asyncio.get_running_loop().create_task(self._run())
        try:
            refused = await self._until_started(began)
            if refused is not None:
                await self._stop()
                return refused
            self._started.result()          # raises what the app's run raised
        except asyncio.CancelledError:
            # The caller went away before the response started (with no
            # deadline, the only way out of a long poll that never answers).
            await self._stop()
            raise
        except _TooLarge:
            await self._stop()
            return scc.refusal(BODY_TOO_LARGE,
                               f"the request body exceeds {self._max_body} bytes")
        except Exception as exc:
            await self._stop()
            return scc.refusal(DISPATCH_FAILED, type(exc).__name__)
        return None

    async def _until_started(self, began: float) -> dict | None:
        """Wait for the response to start: None when it has (or failed:
        its result says so), a refusal when a deadline ran out first."""
        from tools.dashboard import session_control_client as scc

        if self._start_timeout is None:
            await asyncio.shield(self._started)
            return None
        while not self._started.done():
            now = time.monotonic()
            if self._waiting_since is not None:
                left = BODY_STALL_S - (now - self._waiting_since)
                if left <= 0:
                    return scc.refusal(
                        BODY_STALLED,
                        f"no request-body piece for {BODY_STALL_S:.0f}s "
                        f"({self._received} bytes received in {now - began:.1f}s)")
            else:
                left = self._start_timeout - (self._busy + now - self._busy_since)
                if left <= 0:
                    return scc.refusal(DISPATCH_TIMEOUT,
                                       f"no response within {self._start_timeout:.0f}s")
            self._changed.clear()
            changed = asyncio.ensure_future(self._changed.wait())
            try:
                await asyncio.wait({asyncio.shield(self._started), changed}, timeout=left,
                                   return_when=asyncio.FIRST_COMPLETED)
            finally:
                changed.cancel()
        return None

    def _waiting(self, waiting: bool) -> None:
        """The app starts or stops waiting for a body piece."""
        now = time.monotonic()
        if waiting:
            self._busy += now - self._busy_since
            self._waiting_since = now
        else:
            self._waiting_since = None
            self._busy_since = now
        self._changed.set()

    async def _run(self) -> None:
        chunks = aiter(self._body) if self._body is not None else None
        delivered = False
        received = 0

        async def receive():
            nonlocal delivered, chunks, received
            if chunks is not None:
                self._waiting(True)
                try:
                    chunk = await anext(chunks)
                except StopAsyncIteration:
                    chunks = None
                    self._waiting(False)
                except BaseException:
                    self._waiting(False)
                    raise
                else:
                    self._waiting(False)
                    received += len(chunk)
                    self._received = received
                    if self._max_body is not None and received > self._max_body:
                        # Nothing past the cap is pulled from the stream;
                        # what is still arriving is dropped at the channel.
                        self._too_large = True
                        raise _TooLarge()
                    return {"type": "http.request", "body": chunk, "more_body": True}
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await self._gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if self._too_large:
                return      # whatever the app answers to the error, the request is refused
            if message["type"] == "http.response.start":
                self.status = message["status"]
                self.headers = {k.decode("latin-1"): v.decode("latin-1")
                                for k, v in message.get("headers") or []
                                if k.decode("latin-1").lower() in CAPTURED_HEADERS}
                if not self._started.done():
                    self._started.set_result(None)
            elif message["type"] == "http.response.body":
                piece = message.get("body") or b""
                for at in range(0, len(piece), BODY_PIECE_BYTES):
                    await self._pieces.put(piece[at:at + BODY_PIECE_BYTES])
                if not message.get("more_body", False):
                    await self._pieces.put(None)

        failure = None
        try:
            await self._app(self._scope, receive, send)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            failure = exc
        if self._too_large:
            failure = _TooLarge()
        elif failure is None and not self._started.done():
            failure = RuntimeError("the app sent no response")
        if failure is not None:
            if not self._started.done():
                self._started.set_exception(failure)
            else:
                await self._pieces.put(failure)
            return
        await self._pieces.put(None)

    def __aiter__(self):
        return self._messages()

    async def _messages(self):
        from tools.dashboard import session_control_client as scc

        try:
            yield json.dumps(scc.ok({"status": self.status, "headers": self.headers})).encode()
            while True:
                piece = await self._pieces.get()
                if piece is None:
                    return
                if isinstance(piece, Exception):
                    raise piece
                if piece:
                    yield piece
        finally:
            await self._stop()

    async def _stop(self) -> None:
        """The reply ended, or the caller went away: the app sees the
        client disconnect, and is cancelled if it does not finish. The
        request body it did not read is dropped from here on."""
        self._gone.set()
        task = self._task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), 1.0)
            except (asyncio.TimeoutError, Exception):
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        _discard(self._body)


class _TooLarge(Exception):
    """The request body passed the route's ``max_body``."""


def fleet_op(app):
    """The session-control ``api`` op: the caller is the roster machine the
    session:control handshake proved."""

    async def op(body: dict, peer: str, request_body=None) -> dict:
        from tools.dashboard import session_relay

        if isinstance(body, dict) and session_relay.ENVELOPE_FIELD in body:
            # A hosted session's call is accepted only from its host in its
            # organization's scope (org_op), never over the personal fleet:
            # refused, and never run as this machine either (auto-yhsbs.5, Q10).
            from tools.dashboard import session_control_client as scc

            _discard(request_body)
            return scc.refusal(session_relay.WRONG_HOST, "a relayed session call is "
                               "accepted only from its host in its organization's scope")
        acting = body.get("acting_org") if isinstance(body, dict) else None
        org = acting if isinstance(acting, str) and acting else None
        return await dispatch(app, body, RemoteCaller(FLEET, machine_pub=peer, org=org),
                              request_body)

    return op


def org_op(app):
    """The member-message ``api`` op: the caller is the organization member
    the org hello proved (a confirmed member; the connector refuses others)."""
    from tools.dashboard import member_message_client as mmc

    async def op(body: dict, proved: dict, request_body=None) -> dict:
        from tools.dashboard import org_authority, session_relay

        slug = await asyncio.to_thread(mmc.slug_of, proved["org"])
        if slug is None:
            _discard(request_body)
            return mmc.refusal("unknown-organization", "no local store for that organization")
        # A host is its own kind of caller, read from the fold at each call
        # (T8): never an ordinary member on this dashboard.
        try:
            host = await asyncio.to_thread(org_authority.is_host, slug, proved["persona_pub"])
        except Exception:
            logger.warning("remote api: the ledger of %s could not be read", slug,
                           exc_info=True)
            _discard(request_body)
            return mmc.refusal("ledger-unreadable", f"the ledger of {slug} could not be read")
        caller = RemoteCaller(HOST if host else ORG, machine_pub=proved["peer_machine_pub"],
                              persona=proved["persona_pub"], org=slug)
        if isinstance(body, dict) and session_relay.ENVELOPE_FIELD in body:
            # A hosted session's own call, relayed by the host the session's
            # record names, in its organization's scope.
            return await session_relay.relay_org_op(app, body, caller, request_body)
        return await dispatch(app, body, caller, request_body)

    return op

