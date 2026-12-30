"""Dashboard UNLOCK gate — the human sign-in layer (Gate 1: access).

The enforcement half of the identity system whose enrollment half lives
in :mod:`identity_routes` (model notes ``graph://53f65f2f-d73`` two-gate
matrix, ``graph://80ef5131-9f0`` fail-open-then-enforce + password-as-
access-floor, mockup design d49be06b 'Unlock' state). Four pieces:

* **Passkey unlock** — the WebAuthn ASSERT ceremony ('Unlock with
  Face ID'). Same ceremony discipline as the register side: the
  challenge + RP ID + origin are frozen server-side at options time,
  single-use, 10-minute TTL, the completion must arrive on the host
  that minted the options, and minting new options invalidates prior
  pending ceremonies for the same personal identity + RP ID. Verification is
  py_webauthn ``verify_authentication_response`` against the STORED
  credential public key + sign count; a sign-count regression (clone
  signal) is a rejection, and the stored count advances on success.

* **Password unlock** — the always-available floor. The browser fetches
  the armored personal root (``GET /api/identity/personal``), decrypts
  it locally with the password (I1: the password and the plaintext seed
  never leave the browser), and proves possession by signing a
  server-minted single-use challenge with the root key. The server
  verifies the Ed25519 signature against the stored ``root_pub``.
  Removing the last passkey therefore never locks the user out — the
  password path needs no enrolled credential.

* **Approval unlock** — a headless session raises an ordinary pending
  approval with a one-use ephemeral key. An authenticated operator signs the
  server-frozen two-hour ``dashboard:ui`` grant with the personal root; the
  requester proves possession of the ephemeral private key and atomically
  redeems that grant into the same revocable session store.

* **The session + the gate** — success on either path mints a signed,
  tamper-evident session token (HMAC-SHA256 over a server-side secret)
  set as an HttpOnly cookie. :class:`HumanGateMiddleware` enforces it
  on the HUMAN/BROWSER path only — page loads, page fragments, and the
  browser websockets — per fail-open-then-enforce: with NO human auth
  method enrolled (no personal identity, no passkey) everything stays
  open so bootstrap can't lock itself out; the moment one exists,
  enforcement is on, automatically.

CRITICAL SCOPE LINE (do not move it): container sessions — the graph
CLI, the dispatcher, every agent — talk to this dashboard exclusively
through ``/api/...`` routes. Those stay FAIL-OPEN here; agent network
auth is a separate, later layer. The ONLY ``/api`` paths this gate
covers are the passkey *enrollment* endpoints, because leaving those
open once enforcement is on would let anyone on the network enroll
their own credential and walk through the front door. Agents never
enroll passkeys, so gating enrollment cannot lock an agent out.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
import urllib.parse
from pathlib import Path
from typing import NamedTuple

from starlette.requests import HTTPConnection, Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from tools.graph import settings_ops
from tools.graph.db import GraphDBNotReady
from tools.data_paths import resolve_store

logger = logging.getLogger(__name__)
from tools.dashboard import cookies
from tools.dashboard.dao import identity_sessions
from tools.dashboard.dashboard_access_approvals import (
    GRANT_SIGNING_DOMAIN as APPROVAL_GRANT_SIGNING_DOMAIN,
    REDEEM_SIGNING_DOMAIN as APPROVAL_REDEEM_SIGNING_DOMAIN,
    valid_nonce as _valid_approval_nonce,
)
from tools.dashboard.network_routes import _mock_mode
from tools.dashboard.identity_routes import (
    PENDING_MAX,
    PENDING_TTL_S,
    _b64url,
    _b64url_decode,
    _client_challenge,
    _now,
    _passkey_rows,
    _personal_member,
    _rp_from_request,
)
from tools.graph.schemas.personal_identity import (
    PASSKEY_REVISION,
    PASSKEY_SET_ID,
)

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent

#: Domain separator for the password-unlock proof — the browser signs
#: this prefix + canonical JSON, never a bare challenge, so an unlock
#: signature can never be replayed as a registry request or a cert
#: (which use their own domains).
UNLOCK_SIGNING_DOMAIN = b"autonomy.identity.unlock.v1\n"
FACTOR_ACCESS_UNLOCK_DOMAIN = b"autonomy.identity.factor-access-unlock.v1\n"

#: Recovery kill-switch (bead auto-dmnm9). Env-ONLY — nothing derived
#: from a request may ever feed this decision. Only these EXPLICIT
#: values disable the gate; unset, empty, or anything else (including
#: typos like "of") keeps enforcement ON — the switch fails safe.
_AUTH_DISABLING_VALUES = frozenset({"off", "0", "false", "no"})


def gate_disabled() -> bool:
    """True only while DASHBOARD_AUTH holds an explicit disabling value
    (off/0/false/no, case-insensitive). The operator's escape hatch if
    an unlock ever breaks; read per call so tests and in-process flips
    take effect immediately."""
    value = os.environ.get("DASHBOARD_AUTH")
    return value is not None and value.strip().lower() in _AUTH_DISABLING_VALUES


SESSION_COOKIE = "autonomy_dashboard_session"
#: 'Persistent session' per the two-gate model — access only; signing
#: authority still re-proves itself per action with the password.
SESSION_TTL_S = 7 * 24 * 3600

#: Pending ASSERT ceremonies: challenge(b64url) → {rp_id, origin, expires}.
#: Same store discipline as the register side.
_assert_pending: dict[str, dict] = {}

#: Pending PASSWORD challenges: challenge(hex) → {origin, expires}.
_pw_pending: dict[str, dict] = {}


def _prune(store: dict, *, reserve: int = 0) -> None:
    """Expire old ceremonies and reserve bounded FIFO capacity for new ones."""
    cutoff = _now()
    for key in [k for k, p in store.items() if p["expires"] <= cutoff]:
        store.pop(key, None)
    limit = max(PENDING_MAX - reserve, 0)
    while len(store) > limit:
        store.pop(next(iter(store)))


# ── session tokens ────────────────────────────────────────────────────


def _secret_path() -> Path:
    """Return the session realm's manifest-rooted secret path.

    The secret and ``identity_sessions`` store deliberately share one root.
    An independent secret override used to let a deployment move the grant
    database without its cookie/destination identity (or vice versa), creating
    a split realm.  The manifest's ``roots_with`` relationship is now the only
    production resolver.
    """
    return resolve_store("dashboard_session_secret")


_secret_cache: dict = {"path": None, "value": None}


def _session_secret() -> bytes:
    """The HMAC key for session tokens — generated once, file-persisted
    (0600) so sessions survive dashboard restarts."""
    path = _secret_path()
    if _secret_cache["path"] == path and _secret_cache["value"]:
        return _secret_cache["value"]
    try:
        raw = bytes.fromhex(path.read_text().strip())
        if len(raw) < 32:
            raise ValueError("secret too short")
    except (FileNotFoundError, ValueError):
        raw = secrets.token_bytes(32)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # O_EXCL so concurrent workers can't clobber each other: the
            # first to create the file wins, the losers read the winner's
            # value back — otherwise each worker would cache its own
            # secret and reject the others' cookies (random 401s behind a
            # load balancer).
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                os.write(fd, raw.hex().encode("ascii"))
            finally:
                os.close(fd)
        except FileExistsError:
            raw = bytes.fromhex(path.read_text().strip())
    _secret_cache["path"] = path
    _secret_cache["value"] = raw
    return raw


def _request_session_metadata(request: Request | None) -> tuple[str | None, str | None]:
    if request is None:
        return None, None
    user_agent = (request.headers.get("user-agent") or "").strip()[:1024] or None
    source_ip = request.client.host[:128] if request.client and request.client.host else None
    return user_agent, source_ip


def mint_session_token(method: str, *, request: Request | None = None,
                       credential_id: str | None = None,
                       grantee: str | None = None, scope=None,
                       expires_at: int | None = None,
                       root_proof: bool | None = None) -> str:
    """Persist and sign a revocable dashboard session token.

    The durable row is written before the token can reach a caller.  A valid
    HMAC without its matching active row is deliberately not a session.
    """
    issued_at = int(_now())
    expiry = expires_at if expires_at is not None else issued_at + SESSION_TTL_S
    payload = {
        "v": 1,
        "sid": secrets.token_hex(16),
        "method": method,
        "iat": issued_at,
        "exp": expiry,
    }
    secret = _session_secret()
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64url(hmac.new(secret, body.encode("ascii"), hashlib.sha256).digest())
    user_agent, source_ip = _request_session_metadata(request)
    identity_sessions.create_session(
        sid=payload["sid"], method=method, credential_id=credential_id,
        created_at=issued_at, expires_at=expiry, last_activity=_now(),
        user_agent=user_agent, source_ip=source_ip,
        grantee=grantee, scope=scope, root_proof=root_proof,
    )
    return f"{body}.{sig}"


def _token_for_persisted_session(*, sid: str, method: str, issued_at: int,
                                 expires_at: int, secret: bytes) -> str:
    """Sign token claims for a session already inserted transactionally."""
    payload = {
        "v": 1, "sid": sid, "method": method,
        "iat": issued_at, "exp": expires_at,
    }
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64url(hmac.new(secret, body.encode("ascii"), hashlib.sha256).digest())
    return f"{body}.{sig}"


def _verified_session_payload(token: str | None) -> dict | None:
    """Verify only the cookie's HMAC and structural signed claims."""
    if not token or not isinstance(token, str) or token.count(".") != 1:
        return None
    body, sig = token.split(".")
    try:
        expected = hmac.new(_session_secret(), body.encode("ascii"),
                            hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64url_decode(sig)):
            return None
        payload = json.loads(_b64url_decode(body))
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("v") != 1:
        return None
    if not isinstance(payload.get("sid"), str) or not payload["sid"] \
            or not isinstance(payload.get("method"), str) or not payload["method"] \
            or not isinstance(payload.get("iat"), int) \
            or isinstance(payload.get("iat"), bool) \
            or not isinstance(payload.get("exp"), int) \
            or isinstance(payload.get("exp"), bool) \
            or payload["exp"] <= payload["iat"]:
        return None
    return payload


def verify_session_token(token: str | None) -> dict | None:
    """The payload when both cookie and durable revocation state are valid.

    Store absence or failure is fail-closed.  The enrollment check remains
    store-independent, so an unenrolled dashboard still bootstraps open and the
    env-only recovery switch can always bypass this lookup.
    """
    payload = _verified_session_payload(token)
    if payload is None:
        return None
    try:
        active = identity_sessions.check_active(
            sid=payload["sid"], method=payload["method"],
            created_at=payload["iat"], expires_at=payload["exp"], now=_now(),
        )
    except identity_sessions.SessionStoreError:
        return None
    return payload if active else None


def attach_session_cookie(response: Response, request: Request, token: str,
                          *, max_age: int = SESSION_TTL_S) -> None:
    response.set_cookie(
        SESSION_COOKIE, token,
        max_age=max_age, path="/", httponly=True, samesite="lax",
        # Authentication never rides cleartext.  This also avoids trusting a
        # caller-controlled X-Forwarded-Proto header or a proxy that omits it.
        # The one exception is the first screen on http://localhost (the plain
        # listener, published on the host's loopback only): Safari drops a
        # Secure cookie there, where Chrome and Firefox keep it, so creating
        # an identity in Safari left every later onboarding call anonymous
        # (macOS run, 2026-12-03). Loopback never leaves the machine.
        secure=not _plain_loopback(request),
    )


#: Host names that are the machine itself; a browser treats them as a secure
#: context over plain HTTP.
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "[::1]", "::1"})


def _plain_loopback(request: Request) -> bool:
    """True for a plain-HTTP request addressed to a loopback host name: the
    first screen on ``http://localhost``. The scheme comes from the listener
    (the ASGI scope), never from a forwarded header."""
    if request.scope.get("scheme") != "http":
        return False
    host = (request.headers.get("host") or "").strip().lower()
    if host.startswith("["):
        name = host.split("]", 1)[0] + "]"
    else:
        name = host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return name in _LOOPBACK_HOSTS


def session_from_request(connection) -> dict | None:
    """The valid sign-in a request or a socket carries."""
    return cookies.ours(connection.headers, SESSION_COOKIE, verify_session_token)


# ── sessions of passkeys that are let in no more ──────────────────────

#: Sessions ended in this process. What such a browser still holds open (its
#: event stream, a terminal) asks here and closes.
_ended_sids: set[str] = set()


def session_ended(sid: str | None) -> bool:
    return sid is not None and sid in _ended_sids


def socket_sid(websocket) -> str | None:
    """The sign-in a socket was let in with, None where none is asked for (a
    fresh installation, the recovery switch). By the token's own claim: what
    the store says of it is asked when it matters."""
    if not gate_enforced():
        return None
    return (cookies.ours(websocket.headers, SESSION_COOKIE, _verified_session_payload) or {}).get("sid")


def delivers_while_signed_in(deliver, sid: str | None):
    """*deliver(bind, text)* of a voice socket, only while the sign-in the
    socket was opened with is active: the stored session is read, for it can
    have ended in another process, and one that cannot be read delivers
    nothing either. Without a *sid* no sign-in is asked for."""
    async def checked(bind: str, text: str) -> None:
        if sid is not None:
            try:
                row = await asyncio.to_thread(identity_sessions.get_session, sid, now=_now())
            except Exception as exc:
                raise PermissionError("your sign-in can't be checked right now") from exc
            if row is None or row["status"] != "active":
                raise PermissionError("your sign-in has ended")
        await deliver(bind, text)
    return checked


def request_sid(request: Request) -> str | None:
    """The dashboard session a request carries, None for any other caller."""
    return (session_from_request(request) or {}).get("sid")


class LetIn(NamedTuple):
    """The passkeys that open the dashboard: by their *access*, and those
    *entering* at all, the root policy's with a root proof."""

    access: frozenset[str]
    entering: frozenset[str]


def passkeys_let_in() -> LetIn | None:
    """Who is let in with a passkey now, by the signed policy; for an identity
    from before the policy, the enrolled ones. None when that is not known: no
    identity is stored, or that unsigned list is empty or lacks a row that
    could not be used, and so decides nothing. Raises when it cannot be read."""
    personal = _personal_member()
    armor = personal.payload.get("armored_private_key") if personal is not None else None
    if not armor:
        return None
    from tools.network.idkit.armor import armor_version

    if armor_version(armor) == 3:
        from tools.network.idkit.root_factor_policy import (
            access_passkey_ids,
            entering_passkey_ids,
            parse_armored_envelope,
        )
        envelope = parse_armored_envelope(armor)
        return LetIn(access_passkey_ids(envelope), entering_passkey_ids(envelope))
    enrolled = settings_ops.read_owned_set(PASSKEY_SET_ID, org=None)
    ids = [m.payload.get("credential_id") if isinstance(m.payload, dict) else None
           for m in enrolled.members]
    if not ids or None in ids or any(
            count for why, count in enrolled.dropped.items() if why != "deprecated_filtered"):
        return None
    return LetIn(frozenset(ids), frozenset(ids))


def shut_out(let_in: LetIn, credential_id: str, root_proof: bool | None) -> bool:
    """Whether a session this passkey opened may not go on. One opened with a
    root proof goes on while the passkey can enter at all; one opened by
    access, while it has access. One from before that was kept (None) counts
    as the first."""
    return credential_id not in (let_in.access if root_proof is False else let_in.entering)


def end_sessions_not_let_in(*, own: str | None = None, say_only: bool = False,
                            removed: str | None = None) -> dict:
    """End every active passkey session that would not be opened now.

    By state, not by event, so it can run at any time and twice: after a
    policy commit or a removal, when an identity row arrives by sync, and at
    a start. Password sessions are not looked at. Nobody is ended when the
    policy is absent or unreadable, or when a session does not say which
    passkey opened it. *own*, the session making the change, is reported and
    left for the caller, whose answer has to go out first. *removed*, a passkey
    just taken away here: its sessions end whatever is known of the policy.
    *say_only* ends nothing. Returns ``{ended, own, unknown, before, failed}``: *before*
    counts sessions left because nothing says how they were opened, of a
    passkey that has no access any more."""
    said = {"ended": 0, "own": False, "unknown": 0, "before": 0, "failed": 0}
    let_in = None
    try:
        sessions = identity_sessions.active_passkey_sessions(now=_now())
        try:
            let_in = passkeys_let_in()
        except Exception:
            if removed is None:
                raise
            logger.warning("the policy could not be read; only the removed passkey's sessions end",
                           exc_info=True)
            said["failed"] = 1
    except Exception:
        logger.warning("passkey sessions not checked against the policy; none ended", exc_info=True)
        return {**said, "failed": 1}
    if let_in is None:
        others = [s for s in sessions if removed is None or s[1] != removed]
        if others:
            logger.warning("who is let in with a passkey is not known here; none of %d "
                           "passkey sessions ended", len(others))
        sessions = [s for s in sessions if s not in others]
    for sid, credential_id, root_proof in sessions:
        if credential_id is None:
            said["unknown"] += 1
        elif credential_id != removed and not shut_out(let_in, credential_id, root_proof):
            if root_proof is None and credential_id not in let_in.access:
                said["before"] += 1
        elif sid == own:
            said["own"] = True
        elif say_only or end_passkey_session(sid):
            said["ended"] += 1
        else:
            said["failed"] += 1
    if any(said.values()):
        logger.warning("passkey sessions %s: %d not let in any more; left: %d of an unknown passkey, "
                       "%d that do not say how they were opened; %d could not be ended",
                       "that would end" if say_only else "ended",
                       said["ended"] + said["own"], said["unknown"], said["before"], said["failed"])
    return said


def end_password_sessions(own: str | None) -> int:
    """A password was changed or removed here: every other sign-in a password
    opened ends, and so do the links that would hand one on. *own*, the browser
    that made the change, stays; so do passkeys' sign-ins and approved ones.
    How many could not be ended. Asked at the change only: a sign-in doesn't
    say which password opened it, so a later look would end the new ones too."""
    from tools.dashboard import session_handoff

    session_handoff.void_sign_ins()
    try:
        others = [sid for sid in identity_sessions.active_password_sessions(now=_now()) if sid != own]
    except identity_sessions.SessionStoreError:
        logger.exception("the sign-ins of the password before could not be read; none ended")
        return 1
    return sum(not end_passkey_session(sid, reason="password_changed") for sid in others)


def end_passkey_session(sid: str, *, reason: str = "passkey_revoked") -> bool:
    """End one sign-in, and what its browser holds open."""
    try:
        identity_sessions.revoke_session(sid, reason=reason, now=_now())
    except identity_sessions.SessionStoreError:
        logger.exception("a session could not be ended (%s)", reason)
        return False
    _ended_sids.add(sid)
    return True


def end_all_others(own: str | None) -> bool:
    """The set-up's hold opens nothing any more, and neither does what was
    signed in with it: every sign-in but *own*, and the links that carry one."""
    from tools.dashboard import carried_hold, session_handoff

    session_handoff.void_sign_ins()
    carried_hold.forget()
    try:
        _ended_sids.update(identity_sessions.revoke_others(own, reason="the set-up's hold is gone", now=_now()))
    except identity_sessions.SessionStoreError:
        logger.exception("the sign-ins from before the password could not be ended")
        return False
    return True


# ── fail-open-then-enforce ────────────────────────────────────────────

#: Enrollment state is read at most once per TTL; identity_routes busts
#: the cache on writes so enforcement flips the moment enrollment lands.
_ENFORCE_TTL_S = 3.0
_ENROLLMENT_READ_RETRY_S = 0.1
_enforce_cache: dict = {"at": 0.0, "value": None}


def bust_enforce_cache() -> None:
    from tools.dashboard import unfinished_setup
    unfinished_setup.bust()
    _enforce_cache["at"] = 0.0


def gate_enforced() -> bool:
    """Whether the human gate actually demands a session right now.

    False means :class:`HumanGateMiddleware` admits a browser that carries no
    session cookie — either the env-only recovery switch is set or nothing is
    enrolled yet. Both are states in which the dashboard is deliberately open,
    so an API guard downstream cannot treat a cookie-less caller as an
    intruder: the gate already decided this one is the operator.

    Order matters and mirrors the middleware exactly. ``gate_disabled`` is
    read FIRST so the escape hatch survives a wedged settings DB that would
    make the enrollment read fail.
    """
    if gate_disabled():
        return False
    return human_auth_enrolled()


def human_auth_enrolled() -> bool:
    """True the moment ANY human auth method exists — a personal
    identity (password floor) or an enrolled passkey. This is the
    activation condition: False → the gate stays open (bootstrap is
    never locked out); True → the human path requires a session.

    SECURITY: enrollment is always read from explicit personal scope
    (``org=None``). It never follows the request's ``X-Graph-Org`` context or
    the process's ``GRAPH_ORG`` fallback, either of which could otherwise
    split enrollment from shell status and poison the shared cache.
    """
    if _mock_mode():
        return False
    now = _now()
    if _enforce_cache["value"] is not None \
            and now - _enforce_cache["at"] < _ENFORCE_TTL_S:
        return _enforce_cache["value"]
    try:
        for attempt in range(2):
            try:
                personal = _personal_member()
                has_identity = (
                    personal is not None
                    and bool(personal.payload.get("armored_private_key"))
                )
                enrolled = has_identity or bool(_passkey_rows())
                break
            except (GraphDBNotReady, sqlite3.OperationalError):
                if attempt:
                    raise
                time.sleep(_ENROLLMENT_READ_RETRY_S)
    except Exception:
        # Storage unreadable means enrollment is unverifiable, so enforce.
        # A fresh install reads empty and never reaches this branch;
        # DASHBOARD_AUTH remains the recovery path for a wedged store.
        return True
    _enforce_cache["value"] = enrolled
    _enforce_cache["at"] = now
    return enrolled


# ── passkey unlock (WebAuthn assert) ──────────────────────────────────


async def post_unlock_passkey_options(request: Request) -> JSONResponse:
    """Mint WebAuthn authentication options for this host's credentials.

    Challenge/RP ID/origin frozen here, exactly like the register side;
    only credentials enrolled for THIS host are offered (passkeys are
    domain-bound — a localhost credential cannot assert on .ts.net).
    """
    if _mock_mode():
        return JSONResponse({"ok": False,
                             "error": "mock dashboard has no passkeys"},
                            status_code=502)
    try:
        body = await request.json() if await request.body() else {}
    except Exception:
        logger.warning("vault bring-up refused (body-not-json)")
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "body must be a JSON object"},
                            status_code=400)
    rp_id, origin, rp_err = _rp_from_request(request)
    if rp_err is not None:
        return rp_err

    try:
        rows = [r for r in _passkey_rows()
                if r.payload.get("rp_id") == rp_id]
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read enrolled passkeys: {e}"},
                            status_code=500)
    if not rows:
        return JSONResponse({"ok": False, "fallback": "password", "error": (
            f"no passkey is enrolled for {rp_id!r} — unlock with your "
            "password instead"
        )}, status_code=409)

    from webauthn import generate_authentication_options, options_to_json
    from webauthn.helpers.structs import (
        AuthenticatorTransport,
        PublicKeyCredentialDescriptor,
        UserVerificationRequirement,
    )

    allow = []
    for row in rows:
        try:
            transports = [AuthenticatorTransport(t)
                          for t in row.payload.get("transports") or []]
            allow.append(PublicKeyCredentialDescriptor(
                id=_b64url_decode(row.payload["credential_id"]),
                transports=transports or None,
            ))
        except Exception:
            continue
    if not allow:
        return JSONResponse({"ok": False, "fallback": "password", "error": (
            "no stored credential for this host is readable — unlock with "
            "your password instead"
        )}, status_code=409)

    options = generate_authentication_options(
        rp_id=rp_id,
        allow_credentials=allow,
        # The access factor: the person must be verified (Face ID /
        # Touch ID / PIN), not merely present.
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    # Multiple browsers may legitimately start on the same RP ID.  Each
    # challenge is already single-use; keep concurrent ceremonies while the
    # global FIFO bound prevents abandoned-option memory growth.
    _prune(_assert_pending, reserve=1)
    _assert_pending[_b64url(options.challenge)] = {
        "rp_id": rp_id,
        "origin": origin,
        "expires": _now() + PENDING_TTL_S,
    }
    return JSONResponse({
        "ok": True,
        "rp_id": rp_id,
        "origin": origin,
        "options": json.loads(options_to_json(options)),
    })


async def post_unlock_passkey(request: Request) -> JSONResponse:
    """Verify an authenticator's assertion → mint the dashboard session.

    Body: ``{credential: <AuthenticationResponseJSON>, root_signature?}``. The
    pending ceremony is consumed on lookup (single-use); verification is
    pinned to the tuple frozen at options time and to the STORED
    credential public key. The stored sign count advances on success —
    py_webauthn rejects a regression (clone signal) for us. Under a v3 policy,
    the credential must either be enabled for dashboard access or accompany a
    personal-root signature made after its PRF opened the root.
    """
    if _mock_mode():
        return JSONResponse({"ok": False,
                             "error": "mock dashboard has no passkeys"},
                            status_code=502)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    if not isinstance(body, dict) or not set(body) <= {"credential", "root_signature"} \
            or set(body) not in ({"credential"}, {"credential", "root_signature"}) \
            or not isinstance(body.get("credential"), dict) \
            or ("root_signature" in body
                and not isinstance(body.get("root_signature"), str)):
        return JSONResponse({"ok": False, "error": (
            "body must carry 'credential' — the JSON-serialized "
            "navigator.credentials.get() result"
        )}, status_code=400)
    credential = body["credential"]
    challenge_key = _client_challenge(credential)
    _prune(_assert_pending)
    pending = _assert_pending.pop(challenge_key, None) if challenge_key else None
    if pending is None:
        return JSONResponse({"ok": False, "error": (
            "no pending unlock ceremony matches this response — request "
            "fresh options and retry (challenges are single-use and expire "
            "after 10 minutes)"
        )}, status_code=400)
    rp_id, origin, rp_err = _rp_from_request(request)
    if rp_err is not None:
        return rp_err
    if rp_id != pending["rp_id"] or origin != pending["origin"]:
        return JSONResponse({"ok": False, "error": (
            f"this unlock ceremony was started on {pending['origin']} but "
            f"is being completed from {origin} — ceremonies must complete "
            "on the host that minted them"
        )}, status_code=400)

    raw_id = credential.get("rawId") or credential.get("id")
    if not isinstance(raw_id, str):
        return JSONResponse({"ok": False, "error": (
            "the credential response carries no id"
        )}, status_code=400)
    try:
        row = next((r for r in _passkey_rows()
                    if r.payload.get("credential_id") == raw_id), None)
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read enrolled passkeys: {e}"},
                            status_code=500)
    if row is None or row.payload.get("rp_id") != pending["rp_id"]:
        return JSONResponse({"ok": False, "error": (
            "this credential is not enrolled for this host"
        )}, status_code=403)

    # The assertion is checked against the key the root-signed enrollment
    # statement names, never the row's own public_key: passkey rows sync
    # across the fleet unsigned (R4).
    from tools.network.idkit import enrollment
    from tools.network.idkit.errors import IdkitError

    try:
        personal = _personal_member()
        root_pub = personal.payload.get("root_pub") if personal is not None else None
        statement = enrollment.verify(row.payload.get("statement"), root_pub=root_pub)
    except (IdkitError, TypeError) as e:
        return JSONResponse({"ok": False, "error": (
            f"this credential's enrollment statement did not verify: {e}"
        )}, status_code=403)
    if statement.credential_id != raw_id or statement.rp_id != pending["rp_id"]:
        return JSONResponse({"ok": False, "error": (
            "this credential's enrollment statement names another credential"
        )}, status_code=403)

    from webauthn import verify_authentication_response
    from webauthn.helpers.exceptions import InvalidAuthenticationResponse

    try:
        verification = verify_authentication_response(
            credential=credential,
            expected_challenge=_b64url_decode(challenge_key),
            expected_rp_id=pending["rp_id"],
            expected_origin=pending["origin"],
            credential_public_key=bytes.fromhex(statement.credential_public_key),
            credential_current_sign_count=int(row.payload.get("sign_count") or 0),
            require_user_verification=True,
        )
    except InvalidAuthenticationResponse as e:
        return JSONResponse({"ok": False, "error": (
            f"passkey assertion did not verify: {e}"
        )}, status_code=403)
    except Exception as e:
        return JSONResponse({"ok": False, "error": (
            f"malformed passkey assertion response: {e}"
        )}, status_code=400)

    root_released = False
    try:
        personal = _personal_member()
        armor_text = (
            personal.payload.get("armored_private_key") if personal is not None else None
        )
        if armor_text:
            from tools.network.idkit.armor import armor_version
            if armor_version(armor_text) == 3:
                from tools.network.idkit.root_factor_policy import (
                    access_passkey_ids,
                    parse_armored_envelope,
                )
                envelope = parse_armored_envelope(armor_text)
                access_enabled = raw_id in access_passkey_ids(envelope)
                if "root_signature" in body:
                    from tools.network.idkit.keys import verify_signature
                    from tools.network.idkit.canonical import canonical_json
                    verify_signature(
                        envelope["root_pub"], body["root_signature"],
                        UNLOCK_SIGNING_DOMAIN + canonical_json({
                            "v": 1,
                            "challenge": challenge_key,
                            "origin": pending["origin"],
                        }),
                    )
                    root_released = True
                if not access_enabled and not root_released:
                    return JSONResponse({"ok": False, "error": (
                        "this passkey is not enabled for dashboard access and "
                        "did not provide a valid personal-root proof"
                    )}, status_code=403)
    except Exception:
        return JSONResponse({"ok": False, "error": (
            "the passkey's personal-root proof or factor policy did not verify"
        )}, status_code=403)

    payload = dict(row.payload)
    payload["sign_count"] = verification.new_sign_count
    try:
        # Advancing the stored sign count is a write to a protected
        # identity set; the unlock route carries the capability.
        with settings_ops.identity_write_context():
            settings_ops.upsert_by_key(
                PASSKEY_SET_ID, PASSKEY_REVISION, row.key, payload, org=None,
            )
    except Exception as e:
        return JSONResponse({"ok": False, "error": (
            f"could not advance the credential sign count: {e}"
        )}, status_code=500)

    response = JSONResponse({"ok": True, "method": "passkey",
                             "root_released": root_released})
    try:
        token = mint_session_token(
            "passkey", request=request, credential_id=raw_id,
            root_proof=root_released,
        )
    except (OSError, identity_sessions.SessionStoreError) as exc:
        return JSONResponse({"ok": False, "error": (
            "the credential verified, but the dashboard could not create a "
            f"revocable session: {exc}"
        )}, status_code=503)
    attach_session_cookie(response, request, token)
    return response


# ── password unlock (the floor) ───────────────────────────────────────


async def post_unlock_password_options(request: Request) -> JSONResponse:
    """Mint a single-use challenge for the password-unlock proof.

    The browser decrypts the personal armor with the password (locally —
    I1) and signs this challenge with the root key; possession of the
    decrypted root IS the password proof.
    """
    if _mock_mode():
        return JSONResponse({"ok": False,
                             "error": "mock dashboard has no identity"},
                            status_code=502)
    try:
        body = await request.json() if await request.body() else {}
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"ok": False, "error": "body must be a JSON object"},
                            status_code=400)
    rp_id, origin, rp_err = _rp_from_request(request)
    if rp_err is not None:
        return rp_err
    try:
        personal = _personal_member()
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read the personal identity: {e}"},
                            status_code=500)
    if personal is None or not personal.payload.get("armored_private_key"):
        return JSONResponse({"ok": False, "error": (
            "no personal identity is stored — there is nothing a password "
            "can unlock"
        )}, status_code=409)

    _prune(_pw_pending, reserve=1)
    challenge = secrets.token_hex(32)
    _pw_pending[challenge] = {
        "origin": origin,
        "expires": _now() + PENDING_TTL_S,
    }
    return JSONResponse({"ok": True, "challenge": challenge, "origin": origin,
                         "domain": UNLOCK_SIGNING_DOMAIN.decode("ascii")})


async def _complete_challenge_unlock(request: Request, method: str) -> JSONResponse:
    """Verify a root-key signature over a pending challenge → mint the session.

    Shared by every root-releasing unlock (``password`` and the combined MFA
    ``password + passkey``). Body: ``{challenge, signature}`` where
    ``signature`` is hex Ed25519 over ``UNLOCK_SIGNING_DOMAIN +
    canonical_json({v, challenge, origin})``. The server verifies against the
    STORED ``root_pub`` and never learns which factor(s) opened the armor —
    the browser gathers the factor(s), decrypts locally (I1), and signs. The
    ``method`` labels the resulting session.
    """
    if _mock_mode():
        return JSONResponse({"ok": False,
                             "error": "mock dashboard has no identity"},
                            status_code=502)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    root_shape = (
        isinstance(body, dict)
        and set(body) == {"challenge", "signature"}
        and isinstance(body.get("challenge"), str)
        and isinstance(body.get("signature"), str)
    )
    factor_shape = (
        method == "password"
        and isinstance(body, dict)
        and set(body) == {"challenge", "factor_id", "access_signature"}
        and all(isinstance(body.get(key), str)
                for key in ("challenge", "factor_id", "access_signature"))
    )
    if not root_shape and not factor_shape:
        return JSONResponse({"ok": False, "error": (
            "body must carry either challenge + root signature, or challenge + "
            "factor_id + factor access signature"
        )}, status_code=400)
    _prune(_pw_pending)
    pending = _pw_pending.pop(body["challenge"], None)
    if pending is None:
        return JSONResponse({"ok": False, "error": (
            "no pending unlock challenge matches — request a fresh one and "
            "retry (challenges are single-use and expire after 10 minutes)"
        )}, status_code=400)
    rp_id, origin, rp_err = _rp_from_request(request)
    if rp_err is not None:
        return rp_err
    if origin != pending["origin"]:
        return JSONResponse({"ok": False, "error": (
            f"this unlock challenge was minted on {pending['origin']} but "
            f"is being completed from {origin} — complete it on the host "
            "that minted it"
        )}, status_code=400)

    try:
        personal = _personal_member()
    except Exception as e:
        return JSONResponse({"ok": False,
                             "error": f"could not read the personal identity: {e}"},
                            status_code=500)
    if personal is None or not personal.payload.get("armored_private_key"):
        return JSONResponse({"ok": False, "error": (
            "no personal identity is stored"
        )}, status_code=409)
    root_pub = personal.payload.get("root_pub")
    if not root_pub:
        # Older rows might omit the optional column; the armor always
        # encloses the public half.
        from tools.network.idkit.armor import armor_root_pub
        try:
            root_pub = armor_root_pub(personal.payload["armored_private_key"])
        except Exception as e:
            return JSONResponse({"ok": False, "error": (
                f"the stored identity's public key is unreadable: {e}"
            )}, status_code=500)

    from tools.network.idkit.canonical import canonical_json
    from tools.network.idkit.errors import IdkitError
    from tools.network.idkit.keys import verify_signature

    root_released = root_shape
    if root_shape:
        message = UNLOCK_SIGNING_DOMAIN + canonical_json({
            "v": 1,
            "challenge": body["challenge"],
            "origin": pending["origin"],
        })
        try:
            verify_signature(root_pub, body["signature"], message)
        except IdkitError:
            return JSONResponse({"ok": False, "error": (
                "the unlock proof does not verify — the signing key is not "
                "this dashboard's personal root"
            )}, status_code=403)
    else:
        try:
            from tools.network.idkit.root_factor_policy import parse_armored_envelope
            envelope = parse_armored_envelope(personal.payload["armored_private_key"])
            factor = next(
                row for row in envelope["factors"]
                if row["factor_id"] == body["factor_id"]
            )
            if factor["type"] != "password" or body["factor_id"] not in envelope["access"]:
                raise ValueError("factor is not enabled for dashboard access")
            message = FACTOR_ACCESS_UNLOCK_DOMAIN + canonical_json({
                "v": 1,
                "challenge": body["challenge"],
                "factor_id": body["factor_id"],
                "origin": pending["origin"],
            })
            verify_signature(
                factor["access_public_key"], body["access_signature"], message,
            )
        except (IdkitError, StopIteration, ValueError):
            return JSONResponse({"ok": False, "error": (
                "the password factor access proof does not verify or is not "
                "enabled for dashboard access"
            )}, status_code=403)

    response = JSONResponse({"ok": True, "method": method,
                             "root_released": root_released,
                             "display_name": personal.payload.get("display_name")})
    try:
        token = mint_session_token(method, request=request)
    except (OSError, identity_sessions.SessionStoreError) as exc:
        return JSONResponse({"ok": False, "error": (
            "the unlock proof verified, but the dashboard could not create "
            f"a revocable session: {exc}"
        )}, status_code=503)
    attach_session_cookie(response, request, token)
    return response


async def post_unlock_password(request: Request) -> JSONResponse:
    """Verify a root or password-factor access proof → mint the session.

    A root-authorizing password satisfies the current policy locally and signs
    with the stored root. A dashboard-only password signs with its independent
    factor access key and does not release or warm the root.
    """
    return await _complete_challenge_unlock(request, "password")


async def post_unlock_combined(request: Request) -> JSONResponse:
    """Verify the combined (MFA) unlock: BOTH password AND passkey.

    An MFA identity has no standalone password or passkey factor — only the
    combined factor — so neither the password path nor the passkey path can
    open it. The browser gathers both, opens the armor with
    the factor-policy ceremony (locally — I1), and signs the challenge minted
    by ``…/unlock/password/options`` (the challenge is factor-agnostic). The
    server verifies the resulting root signature identically to the password
    path and mints a ``combined`` session. Without a combined unlock an MFA
    user could enable MFA and then never sign in.
    """
    return await _complete_challenge_unlock(request, "combined")


# ── operator-approved headless unlock ─────────────────────────────────


async def post_unlock_approval(request: Request) -> JSONResponse:
    """Redeem one personal-root-approved grant with ephemeral-key proof."""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    if not isinstance(body, dict) or set(body) != {"nonce", "proof"} \
            or not isinstance(body.get("nonce"), str) \
            or not isinstance(body.get("proof"), str):
        return JSONResponse({"ok": False, "error": (
            "body must carry only 'nonce' and 'proof' strings"
        )}, status_code=400)
    if not _valid_approval_nonce(body["nonce"]):
        return JSONResponse({"ok": False,
                             "error": "nonce must be 64 lowercase hex characters"},
                            status_code=400)
    try:
        grant = identity_sessions.get_access_grant(body["nonce"])
    except identity_sessions.SessionStoreError as exc:
        return JSONResponse({"ok": False, "error": (
            f"could not read the dashboard access grant: {exc}"
        )}, status_code=503)
    if grant is None:
        return JSONResponse({"ok": False, "error": "access grant not found"},
                            status_code=404)
    if grant["consumed_at"] is not None:
        return JSONResponse({"ok": False,
                             "error": "access grant has already been used"},
                            status_code=409)
    now = _now()
    if grant["expires_at"] <= now:
        return JSONResponse({"ok": False, "error": "access grant has expired"},
                            status_code=410)

    from tools.network.idkit.canonical import canonical_json
    from tools.network.idkit.errors import IdkitError
    from tools.network.idkit.keys import verify_signature

    proof_input = APPROVAL_REDEEM_SIGNING_DOMAIN + canonical_json({
        "v": 1, "nonce": body["nonce"],
    })
    try:
        verify_signature(grant["ephemeral_pub"], body["proof"], proof_input)
    except IdkitError:
        return JSONResponse({"ok": False,
                             "error": "the ephemeral-key proof does not verify"},
                            status_code=403)

    # Load the cookie key before the atomic datastore transition. If its file
    # cannot be read or created, the grant remains unconsumed and retryable.
    try:
        secret = _session_secret()
    except OSError as exc:
        return JSONResponse({"ok": False,
                             "error": f"could not load the session key: {exc}"},
                            status_code=503)
    issued_at = int(now)
    sid = secrets.token_hex(16)
    user_agent, source_ip = _request_session_metadata(request)
    try:
        redeemed = identity_sessions.redeem_access_grant(
            nonce=body["nonce"], sid=sid, now=now, created_at=issued_at,
            user_agent=user_agent, source_ip=source_ip,
        )
    except (ValueError, identity_sessions.SessionStoreError) as exc:
        return JSONResponse({"ok": False,
                             "error": f"could not create the approved session: {exc}"},
                            status_code=503)
    if redeemed["status"] == "not_found":
        return JSONResponse({"ok": False, "error": "access grant not found"},
                            status_code=404)
    if redeemed["status"] == "expired":
        return JSONResponse({"ok": False, "error": "access grant has expired"},
                            status_code=410)
    if redeemed["status"] == "consumed":
        return JSONResponse({"ok": False,
                             "error": "access grant has already been used"},
                            status_code=409)

    token = _token_for_persisted_session(
        sid=redeemed["sid"], method="approval",
        issued_at=redeemed["created_at"], expires_at=redeemed["expires_at"],
        secret=secret,
    )
    response = JSONResponse({
        "ok": True,
        "method": "approval",
        "grantee": redeemed["grantee"],
        "scope": redeemed["scope"],
        "expires_at": redeemed["expires_at"],
    })
    attach_session_cookie(
        response, request, token,
        max_age=max(1, redeemed["expires_at"] - issued_at),
    )
    return response


# ── session chrome + lock ─────────────────────────────────────────────


async def get_session(request: Request) -> JSONResponse:
    """What the chrome needs: is the gate enforced, are we unlocked."""
    if _mock_mode():
        return JSONResponse({"enforced": False, "unlocked": False,
                             "method": None,
                             "gate_disabled": gate_disabled()})
    payload = session_from_request(request)
    disabled = gate_disabled()
    return JSONResponse({
        # 'enforced' is what the gate actually DOES right now — the
        # kill-switch zeroes it even while enrollment exists, so the
        # chrome renders the forced-open marker instead of 'Locked'.
        "enforced": gate_enforced(),
        "unlocked": payload is not None,
        "method": (payload or {}).get("method"),
        "expires_at": (payload or {}).get("exp"),
        "gate_disabled": disabled,
    })


async def post_lock(request: Request) -> JSONResponse:
    """End this browser's server session and drop only its cookie."""
    payload = cookies.ours(request.headers, SESSION_COOKIE, _verified_session_payload)
    if payload is not None:
        try:
            identity_sessions.end_session(
                payload["sid"], reason="locked", now=_now(),
            )
        except identity_sessions.SessionStoreError as exc:
            # Still clear this browser's cookie.  A 503 is honest that the
            # durable row could not be changed; verification remains fail-closed
            # while the store is unavailable and the operator can retry.
            response = JSONResponse({"ok": False, "error": (
                f"could not end the server-side dashboard session: {exc}"
            )}, status_code=503)
            cookies.forget(response, request.headers.get("host"), SESSION_COOKIE)
            return response
    response = JSONResponse({"ok": True})
    cookies.forget(response, request.headers.get("host"), SESSION_COOKIE)
    return response


# ── the gate ──────────────────────────────────────────────────────────

#: Enrollment endpoints that must NOT stay open once enforcement is on:
#: an open register path would let anyone on the network enroll their
#: own credential and mint themselves a session. Agents never call
#: these. (POST /api/identity/personal needs no entry here — it refuses
#: overwrite with 409 once an identity exists, and an identity existing
#: is exactly when enforcement is on.)
_GATED_API_PATHS = frozenset({
    "/api/identity/passkey/register-options",
    "/api/identity/passkey/register",
})

#: The agent/container surface (graph CLI, dispatcher — ``/api/...``)
#: and the assets the Unlock page itself needs. Everything else is the
#: human path.
#:
#: ``/missions/`` is the one deliberate exception to "everything else is
#: the human path": Mission Control's chromeless site-serving route
#: (``/missions/<mission_id>``), operator-ratified to bypass the gate the
#: same way Present's high-entropy deck links do — the operator hands
#: these URLs to team members outside the dashboard, and the id itself
#: (a UUID4) is the access control until P2's identity shim exists. This
#: does NOT cover ``/mission-control`` (no trailing slash, hyphenated) —
#: that's the plugin's own management page and stays gated.
_OPEN_PREFIXES = ("/api/", "/static/", "/missions/")


def _path_is_gated(path: str) -> bool:
    if path in _GATED_API_PATHS:
        return True
    if path in {"/unlock", "/service-worker.js", "/favicon.ico"}:
        return False
    return not path.startswith(_OPEN_PREFIXES)


# ── Plugin pages a session bearer may open ─────────────────────────────────
# A plugin whose manifest says ``agent_pages: true`` (Design Studio, Present)
# opens its page shell and its ``/pages/<id>`` fragment for a valid session
# bearer as well as the operator's cookie, so an agent can render what it
# made without asking for a dashboard session. The shell carries no data;
# the plugin's API scopes every read to the bearer's organization
# (api_auth.caller_org_scope_hides). The ApiIdentityMiddleware does not
# authenticate non-/api paths, so the human gate validates the bearer itself.
_agent_page_prefixes: tuple[str, ...] = ()
_agent_page_paths: frozenset[str] = frozenset()


def register_agent_pages(plugins) -> None:
    """Admit a session bearer to every page of the *plugins* whose manifest
    declares ``agent_pages``; called once the plugin registry is loaded."""
    global _agent_page_prefixes, _agent_page_paths
    chosen = [p for p in plugins if p.manifest.agent_pages]
    _agent_page_prefixes = tuple(path for p in chosen for path in p.paths)
    _agent_page_paths = frozenset(f"/pages/{p.id}" for p in chosen)


def _path_admits_agent_bearer(path: str) -> bool:
    return path in _agent_page_paths or any(
        path == p or path.startswith(p + "/")
        for p in _agent_page_prefixes
    )


def _valid_bearer_session(scope) -> bool:
    """True when the request carries a valid, non-revoked session bearer."""
    token = None
    for name, value in scope.get("headers") or []:
        if name == b"authorization":
            parts = value.decode("latin-1").split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1]:
                token = parts[1]
            break
    if not token:
        return False
    try:
        import hashlib
        from tools.dashboard.dao import auth_db
        return auth_db.resolve_token(
            hashlib.sha256(token.encode()).hexdigest()) is not None
    except Exception:
        return False


class HumanGateMiddleware:
    """Enforce the dashboard session on the human/browser path only.

    Pure ASGI (not BaseHTTPMiddleware) so websocket handshakes are
    covered too: an unauthenticated ``/ws/terminal`` connect would
    otherwise hand out a shell prompt without ever loading a page.

    Fail-open-then-enforce: :func:`human_auth_enrolled` decides per
    request (cached, write-busted). :func:`gate_disabled` — the env-only
    DASHBOARD_AUTH recovery switch — short-circuits enforcement entirely
    and is checked before the enrollment read so a wedged settings DB
    can't defeat the escape hatch. Refusals: page loads redirect to
    ``/unlock?next=…`` so the human lands on the mockup's lock screen;
    fragment/API-shaped requests get 401 JSON; websockets get a 4401
    handshake close.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        if not _path_is_gated(path):
            await self.app(scope, receive, send)
            return
        # Dispatched in-process by the remote API: authenticated by its
        # handshake (remote_api.SCOPE_KEY is not settable over HTTP).
        if "autonomy.remote_caller" in scope:
            await self.app(scope, receive, send)
            return
        if not gate_enforced():
            await self.app(scope, receive, send)
            return
        # The set-up's own page, while there is no password to ask for: the
        # browser it was begun in signs in there by itself (unfinished_setup.py).
        # The page holds nothing; what it reads is guarded under /api.
        from tools.dashboard import unfinished_setup
        if path in unfinished_setup.PAGES and scope["type"] == "http" and await asyncio.to_thread(unfinished_setup.unfinished):
            await self.app(scope, receive, send)
            return
        if session_from_request(HTTPConnection(scope)) is not None:
            await self.app(scope, receive, send)
            return

        # A plugin page declared ``agent_pages`` admits a session bearer.
        if scope["type"] == "http" and _path_admits_agent_bearer(path) \
                and _valid_bearer_session(scope):
            await self.app(scope, receive, send)
            return

        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4401})
            return
        page = scope.get("method") in ("GET", "HEAD") and not path.startswith("/pages/") and path not in _GATED_API_PATHS
        if await asyncio.to_thread(unfinished_setup.unfinished):
            # Nobody has a password that could be asked for. /welcome says
            # where the set-up goes on; programs are not sent to /unlock,
            # which would lead back there.
            await (RedirectResponse("/welcome", status_code=303) if page else JSONResponse(
                {"ok": False, "error": unfinished_setup.SENTENCE, "code": unfinished_setup.ERROR}, status_code=409))(scope, receive, send)
            return
        if page:
            nxt = path
            query = scope.get("query_string") or b""
            if query:
                nxt += "?" + query.decode("latin-1")
            response: Response = RedirectResponse(
                "/unlock?next=" + urllib.parse.quote(nxt, safe=""),
                status_code=302)
        else:
            response = JSONResponse({"error": (
                "the dashboard is locked — unlock it first"
            ), "unlock": "/unlock"}, status_code=401,
                headers={"x-autonomy-unlock": "/unlock"})
        await response(scope, receive, send)


def sanitize_next(raw: str | None) -> str:
    """A same-site path for the post-unlock redirect, never an absolute
    or protocol-relative URL (open-redirect guard)."""
    if not raw or not raw.startswith("/") or raw.startswith("//") \
            or "\\" in raw or ":" in raw.split("?", 1)[0]:
        return "/"
    return raw



# ── the vault's one warm moment ───────────────────────────────────────


async def post_unlock_vault_keys(request: Request) -> JSONResponse:
    """Receive scoped decryption keys after the authenticated root unlock.

    The personal root stays in the client. Its audited X25519 recipient opens
    personal values.
    The existing organization signing-author handoff is separate from this
    personal recipient and is not provisioned by personal warm-up.
    Organization KEM keys are matched to current credentials, held in memory,
    and used to open persisted grants without publishing recovery records.
    """
    if session_from_request(request) is None:
        return JSONResponse({"ok": False, "error": (
            "bringing the vault up requires an unlocked session — this is the "
            "step AFTER proving possession of the root, not a way to skip it"
        )}, status_code=401)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"ok": False, "error": "body must be JSON"},
                            status_code=400)
    keys = body.get("generation_keys") if isinstance(body, dict) else None
    if not isinstance(keys, dict):
        logger.warning("vault bring-up refused (generation-keys-shape)")
        return JSONResponse({"ok": False, "error": (
            "body must carry 'generation_keys' as {state_id: hex}"
        )}, status_code=400)
    organization_kem_keys = body.get("organization_kem_keys", [])
    if not isinstance(organization_kem_keys, list):
        return JSONResponse({"ok": False, "error": "organization_kem_keys must be a list"},
                            status_code=400)
    decoded: dict[str, bytes] = {}
    for state_id, hexed in keys.items():
        if not isinstance(state_id, str) or not isinstance(hexed, str):
            logger.warning("vault bring-up refused (generation-keys-entry-shape)")
            return JSONResponse({"ok": False, "error": (
                "generation_keys must map a state id to a hex secret"
            )}, status_code=400)
        try:
            raw = bytes.fromhex(hexed)
        except ValueError:
            logger.warning(
                "vault bring-up refused (generation-key-not-hex): %s", state_id)
            return JSONResponse({"ok": False, "error": (
                f"generation key for {state_id} is not hex"
            )}, status_code=400)
        if len(raw) != 32:
            # Refuse rather than cache a wrong-length secret: it would fail
            # later, at a read, looking like a key-agreement problem.
            logger.warning(
                "vault bring-up refused (generation-key-wrong-length): %s "
                "is %d bytes", state_id, len(raw))
            return JSONResponse({"ok": False, "error": (
                f"generation key for {state_id} is {len(raw)} bytes, not 32"
            )}, status_code=400)
        decoded[state_id] = raw

    if "delegate_signing_key" in body:
        logger.warning(
            "vault bring-up refused (delegate-signing-key-shape)")
        return JSONResponse({"ok": False, "error": (
            "delegate_signing_key is unscoped; submit organization_delegates instead"
        )}, status_code=400)

    audited_private = body.get("delegate_audited_private_key")
    audited_public = body.get("delegate_audited_public_key")
    try:
        if (audited_private is None) != (audited_public is None):
            raise ValueError("both private and public keys are required")
        if audited_private is not None:
            audited_private, audited_public = _validate_audited_delegate_pair(
                audited_private, audited_public
            )
            _assert_audited_recipient_compatible(audited_public)
    except Exception as exc:  # noqa: BLE001 — fail before any warm seam lands
        logger.warning(
            "vault bring-up refused (audited-recipient): %s", exc)
        return JSONResponse({"ok": False, "error": (
            f"audited delegate recipient was refused: {exc}"
        )}, status_code=400)

    organization_delegates = {}
    try:
        loaded = _bring_vault_up(decoded)
        if audited_private is not None:
            _install_personal_audited_delegate(audited_private, audited_public)
        if body.get("organization_delegates"):
            # Off the event loop: each accept opens the org's ledger and folds
            # it, and a new grant appends to the org DB, which waits behind a
            # running sync apply (auto-kd6tl).
            organization_delegates = await asyncio.to_thread(
                _accept_organization_delegates, body["organization_delegates"])
        if audited_private is not None:
            # Certificate issuance may have failed before this first recipient
            # existed. Wake it at the exact state transition that removes that
            # blocker; do not depend on a later UI maintenance-report request.
            from tools.dashboard import service_certificate_manager

            service_certificate_manager.request_reconcile()
    except Exception as exc:  # noqa: BLE001 — one refusal shape to the caller
        logger.warning("vault bring-up failed", exc_info=True)
        return JSONResponse({"ok": False, "error": (
            f"the vault could not be brought up: {exc}"
        )}, status_code=500)
    if audited_private is not None:
        # Strictly after _install_personal_audited_delegate: the audited
        # write is a cold delegate seal against the recipient just published.
        _ensure_sealed_settings_pepper()
        _schedule_settings_signing_pass()
        _schedule_org_key_signing()
        _schedule_vault_releases()
    organization_recovery = await asyncio.to_thread(
        _accept_organization_kem_keys, organization_kem_keys)
    # Use the existing RAM-backed carrier at unlock as well as shutdown.
    snapshot = False
    try:
        snapshot = save_vault_across_hot_reload()
    except Exception:
        logger.exception("unlock: vault snapshot write raised")
    if not snapshot:
        # SAY SO IN THE RESPONSE. The UI reported "unlocked" five times while
        # the log said the next process would boot locked; that gap is what
        # made repeated unlock requests look reasonable.
        logger.warning(
            "unlock: this process is warm but NO ramfs snapshot was written — "
            "nothing is carried forward unless a later graceful shutdown "
            "writes one")
    return JSONResponse({
        "ok": True,
        "generations": loaded,
        # False means warm-but-not-durable: this process can serve, and a
        # restart returns to locked.
        "snapshot_persisted": snapshot,
        **({"organization_delegates": organization_delegates} if organization_delegates else {}),
        **({"organization_recovery": organization_recovery} if organization_recovery else {}),
    })


def _accept_organization_delegates(items: list) -> dict:
    """Accept each organization delegate handoff; runs in a worker thread."""
    from tools.dashboard.org_storage_delegate import accept

    results = {}
    for item in items:
        org = item["organization"]
        try:
            accept(item)
            results[org] = {"ok": True}
        except Exception as exc:
            logger.warning("organization delegate refused for %s: %s", org, exc)
            results[org] = {"ok": False, "error": str(exc)}
    return results


class _HandoffRefused(ValueError):
    """A refusal raised by the handoff itself: its text is a fixed sentence
    naming the check, never request data (auto-ehpfo)."""


def _refusal_cause(exc: BaseException) -> str:
    """What refused an organization encryption handoff, safe to show.

    The handoff's own refusals name their check. Anything raised further in
    (key parsing, fold verification, recovery) is named by its class and the
    frame that raised it, and NEVER by its message, which may carry private
    input. organization-encryption-refused alone, as before, left nobody
    able to tell which of about ten sites fired (auto-ehpfo)."""
    if isinstance(exc, _HandoffRefused):
        return str(exc)
    import traceback

    frames = traceback.extract_tb(exc.__traceback__)
    where = (f" at {Path(frames[-1].filename).name}:{frames[-1].lineno} in {frames[-1].name}"
             if frames else "")
    return f"{type(exc).__name__}{where}"


def _accept_organization_kem_keys(items: list) -> dict:
    """Accept each organization encryption handoff; runs in a worker thread."""
    results = {}
    for item in items:
        org = item.get("organization") if isinstance(item, dict) else None
        label = org if isinstance(org, str) else "unknown"
        try:
            recovered = _accept_organization_kem_key(item)
            results[label] = {"ok": True, "recovered": recovered}
        except Exception as exc:
            # Never echo request data or exception text containing private input.
            cause = _refusal_cause(exc)
            logger.warning("organization encryption handoff refused for %s: %s", label, cause)
            results[label] = {"ok": False, "error": f"organization-encryption-refused: {cause}"}
    return results


def _accept_organization_kem_key(item: dict) -> int:
    """Validate membership, optionally publish initial public KEM, retain private in RAM."""
    from tools.dashboard.signon_preparation import organization_encryption_recovery
    from tools.network.storagekit.keycontrol import KeyControlStore
    from tools.vault.db_content_store import vault_db_path_for
    from tools.vault.unlock import recover_organization_generations, current_recovery_credentials

    org = item["organization"]
    if not isinstance(org, str) or not org:
        raise _HandoffRefused("organization required")
    context = organization_encryption_recovery(org)
    if item["genesis_id"] != context["genesis_id"]:
        raise _HandoffRefused("organization genesis mismatch")
    publication = item.get("kem_credential")
    if publication is not None:
        from tools.network.ledger import LedgerStore, org_ledger_db_path
        from tools.network.storagekit.credentials import verify_against_fold

        with LedgerStore(org_ledger_db_path(org)) as ledger:
            frontier = ledger.fold(now=int(time.time() * 1000))
            proposed = verify_against_fold(publication, frontier)
            if proposed.kem_key_id != item["kem_key_id"]:
                raise _HandoffRefused("organization credential key id mismatch")
            if not proposed.authority_heads or not set(proposed.authority_heads).issubset(ledger.ledger.all_ids()):
                raise _HandoffRefused("organization credential cites unknown authority")
            _validate_audited_delegate_pair(item["persona_kem_private_key"], proposed.kem_public_key)
            with KeyControlStore(vault_db_path_for(org)) as key_control:
                current = current_recovery_credentials(frontier, key_control, ledger.ledger.ancestry)
                if any(c.persona == proposed.persona and c.kem_key_id != proposed.kem_key_id
                       for c in current):
                    raise _HandoffRefused("initial setup cannot replace an organization credential")
                key_control.accept_credential(proposed)
        context = organization_encryption_recovery(org)
    credential = next((c for c in context["credentials"]
                       if c["kem_key_id"] == item["kem_key_id"]), None)
    if credential is None:
        raise _HandoffRefused("no current organization credential")
    private, _ = _validate_audited_delegate_pair(
        item["persona_kem_private_key"], credential["kem_public_key"])
    # Same process-lifetime custody as the personal KEM, not a vaulted Setting.
    held = _VAULT_CACHE.setdefault("organization_kem_keys", {})
    held.setdefault(context["genesis_id"], {})[credential["kem_key_id"]] = private
    ledger = _fold_for(org)
    if ledger is None:
        raise _HandoffRefused("organization ledger is not founded")
    with KeyControlStore(vault_db_path_for(org)) as key_control:
        recovered = recover_organization_generations(context["genesis_id"], {credential["kem_key_id"]: private},
                                                     key_control, _VAULT_CACHE["cache"], ledger[1:])
    recovered += _open_private_view(org, {credential["kem_key_id"]: private})
    # Crib §15 repair: a holder's sign-in provisions members admission missed.
    provision_organization_members(org)
    return recovered


def _validate_audited_delegate_pair(private_hex: object,
                                    public_hex: object) -> tuple[str, str]:
    """Return one canonical matching X25519 private/public pair."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    if not isinstance(private_hex, str) or not isinstance(public_hex, str):
        raise ValueError("keys must be lowercase hexadecimal strings")
    try:
        private = bytes.fromhex(private_hex)
        public = bytes.fromhex(public_hex)
    except ValueError as exc:
        raise ValueError("keys must be lowercase hexadecimal strings") from exc
    if len(private) != 32 or len(public) != 32 \
            or private.hex() != private_hex or public.hex() != public_hex:
        raise ValueError("keys must each be canonical 32-byte hexadecimal")
    derived_public = (
        X25519PrivateKey.from_private_bytes(private)
        .public_key()
        .public_bytes_raw()
    )
    if derived_public != public:
        raise ValueError("public key does not match private key")
    return private_hex, public_hex


def _install_personal_audited_delegate(private_hex: str,
                                       public_hex: str) -> None:
    """Publish and warm a validated root-derived audited recipient."""
    from tools.graph.schemas.vault_policy_class import VAULT_POLICY_CLASS_SET_ID
    from tools.vault.key_holder import _scoped_db
    from tools.vault.store import VaultStore

    with VaultStore(_scoped_db(VAULT_POLICY_CLASS_SET_ID, None)) as store:
        store.put_delegate_audited_recipient(public_hex)
    settings_ops.set_personal_delegate_audited_key(private_hex)
    _VAULT_CACHE["audited_delegate"] = private_hex


def _release_to_host() -> None:
    """Release every autonomy.host.release row, then the backup's non-secret
    offsite.env beside its secrets (last: the cron run needs both). Neither
    raises."""
    from tools.dashboard import host_release
    from tools.dashboard.plugins.backup import credentials as backup_credentials

    host_release.release_all()
    backup_credentials.release_offsite()


def _schedule_vault_releases() -> None:
    """Once the audited delegate is warm, release vault values to the host
    processes that cannot open the vault themselves (auto-5gdao): the
    autonomy.host.release rows.
    Off the unlock's own path; never fails the unlock."""
    try:
        import threading

        threading.Thread(target=_release_to_host,
                         name="host-credential-release", daemon=True).start()
        from tools.graph import harness_credentials

        threading.Thread(target=harness_credentials.fold_where_due,
                         name="harness-account-fold", daemon=True).start()
    except Exception:  # noqa: BLE001
        logger.warning("vault releases could not be scheduled", exc_info=True)


def _schedule_org_key_signing() -> None:
    """Sign the key row of an organization founded here (org_key_signed), off
    the path of the founding and the sign-in, which never fail for it."""
    try:
        from tools.dashboard import org_key_signed

        threading.Thread(target=org_key_signed.sign_all, name="org-key-signing", daemon=True).start()
    except Exception:  # noqa: BLE001
        logger.warning("the signing of organizations' key rows could not be scheduled", exc_info=True)


def _schedule_settings_signing_pass() -> None:
    """TEMPORARY (auto-qrmlg.6 S4): once the audited delegate is warm, sign
    the organization settings rows that predate signed writes, off the
    unlock's own path. Idempotent and election-gated inside; removed with
    tools/dashboard/settings_signing_pass.py when the fleet has migrated."""
    try:
        from tools.dashboard import settings_signing_pass

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            loop.run_in_executor(None, settings_signing_pass.run_after_unlock)
        else:
            import threading

            threading.Thread(
                target=settings_signing_pass.run_after_unlock,
                name="settings-signing-pass", daemon=True,
            ).start()
    except Exception:  # noqa: BLE001 — never fail the unlock for this
        logger.warning("settings signing pass could not be scheduled", exc_info=True)


async def post_settings_signing_pass(request: Request) -> JSONResponse:
    """POST /api/settings/signing-pass — TEMPORARY (auto-qrmlg.6 S4).
    Body ``{"org": slug | null, "apply": bool}``; ``apply`` defaults to
    false (a report of what would be signed). Operator authority. Runs the
    pass in a worker thread and returns its per-store reports."""
    from tools.dashboard.api_auth import principal_from_request

    if not principal_from_request(request).global_authority:
        return JSONResponse(
            {"error": "the settings signing pass requires operator authority"},
            status_code=403,
        )
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    org = body.get("org")
    orgs = [str(org)] if isinstance(org, str) and org else None
    apply = bool(body.get("apply", False))
    from tools.dashboard import settings_signing_pass

    reports = await asyncio.to_thread(settings_signing_pass.run, apply=apply, orgs=orgs)
    return JSONResponse({"ok": True, "apply": apply, "reports": reports})


def _ensure_sealed_settings_pepper() -> None:
    """Mint the shared sealed-settings pepper once the audited seam is warm.

    Runs strictly AFTER :func:`_install_personal_audited_delegate` — the
    audited write is a cold delegate seal that fails without the published
    recipient. Best-effort by design: a failed mint leaves sealed stores
    unaddressable until the next unlock retries it, and must never fail the
    unlock itself. Presence in any state short-circuits inside
    ``ensure_pepper_minted`` — re-minting would orphan every store address.
    """
    try:
        from tools.graph.sealed_settings import ensure_pepper_minted

        if ensure_pepper_minted():
            logger.info("sealed-settings pepper minted at vault bring-up")
    except Exception:  # noqa: BLE001 — provisioning is best-effort here
        logger.warning("sealed-settings pepper mint failed", exc_info=True)


def _published_audited_recipient() -> str | None:
    """The recipient this dashboard has published, None before the first."""
    from tools.graph.schemas.vault_policy_class import VAULT_POLICY_CLASS_SET_ID
    from tools.vault.errors import VaultError
    from tools.vault.key_holder import _scoped_db
    from tools.vault.store import VaultStore

    with VaultStore(_scoped_db(VAULT_POLICY_CLASS_SET_ID, None)) as store:
        try:
            return store.get_delegate_audited_recipient()
        except VaultError as exc:
            if "no audited delegate recipient is published" in str(exc):
                return None
            raise


def _assert_audited_recipient_compatible(public_hex: str) -> None:
    """Refuse root-recipient drift before any process-warm seam changes."""
    from tools.vault.errors import VaultError

    if _published_audited_recipient() not in (None, public_hex):
        raise VaultError(
            "the audited delegate recipient belongs to a different root; "
            "root rotation requires explicit re-provisioning"
        )


def _bring_vault_up(generation_keys: dict) -> int:
    """Install the vault seams for this process. Returns how many keys landed.

    Split out so the route stays about the request and this stays about the
    wiring — and so a test can drive the wiring without a session cookie.
    """
    from tools.vault.bringup import register_vault_for_unlock

    cache = register_vault_for_unlock(
        generation_keys=generation_keys,
        author_provider=_agent_delegate,
        org_ledger_provider=_org_fold,
        cache=_VAULT_CACHE.get("cache"),
        organization_kem_provider=lambda genesis: _VAULT_CACHE.get("organization_kem_keys", {}).get(genesis, {}),
        private_view_provider=private_view,
    )
    _VAULT_CACHE["cache"] = cache
    return len(cache.secrets)


#: Survives across unlocks within one process, so unlocking a second
#: organization adds to the same cache rather than replacing it.
_VAULT_CACHE: dict = {}


def _agent_delegate(org):
    """The attenuated delegate's signing key, or None before one is held.

    This is the organization storage-author seam, not the personal audited
    decryption recipient. Personal warm-up deliberately does not supply it.
    """
    from tools.dashboard.org_storage_delegate import signing_key
    return signing_key(org)


def provision_organization_members(slug) -> int:
    """Grant every unprovisioned current member of every audience its held heads.

    Crib §15 / graph://52d41773-fb9 §5.5: the approver's dashboard runs this on
    admission, and any holder's sign-in runs it as the repair. It reads the
    seams the sealer is given — the fold, the storage delegate, the shared
    key cache — and grants only the current heads: a head reaches every
    ancestor through its bridges, which is FULL history. The audiences are the
    organization and each chartered secret group, so the same call provisions
    a newcomer after a group add and a member's superseding credential after a
    rotation (its new ``kem_key_id`` is unprovisioned). Returns how many grants
    were persisted; 0 when this process holds no delegate, no keys or no
    founded ledger, so the next holder's sign-in provisions instead.
    """
    from tools.network.storagekit.distribution import provision_missing
    from tools.network.storagekit.groups import audiences
    from tools.network.storagekit.keycontrol import KeyControlStore
    from tools.vault.db_content_store import vault_db_path_for
    from tools.vault.key_sealer import member_credentials
    from tools.vault.storage_object import Holdings

    grantor = _agent_delegate(slug)
    cache = _VAULT_CACHE.get("cache")
    ledger = _fold_for(slug)
    if grantor is None or cache is None or ledger is None:
        return 0
    frontier, _fold_at, authority_ancestry = ledger
    secrets = cache.secrets
    persisted = 0
    with KeyControlStore(vault_db_path_for(slug)) as key_control:
        holdings = Holdings(
            secrets=secrets,
            descriptors=key_control.states,
            bridges=list(key_control.accepted_bridges()),
        )
        for audience in audiences(frontier):
            credentials = member_credentials(
                frontier, audience.members, key_control, authority_ancestry
            )
            grants = provision_missing(
                grantor,
                audience.domain_id,
                audience.members,
                {credential.persona: credential for credential in credentials},
                holdings.usable_heads(audience.domain_id),
                secrets,
                key_control.accepted_grants(),
                sorted(frontier.heads),
            )
            for grant in grants:
                key_control.accept_grant(grant)
            persisted += len(grants)
    view = private_view(slug)
    if view is not None:
        persisted += view.provision(grantor, cache)
    return persisted


def private_view(org):
    """This process's private view of *org* (its private groups, in RAM), or
    None before the member's organization KEM key is held."""
    return _VAULT_CACHE.get("private_views", {}).get(org)


def _open_private_view(org, kem_keys: dict) -> int:
    """Build or extend *org*'s private view from the pool with *kem_keys*
    and load the generations its grants open; returns how many. Lives
    beside the KEM keys it reads with, for the life of the process."""
    from tools.vault.private_domain import PrivateView

    views = _VAULT_CACHE.setdefault("private_views", {})
    view = views.get(org)
    if view is None:
        view = views[org] = PrivateView(org, kem_keys)
    else:
        view.add_kem_keys(kem_keys)
    view.refresh()
    recovered = view.recover(_VAULT_CACHE["cache"])
    view.refresh(_VAULT_CACHE["cache"], _agent_delegate(org))
    # The member's group workspaces become readable with the view (B5).
    from agents import workspace_settings

    workspace_settings.invalidate_caches()
    return recovered


# ── Surviving a GRACEFUL hot reload (auto-a1pub) ─────────────────────────────
#
# A dashboard hot reload restarts the process. The in-memory vault cache dies,
# and cold recovery needs a human unlock — the accepted cost of a REBOOT
# (crib §10). A graceful reload is not a reboot: the shutdown hook runs, so it
# can hand the warm keys to the next process through the ramfs key cache and
# come back warm with nobody present.
#
# What crosses: the personal audited decryption key and organization KEM keys.
# (`_HOTRELOAD_KEM` is only cleared: a pre-2026-10-02 process may have left
# the retired personal KEM carrier behind.) None grants membership or signs anything.
# The snapshot uses the existing ramfs carrier: no disk fallback, no reboot
# persistence. Successful restoration consumes it; failed application retains
# it for a retry. It is written at unlock and at graceful shutdown.


def _keycache_dir() -> "Path":
    from pathlib import Path

    override = os.environ.get("AUTONOMY_KEYCACHE_MOUNT")
    if override:
        return Path(override)
    from agents.secret_ramfs import KEYCACHE_MOUNT

    return Path(KEYCACHE_MOUNT)


def _keycache_write(name: str, data: bytes) -> None:
    from tools.network.storagekit.memory_cache import assert_memory_backed

    directory = _keycache_dir()
    assert_memory_backed(directory)  # ramfs only — refuses tmpfs/disk
    path = directory / name
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)  # flushed before we return
    finally:
        os.close(fd)


def _keycache_read(name: str) -> "bytes | None":
    from tools.network.storagekit.memory_cache import assert_memory_backed

    path = _keycache_dir() / name
    if not path.exists():
        return None
    assert_memory_backed(path.parent)
    return path.read_bytes()


def _keycache_clear(name: str) -> None:
    try:
        (_keycache_dir() / name).unlink()
    except FileNotFoundError:
        pass


_HOTRELOAD_KEM = "vault.hotreload.kem"
_HOTRELOAD_AUDITED_DELEGATE = "vault.hotreload.audited-delegate"
_HOTRELOAD_ORGANIZATION_KEM = "vault.hotreload.organization-kem"


def _clear_vault_snapshot() -> None:
    _keycache_clear(_HOTRELOAD_KEM)
    _keycache_clear(_HOTRELOAD_AUDITED_DELEGATE)
    _keycache_clear(_HOTRELOAD_ORGANIZATION_KEM)
    # Discard the obsolete signing-key file from a pre-cleanup process too.
    _keycache_clear("vault.hotreload.delegate")


#: Serializes snapshot writers: the reload notice (a worker thread), unlock,
#: the lifespan shutdown, and the SIGTERM handler (auto-wb6ok).
_SNAPSHOT_LOCK = threading.Lock()


def save_vault_across_hot_reload(*, blocking: bool = True) -> bool:
    """Retain personal and organization decryption keys in the existing RAM carrier.

    The audited recipient suffices for personal values; organization KEM keys
    ride their own carrier. No signing key is saved.

    ``blocking=False`` is the SIGTERM path (:func:`save_vault_on_sigterm`):
    it runs between bytecodes of whatever the main thread was doing, so it
    must never wait on a lock that code may hold. If another snapshot is in
    progress it skips; that snapshot, or the lifespan one, still lands.
    """
    if not _SNAPSHOT_LOCK.acquire(blocking=blocking):
        logger.warning("vault snapshot skipped: another snapshot write is in progress")
        return False
    try:
        return _save_vault_snapshot()
    finally:
        _SNAPSHOT_LOCK.release()


def save_vault_on_sigterm() -> bool:
    """The SIGTERM-handler snapshot (installed by
    ``worker_handoff.install_snapshot_on_sigterm``). Locks on this path: only
    the non-blocking ``_SNAPSHOT_LOCK`` try-acquire, plus logging's re-entrant
    handler locks. ``_VAULT_CACHE`` is a plain dict, the key cache writes are
    bare ``os`` calls, and libc for the ramfs check is cached
    (:func:`prepare_sigterm_snapshot`), so nothing forks or imports.

    Runs on every SIGTERM, including a plain container stop, exactly as the
    lifespan-shutdown snapshot always has; no new exposure. A log line from
    here can hit "reentrant call inside BufferedWriter" when the signal
    interrupted a write to the same stream; logging's handleError swallows
    it and only that line is lost, never the snapshot."""
    return save_vault_across_hot_reload(blocking=False)


def prepare_sigterm_snapshot() -> None:
    """Load everything the SIGTERM snapshot touches, ahead of the signal."""
    from tools.network.storagekit import memory_cache

    memory_cache._libc()
    _keycache_dir()


def _save_vault_snapshot() -> bool:
    audited_delegate = _VAULT_CACHE.get("audited_delegate")
    if not audited_delegate:
        logger.warning("vault snapshot NOT written: missing audited recipient")
        return False
    try:
        _keycache_clear(_HOTRELOAD_KEM)
        _keycache_write(_HOTRELOAD_AUDITED_DELEGATE, audited_delegate.encode("ascii"))
        organization_keys = _VAULT_CACHE.get("organization_kem_keys", {})
        if organization_keys:
            _keycache_write(_HOTRELOAD_ORGANIZATION_KEM,
                            json.dumps(organization_keys, separators=(",", ":")).encode("ascii"))
        else:
            _keycache_clear(_HOTRELOAD_ORGANIZATION_KEM)
        _keycache_clear("vault.hotreload.delegate")
        logger.warning("vault snapshot written: personal decryption keys and %d org KEM scopes",
                       len(organization_keys))
        return True
    except Exception:
        logger.exception("vault snapshot write FAILED")
        _clear_vault_snapshot()
        return False


def restore_vault_across_hot_reload() -> bool:
    """Restore personal keys first, then organization keys independently.

    Consume after successful apply only; retain the snapshot on transient error.
    """
    if _personal_member() is None:
        # The key cache outlives the volumes: after a reset it still holds the
        # erased dashboard's keys. Taken over, they would be published here as
        # this dashboard's own and refuse every identity created from then on.
        # Not discarded: "no identity" can also be a row this code cannot read
        # (an older version, a volume not mounted).
        if _keycache_read(_HOTRELOAD_AUDITED_DELEGATE):
            logger.warning("vault snapshot left alone: this dashboard has no identity to open")
        return False
    audited_raw = _keycache_read(_HOTRELOAD_AUDITED_DELEGATE)
    if not audited_raw:
        logger.warning("vault snapshot NOT restored: missing audited recipient")
        _clear_vault_snapshot()
        return False
    try:
        generation_keys = {}
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

        audited_private_hex = audited_raw.decode("ascii").strip()
        audited_public_hex = (
            X25519PrivateKey.from_private_bytes(bytes.fromhex(audited_private_hex))
            .public_key().public_bytes_raw().hex()
        )
        private_hex, public_hex = _validate_audited_delegate_pair(
            audited_private_hex, audited_public_hex
        )
        published = _published_audited_recipient()
        if published is None:
            # _install_personal_audited_delegate stores the recipient before
            # this process can hold, or save, the key: these are not its own.
            logger.warning("vault snapshot left alone: this dashboard never stored its recipient")
            return False
        if published != public_hex:
            logger.warning("vault snapshot discarded: its keys belong to another identity than "
                           "this dashboard's")
            _clear_vault_snapshot()
            return False
        _bring_vault_up(generation_keys)
        _install_personal_audited_delegate(private_hex, public_hex)
        _ensure_sealed_settings_pepper()
        _schedule_settings_signing_pass()
        _schedule_org_key_signing()
        _schedule_vault_releases()
        logger.info(
            "vault keys successfully hot-reloaded: personal recipient")
    except Exception:
        logger.exception("vault hot-reload restore failed; retaining snapshot")
        return False
    # Personal restoration succeeded. An org failure must not undo it, nor
    # discard valid held keys just because no synchronized grant opens yet.
    try:
        _restore_organization_kem_keys(_keycache_read(_HOTRELOAD_ORGANIZATION_KEM))
    except Exception:
        logger.warning("organization KEM restore unavailable; personal vault restored")
    _clear_vault_snapshot()
    return True


def _restore_organization_kem_keys(raw):
    """Restore validated memory-carrier entries, then open each existing org.

    Stable genesis identifies keys. Local slugs only locate already-existing
    stores; recovery never creates an org or persists a key-control record.
    """
    if not raw:
        return
    from tools.graph import org_ops
    from tools.data_paths import LOCAL_STORE_KEYS
    from tools.network.ledger import LedgerStore, org_ledger_db_path
    from tools.network.storagekit.keycontrol import KeyControlStore
    from tools.vault.db_content_store import vault_db_path_for
    from tools.vault.unlock import recover_organization_generations

    def valid_hex(value):
        return isinstance(value, str) and len(value) == 64 and bytes.fromhex(value).hex() == value

    restored = json.loads(raw)
    held = _VAULT_CACHE.setdefault("organization_kem_keys", {})
    for genesis, keys in restored.items():
        try:
            if not valid_hex(genesis) or not isinstance(keys, dict):
                raise ValueError("invalid scope")
            for key_id, private in keys.items():
                try:
                    if not valid_hex(key_id) or not valid_hex(private):
                        raise ValueError("invalid key")
                    held.setdefault(genesis, {})[key_id] = private
                except (TypeError, ValueError):
                    logger.warning("invalid organization KEM carrier entry skipped")
        except (TypeError, ValueError):
            logger.warning("invalid organization KEM carrier scope skipped")
    for ref in org_ops.list_orgs():
        if ref.slug in LOCAL_STORE_KEYS:
            continue
        try:
            path = org_ledger_db_path(ref.slug)
            if not path.exists():
                continue
            with LedgerStore(path) as ledger:
                genesis = ledger.ledger.genesis_id
            if genesis not in held:
                continue
            ledger = _fold_for(ref.slug)
            if ledger is None:
                continue
            with KeyControlStore(vault_db_path_for(ref.slug)) as key_control:
                recover_organization_generations(genesis, held[genesis], key_control,
                                                _VAULT_CACHE["cache"], ledger[1:])
            _open_private_view(ref.slug, held[genesis])
        except Exception:
            logger.warning("organization grant restore unavailable for %s", ref.slug)


def _fold_for(slug):
    """``(frontier, fold_at, authority_ancestry)`` for *slug*, or None.

    The three ledger seams the sealer needs, and they are NOT interchangeable:
    ``frontier`` is a folded VALUE for seal_revision, ``fold_at`` is a CALLABLE
    that folds at a descriptor's own cited heads, and the ancestry is the
    AUTHORITY ledger's — a different DAG from the storage one.

    Returns None when the ledger has no genesis, which is what an unfounded
    store looks like. The sealer turns that into a refusal naming the
    organization rather than a crash naming a missing attribute.
    """
    from tools.network.ledger import LedgerStore, org_ledger_db_path
    from tools.network.ledger.fold import fold

    # The store is read once and closed here: folding needs only the
    # in-memory ledger it hydrates. The returned fold_at used to close over
    # the open store, and the vault key holder calls this on every
    # organization read (the connector's channel-key requests, ~1/s), so
    # each call left one orgs/<slug>.db connection open until the worker
    # hit its 65,536-descriptor limit (2026-11-23).
    try:
        with LedgerStore(org_ledger_db_path(slug)) as store:
            ledger = store.ledger
    except Exception:
        return None
    try:
        frontier = fold(ledger)
    except Exception:
        # No genesis: an unfounded store, not an error worth raising here.
        return None
    return (
        frontier,
        lambda heads: fold(ledger, heads=list(heads)),
        ledger.ancestry,
    )


def _org_fold(org):
    """The organization's folded ledger, or None if it is not founded."""
    return _fold_for(org) if org else None





from tools.dashboard.signon_preparation import get_preparation

ROUTES = [
    # TEMPORARY (auto-qrmlg.6 S4): removed with settings_signing_pass.py.
    Route("/api/settings/signing-pass", post_settings_signing_pass, methods=["POST"]),
    Route("/api/identity/unlock/preparation", get_preparation, methods=["GET"]),
    Route("/api/identity/unlock/passkey/options", post_unlock_passkey_options,
          methods=["POST"]),
    Route("/api/identity/unlock/passkey", post_unlock_passkey,
          methods=["POST"]),
    Route("/api/identity/unlock/password/options", post_unlock_password_options,
          methods=["POST"]),
    Route("/api/identity/unlock/combined", post_unlock_combined,
          methods=["POST"]),
    Route("/api/identity/unlock/password", post_unlock_password,
          methods=["POST"]),
    Route("/api/identity/unlock/approval", post_unlock_approval,
          methods=["POST"]),
    Route("/api/identity/unlock/vault-keys", post_unlock_vault_keys,
          methods=["POST"]),
    Route("/api/identity/session", get_session, methods=["GET"]),
    Route("/api/identity/lock", post_lock, methods=["POST"]),
]
