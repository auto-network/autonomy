"""The ``browser`` plugin's routes (auto-czoc0; design graph://c330323d-986).

Caller routes (``/api/browser/leases`` and below) are authorized by the
session token and the workspace's ``browser`` capability. Organization,
workspace and session come only from the authenticated caller; a lease owned
by another session answers 404, like one that does not exist. The operator
routes, the viewer WebSocket and the ``/browser`` page need operator
authority. ``session_contributions`` puts the globe on the session viewer.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import secrets
import struct
import threading
import time
from pathlib import Path

from typing import Optional

from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard.plugins.browser import containers
from tools.dashboard.plugins.browser import reconciler
from tools.dashboard.capability_gate import CapabilityRefused, require_capability
from tools.dashboard.plugins.browser import store

logger = logging.getLogger(__name__)

ADAPTERS = ("chrome-headed",)
_LEASE_RE = re.compile(r"^brl_[0-9a-f]{32}$")
#: What the assistant reads, and passes on, where the image was never made.
NOT_SET_UP_HERE = "The shared browser isn't set up on this computer yet."


class _Reply(Exception):
    def __init__(self, status: int, payload: dict):
        self.status = status
        self.payload = payload


def _scope(caller):
    try:
        return require_capability(caller, "browser")
    except CapabilityRefused as exc:
        raise _Reply(exc.status, {"error": exc.detail}) from exc


def _epoch() -> int:
    epoch = reconciler.epoch()
    if epoch is None:
        raise _Reply(503, {"error": "unavailable", "reason": "broker-starting"})
    return epoch


def parse_request(body) -> tuple[str, str, str | None, int | None]:
    """``(adapter, profile_kind, profile_name, ttl_s)`` or a 400 reply."""
    if not isinstance(body, dict) or set(body) - {"adapter", "profile", "ttl_s"}:
        raise _Reply(400, {"error": "body must be {adapter, profile, ttl_s?}"})
    adapter = body.get("adapter")
    if adapter == "agent-headless":
        raise _Reply(400, {"error": "adapter-unavailable",
                           "detail": "agent-headless leases are not offered yet; use agent-browser"})
    if adapter not in ADAPTERS:
        raise _Reply(400, {"error": f"adapter must be one of {list(ADAPTERS)}"})
    profile = body.get("profile")
    if profile == {"kind": "ephemeral"}:
        kind, name = "ephemeral", None
    elif isinstance(profile, dict) and set(profile) == {"kind", "store"} \
            and profile["kind"] == "persistent" and isinstance(profile["store"], str):
        kind, name = "persistent", profile["store"]
    else:
        raise _Reply(400, {"error": "profile must be {kind: ephemeral} or {kind: persistent, store}"})
    ttl = body.get("ttl_s")
    if ttl is not None and (isinstance(ttl, bool) or not isinstance(ttl, int) or ttl < 60):
        raise _Reply(400, {"error": "ttl_s must be an integer of at least 60"})
    return adapter, kind, name, ttl


def _free_gib() -> float:
    from tools.data_paths import resolve_store

    path = resolve_store("browser_profiles")
    while not path.exists() and path != path.parent:
        path = path.parent
    return containers.free_gib(path)


def _no_room(reason: str, sentence: str) -> _Reply:
    """Why no browser starts now: a word for programs, a sentence for people."""
    return _Reply(503, {"error": "admission", "reason": reason, "detail": sentence})


def create_lease(caller, body) -> tuple[int, dict]:
    scope = _scope(caller)
    adapter, kind, name, ttl = parse_request(body)
    epoch = _epoch()
    if not reconciler.isolation_checked():
        # A worker that just activated has not checked isolation yet: a reload,
        # not an isolation failure.
        raise _Reply(503, {"error": "unavailable", "reason": "broker-starting"})
    if not reconciler.isolated():
        raise _Reply(503, {"error": "unavailable", "reason": "isolation"})
    limits = reconciler.defaults()
    if kind == "persistent":
        from tools.browser_broker.profiles import profile_container_name, profile_path
        try:
            path = profile_path(scope.org, scope.workspace, name)
        except ValueError as exc:
            raise _Reply(400, {"error": str(exc)}) from exc
        container_name = profile_container_name(scope.org, scope.workspace, name)
    else:
        path, container_name = None, "brw-e-" + secrets.token_hex(8)
    try:
        free = _free_gib()
    except OSError as exc:
        raise _no_room("disk", "The browser isn't started: this computer's free disk space can't be read.") from exc
    if free < limits["min_free_gib"]:
        raise _no_room("disk", f"The browser needs {limits['min_free_gib']} GB free on this computer; there are {int(free)}.")

    limit = limits["persistent_ttl_s" if kind == "persistent" else "ephemeral_ttl_s"]
    expires_at = time.time() + min(ttl or limit, limit)
    lease_id = store.new_lease_id()
    lease_hash = store.lease_hash(lease_id)
    secret, vnc_password = store.new_lease_secret(), store.new_vnc_password()
    try:
        store.admit(epoch=epoch, max_leases=limits["max_leases"], lease_hash_=lease_hash,
                    session=scope.session, org=scope.org, workspace=scope.workspace,
                    profile_kind=kind, profile_name=name, adapter=adapter,
                    container_name=container_name, expires_at=expires_at,
                    secret=secret, vnc_password=vnc_password)
    except store.AdmissionRefused as exc:
        # The count is the only thing it refuses for.
        most = limits["max_leases"]
        raise _no_room(exc.reason, {
            0: "This computer is set to run no browsers.",
            1: "This computer runs at most 1 browser at a time, and it is in use.",
        }.get(most, f"This computer runs at most {most} browsers at a time, and all are in use.")) from exc
    except store.StaleEpoch as exc:
        raise _Reply(503, {"error": "unavailable", "reason": "broker-starting"}) from exc

    try:
        mount_argv: list[str] = []
        if path is not None:
            containers.prepare_profile_dir(path)
            mount_argv = containers.profile_mount_argv(scope.org, scope.workspace, name)
        argv = containers.create_args(
            name=container_name,
            lease_labels=containers.labels(
                lease_hash=lease_hash, session=scope.session, org=scope.org,
                workspace=scope.workspace, profile=f"{kind}:{name or ''}", adapter=adapter,
                expires_at=expires_at),
            caps=containers.Caps(limits["memory_mb"], limits["cpus"], limits["pids"]),
            mount_argv=mount_argv, timezone=os.environ.get("TZ"), gpu=limits["gpu"],
            quotas={"BROWSER_CAPTURE_BODY_MB": limits["capture_body_mb"],
                    "BROWSER_CAPTURE_TOTAL_MB": limits["capture_total_mb"],
                    "BROWSER_CAPTURE_ENTRIES": limits["capture_entries"],
                    "BROWSER_REQUEST_BODY_MB": limits["request_body_mb"]})
        address = containers.create_and_start(
            argv=argv, secret=secret, vnc_password=vnc_password, expires_at=expires_at,
            name=container_name,
            before_start=(lambda: containers.profile_integrity(path)) if path else None)
    except containers.NameConflict:
        store.delete_requested(lease_hash, epoch=epoch)
        raise _Reply(409, {"error": "profile-busy"}) from None
    except containers.ProfileDamaged as exc:
        store.transition(lease_hash, epoch=epoch, to="failed", audit_op="start",
                         result="profile-damaged", diagnostic=str(exc))
        return 201, {"lease": lease_id, "state": "failed", "adapter": adapter,
                     "expires_at": expires_at, "diagnostic": str(exc)}
    except containers.NotSetUpHere:
        store.transition(lease_hash, epoch=epoch, to="failed", audit_op="start",
                         result="not-set-up", diagnostic=NOT_SET_UP_HERE)
        raise _Reply(503, {"error": "unavailable", "reason": "not-set-up-on-this-computer",
                           "detail": NOT_SET_UP_HERE}) from None
    except containers.DockerUnavailable as exc:
        store.transition(lease_hash, epoch=epoch, to="failed", audit_op="start",
                         result="docker-unavailable", diagnostic="docker unavailable")
        raise _Reply(503, {"error": "unavailable", "reason": "docker"}) from exc
    except Exception:
        store.transition(lease_hash, epoch=epoch, to="failed", audit_op="start",
                         result="error", diagnostic="container start failed")
        raise

    store.transition(lease_hash, epoch=epoch, to="starting", expect=("requested",),
                     audit_op="start", address=address)
    threading.Thread(target=reconciler.wait_ready, args=(lease_hash, epoch), daemon=True,
                     name=f"browser-start-{container_name}").start()
    return 201, {"lease": lease_id, "state": "starting", "adapter": adapter,
                 "expires_at": expires_at}


def _owned(caller, lease_id: str) -> store.Lease:
    scope = _scope(caller)
    lease = store.get(store.lease_hash(lease_id)) if _LEASE_RE.fullmatch(lease_id) else None
    if lease is None or lease.session != scope.session:
        raise _Reply(404, {"error": "not found"})
    return lease


def lease_status(caller, lease_id: str) -> tuple[int, dict]:
    lease = _owned(caller, lease_id)
    running = lease.state in ("starting", "ready", "busy", "locked", "unhealthy")
    usage = containers.stats(lease.container_name) if running else {"cpu": None, "mem_mb": None}
    if lease.state in ("ready", "busy", "locked"):
        health = "ok" if lease.health_failures == 0 else "failing"
    else:
        health = "unhealthy" if lease.state == "unhealthy" else "unknown"
    payload = {"state": lease.state, "health": health, "adapter": lease.adapter,
               "age_s": round(time.time() - lease.created_at), **usage,
               "expires_at": lease.expires_at}
    if lease.diagnostic:
        payload["diagnostic"] = lease.diagnostic
    return 200, payload


def release_lease(caller, lease_id: str) -> tuple[int, dict]:
    lease = _owned(caller, lease_id)
    if lease.state in store.FINAL_STATES:
        return 200, {"state": lease.state}
    epoch = _epoch()
    if lease.state != "releasing":
        store.transition(lease.lease_hash, epoch=epoch, to="releasing", audit_op="release",
                         result="caller")
    fresh = store.get(lease.lease_hash)
    reconciler.release_async(fresh, "caller")
    return 200, {"state": "releasing"}


def run_command(caller, lease_id: str, body) -> tuple[int, dict]:
    """Forward one structured command from the lease's owner to its agent.

    404 for another session's lease (nothing reaches the agent), 400 for an
    operation outside the list, 409 while the lease is locked or busy. The
    busy state is taken by compare-and-set; if take-control lands while the
    command runs, its result is discarded and the caller gets 409. The audit
    trail records the operation and a result category, never page content."""
    from tools.browser_broker.lease_agent import BadRequest, validate_command

    lease = _owned(caller, lease_id)
    try:
        op, checked = validate_command(body)
    except BadRequest as exc:
        raise _Reply(400, {"error": str(exc)}) from exc
    agent_body = {"op": op, "args": (body or {}).get("args", {})}
    if op in ("capture", "request", "fetch"):
        # The operator's response rules travel with every capture and request:
        # read from the sealed sign-in store (same unlock as secure sign-in),
        # never from the caller. Without them nothing is recorded.
        from tools.dashboard.plugins.browser import logins
        scope = _scope(caller)
        try:
            login_store = _secrets_pool().submit(logins.open_store, scope.session).result(timeout=30)
        except logins.GrantNeeded as needed:
            status, payload = _grant_reply(_session_principal(caller, scope.session), needed)
            raise _Reply(status, payload) from None
        agent_body["rules"] = _secrets_pool().submit(
            logins.all_response_rules, login_store).result(timeout=30)
    epoch = _epoch()
    refusal = _command_refusal(lease)
    if refusal:
        raise _Reply(409, refusal)
    if not store.transition(lease.lease_hash, epoch=epoch, to="busy", expect=("ready",),
                            last_activity=time.time()):
        fresh = store.get(lease.lease_hash)
        raise _Reply(409, _command_refusal(fresh) or {"error": "busy"})
    status, reply, category = 502, {"error": "lease agent unreachable"}, "error"
    try:
        # The raw args that passed validate_command are forwarded (its parsed
        # form is internal); the agent re-validates with the same function.
        status, reply = containers.agent_request(
            lease.address, lease.secret, "POST", "/command", agent_body,
            timeout=checked["timeout_ms"] / 1000 + 35)
        if status == 200 and reply.get("ok"):
            category = "ok"
        elif reply.get("error") in ("aborted", "locked"):
            category = "aborted"
    except Exception:
        logger.warning("browser command %s to %s failed", op, lease.container_name, exc_info=True)
    finally:
        # busy -> ready unless take-control moved the lease on meanwhile.
        store.transition(lease.lease_hash, epoch=epoch, to="ready", expect=("busy",),
                         audit_op=f"command:{op}", result=category, last_activity=time.time())
    after = store.get(lease.lease_hash)
    if after is not None and after.state == "locked":
        raise _Reply(409, {"error": "locked", "holder": after.lock_holder or "privileged"})
    if category == "aborted":
        # Stopped, but nobody holds the lease: the broker freed it (a dead
        # request's lease was reclaimed); do not claim a take-control.
        raise _Reply(409, {"error": "interrupted"})
    if status == 409:
        raise _Reply(409, {"error": reply.get("error", "busy")})
    if 400 <= status < 500:
        # A secret or validation disagreement between broker and agent is a
        # broker fault, not the caller's outcome.
        raise _Reply(502, {"error": "lease agent refused"})
    if status >= 500:
        raise _Reply(502, {"error": "lease agent unreachable"})
    return 200, {"ok": bool(reply.get("ok")), **({"result": reply["result"]} if "result" in reply
                                                 else {"error": reply.get("error")})}


def _command_refusal(lease) -> dict | None:
    if lease is None or lease.state in store.FINAL_STATES or lease.state == "releasing":
        return {"error": "gone"}
    if lease.state == "locked":
        return {"error": "locked", "holder": lease.lock_holder or "privileged"}
    if lease.state == "busy":
        return {"error": "busy"}
    if lease.state != "ready":
        return {"error": "not-ready", "state": lease.state}
    return None


async def post_command(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "body is not JSON"}, status_code=400)
    return await _serve(run_command, request,
                        request.path_params["lease"], body)


# ── password sign-in (auto-8q7oe.9) ────────────────────────────────────

_WORKSPACE_REF_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}/[a-z0-9][a-z0-9._-]{0,127}$")
_FILE_ID_RE = re.compile(r"^[0-9a-f]{16}$")
#: Credentials are decrypted here, never on a request thread.
_SECRETS = None


def _secrets_pool():
    global _SECRETS
    if _SECRETS is None:
        from concurrent.futures import ThreadPoolExecutor
        _SECRETS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="browser-secrets")
    return _SECRETS


#: Pending store-grant approvals per session: (approval id, filed at). A
#: retried secure_login or provisioning call reuses the open request instead
#: of filing another for the operator to approve.
_PENDING_GRANTS: dict = {}
_GRANT_REUSE_S = 900


def _session_principal(caller, session: str):
    """The vault_open requester for the calling session (an org or local
    session), from the dashboard's one session resolver."""
    from tools.dashboard import api_auth
    from tools.dashboard.capability_gate import CapabilityRefused, calling_session

    try:
        _session, token_org = calling_session(caller)
    except CapabilityRefused:
        token_org = None
    return api_auth.ApiPrincipal(
        api_auth.ApiPrincipalKind.ORG_SESSION if token_org else api_auth.ApiPrincipalKind.LOCAL_SESSION,
        subject=session, org=token_org or None)


def _request_grant(principal, address: str) -> str:
    """File (or reuse) the operator approval that releases the sign-in store's
    sealed index to the browser capability for this session."""
    filed = _PENDING_GRANTS.get(principal.subject)
    if filed and time.time() - filed[1] < _GRANT_REUSE_S:
        return filed[0]
    from tools.dashboard.approvals_routes import _approval_http_bridge
    from tools.graph.schemas.vault_credential import VAULT_SECURED_SET_ID

    approval_id = _approval_http_bridge().create(
        "vault_open", principal,
        {"set_id": VAULT_SECURED_SET_ID, "key": address, "deliver_to": "browser"})
    _PENDING_GRANTS[principal.subject] = (approval_id, time.time())
    return approval_id


def _why(exc: BaseException, address: str) -> str:
    """The first reason beneath *exc*, for the log. Which row is the sign-in
    store's stands nowhere in the clear, so its address is left out."""
    while exc.__cause__ is not None:
        exc = exc.__cause__
    return f"{type(exc).__name__}: {exc}".replace(address, "<the sign-in store>")[:300]


def _grant_reply(principal, needed) -> tuple[int, dict]:
    try:
        approval_id = _request_grant(principal, needed.address)
    except Exception as exc:
        logger.warning("browser sign-in: store approval could not be filed for %s: %s",
                       principal.subject, _why(exc, needed.address))
        return 200, {"authenticated": False, "human_required": False,
                     "reason": "approval-unavailable"}
    return 202, {"authenticated": False, "human_required": False, "reason": "approval-required",
                 "approval_id": approval_id,
                 "detail": "The operator must approve this session's use of the sign-in store "
                           "in Central; retry after approval. The session never receives it."}


def _page_origin(lease) -> Optional[str]:
    """The canonical https origin of the page the lease is showing, read from
    the lease agent (never from the caller). The stored login is looked up by
    this origin only; a form embedded from another host is named by the
    record's ``frame`` argument, so a login never runs on a page that is not
    the site's own (review of e421a130d)."""
    from tools.dashboard.plugins.browser import logins

    status, reply = containers.agent_request(lease.address, lease.secret, "POST", "/command",
                                             {"op": "url", "args": {}}, timeout=15)
    url = reply.get("result") if status == 200 and isinstance(reply, dict) else None
    return logins.canonical_origin(url) if isinstance(url, str) else None


def _owned_lease(scope, lease_id: str):
    lease = store.get(store.lease_hash(lease_id)) if _LEASE_RE.fullmatch(lease_id) else None
    if lease is None or lease.session != scope.session:
        raise _Reply(404, {"error": "not found"})
    return lease


def secure_login(caller, lease_id: str, body) -> tuple[int, dict]:
    """Sign in at the page the lease is on, with the login stored for that
    origin, in the caller's name and without the caller seeing anything
    secret (the design's seven steps: lock, check the page, decrypt, type,
    wait, clean up, unlock).

    The body is ``{}``: the origin comes from the page, the login function
    and its arguments from the sealed sign-in store, the password from the
    audited vault. The first call in a session files an operator approval
    for the store and returns 202 with its id."""
    from tools.dashboard.plugins.browser import logins

    scope = _scope(caller)
    lease = _owned_lease(scope, lease_id)
    if body not in (None, {}) and body not in ({"method": "password"}, {"method": "passkey"}):
        raise _Reply(400, {"error": 'body is {} or {"method": "password"|"passkey"}; '
                                    "the origin is read from the page"})
    method = (body or {}).get("method")
    epoch = _epoch()
    refusal = _command_refusal(lease)
    if refusal:
        raise _Reply(409, refusal)
    origin = _page_origin(lease)
    if origin is None:
        return 200, {"authenticated": False, "human_required": False, "reason": "page-not-https"}
    try:
        login_store = _secrets_pool().submit(logins.open_store, scope.session).result(timeout=30)
    except logins.GrantNeeded as needed:
        return _grant_reply(_session_principal(caller, scope.session), needed)
    except Exception as exc:
        logger.warning("browser sign-in: store unavailable for %s: %s",
                       scope.session, type(exc).__name__)
        return 200, {"authenticated": False, "human_required": False,
                     "reason": "store-unavailable"}
    record = _secrets_pool().submit(login_store.get, origin).result(timeout=30)
    if not isinstance(record, dict):
        return 200, {"authenticated": False, "human_required": False, "reason": "not-provisioned"}
    if not logins.allowed(record, scope.org, scope.workspace):
        return 200, {"authenticated": False, "human_required": False,
                     "reason": "workspace-not-allowed"}
    if method != "password":
        passkey = _secrets_pool().submit(login_store.get, logins.passkey_item(origin)).result(timeout=30)
        if isinstance(passkey, dict):
            return _passkey_sign_in(lease, epoch, login_store, origin, record, passkey, scope)
        if method == "passkey":
            return 200, {"authenticated": False, "human_required": False, "reason": "no-passkey"}
    credentials = {}
    for secret in logins.referenced_secrets(record) or ["password"]:
        try:
            value = _secrets_pool().submit(
                logins.read_password, logins.secret_name(login_store, origin, secret, record)).result(timeout=30)
        except Exception as exc:
            credentials.clear()
            logger.warning("browser sign-in: %s unavailable for %s: %s",
                           secret, scope.session, type(exc).__name__)
            return 200, {"authenticated": False, "human_required": False,
                         "reason": "credential-unavailable"}
        if value is None:
            credentials.clear()
            return 200, {"authenticated": False, "human_required": False,
                         "reason": f"{secret}-not-provisioned"}
        credentials[secret] = value
        del value
    page_work = {"origin": origin, "function": record.get("function"), "args": record.get("args")}
    try:
        return _sign_in(lease, page_work, epoch, credentials)
    finally:
        credentials.clear()


def provision_login(caller, body) -> tuple[int, dict]:
    """Store (or replace) the login for an origin in the sealed sign-in store:
    ``{origin, function, args, workspaces}``, from any session with the
    browser capability. Nothing secret is in the body.

    The operator approves the record by depositing its secrets: the
    capability itself files one masked value request per secret the record
    types, with prompt text it writes from the record (the real site and the
    workspaces allowed), so an agent cannot misdescribe it. The rows are
    named after the record's digest, so a changed record (another
    workspace, another site's form) has no secrets until the operator
    deposits again."""
    from tools.browser_broker.lease_agent import BadRequest, parse_login_request
    from tools.dashboard.plugins.browser import logins

    scope = _scope(caller)
    if not isinstance(body, dict) or set(body) != {"origin", "function", "args", "workspaces"}:
        raise _Reply(400, {"error": "body is {origin, function, args, workspaces}"})
    origin = logins.canonical_origin(body["origin"]) if isinstance(body["origin"], str) else None
    if origin is None:
        raise _Reply(400, {"error": "origin must be an https origin"})
    try:
        parse_login_request({"origin": origin, "function": body["function"], "args": body["args"]})
    except BadRequest as exc:
        raise _Reply(400, {"error": str(exc)}) from exc
    workspaces = body["workspaces"]
    if not isinstance(workspaces, list) or not 1 <= len(workspaces) <= 16 or not all(
            isinstance(w, str) and _WORKSPACE_REF_RE.fullmatch(w) for w in workspaces):
        raise _Reply(400, {"error": "workspaces is a list of 1-16 \"<org>/<workspace>\" strings"})
    principal = _session_principal(caller, scope.session)
    try:
        login_store = _secrets_pool().submit(logins.open_store, scope.session).result(timeout=30)
    except logins.GrantNeeded as needed:
        return _grant_reply(principal, needed)
    record = {"function": body["function"], "args": body["args"],
              "workspaces": sorted(set(workspaces)), "bound": True}
    outcome = _secrets_pool().submit(login_store.put, origin, record).result(timeout=30)
    requests = {}
    for secret in logins.referenced_secrets(record):
        name = logins.secret_name(login_store, origin, secret, record)
        if _secrets_pool().submit(_vault_name_exists, name).result(timeout=30):
            requests[secret] = {"vault_name": name, "state": "stored"}
            continue
        try:
            approval_id = _request_secret(principal, name, secret, origin, record)
        except Exception as exc:
            logger.warning("browser login: %s request could not be filed for %s: %s",
                           secret, scope.session, type(exc).__name__)
            requests[secret] = {"vault_name": name, "state": "request-failed"}
            continue
        requests[secret] = {"vault_name": name, "state": "requested", "approval_id": approval_id}
    return 201, {"origin": origin, "stored": bool(outcome.won), "secrets": requests}


def _request_secret(principal, name: str, secret: str, origin: str, record: dict) -> str:
    """File the masked value request for one of a login's secrets, with text
    the capability writes from the record (never the caller's words) and the
    browser sign-in presentation only this server-side call can set."""
    from tools.dashboard import vault_seal_central

    field = "USERNAME (sign-in ID)" if secret == "username" else "PASSWORD"
    from tools.dashboard.plugins.browser import logins

    raw_frame = (record.get("args") or {}).get("frame")
    frame = logins.canonical_origin(raw_frame) if isinstance(raw_frame, str) else None
    where = f"{origin} (form on {frame})" if frame else origin
    description = (f"Site: {where} · browser sign-in {field} · typed only there by the browser "
                   f"broker · usable by {', '.join(record['workspaces'])} · no agent sees it")
    return vault_seal_central.request_from_capability(
        principal, name=name, tier="audited", description=description,
        presentation={"kind": "browser_sign_in", "origin": origin, "frame": frame,
                      "field": secret, "workspaces": list(record["workspaces"])})


def login_status(caller, origin: str) -> tuple[int, dict]:
    """Whether a login is stored for an origin, and whether its password is."""
    from tools.dashboard.plugins.browser import logins

    scope = _scope(caller)
    canonical = logins.canonical_origin(origin or "")
    if canonical is None:
        raise _Reply(400, {"error": "origin must be an https origin"})
    try:
        login_store = _secrets_pool().submit(logins.open_store, scope.session).result(timeout=30)
    except logins.GrantNeeded as needed:
        return _grant_reply(_session_principal(caller, scope.session), needed)
    record = _secrets_pool().submit(login_store.get, canonical).result(timeout=30)
    name = logins.secret_name(login_store, canonical, "password",
                              record if isinstance(record, dict) else None)
    stored = _secrets_pool().submit(_vault_name_exists, name).result(timeout=30)
    secrets_stored = {secret: _secrets_pool().submit(
        _vault_name_exists, logins.secret_name(login_store, canonical, secret, record)).result(timeout=30)
        for secret in (logins.referenced_secrets(record) if isinstance(record, dict) else [])}
    return 200, {"origin": canonical, "login": isinstance(record, dict),
                 "allowed_here": isinstance(record, dict)
                 and logins.allowed(record, scope.org, scope.workspace),
                 "function": record.get("function") if isinstance(record, dict) else None,
                 "password": stored, "password_vault_name": name, "secrets": secrets_stored,
                 "passkey": isinstance(_secrets_pool().submit(
                     login_store.get, logins.passkey_item(canonical)).result(timeout=30), dict)}


def _vault_name_exists(name: str) -> bool:
    """Whether an audited vault row exists by name (the listing ``graph vault
    list`` uses; the caller learns presence only)."""
    from tools.graph import settings_ops
    from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID

    listed = settings_ops.read_set(VAULT_AUDITED_SET_ID, org=None, peers=[])
    return any(m.key == name for m in listed.members)


def _passkey_sign_in(lease, epoch, login_store, origin, record, passkey, scope) -> tuple[int, dict]:
    """Sign in with the origin's vaulted passkey: the private key goes only
    to the lease agent, which loads it into a fresh virtual authenticator for
    this one sign-in."""
    from tools.dashboard.plugins.browser import logins

    # The passkey belongs to the record it was enrolled under: any change to
    # that record (another workspace, other steps) orphans it until it is
    # enrolled again, as a changed record's password rows go empty.
    if passkey.get("record_digest") != logins.record_digest(origin, record):
        return 200, {"authenticated": False, "human_required": False, "reason": "passkey-record-changed"}
    try:
        private_key = _secrets_pool().submit(logins.read_password, passkey["vault_name"]).result(timeout=30)
    except Exception as exc:
        logger.warning("browser passkey: key unavailable for %s: %s", scope.session, type(exc).__name__)
        return 200, {"authenticated": False, "human_required": False, "reason": "credential-unavailable"}
    if private_key is None:
        return 200, {"authenticated": False, "human_required": False, "reason": "passkey-not-provisioned"}
    args = {"steps": passkey["steps"]}
    if passkey.get("frame"):
        args["frame"] = passkey["frame"]
    page_work = {"origin": origin, "function": "passkey-steps", "args": args}
    credentials = {}
    probe = {"args": args}
    if "username" in logins.referenced_secrets(probe):
        value = _secrets_pool().submit(
            logins.read_password, logins.secret_name(login_store, origin, "username", record)).result(timeout=30)
        if value is None:
            return 200, {"authenticated": False, "human_required": False, "reason": "username-not-provisioned"}
        credentials["username"] = value
    credential = {"credential_id": passkey["credential_id"], "rp_id": passkey["rp_id"],
                  "user_handle": passkey.get("user_handle"), "private_key": private_key}
    del private_key
    try:
        return _sign_in(lease, page_work, epoch, credentials, submit_path="/login/passkey",
                        extra={"credential": credential})
    finally:
        credential.clear()
        credentials.clear()


def _sign_in(lease, page_work, epoch, credentials: dict, *, submit_path: str = "/login/submit",
             extra: Optional[dict] = None) -> tuple[int, dict]:
    from tools.browser_broker.lease_agent import BadRequest, parse_login_request
    try:
        parse_login_request(page_work)
    except BadRequest as exc:
        return 200, {"authenticated": False, "human_required": False,
                     "reason": "stored-login-invalid", "detail": str(exc)[:200]}

    # 1. Lock against the caller (row, then the agent; fail closed).
    refusal = _command_refusal(lease)
    if refusal:
        raise _Reply(409, refusal)
    if not store.transition(lease.lease_hash, epoch=epoch, to="locked", expect=("ready",),
                            lock_holder="privileged", last_activity=time.time()):
        raise _Reply(409, _command_refusal(store.get(lease.lease_hash)) or {"error": "busy"})
    handed_over = False
    agent_locked = False
    reason = "error"
    try:
        agent_locked = containers.agent_lock(lease, True)
        if not agent_locked:
            reason = "agent-lock-failed"
            return 502, {"authenticated": False, "human_required": False, "reason": reason}
        # 2. Check the page before any secret exists.
        status, checked = containers.agent_request(lease.address, lease.secret, "POST",
                                                   "/login/check", page_work, timeout=35)
        if status != 200 or not checked.get("ok"):
            reason = checked.get("reason", "check-failed") if status == 200 else "agent-error"
            return 200, {"authenticated": False, "human_required": False, "reason": reason}
        # 3-6. Type, wait and clean up in the lease agent. The credential was
        #    opened from the vault before this call and is cleared by the caller.
        status, outcome = containers.agent_request(
            lease.address, lease.secret, "POST", submit_path,
            {**page_work, "credentials": credentials, **(extra or {})}, timeout=180)
        if status != 200:
            reason = "agent-error"
            return 502, {"authenticated": False, "human_required": False, "reason": reason}
        reason = str(outcome.get("reason", "unknown"))[:40]
        handed_over = bool(outcome.get("human_required"))
        return 200, {"authenticated": bool(outcome.get("authenticated")),
                     "human_required": handed_over, "reason": reason}
    finally:
        # 7. Unlock — or, on a verification-code request, pass to the operator
        #    (still locked against the caller; cleanup runs on their return).
        if handed_over:
            store.transition(lease.lease_hash, epoch=epoch, to="locked", expect=("locked",),
                             lock_holder="human", audit_op="secure-login", result=reason)
        elif not agent_locked or containers.agent_lock(lease, False):
            # (An agent that never confirmed the lock has nothing to unlock.)
            store.transition(lease.lease_hash, epoch=epoch, to="ready", expect=("locked",),
                             lock_holder=None, audit_op="secure-login", result=reason,
                             last_activity=time.time())
        else:
            # The agent may still be locked: keep the row locked (privileged) so
            # the reconciler's reclaim retries, rather than showing a false ready.
            store.transition(lease.lease_hash, epoch=epoch, to="locked", expect=("locked",),
                             audit_op="secure-login", result=f"{reason}:unlock-unconfirmed")


async def post_secure_login(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "body is not JSON"}, status_code=400)
    return await _serve(secure_login, request,
                        request.path_params["lease"], body)


def passkey_enroll(caller, lease_id: str, body) -> tuple[int, dict]:
    """Enroll a passkey for the site the lease is on, held only by the broker.

    ``{"action": "start"}`` gives the page an empty virtual authenticator;
    then the operator or the caller accepts the site's passkey offer.
    ``{"action": "finish", "steps": [...], "frame"?: origin}`` takes the one
    credential the site created, seals its private key into the operator's
    audited vault and stores its public facts with the steps that start the
    site's passkey sign-in. Only a site whose login record allows this
    workspace (approved through the operator's deposits) can hold one."""
    from tools.browser_broker.lease_agent import BadRequest, parse_login_request
    from tools.dashboard.plugins.browser import logins

    scope = _scope(caller)
    lease = _owned_lease(scope, lease_id)
    if not isinstance(body, dict) or body.get("action") not in ("start", "finish") \
            or set(body) - {"action", "steps", "frame"} \
            or (body["action"] == "start" and set(body) != {"action"}):
        raise _Reply(400, {"error": 'body is {"action": "start"} or {"action": "finish", "steps", "frame"?}'})
    refusal = _command_refusal(lease)
    if refusal:
        raise _Reply(409, refusal)
    origin = _page_origin(lease)
    if origin is None:
        return 200, {"enrolled": False, "reason": "page-not-https"}
    principal = _session_principal(caller, scope.session)
    try:
        login_store = _secrets_pool().submit(logins.open_store, scope.session).result(timeout=30)
    except logins.GrantNeeded as needed:
        return _grant_reply(principal, needed)
    record = _secrets_pool().submit(login_store.get, origin).result(timeout=30)
    if not isinstance(record, dict):
        return 200, {"enrolled": False, "reason": "not-provisioned"}
    if not logins.allowed(record, scope.org, scope.workspace):
        return 200, {"enrolled": False, "reason": "workspace-not-allowed"}
    if body["action"] == "start":
        status, reply = containers.agent_request(lease.address, lease.secret, "POST",
                                                 "/passkey/enroll/start", {}, timeout=35)
        return (200, {"started": True}) if status == 200 and reply.get("ready") else \
            (502, {"started": False, "reason": "agent-error"})
    args = {"steps": body.get("steps")}
    if body.get("frame") is not None:
        args["frame"] = body["frame"]
    try:
        parse_login_request({"origin": origin, "function": "passkey-steps", "args": args})
    except BadRequest as exc:
        raise _Reply(400, {"error": str(exc)}) from exc
    status, reply = containers.agent_request(lease.address, lease.secret, "POST",
                                             "/passkey/enroll/finish", {}, timeout=35)
    credential = reply.get("credential") if status == 200 and reply.get("enrolled") else None
    if not isinstance(credential, dict):
        return 200, {"enrolled": False, "reason": (reply or {}).get("reason", "agent-error")}
    host = origin.split("//", 1)[1].rsplit(":", 1)[0]
    rp_id = str(credential.get("rp_id") or "")
    if not rp_id or not (host == rp_id or host.endswith("." + rp_id)) or "." not in rp_id:
        credential.clear()
        return 200, {"enrolled": False, "reason": "rp-id-not-this-site"}
    try:
        digest = logins.record_digest(origin, record)
        name = logins.passkey_vault_name(login_store, origin, f'{digest}|{credential["credential_id"]}')
        _secrets_pool().submit(logins.store_secret, name, credential["private_key"]).result(timeout=30)
        item = {"credential_id": credential["credential_id"], "rp_id": credential["rp_id"],
                "user_handle": credential.get("user_handle"), "steps": args["steps"],
                "frame": args.get("frame"), "vault_name": name, "record_digest": digest}
        _secrets_pool().submit(login_store.put, logins.passkey_item(origin), item).result(timeout=30)
    finally:
        credential.clear()
    return 201, {"enrolled": True, "origin": origin, "rp_id": item["rp_id"]}


async def post_passkey(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "body is not JSON"}, status_code=400)
    return await _serve(passkey_enroll, request,
                        request.path_params["lease"], body)


async def post_login(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "body is not JSON"}, status_code=400)
    return await _serve(provision_login, request, body)


async def get_login(request: Request) -> JSONResponse:
    return await _serve(login_status, request,
                        request.query_params.get("origin", ""))


def _file_source(caller, lease_id: str, file_id: str):
    scope = _scope(caller)
    lease = _owned_lease(scope, lease_id)
    if not _FILE_ID_RE.fullmatch(file_id or ""):
        raise _Reply(404, {"error": "not found"})
    if not lease.address or lease.state in store.FINAL_STATES or lease.state == "releasing":
        raise _Reply(409, {"error": "gone"})
    import urllib.error
    import urllib.request

    req = urllib.request.Request(
        f"http://{lease.address}:{containers.AGENT_PORT}/files/{file_id}",
        headers={"X-Lease-Secret": lease.secret})
    try:
        response = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as exc:
        raise _Reply(404 if exc.code == 404 else 502, {"error": "no such file"}) from None
    return response


async def get_file(request: Request):
    """A file a download or fetch command saved in the lease, streamed to
    the lease's owner. The file id is the one the command returned."""
    try:
        response = await asyncio.to_thread(
            _file_source, request,
            request.path_params["lease"], request.path_params["file_id"])
    except _Reply as reply:
        return JSONResponse(reply.payload, status_code=reply.status)
    from starlette.responses import StreamingResponse

    length = response.headers.get("Content-Length")

    def chunks():
        with response:
            for chunk in iter(lambda: response.read(1 << 20), b""):
                yield chunk

    headers = {"Cache-Control": "no-store"}
    if length:
        headers["Content-Length"] = length
    return StreamingResponse(chunks(), media_type="application/octet-stream", headers=headers)


def delete_file(caller, lease_id: str, file_id: str) -> tuple[int, dict]:
    """Delete a lease file, freeing its share of the lease's disk quota."""
    scope = _scope(caller)
    lease = _owned_lease(scope, lease_id)
    if not _FILE_ID_RE.fullmatch(file_id or ""):
        raise _Reply(404, {"error": "not found"})
    if not lease.address or lease.state in store.FINAL_STATES or lease.state == "releasing":
        raise _Reply(409, {"error": "gone"})
    status, reply = containers.agent_request(lease.address, lease.secret, "DELETE",
                                             f"/files/{file_id}", timeout=15)
    if status == 404:
        raise _Reply(404, {"error": "no such file"})
    if status != 200:
        raise _Reply(502, {"error": "lease agent refused"})
    return 200, {"deleted": True}


async def del_file(request: Request) -> JSONResponse:
    return await _serve(delete_file, request,
                        request.path_params["lease"], request.path_params["file_id"])


def read_notifications(caller, query) -> tuple[int, dict]:
    """The website notifications a running lease on one of the caller's
    persistent stores showed, as the lease keeps them. For the lease's owner
    and, on a standing lease, the session its autonomy.browser.standing row
    names; anyone else, or no running lease, is 404."""
    from tools.browser_broker.profiles import PROFILE_NAME_RE

    scope = _scope(caller)
    store_name, since = query.get("store", ""), query.get("since", "0")
    if not PROFILE_NAME_RE.fullmatch(store_name) or not since.isdigit() or len(since) > 12:
        raise _Reply(400, {"error": "store must be a persistent store name and since an integer"})
    lease = next((l for l in store.list_leases(("ready", "busy", "locked"))
                  if l.profile_kind == "persistent" and l.profile_name == store_name
                  and l.org == scope.org and l.workspace == scope.workspace and l.address), None)
    if lease is None or scope.session not in (lease.session, reconciler.standing_target(lease, {})):
        raise _Reply(404, {"error": "no running lease on that store"})
    status, page = containers.agent_request(lease.address, lease.secret, "GET",
                                            f"/notifications?since={int(since)}", timeout=5)
    if status != 200:
        raise _Reply(502, {"error": "the lease did not answer"})
    return 200, {"store": store_name, **page}


async def get_notifications(request: Request) -> JSONResponse:
    return await _serve(read_notifications, request,
                        dict(request.query_params))


async def _serve(fn, *args) -> JSONResponse:
    try:
        status, payload = await asyncio.to_thread(fn, *args)
    except _Reply as reply:
        status, payload = reply.status, reply.payload
    return JSONResponse(payload, status_code=status)


async def post_lease(request: Request) -> JSONResponse:
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "body is not JSON"}, status_code=400)
    response = await _serve(create_lease, request, body)
    if response.status_code == 201:
        import json as _json
        lease_id = _json.loads(response.body).get("lease", "")
        await _refresh_session_icon(await asyncio.to_thread(_session_of, lease_id))
    return response


async def get_lease(request: Request) -> JSONResponse:
    return await _serve(lease_status, request,
                        request.path_params["lease"])


async def delete_lease(request: Request) -> JSONResponse:
    response = await _serve(release_lease, request,
                            request.path_params["lease"])
    if response.status_code == 200:
        await _refresh_session_icon(await asyncio.to_thread(_session_of, request.path_params["lease"]))
    return response


# ── response rules (operator only) ─────────────────────────────────────


def _rules_caller(request: Request):
    """The operator's local session (a host terminal): rules are the
    operator's to state, and opening the sealed store needs a session the
    browser capability can hold the store's release for."""
    from tools.dashboard.api_auth import ApiPrincipalKind, principal_from_request, require_global_api_authority

    refused = require_global_api_authority(request)
    if refused is not None:
        raise _Reply(refused.status_code, {"error": "operator authority required"})
    origin_header = request.headers.get("origin")
    if origin_header and not viewer.same_origin(origin_header, request.headers.get("host")):
        raise _Reply(403, {"error": "cross-origin request refused"})
    principal = principal_from_request(request)
    if principal.kind is not ApiPrincipalKind.LOCAL_SESSION or not principal.subject:
        raise _Reply(400, {"error": "use a host terminal session to read or set response rules"})
    return principal


def response_rules(principal, caller, origin: str, rules) -> tuple[int, dict]:
    """GET (rules None) or set an origin's response rules in the sealed
    sign-in store. An empty list removes them."""
    from tools.browser_broker.observe import ObserveError, parse_response_rules
    from tools.dashboard.plugins.browser import logins

    canonical = logins.canonical_origin(origin or "")
    if canonical is None:
        raise _Reply(400, {"error": "origin must be an https origin"})
    try:
        login_store = _secrets_pool().submit(logins.open_store, principal.subject).result(timeout=30)
    except logins.GrantNeeded as needed:
        return _grant_reply(principal, needed)
    item = logins.response_rules_item(canonical)
    if rules is None:
        record = _secrets_pool().submit(login_store.get, item).result(timeout=30)
        return 200, {"origin": canonical, "rules": (record or {}).get("rules", [])}
    try:
        checked = parse_response_rules(rules)
    except ObserveError as exc:
        raise _Reply(400, {"error": str(exc)}) from exc
    if checked:
        _secrets_pool().submit(login_store.put, item, {"rules": checked}).result(timeout=30)
    else:
        _secrets_pool().submit(login_store.delete, item).result(timeout=30)
    return 200, {"origin": canonical, "rules": checked}


async def get_response_rules(request: Request) -> JSONResponse:
    try:
        principal = _rules_caller(request)
    except _Reply as reply:
        return JSONResponse(reply.payload, status_code=reply.status)
    return await _serve(response_rules, principal, request,
                        request.query_params.get("origin", ""), None)


async def put_response_rules(request: Request) -> JSONResponse:
    try:
        principal = _rules_caller(request)
        body = await request.json()
    except _Reply as reply:
        return JSONResponse(reply.payload, status_code=reply.status)
    except ValueError:
        return JSONResponse({"error": "body is not JSON"}, status_code=400)
    if not isinstance(body, dict) or set(body) != {"origin", "rules"}:
        return JSONResponse({"error": "body is {origin, rules}"}, status_code=400)
    return await _serve(response_rules, principal, request,
                        body["origin"], body["rules"])


# ── operator side (auto-8q7oe.7) ───────────────────────────────────────

from starlette.routing import WebSocketRoute  # noqa: E402
from starlette.websockets import WebSocket, WebSocketDisconnect  # noqa: E402

from tools.dashboard.plugins.browser import viewer  # noqa: E402

_VIEWER_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


def _operator_refusal(request: Request):
    """Global operator authority and the dashboard's own origin, or a reply."""
    from tools.dashboard.api_auth import require_global_api_authority

    refused = require_global_api_authority(request)
    if refused is not None:
        return refused
    if request.method != "GET" and not viewer.same_origin(
            request.headers.get("origin"), request.headers.get("host")):
        return JSONResponse({"error": "cross-origin request refused"}, status_code=403)
    return None


def operator_leases() -> list[dict]:
    from tools.dashboard.dao import dashboard_db

    out = []
    snapshot = containers.usage_snapshot()  # cached: the list never waits on docker
    for lease in store.list_leases():
        row = dashboard_db.get_session(lease.session) or {}
        running = lease.state in ("starting", "ready", "busy", "locked", "unhealthy")
        usage = snapshot.get(lease.container_name) if running else None
        usage = usage or {"cpu": None, "mem_mb": None}
        out.append({
            "lease_ref": lease.lease_hash[:16], "session": lease.session,
            "session_label": row.get("label") or lease.session,
            "profile_kind": lease.profile_kind, "profile_name": lease.profile_name,
            "state": lease.state, "lock_holder": lease.lock_holder,
            "created_at": lease.created_at, "expires_at": lease.expires_at, **usage,
        })
    return out


async def get_operator_leases(request: Request) -> JSONResponse:
    refused = _operator_refusal(request)
    if refused is not None:
        return refused
    leases = await asyncio.to_thread(operator_leases)
    limits = await asyncio.to_thread(reconciler.defaults)
    return JSONResponse({"leases": leases, "limits": {"max_leases": limits["max_leases"],
                                                      "memory_mb": limits["memory_mb"]}})


async def post_control(request: Request) -> JSONResponse:
    refused = _operator_refusal(request)
    if refused is not None:
        return refused
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "body is not JSON"}, status_code=400)
    action, viewer_id = (body or {}).get("action"), (body or {}).get("viewer")
    if action not in ("take", "return") or not isinstance(viewer_id, str) \
            or not _VIEWER_RE.fullmatch(viewer_id):
        return JSONResponse({"error": 'body must be {"action": "take"|"return", "viewer"}'},
                            status_code=400)
    lease = await asyncio.to_thread(viewer.find_lease, request.path_params["lease"])
    if lease is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    fn = viewer.take_control if action == "take" else viewer.return_control
    try:
        result = await asyncio.to_thread(fn, lease, viewer_id)
    except viewer.ControlRefused as exc:
        return JSONResponse({"error": exc.error}, status_code=exc.status)
    await _refresh_session_icon(lease.session)  # the globe turns amber / back
    return JSONResponse(result)


class _WsReader:
    """Byte-exact reads over WebSocket binary messages (handshake only)."""

    def __init__(self, websocket: WebSocket):
        self.ws, self.buffer = websocket, b""

    async def read(self, n: int) -> bytes:
        while len(self.buffer) < n:
            self.buffer += await self.ws.receive_bytes()
        data, self.buffer = self.buffer[:n], self.buffer[n:]
        return data


async def ws_view(websocket: WebSocket) -> None:
    """Relay VNC between the operator's noVNC and the lease's x11vnc."""
    headers = websocket.headers
    if not viewer.same_origin(headers.get("origin"), headers.get("host")):
        await websocket.close(code=4403)
        return
    if await asyncio.to_thread(viewer.organization_bearer, headers.get("authorization")):
        await websocket.close(code=4403)
        return
    viewer_id = websocket.query_params.get("viewer", "")
    lease = await asyncio.to_thread(viewer.find_lease, websocket.path_params["lease"])
    if lease is None or not _VIEWER_RE.fullmatch(viewer_id) or not lease.address:
        await websocket.close(code=4404)
        return
    try:
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(lease.address, viewer.VNC_PORT), timeout=5)
        await asyncio.wait_for(_server_handshake(reader, writer, lease), timeout=10)
    except Exception:
        logger.warning("browser viewer: cannot reach VNC for %s", lease.container_name, exc_info=True)
        await websocket.close(code=4502)
        return
    offered = websocket.scope.get("subprotocols") or []
    await websocket.accept(subprotocol="binary" if "binary" in offered else None)
    state = viewer._control(lease.lease_hash)
    state.viewers.add(viewer_id)
    loop = asyncio.get_running_loop()
    try:
        client = _WsReader(websocket)
        await websocket.send_bytes(viewer.RFB_VERSION)
        await client.read(12)
        await websocket.send_bytes(bytes([1, 1]))          # one security type: None
        if (await client.read(1)) != b"\x01":
            return
        await websocket.send_bytes(struct.pack(">I", 0))    # security result: OK
        await client.read(1)                                 # ClientInit
        writer.write(b"\x01")                               # always shared: many viewers watch
        await writer.drain()
        await _relay(websocket, client, reader, writer, lease, viewer_id)
    except (WebSocketDisconnect, ConnectionError, asyncio.IncompleteReadError, viewer.ProtocolError):
        pass
    finally:
        writer.close()
        viewer.viewer_left(lease.lease_hash, viewer_id, loop)


async def _server_handshake(reader, writer, lease: store.Lease) -> None:
    await reader.readexactly(12)
    writer.write(viewer.RFB_VERSION)
    types = await reader.readexactly((await reader.readexactly(1))[0])
    if 2 not in types:
        raise viewer.ProtocolError("the lease's VNC server does not offer VNC authentication")
    writer.write(b"\x02")
    challenge = await reader.readexactly(16)
    password = await asyncio.to_thread(lambda: lease.vnc_password)
    writer.write(viewer.vnc_auth_response(password, challenge))
    await writer.drain()
    if struct.unpack(">I", await reader.readexactly(4))[0] != 0:
        raise viewer.ProtocolError("the lease's VNC server refused the password")


async def _relay(websocket, client, reader, writer, lease, viewer_id) -> None:
    from tools.dashboard import unlock_routes

    filt = viewer.ClientFilter()
    last_activity = [0.0]

    async def lease_to_operator():
        while True:
            data = await reader.read(65536)
            if not data:
                return
            await websocket.send_bytes(data)

    async def operator_to_lease():
        if client.buffer:  # bytes that arrived with the handshake
            pending, client.buffer = client.buffer, b""
            await _forward(pending)
        while True:
            await _forward(await websocket.receive_bytes())

    async def _forward(data: bytes):
        allowed = viewer.holds_control(lease.lease_hash, viewer_id)
        out, saw_input = filt.feed(data, allowed)
        if out:
            writer.write(out)
            await writer.drain()
        if saw_input and allowed and time.monotonic() - last_activity[0] >= viewer.ACTIVITY_WRITE_S:
            last_activity[0] = time.monotonic()
            epoch = reconciler.epoch()
            if epoch is not None:
                await asyncio.to_thread(store.update, lease.lease_hash, epoch=epoch,
                                        last_activity=time.time())

    async def session_still_valid():
        while True:
            await asyncio.sleep(viewer.SESSION_RECHECK_S)
            if unlock_routes.gate_enforced() and \
                    await asyncio.to_thread(unlock_routes.session_from_request, websocket) is None:
                await websocket.close(code=4401)
                return
            fresh = await asyncio.to_thread(store.get, lease.lease_hash)
            if fresh is None or fresh.state in store.FINAL_STATES + ("releasing",):
                await websocket.close(code=4410)
                return

    tasks = [asyncio.create_task(t()) for t in (lease_to_operator, operator_to_lease, session_still_valid)]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()


# ── session viewer icon ────────────────────────────────────────────────

_GLOBE_SVG = (
    '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.5" '
    'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<circle cx="10" cy="10" r="7.25"></circle>'
    '<path d="M2.75 10h14.5M10 2.75c2 2 3 4.4 3 7.25s-1 5.25-3 7.25c-2-2-3-4.4-3-7.25s1-5.25 3-7.25z"></path>'
    '</svg>'
)
_RUNNING = ("starting", "ready", "busy", "locked", "unhealthy")


def session_contributions(session_ids: list[str], request) -> dict[str, list[dict]]:
    """A globe on each session that has a browser running, linking to its live
    view. Operator only: the viewer is operator-only, and an agent session must
    not learn about other sessions' browsers."""
    from tools.dashboard import api_auth

    result: dict[str, list[dict]] = {session_id: [] for session_id in session_ids}
    if not api_auth.principal_from_request(request).global_authority:
        return result
    for lease in store.list_leases(_RUNNING):
        if lease.session not in result:
            continue
        operator = lease.state == "locked" and lease.lock_holder == "human"
        result[lease.session].append({
            "id": lease.lease_hash[:16], "kind": "action", "label": "Browser",
            "title": "Operator has control of this browser" if operator else "Open this session's browser",
            "href": f"/browser/{lease.lease_hash[:16]}", "icon_svg": _GLOBE_SVG,
            "accent": "#f59e0b" if operator else "#38bdf8", "hard_reload": True,
        })
    return result


async def _refresh_session_icon(session: str | None) -> None:
    if not session:
        return
    try:
        from tools.dashboard.event_bus import event_bus
        from tools.dashboard.plugin_api.session_contributions import SESSION_CONTRIBUTIONS_TOPIC

        await event_bus.broadcast(SESSION_CONTRIBUTIONS_TOPIC, {"session_id": session}, dedup=False)
    except Exception:
        logger.debug("browser: session icon refresh failed", exc_info=True)


def _session_of(lease_key: str) -> str | None:
    lease_hash = store.lease_hash(lease_key) if lease_key.startswith("brl_") else None
    lease = store.get(lease_hash) if lease_hash else viewer_find(lease_key)
    return lease.session if lease is not None else None


def viewer_find(lease_ref: str):
    from tools.dashboard.plugins.browser import viewer as browser_viewer
    return browser_viewer.find_lease(lease_ref)


_PAGE = Path(__file__).resolve().parent.parent / "browser.html"


async def browser_page(request: Request):
    """The operator's lease list (/browser) and viewer (/browser/{lease}). The
    dashboard sign-in gate covers these paths; the page carries no data and
    reads everything from the operator-authority APIs."""
    from starlette.responses import FileResponse

    return FileResponse(_PAGE, media_type="text/html", headers={"Cache-Control": "no-store"})


ROUTES = [
    Route("/browser", browser_page, methods=["GET"]),
    Route("/browser/{lease}", browser_page, methods=["GET"]),
    Route("/api/browser/leases", post_lease, methods=["POST"]),
    Route("/api/browser/leases/{lease}", get_lease, methods=["GET"]),
    Route("/api/browser/leases/{lease}", delete_lease, methods=["DELETE"]),
    Route("/api/browser/leases/{lease}/commands", post_command, methods=["POST"]),
    Route("/api/browser/leases/{lease}/secure-login", post_secure_login, methods=["POST"]),
    Route("/api/browser/leases/{lease}/files/{file_id}", get_file, methods=["GET"]),
    Route("/api/browser/leases/{lease}/files/{file_id}", del_file, methods=["DELETE"]),
    Route("/api/browser/logins", post_login, methods=["POST"]),
    Route("/api/browser/leases/{lease}/passkey", post_passkey, methods=["POST"]),
    Route("/api/browser/logins", get_login, methods=["GET"]),
    Route("/api/browser/notifications", get_notifications, methods=["GET"]),
    Route("/api/browser/operator/leases", get_operator_leases, methods=["GET"]),
    Route("/api/browser/response-rules", get_response_rules, methods=["GET"]),
    Route("/api/browser/response-rules", put_response_rules, methods=["PUT"]),
    Route("/api/browser/leases/{lease}/control", post_control, methods=["POST"]),
    WebSocketRoute("/ws/browser/{lease}/view", ws_view),
]
